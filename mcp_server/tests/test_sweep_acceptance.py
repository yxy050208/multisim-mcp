"""Transfer masks, topology identification and isolated AC sweep requalification."""
import cmath
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from multisim_mcp import server
from multisim_mcp.feedback_diagnostics import best_response, feedback_network, diagnose_feedback
from multisim_mcp.gain_acceptance import GainEvidenceError
from multisim_mcp.sweep_acceptance import SweepGoal
from multisim_mcp.tool_discovery import ToolWindow
from tests.test_gain_acceptance import FakeWorker, NAMES


def response(fn, density=100):
    axis = [10**(i/density) for i in range(4*density+1)]
    voltages = [[2j]*len(axis), [2j*fn(f) for f in axis]]
    return {"analysis": "ac_sweep", "ready": True, "requested_outputs": NAMES,
            "ready_outputs": NAMES, "results": {
                name: {"output": name, "n_points": len(axis), "sampled_points": len(axis),
                       "rows": [axis.copy(), [v.real for v in vs], [v.imag for v in vs]]}
                for name, vs in zip(NAMES, voltages)}}


LOW = dict(response="lowpass", reference_hz=1, cutoff_hz=100, tolerance_pct=5)
POINT = dict(hz=100, gain=3, tolerance_pct=1, phase_deg=0, phase_tolerance_deg=1)


def evaluate(fn, **mask):
    return SweepGoal(NAMES, 1, 10000, 100, 500, mask).evaluate(response(fn))


class SweepTest(unittest.TestCase):
    def test_scaled_lowpass_phase_and_log_interpolation(self):
        item = dict(hz=123, gain=5/math.hypot(1, 1.23), tolerance_pct=.1,
                    phase_deg=-math.degrees(math.atan(1.23)), phase_tolerance_deg=.1)
        result = evaluate(lambda f: 5/(1+1j*f/100), **LOW, points=[item])
        self.assertTrue(result["pass"])
        self.assertAlmostEqual(result["edges_hz"]["cutoff"], 100, delta=.02)
        self.assertEqual(result["edges_hz"]["bandwidth"], result["edges_hz"]["cutoff"])

    def test_wrap_and_unwrap(self):
        point = dict(hz=100, phase_deg=179, phase_tolerance_deg=2.01)
        result = evaluate(lambda f: cmath.exp(1j*math.radians(161+10*math.log10(f))), points=[point])
        self.assertTrue(result["pass"])
        self.assertAlmostEqual(result["checks"]["phase@100"]["error"], 2)
        self.assertAlmostEqual(result["curve"]["phase_deg"][-1], 201)

    def test_highpass_no_invented_upper_band(self):
        m = dict(LOW, reference_hz=10000, response="highpass")
        result = evaluate(lambda f: 2/(1-100j/f), **m)
        self.assertTrue(result["pass"])
        self.assertNotIn("bandwidth", result["edges_hz"])

    def test_bandpass_half_power_width(self):
        result = evaluate(lambda f: 2/(1+1j*(f/100-100/f)), response="bandpass",
                          reference_hz=100, bandwidth_hz=100, tolerance_pct=6)
        self.assertTrue(result["pass"])
        self.assertAlmostEqual(result["edges_hz"]["bandwidth"], 100, delta=.1)

    def test_missing_ambiguous_and_borderline_crossings(self):
        for fn, reason in [(lambda f: 2, "ambiguous_band"),
                           (lambda f: 2+math.cos(4*math.log(f)), "ambiguous_band"),
                           (lambda f: 1/(1+1j*f/105), "grid_limit")]:
            with self.assertRaises(GainEvidenceError) as err:
                evaluate(fn, **LOW)
            self.assertEqual(err.exception.diagnostic["reason"], reason)

    def test_invalid_mask_no_partial_acceptance(self):
        for m in [{}, {"points": [POINT]*2}, {"points": [dict(POINT, hz=0)]},
                  dict(LOW, bandwidth_hz=100), dict(LOW, response="bandpass"),
                  dict(LOW, reference_hz=None), dict(LOW, extra=1),
                  {"points": [dict(POINT, phase_deg=math.inf)]},
                  {"points": [dict(POINT, tolerance_pct=0)]}, {"points": [{"hz": 1}]}]:
            with self.assertRaises(ValueError):
                SweepGoal(NAMES, 1, 10000, 100, 500, m)

    def test_no_thinning_missing_input_or_mixed_axis(self):
        goal = SweepGoal(NAMES, 1, 10000, 100, 500, LOW)
        for key in ("thin", "shift", "nan", "missing", "zero", "truncate"):
            data = response(lambda f: 1/(1+1j*f/100))
            a, b = data["results"].values()
            if key == "thin":
                b["sampled_points"] -= 1
            elif key == "shift":
                a["rows"][0][1] += .001
            elif key == "nan":
                b["rows"][2][3] = math.nan
            elif key == "missing":
                data["ready_outputs"] = [NAMES[1]]
            elif key == "zero":
                a["rows"][2][5] = 0
            else:
                for block in (a, b):
                    for row in block["rows"]:
                        del row[-1:]
                    block["sampled_points"] -= 1
                    block["n_points"] -= 1
            with self.assertRaises(GainEvidenceError):
                goal.evaluate(data)

    def test_no_tradeoff_of_passing_metric(self):
        base = evaluate(lambda f: 2, points=[POINT])
        trial = evaluate(lambda f: 3*cmath.exp(.05j), points=[POINT])
        self.assertLess(trial["worst_ratio"], base["worst_ratio"])
        self.assertIsNone(best_response([trial, {"unverified": "grid_limit"}], base))

    def test_discovery_and_legacy(self):
        tools = ToolWindow(server.PROFILE_TOOL_NAMES["full"], True)
        self.assertIn("run_ac_sweep", tools.search("运放带宽和相位")["tools"])
        with patch.object(server, "client") as shared:
            server.run_ac_sweep(NAMES, 2, 40, 10, 100, 15, 100)
            shared.run_ac_sweep.assert_called_once_with(NAMES, 2, 40, 10, 100, 15, 100)


class FeedbackTest(unittest.TestCase):
    def test_identify_by_pins_and_reject_unknown_branch(self):
        pins = {"U2A": {"1IN+": "0", "1IN-": "fb", "1OUT": "y"},
                "R6": {1: "fb", 2: "in"}, "R7": {2: "fb", 1: "y"},
                "C2": {1: "fb", 2: "y"}}
        values = {"R6": 5000., "R7": 15e3, "C2": 1e-8}
        report = feedback_network(pins, values)
        self.assertEqual(report["type"], "inverting_lowpass")
        self.assertEqual(report["roles"]["feedback"], "R7")
        self.assertEqual(report["ideal_dc_gain"], -3)
        self.assertAlmostEqual(report["feedback_pole_hz"], 1061.03, delta=.01)
        pins["R8"] = {1: "fb", 2: "other"}
        self.assertFalse(feedback_network(pins, values))

    def test_noninverting_divider(self):
        pins = {"U1A": {"1IN+": "in", "1IN-": "fb", "1OUT": "y"},
                "R2": {1: "fb", 2: "0"}, "R1": {1: "fb", 2: "y"}}
        report = feedback_network(pins, {"R1": 15e3, "R2": 10e3})
        self.assertEqual(report["type"], "non_inverting")
        self.assertEqual(report["ideal_dc_gain"], 2.5)
        base = evaluate(lambda f: 2.5, points=[POINT])
        diagnosis = diagnose_feedback(report, base, {"component": "R1", "from": 15000, "to": 20000})
        self.assertIn("增大反馈电阻 R1", diagnosis)


class SweepWorker(FakeWorker):
    def call(self, target, action, *args, rpc_timeout, **kwargs):
        if action != "run_ac_sweep":
            return super().call(target, action, *args, rpc_timeout=rpc_timeout, **kwargs)
        self.calls.append(action)
        if self.fault == "timeout":
            raise TimeoutError()
        def fn(f):
            shifted = self.reopened and self.fault == "phase" and f == 10
            return (3 if self.value == 1200 else 2) * (cmath.exp(.002j) if shifted else 1)
        return response(fn)


class PrivateSweepTest(unittest.TestCase):
    def run_case(self, fault):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        src, out = Path(tmp.name)/"source.ms14", Path(tmp.name)/"out"
        src.write_text("1600")
        workers = []
        def factory(**kwargs):
            workers.append(SweepWorker(fault, bool(workers)))
            return workers[-1]
        with patch("multisim_mcp.native_gain_task.MultisimWorkerProcess", factory), \
                patch.object(server, "client") as shared, \
                patch.object(server, "_WINDOW", ToolWindow(server.PROFILE_TOOL_NAMES["full"], False)):
            result = server.run_ac_sweep(NAMES, start_frequency=1, stop_frequency=10000,
                                         project_path=str(src), output_dir=str(out),
                                         acceptance={"points": [POINT]}, adjust_component="R1",
                                         candidate_values=[1200])
            self.assertFalse(shared.mock_calls)
        self.assertEqual(src.read_text(), "1600")
        self.assertTrue(all(w.closed for w in workers))
        self.assertEqual((out/"candidate.ms14").exists(), fault is None)
        self.assertEqual(result, json.loads((out/"evidence.json").read_bytes())["summary"])
        self.assertNotIn("curve", json.dumps(result))
        return result, workers

    def test_copy_save_reopen(self):
        result, workers = self.run_case(None)
        self.assertEqual(result["verdict"], "pass")
        self.assertEqual(len(workers), 2)

    def test_off_mask_phase_drift_on_reopen_rejected(self):
        result, _ = self.run_case("phase")
        self.assertEqual(result["stage"], "reopen")
        self.assertEqual(result["verdict"], "unverified")

    def test_no_replay(self):
        result, workers = self.run_case("timeout")
        self.assertTrue(result["timed_out"])
        self.assertEqual(workers[0].calls.count("run_ac_sweep"), 1)
