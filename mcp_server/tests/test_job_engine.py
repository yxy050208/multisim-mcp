"""COM-free tests for durable and process-isolated experiment jobs."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import DEFAULT, patch

from multisim_mcp import job_engine, job_worker
from multisim_mcp.job_engine import ExperimentJobManager, output_lease


SUCCESS_WORKER = r"""
import json, sys
from pathlib import Path
request = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
root = Path(request['spec']['output_dir'])
root.mkdir(parents=True, exist_ok=True)
for name in ('circuit.ms14', 'circuit.ms14.xml', 'schematic.png', 'data.csv',
             'result.raw', 'run.log', 'run.txt', 'circuit.cir', 'plot.svg', 'report.md'):
    (root / name).write_bytes(b'fixture')
Path(request['progress_path']).write_text(
    json.dumps({'stage': 'complete', 'progress': 100, 'message': 'done'}),
    encoding='utf-8',
)
result = {
    'success': True,
    'experiment_id': 'worker-placeholder',
    'resources': {},
    'schematic': {'success': True},
    'simulation': {'success': True},
    'report': str(root / 'report.md'),
    'plot': str(root / 'plot.svg'),
    'output_dir': str(root),
}
Path(request['result_path']).write_text(
    json.dumps({'success': True, 'result': result}), encoding='utf-8'
)
"""

SERIAL_WORKER = r"""
import json, os, sys, time
from pathlib import Path
request = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
marker = Path(request['spec']['serial_marker'])
violation = marker.with_suffix('.violation')
try:
    descriptor = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    os.close(descriptor)
except FileExistsError:
    violation.write_text('workers overlapped', encoding='utf-8')
time.sleep(0.4)
marker.unlink(missing_ok=True)
""" + SUCCESS_WORKER

SUCCESS_SWEEP_WORKER = r"""
import json, sys
from pathlib import Path
request = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
root = Path(request['spec']['output_dir'])
root.mkdir(parents=True, exist_ok=True)
(root / 'summary.json').write_text(
    json.dumps({'schema_version': 1, 'result_type': 'sweep', 'run_count': 2}),
    encoding='utf-8',
)
(root / 'data.csv').write_text('run_id,status\nrun-0001,measured\n', encoding='utf-8')
result = {
    'success': True,
    'result_type': 'sweep',
    'sweep_id': 'worker-placeholder',
    'resources': {},
    'summary': str(root / 'summary.json'),
    'data': str(root / 'data.csv'),
    'output_dir': str(root),
    'run_count': 2,
}
Path(request['result_path']).write_text(
    json.dumps({'success': True, 'result': result}), encoding='utf-8'
)
"""

SUCCESS_OPTIMIZATION_WORKER = r"""
import json, sys
from pathlib import Path
request = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
root = Path(request['spec']['output_dir'])
root.mkdir(parents=True, exist_ok=True)
summary = root / 'optimization.json'
summary.write_text(json.dumps({'schema_version': 1, 'status': 'optimized'}), encoding='utf-8')
result = {
    'schema_version': 1,
    'success': True,
    'status': 'optimized',
    'optimization_id': 'optimization-test',
    'output_dir': str(root),
    'summary': str(summary),
}
Path(request['result_path']).write_text(
    json.dumps({'success': True, 'result': result}), encoding='utf-8'
)
"""


def _spec(output_dir: str, **overrides: object) -> dict[str, object]:
    value: dict[str, object] = {
        "netlist": "V1 a 0 1\nR1 a 0 1k\n.end\n",
        "commands": "op",
        "output_dir": output_dir,
        "title": "job test",
        "timeout": 1.0,
        "max_points": 10,
        "overwrite": False,
        "job_timeout": 5.0,
        "heartbeat_timeout": 2.0,
    }
    value.update(overrides)
    return value


def _wait_terminal(manager: ExperimentJobManager, job_id: str, seconds: float = 8) -> dict:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        record = manager.get(job_id)
        if record["state"] in {"succeeded", "failed", "cancelled", "timed_out"}:
            return record
        time.sleep(0.05)
    raise AssertionError(f"job did not finish: {manager.get(job_id)}")


class DurableJobStateTest(unittest.TestCase):
    def test_atomic_json_retries_transient_replace_denial(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for module in (job_engine, job_worker):
                with self.subTest(writer=module.__name__):
                    target = Path(tmp) / "progress.json"
                    target.write_text('{"progress": 10}', encoding="utf-8")
                    denied = PermissionError(13, "simulated sharing violation", str(target))
                    with patch.object(
                        os, "replace", wraps=os.replace, side_effect=[denied, DEFAULT]
                    ) as replace:
                        module._atomic_json(target, {"progress": 20})

                    self.assertEqual(replace.call_count, 2)
                    self.assertEqual(
                        json.loads(target.read_text(encoding="utf-8")), {"progress": 20}
                    )

    def test_default_worker_inherits_frontend_import_roots(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = ExperimentJobManager(Path(tmp) / "state", start=False)
            try:
                self.assertEqual(manager._worker_command[:2], [sys.executable, "-c"])
                bootstrap = manager._worker_command[2]
                self.assertIn("sys.path[:0]", bootstrap)
                self.assertIn("multisim_mcp.job_worker", bootstrap)
            finally:
                manager.shutdown()

    def test_submit_hides_spec_rejects_duplicate_and_cancels_queue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manager = ExperimentJobManager(root / "state", start=False)
            try:
                submitted = manager.submit(_spec(str(root / "out")))
                record = manager.get(submitted["job_id"])
                self.assertEqual(record["state"], "queued")
                self.assertNotIn("spec", record)
                self.assertNotIn("V1 a 0", json.dumps(record))
                with self.assertRaisesRegex(RuntimeError, "already owns"):
                    manager.submit(_spec(str(root / "out")))
                cancelled = manager.cancel(submitted["job_id"])
                self.assertEqual(cancelled["state"], "cancelled")
                self.assertIsNotNone(cancelled["finished_at"])
                retried = manager.retry(submitted["job_id"])
                retry_record = manager.get(retried["job_id"])
                self.assertEqual(retry_record["retry_of"], submitted["job_id"])
                self.assertEqual(retry_record["mcp_task_status"], "working")
            finally:
                manager.shutdown()

    def test_approval_bound_submission_is_idempotent_after_queue_persist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manager = ExperimentJobManager(root / "state", start=False)
            try:
                first_spec = _spec(
                    str(root / "out"),
                    approval_id="search-approval-1234567890abcdef1234567890abcdef",
                    search_plan_spec_sha256="a" * 64,
                )
                first = manager.submit(first_spec)
                replay = manager.submit(dict(first_spec))
                self.assertEqual(replay["job_id"], first["job_id"])
                changed = dict(first_spec)
                changed["search_plan_spec_sha256"] = "b" * 64
                with self.assertRaisesRegex(RuntimeError, "bound to a different"):
                    manager.submit(changed)
            finally:
                manager.shutdown()

    def test_interrupted_before_first_dispatch_is_requeued_on_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            first = ExperimentJobManager(state, start=False)
            submitted = first.submit(_spec(str(Path(tmp) / "out")))
            record_path = state / "records" / f"{submitted['job_id']}.json"
            stored = json.loads(record_path.read_text(encoding="utf-8"))
            stored["state"] = "running"
            stored["stage"] = "simulation"
            record_path.write_text(json.dumps(stored), encoding="utf-8")
            first.shutdown()

            second = ExperimentJobManager(state, start=False)
            try:
                recovered = second.get(submitted["job_id"])
                self.assertEqual(recovered["state"], "queued")
                self.assertEqual(recovered["stage"], "recovered")
                self.assertEqual(recovered["recovery_count"], 1)
            finally:
                second.shutdown()

    def test_lost_worker_does_not_replay_on_restart_or_on_live_refresh(self) -> None:
        for startup in (True, False):
            with self.subTest(startup=startup), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                manager = ExperimentJobManager(root, start=False)
                job = manager.submit(_spec(str(root / "out"), job_kind="transient_batch"))["job_id"]
                path = manager._record_path(job)
                record = job_engine._read_json(path)
                record.update(state="running", stage="simulation", progress=41, attempt=1)
                job_engine._atomic_json(path, record)
                lease = manager.runtime_dir / f"{job}.lease"
                job_engine._atomic_json(lease, {"pid": os.getpid()})
                self.assertEqual(manager.get(job)["state"], "running")
                lease.unlink()
                if startup:
                    manager.shutdown()
                    manager = ExperimentJobManager(root, start=False)
                recovered = manager.get_transient_batch(job)
                self.assertEqual(recovered["state"], "failed")
                self.assertEqual(recovered["failure"]["code"], "WORKER_LOST")
                self.assertEqual(recovered["failure"]["last_checkpoint"], "simulation")
                self.assertEqual(recovered["progress"], 41)
                self.assertEqual(recovered["attempt"], 1)
                self.assertEqual(recovered["recovery_count"], 1)
                self.assertIsNotNone(recovered["finished_at"])
                self.assertEqual(manager.get(job), recovered)
                self.assertIsNone(manager._next_job())
                retry = manager.retry(job)
                self.assertNotEqual(job, retry["job_id"])
                self.assertEqual(manager.get_transient_batch(retry["job_id"])["retry_of"], job)
                self.assertEqual(manager.get(job), recovered)
                manager.shutdown()

    def test_lost_cancel_or_uncertain_dispatch_keeps_evidence(self) -> None:
        for state, attempt, marker, expected in (
            ("cancelling", 0, None, "cancelled"),
            ("running", 1, "cancel", "cancelled"),
            ("running", None, None, "failed"),
            ("running", 0, "request.json", "failed"),
            ("queued", 1, None, "failed"),
            ("queued", 0, "result.json", "failed"),
            ("queued", 0, "cancel", "cancelled"),
        ):
            with (self.subTest(state=state, attempt=attempt, marker=marker),
                  tempfile.TemporaryDirectory() as tmp, patch.object(subprocess, "Popen") as start):
                manager = ExperimentJobManager(Path(tmp), start=False)
                job = manager.submit(_spec(str(Path(tmp) / "out"), job_kind="sweep"))["job_id"]
                path = manager._record_path(job)
                record = job_engine._read_json(path)
                record.update(state=state, stage="recovered" if state == "queued" else "sweep_run")
                if attempt is None:
                    record.pop("attempt")
                else:
                    record["attempt"] = attempt
                job_engine._atomic_json(path, record)
                artifact = manager.runtime_dir / f"{job}.{marker}"
                if marker:
                    artifact.write_bytes(b"previous attempt")
                self.assertEqual(manager.get(job)["state"], expected)
                manager._run_one(job)
                start.assert_not_called()
                self.assertEqual(manager.get(job)["state"], expected)
                if marker:
                    self.assertEqual(artifact.read_bytes(), b"previous attempt")
                manager.shutdown()

    def test_refresh_does_not_overwrite_concurrent_completion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = ExperimentJobManager(Path(tmp), start=False)
            job = manager.submit(_spec(str(Path(tmp) / "out")))["job_id"]
            path = manager._record_path(job)
            record = job_engine._read_json(path)
            record.update(state="running", attempt=1)
            job_engine._atomic_json(path, record)

            def finish(_lease):
                record.update(state="succeeded", stage="complete", progress=100)
                job_engine._atomic_json(path, record)
                return False

            with patch.object(job_engine, "_live_lease", side_effect=finish) as lease, \
                    patch.object(job_engine, "_read_json", wraps=job_engine._read_json,
                                 side_effect=[DEFAULT, PermissionError(), DEFAULT]):
                self.assertEqual(manager.get(job)["state"], "succeeded")
                lease.assert_called_once()
            self.assertEqual(job_engine._read_json(path), record)
            manager.shutdown()

    def test_restricted_batch_handle_never_reads_or_cancels_another_job_kind(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manager = ExperimentJobManager(root, start=False)
            other = manager.submit(_spec(str(root / "other"), job_kind="sweep"))["job_id"]
            batch = manager.submit(_spec(str(root / "batch"), job_kind="transient_batch"))["job_id"]
            for handle in (other, "job-" + 32 * "0"):
                for cancel in (True, False):
                    with self.assertRaisesRegex(KeyError, "Unknown transient batch handle"):
                        manager.get_transient_batch(handle, cancel=cancel)
            self.assertEqual(manager.get(other)["state"], "queued")
            self.assertFalse((manager.runtime_dir / f"{other}.cancel").exists())
            with self.assertRaises(ValueError):
                manager.get_transient_batch(batch, cancel="false")
            self.assertEqual(manager.get_transient_batch(batch), manager.get(batch))
            self.assertNotIn("spec", manager.get_transient_batch(batch))
            self.assertEqual(manager.get_transient_batch(batch, cancel=True)["state"], "cancelled")
            manager.shutdown()

    def test_explicit_retry_does_not_self_link_a_consumed_approval(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = ExperimentJobManager(Path(tmp), start=False)
            submitted = manager.submit(_spec(str(Path(tmp) / "out"), approval_id="one-use"))
            job = submitted["job_id"]
            cancelled = manager.cancel(job)
            self.assertEqual(manager.retry(job)["job_id"], job)
            self.assertEqual(manager.get(job), cancelled)
            manager.shutdown()

    def test_shared_record_read_recovers_without_replaying_cached_job(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.object(subprocess, "Popen") as start:
            root = Path(tmp)
            reader = ExperimentJobManager(root, start=False)
            writer = ExperimentJobManager(root, start=False)
            for error in (PermissionError(), FileNotFoundError()):
                job = reader.submit(_spec(str(root / type(error).__name__)))["job_id"]
                writer.cancel(job)
                with patch.object(job_engine, "_read_json", wraps=job_engine._read_json,
                                  side_effect=[error, DEFAULT]) as read:
                    self.assertEqual(reader.get(job)["state"], "cancelled")
                    self.assertEqual(read.call_count, 2)
                reader._run_one(job)
                start.assert_not_called()
            reader.shutdown()
            writer.shutdown()

    def test_persistent_sharing_error_never_authorizes_cached_job(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.object(subprocess, "Popen") as start:
            root = Path(tmp)
            manager = ExperimentJobManager(root, start=False)
            job = manager.submit(_spec(str(root / "out"), job_kind="transient_batch"))["job_id"]
            original = manager._record_path(job).read_bytes()
            with patch.object(job_engine, "_read_json", side_effect=PermissionError()), \
                    patch.object(job_engine.time, "sleep") as delay:
                with self.assertRaises(KeyError):
                    manager.get_transient_batch(job, cancel=True)
                self.assertGreater(delay.call_count, 0)
                self.assertLessEqual(sum(c.args[0] for c in delay.call_args_list), 0.2)
                manager._run_one(job)
            start.assert_not_called()
            self.assertFalse((manager.runtime_dir / f"{job}.cancel").exists())
            self.assertEqual(manager._record_path(job).read_bytes(), original)
            manager.shutdown()

    def test_unreadable_record_does_not_authorize_cached_batch_or_dispatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.object(subprocess, "Popen") as start:
            manager = ExperimentJobManager(Path(tmp), start=False)
            job = manager.submit(_spec(str(Path(tmp) / "out"), job_kind="transient_batch"))["job_id"]
            path = manager._record_path(job)
            path.write_bytes(b"{")
            with self.assertRaises(KeyError):
                manager.get_transient_batch(job, cancel=True)
            manager._run_one(job)
            start.assert_not_called()
            self.assertEqual(path.read_bytes(), b"{")
            self.assertIsNone(manager._next_job())
            manager.shutdown()

    def test_cancel_after_staging_never_starts_worker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.object(subprocess, "Popen") as start:
            manager = ExperimentJobManager(Path(tmp), start=False)
            job = manager.submit(_spec(str(Path(tmp) / "out"), job_kind="transient_batch"))["job_id"]
            save = job_engine._atomic_json

            def cancel_after_write(path, value):
                save(path, value)
                if path.name.endswith(".request.json"):
                    Path(value["cancel_path"]).touch()

            with patch.object(job_engine, "_atomic_json", side_effect=cancel_after_write):
                manager._run_one(job)
            start.assert_not_called()
            self.assertEqual(manager.get_transient_batch(job)["state"], "cancelled")
            manager.shutdown()

    def test_output_lease_is_exclusive_and_released(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = str(Path(tmp) / "same-name")
            with output_lease(output, "first"):
                with self.assertRaisesRegex(RuntimeError, "already in use"):
                    with output_lease(output, "second"):
                        pass
            with output_lease(output, "third"):
                self.assertTrue(True)


class WorkerRecoveryTest(unittest.TestCase):
    def test_optimization_results_survive_restart_without_resource_registration(
        self,
    ) -> None:
        cases = {
            "transient_batch": "Transient batch completed",
            "optimization": "Optimization completed",
            "global_optimization": "Global optimization completed",
            "autonomous_correction": "Autonomous correction completed",
        }
        for job_kind, expected_message in cases.items():
            with self.subTest(job_kind=job_kind), tempfile.TemporaryDirectory() as tmp:
                state = Path(tmp) / "state"
                manager = ExperimentJobManager(
                    state,
                    worker_command=[sys.executable, "-c", SUCCESS_OPTIMIZATION_WORKER],
                )
                try:
                    submitted = manager.submit(
                        _spec(str(Path(tmp) / job_kind), job_kind=job_kind)
                    )
                    complete = _wait_terminal(manager, submitted["job_id"])
                    self.assertEqual(complete["state"], "succeeded")
                    self.assertEqual(complete["message"], expected_message)
                    self.assertEqual(complete["result"]["status"], "optimized")
                    self.assertNotIn("experiment_id", complete["result"])
                finally:
                    manager.shutdown()
                restored = ExperimentJobManager(state, start=False)
                try:
                    after_restart = restored.get(submitted["job_id"])
                    self.assertEqual(after_restart["state"], "succeeded")
                    self.assertEqual(after_restart["result"]["status"], "optimized")
                finally:
                    restored.shutdown()

    def test_sweep_worker_registers_and_restores_sweep_resources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            manager = ExperimentJobManager(
                state, worker_command=[sys.executable, "-c", SUCCESS_SWEEP_WORKER]
            )
            try:
                submitted = manager.submit(
                    _spec(
                        str(Path(tmp) / "sweep"),
                        job_kind="sweep",
                        sweep_spec={"schema_version": 1},
                    )
                )
                complete = _wait_terminal(manager, submitted["job_id"])
                self.assertEqual(complete["state"], "succeeded")
                self.assertRegex(complete["result"]["sweep_id"], r"^sweep-[0-9a-f]{24}$")
                self.assertIn("summary", complete["result"]["resources"])
            finally:
                manager.shutdown()
            restored = ExperimentJobManager(state, start=False)
            try:
                self.assertEqual(
                    restored.get(submitted["job_id"])["result"]["sweep_id"],
                    complete["result"]["sweep_id"],
                )
            finally:
                restored.shutdown()

    def test_two_managers_share_one_global_worker_lease(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            marker = Path(tmp) / "worker.marker"
            command = [sys.executable, "-c", SERIAL_WORKER]
            first_manager = ExperimentJobManager(state, worker_command=command)
            second_manager = ExperimentJobManager(state, worker_command=command)
            try:
                first = first_manager.submit(
                    _spec(str(Path(tmp) / "one"), serial_marker=str(marker))
                )
                second = second_manager.submit(
                    _spec(str(Path(tmp) / "two"), serial_marker=str(marker))
                )
                first_result = _wait_terminal(first_manager, first["job_id"])
                second_result = _wait_terminal(second_manager, second["job_id"])
                self.assertEqual(first_result["state"], "succeeded", first_result)
                self.assertEqual(second_result["state"], "succeeded", second_result)
                self.assertFalse(marker.with_suffix(".violation").exists())
            finally:
                first_manager.shutdown()
                second_manager.shutdown()

    def test_successful_worker_registers_resources_and_survives_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            manager = ExperimentJobManager(
                state, worker_command=[sys.executable, "-c", SUCCESS_WORKER]
            )
            try:
                submitted = manager.submit(_spec(str(Path(tmp) / "out")))
                complete = _wait_terminal(manager, submitted["job_id"])
                self.assertEqual(complete["state"], "succeeded")
                self.assertRegex(
                    complete["result"]["experiment_id"], r"^exp-[0-9a-f]{24}$"
                )
                self.assertIn("report", complete["result"]["resources"])
                self.assertEqual(complete["mcp_task_status"], "completed")
                self.assertEqual(complete["task_event"]["state"], "succeeded")
                self.assertEqual(complete["task_event"]["event_type"], "completed")
                self.assertEqual(complete["task_event"]["job_id"], submitted["job_id"])
            finally:
                manager.shutdown()

            restored = ExperimentJobManager(state, start=False)
            try:
                after_restart = restored.get(submitted["job_id"])
                self.assertEqual(after_restart["state"], "succeeded")
                self.assertEqual(
                    after_restart["result"]["experiment_id"],
                    complete["result"]["experiment_id"],
                )
            finally:
                restored.shutdown()

    def test_worker_crash_is_structured_and_next_job_can_run(self) -> None:
        crash_command = [sys.executable, "-c", "raise RuntimeError('worker boom')"]
        with tempfile.TemporaryDirectory() as tmp:
            manager = ExperimentJobManager(
                Path(tmp) / "state", worker_command=crash_command
            )
            try:
                first = manager.submit(_spec(str(Path(tmp) / "one")))
                failed = _wait_terminal(manager, first["job_id"])
                self.assertEqual(failed["state"], "failed")
                self.assertEqual(failed["failure"]["code"], "WORKER_CRASH")
                self.assertTrue(failed["failure"]["recoverable"])

                second = manager.submit(_spec(str(Path(tmp) / "two")))
                failed_again = _wait_terminal(manager, second["job_id"])
                self.assertEqual(failed_again["failure"]["code"], "WORKER_CRASH")
                self.assertEqual(failed_again["attempt"], 1)
            finally:
                manager.shutdown()

    def test_unresponsive_worker_is_terminated(self) -> None:
        sleep_command = [sys.executable, "-c", "import time; time.sleep(30)"]
        with tempfile.TemporaryDirectory() as tmp:
            manager = ExperimentJobManager(
                Path(tmp) / "state", worker_command=sleep_command
            )
            try:
                submitted = manager.submit(
                    _spec(
                        str(Path(tmp) / "out"),
                        heartbeat_timeout=0.3,
                        job_timeout=3.0,
                    )
                )
                failed = _wait_terminal(manager, submitted["job_id"], seconds=5)
                self.assertEqual(failed["state"], "failed")
                self.assertEqual(failed["failure"]["code"], "WORKER_UNRESPONSIVE")
            finally:
                manager.shutdown()

    def test_worker_start_failure_does_not_kill_scheduler(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = str(Path(tmp) / "missing-worker.exe")
            manager = ExperimentJobManager(
                Path(tmp) / "state", worker_command=[missing]
            )
            try:
                submitted = manager.submit(_spec(str(Path(tmp) / "out")))
                failed = _wait_terminal(manager, submitted["job_id"])
                self.assertEqual(failed["failure"]["code"], "WORKER_START_FAILED")
                self.assertEqual(failed["state"], "failed")
            finally:
                manager.shutdown()


if __name__ == "__main__":
    unittest.main()
