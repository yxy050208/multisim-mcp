"""Disposable project batches must never operate on interactive MCP state."""
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import Mock, patch

from multisim_mcp import server, transient_batch, transient_session
from multisim_mcp.circuit_task import _digest
from multisim_mcp.com_worker_client import TransientTiming
from multisim_mcp.transient_session import TransientSessions


class SessionTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / "source.ms14"
        self.src.write_bytes(b"saved bytes")
        self.sha = _digest(self.src)
        self.out = self.root / "results"
        self.workers = []
        self.copies = []
        self.events = []
        self.order = []
        self.runs = []
        self.stop = False

        def factory(*, single_session):
            self.assertTrue(single_session)
            worker = Mock()
            self.workers.append(worker)
            worker.diagnostics.return_value = dict(worker_pid=len(self.workers), python_bits=32, private_desktop=True)
            worker.transient_timing.return_value = {"slow": False}
            worker.close.side_effect = lambda: self.order.append("close")
            return worker

        def connect(**kwargs):
            self.order.append("connect")
            return {"connected": True, "version": "14.3"}

        def opened(path, **kwargs):
            self.copies.append(Path(path))
            self.assertFalse(self.src.samefile(path))
            self.assertEqual(_digest(Path(path)), self.sha)
            client.circuit_info.return_value = dict(file=path, state=0)
            return client.circuit_info.return_value

        def run(name, *args, **kwargs):
            self.runs.append(name)
            return dict(ready=True, output=name, n_points=3, rows=[[0., .0005, .001], [0., 1., 0.]])

        self.client = client = Mock()
        client.connect.side_effect = connect
        client.open_circuit.side_effect = opened
        client.run_transient.side_effect = run
        for key, value in (
            ("MultisimWorkerProcess", factory),
            ("WorkerMultisimClient", lambda worker: client),
            ("_process_ids", lambda name: {42}),
            ("_wait_for_shutdown", lambda: self.order.append("released")),
        ):
            ctx = patch.object(transient_session, key, value)
            ctx.start()
            self.addCleanup(ctx.stop)

    def group(self, session, count=1):
        return session.project(self.src, count, sha256=self.sha)

    def test_rotate_only_between_whole_groups_and_release_copies(self):
        with TransientSessions(limit=3, event=self.events.append) as session:
            for k in (2, 2, 1):
                with self.group(session, k) as simulate:
                    for _ in range(k):
                        simulate("V(1)")
            self.assertEqual((session.sessions, session.completed), (2, 5))
        self.assertEqual(self.order, ["connect", "close", "released"] * 2)
        self.assertEqual([x["completed"] for x in self.events if x["event"] == "released"], [2, 3])
        self.assertTrue(all(not path.exists() for path in self.copies))
        self.assertEqual(_digest(self.src), self.sha)
        self.client.save_circuit.assert_not_called()
        self.client.stop_simulation.assert_not_called()

    def test_persistent_slowdown_requires_separate_windows_and_absolute_cost(self):
        timing = TransientTiming()
        for seconds in [.2] * 32 + [.55] * 31:
            timing.record(seconds)
            self.assertFalse(timing.summary()["slow"])
        timing.record(.55)
        self.assertTrue(timing.summary()["slow"])
        for _ in range(32):
            timing.record(.21)
        self.assertFalse(timing.summary()["slow"])
        with TransientSessions() as session:
            with self.group(session) as simulate:
                self.workers[-1].transient_timing.return_value = {"slow": True}
                simulate("A")
                self.assertEqual(self.order, ["connect"])
            with self.group(session) as simulate:
                simulate("B")
        self.assertEqual(self.order, ["connect", "close", "released"] * 2)

    def test_reject_overlapping_open_and_stale_or_extra_callers(self):
        with TransientSessions() as session:
            with self.group(session) as first:
                with self.assertRaisesRegex(RuntimeError, "active"), self.group(session):
                    pass
                first("A")
                with self.assertRaisesRegex(RuntimeError, "exceeded"):
                    first("A")
            with self.group(session) as second:
                with self.assertRaises(RuntimeError):
                    first("A")
                second("B")
        self.assertEqual(self.runs, ["A", "B"])

    def test_preconnected_com_race_never_open_save_or_disconnect(self):
        from multisim_mcp.multisim_client import MultisimClient

        client = MultisimClient()
        app = Mock(IsConnected=True)
        with patch.object(client, "_ensure_app", return_value=app):
            client._app = app
            with self.assertRaisesRegex(RuntimeError, "ownership"):
                client.connect(require_owned=True)
            client.close()
        app.Connect.assert_not_called()
        app.OpenFile.assert_not_called()
        app.Disconnect.assert_not_called()

    def test_foreign_session_never_opens_project(self):
        for issue in (RuntimeError("host busy"), RuntimeError("unsaved project")):
            self.client.connect.side_effect = issue
            with self.assertRaises(RuntimeError), TransientSessions() as session, self.group(session):
                pass
        self.client.open_circuit.assert_not_called()
        self.client.disconnect.assert_not_called()
        self.assertEqual(self.order, ["close", "close"])

    def test_missing_desktop_does_not_attempt_connect(self):
        with (patch.object(transient_session, "MultisimWorkerProcess") as factory,
              self.assertRaisesRegex(RuntimeError, "private"), TransientSessions() as session,
              self.group(session)):
            pass
        self.client.connect.assert_not_called()

    def test_no_rotation_into_changed_or_busy_project_or_after_worker_drift(self):
        for fault in ("running", "binding", "pid", "shutdown"):
            with self.subTest(fault=fault), TransientSessions(limit=1) as session:
                with self.group(session) as simulate:
                    simulate(fault)
                before = len(self.copies)
                if fault == "running":
                    self.client.circuit_info.return_value.update(state=1)
                if fault == "binding":
                    self.client.circuit_info.return_value.update(file=str(self.src))
                if fault == "pid":
                    self.workers[-1].diagnostics.return_value.update(worker_pid=-1)
                with patch.object(transient_session, "_wait_for_shutdown",
                                  side_effect=RuntimeError("still open") if fault == "shutdown" else None):
                    with self.assertRaises(RuntimeError), self.group(session):
                        pass
                with self.assertRaisesRegex(RuntimeError, "replay"), self.group(session):
                    pass
                self.assertEqual(len(self.copies), before)
        self.assertEqual(self.runs, ["running", "binding", "pid", "shutdown"])

    def test_incomplete_or_ambiguous_group_never_replayed(self):
        for action in ("incomplete", "timeout", "dropped"):
            with self.subTest(action=action), TransientSessions() as session:
                with self.assertRaises(RuntimeError), self.group(session, 2) as simulate:
                    if action == "dropped":
                        self.client.run_transient.side_effect = RuntimeError("dropped")
                    if action == "timeout":
                        self.client.run_transient.side_effect = lambda *a, **kw: dict(ready=False, timed_out=True)
                    simulate("A")
                with self.assertRaisesRegex(RuntimeError, "replay"), self.group(session):
                    pass
        self.assertEqual(self.client.run_transient.call_count, 3)

    def plan(self, **overrides):
        options = dict(batch={"projects": [dict(path=str(self.src), outputs=["left", "right"])]},
                       output_dir=str(self.out))
        manager = Mock()
        manager.submit.return_value = dict(job_id="test", state="queued")
        with patch.object(server, "_job_manager", return_value=manager):
            reply = server.run_transient(**{**options, **overrides})
        self.assertEqual(reply, {"job_id": "test", "state": "queued", "runs": 2})
        return manager.submit.call_args.args[0]

    def execute(self, plan):
        return transient_batch.run(plan, checkpoint=lambda *args: None, cancelled=lambda: self.stop)

    def test_relative_manifest_and_two_output_files_require_one_open(self):
        manifest = self.root / "batch.json"
        manifest.write_text(json.dumps([dict(path=self.src.name, outputs=["A", "B"])]))
        spec = self.plan(batch=dict(file=str(manifest)))
        with patch.object(server, "client") as interactive:
            result = self.execute(spec)
            self.assertEqual(interactive.mock_calls, [])
        self.assertEqual(result["completed"], 2)
        self.assertEqual(len(self.copies), 1)
        self.assertEqual(len(list(self.out.glob("*/waveform.csv"))), 2)
        self.assertNotIn("rows", json.dumps(result))
        with self.assertRaises(FileExistsError):
            self.execute(spec)
        self.assertEqual(self.runs, ["A", "B"])

    def test_source_change_is_detected_before_open(self):
        spec = self.plan()
        self.src.write_bytes(b"new version")
        with self.assertRaisesRegex(RuntimeError, "Source changed"):
            self.execute(spec)
        self.assertEqual(self.copies, [])

    def test_reject_repeated_project_and_conflicting_parameters_before_dispatch(self):
        for batch in (dict(projects=[]), dict(projects=[str(self.src)] * 2),
                      dict(projects=[dict(path=str(self.src), outputs=["a", " A"])]),
                      dict(projects=[dict(path=str(self.src), repeat=2)])):
            with self.subTest(batch=batch), self.assertRaises(ValueError):
                self.plan(batch=batch)
        for args in (dict(netlist="x"), dict(project_path=str(self.src)), dict(compact=False),
                     dict(repeat_flag=True), dict(timeout=1000), dict(duration=float("nan"))):
            with self.assertRaises(ValueError):
                self.plan(**args)
        self.assertFalse(self.out.exists())

    def test_no_implicit_retry_after_interrupted_write(self):
        spec = self.plan()
        with patch.object(transient_batch, "_waveform", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.execute(spec)
        with self.assertRaises(FileExistsError):
            self.execute(spec)
        rows = [json.loads(x) for x in (self.out / "journal.jsonl").read_bytes().splitlines()]
        self.assertEqual([row["event"] for row in rows], ["connected", "intent", "released"])
        self.assertEqual(self.runs, ["left"])

    def test_cancel_before_first_request_does_not_connect(self):
        self.stop = True
        with self.assertRaises(InterruptedError):
            self.execute(self.plan())
        self.assertEqual(self.workers, [])

    def test_status_compact_and_scoped_to_batch_jobs(self):
        manager = Mock()
        manager.get_transient_batch.return_value = {"job_id": "id", "state": "cancelled", "spec": {"x": 1}}
        with patch.object(server, "_job_manager", return_value=manager):
            status = server.run_transient(batch=dict(job_id="id", cancel=True))
        manager.get_transient_batch.assert_called_once_with("id", cancel=True)
        self.assertEqual(status, {"job_id": "id", "state": "cancelled"})
