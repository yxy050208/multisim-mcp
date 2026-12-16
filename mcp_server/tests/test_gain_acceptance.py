"""Independent gain math, private copy boundaries and failed requalification."""
from __future__ import annotations

import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from multisim_mcp import server
from multisim_mcp.gain_acceptance import GainGoal, trial_values
from multisim_mcp.tool_discovery import ToolWindow

NAMES = ["V(in)", "V(out)"]


def response(gain=.8, frequency=1000):
    # Non-unit input with phase, so neither Vout nor its real part equals gain.
    values = [2j, 2 * gain + 0j]
    return {"analysis": "ac_single", "ready": True, "requested_outputs": NAMES,
            "ready_outputs": NAMES, "results": {
                name: {"output": name, "n_points": 1, "sampled_points": 1,
                       "rows": [[frequency], [v.real], [v.imag]]}
                for name, v in zip(NAMES, values)}}


class GainMathTest(unittest.TestCase):
    def test_ratio_phase_and_inclusive_relative_boundary(self):
        metrics = GainGoal(1000, .8, 1, *NAMES).evaluate(response(.808))
        self.assertTrue(metrics["pass"])
        self.assertAlmostEqual(metrics["gain"], .808)
        self.assertAlmostEqual(metrics["error_pct"], 1)
        self.assertAlmostEqual(metrics["phase_deg"], -90)
        self.assertFalse(GainGoal(1000, .8, 1, *NAMES).evaluate(response(.809))["pass"])

    def test_reject_incomplete_or_misaligned_channels(self):
        for changes in ({"rows": [[999], [1], [0]]}, {"rows": [[1000], [0], [0]]},
                        {"rows": [[1000], [math.nan], [1]]}, {"sampled_points": 2},
                        {"output": "V(other)"}, {"n_points": 2}):
            data = response()
            data["results"][NAMES[0]].update(changes)
            with self.assertRaises(ValueError):
                GainGoal(1000, .8, 1, *NAMES).evaluate(data)

    def test_limits_and_preferred_values(self):
        for goal in ((0, .8, 1), (1000, math.nan, 1), (1, .8, -1), (1, .8, 100)):
            with self.assertRaises(ValueError):
                GainGoal(*goal, *NAMES)
        with self.assertRaises(ValueError):
            GainGoal(1000, .8, 1, NAMES[0], NAMES[0])
        with self.assertRaises(ValueError):
            GainGoal(1000, .8, 1, NAMES[0], "I(out)")
        for values in ([], [0], [1]*17, [True], [math.inf]):
            with self.assertRaises(ValueError):
                trial_values(1600, values)
        self.assertIn(1200, trial_values(1600, None))
        self.assertEqual(trial_values(1600, [1500, 1500, 1600]), [1500])


class FakeWorker:
    def __init__(self, fault, reopened):
        self.fault = fault
        self.reopened = reopened
        self.closed = False
        self.calls = []

    def close(self):
        self.closed = True

    def call(self, target, action, *args, rpc_timeout, **kwargs):
        assert target == "client" and 0 < rpc_timeout <= 90
        self.calls.append(action)
        if action == "connect":
            return {"connected": True}
        if action == "open_circuit":
            self.file = Path(args[0])
            self.value = float(self.file.read_text())
            if self.reopened and self.fault == "value":
                self.value = 1600
        if action in ("open_circuit", "circuit_info"):
            return {"state": int(self.fault == "busy"), "file": str(self.file)}
        if action == "report_netlist":
            net = "wrong" if self.reopened and self.fault == "pins" else "out"
            Path(args[0]).write_text(f"in X R1 1\n{net} X R1 2\n")
            return ""
        if action == "enum_outputs":
            return [] if self.fault == "missing" else NAMES
        if action == "enum_components":
            return ["R1"]
        if action == "get_rlc_value":
            return {"component": "R1", "value": self.value}
        if action == "set_rlc_value":
            if self.fault != "readback":
                self.value = args[1]
            return {}
        if action == "save_circuit":
            if self.fault != "save":
                self.file.write_text(str(self.value))
            return str(self.file)
        if action == "run_ac_single_frequency":
            if self.fault == "timeout":
                raise TimeoutError("secret error")
            if self.reopened and self.fault == "gain":
                return response(.7)
            return response(.8 + (1200 - self.value) / 4000)
        raise AssertionError(action)


class GainTaskTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.src = self.root / "source.ms14"
        self.src.write_text("1600")
        self.workers = []
        self.fault = None
        self.options = dict(output_names=NAMES, project_path=str(self.src), output_dir=str(self.root / "out"),
                            target_gain=.8, tolerance_pct=1, adjust_component="R1",
                            candidate_values=[1200, 1500])
        def factory(**kwargs):
            worker = FakeWorker(self.fault, bool(self.workers))
            self.workers.append(worker)
            return worker
        for name, obj in (("multisim_mcp.native_gain_task.MultisimWorkerProcess", factory),
                          ("multisim_mcp.server._WINDOW", ToolWindow(server.PROFILE_TOOL_NAMES["full"], False))):
            substitute = patch(name, obj)
            substitute.start()
            self.addCleanup(substitute.stop)

    def execute(self, **options):
        output = self.root / (self.fault or "out")
        with patch.object(server, "client") as shared:
            result = server.run_ac_single_frequency(**{**self.options, **options, "output_dir": str(output)})
            self.assertFalse(shared.mock_calls)
        self.assertEqual(self.src.read_text(), "1600")
        self.assertTrue(all(w.closed for w in self.workers))
        self.assertLessEqual(self.workers[0].calls.count("save_circuit"), 1)
        self.assertEqual(result, json.loads((output / "evidence.json").read_bytes())["summary"])
        self.assertEqual((output / "candidate.ms14").exists(), "candidate" in result)
        self.assertFalse(list(output.glob("trial-*")))
        return result

    def test_same_tick_reopen_does_not_exceed_90_seconds(self):
        with patch("time.monotonic", return_value=1960.001):
            self.assertTrue(self.execute()["success"])

    def test_independent_reopen_and_best_value(self):
        result = self.execute()
        self.assertEqual(result["verdict"], "pass")
        self.assertFalse(result["baseline"]["pass"])
        self.assertEqual(result["change"]["to"], 1200)
        self.assertEqual(result["responsive_parts"], ["R1"])
        self.assertEqual(result["passing_parts_in_trials"], ["R1"])
        self.assertTrue(result["reopened"]["pass"])
        self.assertEqual(len(self.workers), 2)
        self.assertNotIn("set_rlc_value", self.workers[1].calls)
        self.assertLess(len(json.dumps(result)), 1024)

    def test_already_good_never_edits(self):
        result = self.execute(target_gain=.7)
        self.assertTrue(result["success"])
        self.assertNotIn("candidate", result)
        self.assertNotIn("set_rlc_value", self.workers[0].calls)

    def test_improvement_outside_limits_is_still_failure(self):
        result = self.execute(candidate_values=[1500])
        self.assertEqual(result["verdict"], "fail")
        self.assertIn("candidate", result)
        self.assertEqual(result["passing_parts_in_trials"], [])
        self.assertLess(result["reopened"]["error_pct"], result["baseline"]["error_pct"])

    def test_no_improvement_never_saves(self):
        result = self.execute(candidate_values=[1800])
        self.assertEqual(result["verdict"], "fail")
        self.assertNotIn("candidate", result)
        self.assertNotIn("save_circuit", self.workers[0].calls)

    def test_incomplete_evidence_fails_closed(self):
        for failure in ("busy", "missing", "readback", "save", "pins", "value", "gain", "timeout"):
            with self.subTest(failure=failure):
                self.fault = failure
                self.workers = []
                result = self.execute()
                self.assertEqual(result["verdict"], "unverified")
                self.assertNotIn("candidate", result)
                if failure == "missing":
                    self.assertEqual(result["reason"], "missing_probe")
                    self.assertEqual(result["missing"], NAMES)
                if failure == "timeout":
                    self.assertEqual(self.workers[0].calls.count("run_ac_single_frequency"), 1)
                    self.assertTrue(result["timed_out"])
                    self.assertNotIn("secret", str(result))

    def test_no_overwrite_and_no_profile_bypass(self):
        (self.root / "out").mkdir()
        with self.assertRaises(FileExistsError):
            server.run_ac_single_frequency(**self.options)
        with patch.object(server, "_WINDOW", ToolWindow(server.PROFILE_TOOL_NAMES["optimization"], False)):
            with self.assertRaises(ValueError):
                server.run_ac_single_frequency(**self.options)
        self.assertFalse(self.workers)

    def test_original_call_uses_current_session(self):
        with patch.object(server, "client") as shared:
            server.run_ac_single_frequency(NAMES, 1234, 15, 99)
            shared.run_ac_single_frequency.assert_called_once_with(NAMES, 1234, 15, 99)
        self.assertFalse(self.workers)
