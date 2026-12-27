"""A successful COM return alone must never count as a good soak iteration."""
import math
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from tools import soak_multisim as soak
from tools.soak_multisim import _binding, _measure


class SoakChecks(unittest.TestCase):
    def trace(self, k=1):
        t = [i / 100000 for i in range(501)]
        peak = 1 / math.hypot(1, math.tau * .1 * k)
        y = [peak * math.sin(math.tau * 1000 * x) for x in t]
        return dict(ready=True, rows=[t, y], n_points=len(t))

    def test_waveform_must_distinguish_same_named_probe_on_another_project(self):
        self.assertLess(_measure(self.trace(), 1), 1e-8)
        for k in (2, 3):
            with self.assertRaisesRegex(RuntimeError, "cross-project"):
                _measure(self.trace(), k)

    def test_nonfinite_truncated_or_stale_samples_fail(self):
        for row, index, value in ((0, -1, .004), (1, 20, math.nan), (0, 50, .0)):
            trace = self.trace()
            trace["rows"][row][index] = value
            with self.assertRaises(RuntimeError):
                _measure(trace, 1)
        for change in ({"timed_out": True}, {"ready": False}, {"n_points": 600}):
            with self.assertRaises(RuntimeError):
                _measure({**self.trace(), **change}, 1)

    def test_same_filename_is_not_the_same_binding(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = (Path(tmp) / n / "circuit.ms14" for n in ("A", "B"))
            for p in (a, b):
                p.parent.mkdir()
                p.touch()
            _binding(dict(state=0, file=str(a)), a)
            for state, path in ((0, b), (1, a)):
                with self.assertRaises(RuntimeError):
                    _binding(dict(state=state, file=str(path)), a)

    def test_legacy_defaults_and_bounded_workloads(self):
        self.assertEqual(soak._run_limits(None, None, 4), (10, None))
        self.assertEqual(soak._run_limits(2000, None, 16), (2000, None))
        self.assertEqual(soak._run_limits(None, 61, 8), (None, 3660))
        for args in ((1, 1, 1), (0, None, 1), (2001, None, 1), (None, 0, 1),
                     (None, 121, 1), (1, None, 0), (None, 1, 17)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                soak._run_limits(*args)

    def test_latency_includes_slowest_request_and_uses_nearest_rank(self):
        self.assertEqual(soak._latency(list(range(20, 0, -1))),
                         dict(median_s=10.5, p95_s=19, max_s=20))

    def exercise(self, *, rounds=None, seconds=None, open_s=10, new_pid=42, change=False):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for k in (1, 2, 3):
                (folder / f"R{k}").mkdir()
                (folder / f"R{k}" / "circuit.ms14").write_bytes(bytes([k]))
            info = dict(private_desktop=True, python_bits=32, worker_pid=42)
            report, checkpoints = {}, []
            with patch.object(soak, "MultisimWorkerProcess") as factory, \
                    patch.object(soak, "WorkerMultisimClient") as client_type, \
                    patch.object(soak, "_check_contention"), patch.object(soak, "time") as clock:
                worker, client = factory.return_value, client_type.return_value
                worker.diagnostics.side_effect = [info] + [dict(info, worker_pid=new_pid)] * 4
                client.connect.return_value = {"version": "test"}
                clock.monotonic.return_value = 0.

                def opened(path):
                    clock.monotonic.return_value += open_s
                    if change:
                        Path(path).write_bytes(b"modified")
                    client.run_transient.return_value = self.trace(int(Path(path).parent.name[1]))
                    client.circuit_info.return_value = dict(state=0, file=path)
                    return client.circuit_info.return_value

                client.open_circuit.side_effect = opened
                try:
                    soak.exercise(folder, rounds, 2, report, threading.Event(),
                                  lambda: checkpoints.append(report["completed"]), seconds=seconds)
                finally:
                    worker.close.assert_called_once()
            return report, checkpoints

    def test_timed_run_finishes_three_project_cycle_before_stopping(self):
        report, checkpoints = self.exercise(seconds=65)
        self.assertEqual(checkpoints, [6, 18])
        self.assertEqual([w["count"] for w in report["windows"]], [6, 12])
        self.assertEqual((report["rounds"], report["opens"], report["run_seconds"]), (3, 9, 90))
        self.assertTrue(report["sources_unchanged"])

    def test_fixed_rounds_include_last_incomplete_latency_window(self):
        report, checkpoints = self.exercise(rounds=4)
        self.assertEqual(checkpoints, [6, 18, 24])
        self.assertEqual(sum(w["count"] for w in report["windows"]), 24)

    def test_stall_pid_drift_or_modified_source_invalidates_soak(self):
        for kwargs, reason in ((dict(open_s=60), "Interrupted"), (dict(new_pid=43), "Worker changed"),
                               (dict(change=True), "Source file changed")):
            with self.subTest(reason=reason), self.assertRaisesRegex(RuntimeError, reason):
                self.exercise(seconds=60, **kwargs)
