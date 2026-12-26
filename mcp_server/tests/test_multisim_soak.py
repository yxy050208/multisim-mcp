"""A successful COM return alone must never count as a good soak iteration."""
import math
from pathlib import Path
import tempfile
import unittest

from tools.soak_multisim import _binding, _measure


class SoakChecks(unittest.TestCase):
    def trace(self):
        t = [i / 100000 for i in range(501)]
        peak = 1 / math.hypot(1, math.tau * .1)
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
