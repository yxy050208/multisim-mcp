"""Large-signal measurement math, mismatches, private work and readback."""
from __future__ import annotations

import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from multisim_mcp import server
from multisim_mcp.large_signal import (
    LargeSignalPlan, amplitude_bracket, sine_metrics, step_metrics, validate_trace,
)
from multisim_mcp.gain_acceptance import GainEvidenceError
from multisim_mcp.tool_discovery import ToolWindow
from tests.test_gain_acceptance import FakeWorker


NAMES = ["V(in)", "V(out)", "V(vcc)", "V(vss)"]
SPEC = dict(source="V1", probes=NAMES, gain=3, frequency_hz=1000,
            amplitudes_vpk=[1, 4, 5], required_vpk=4, step_peak_v=1, refine=2)


def data(t, x, y):
    signals = (x, y, [15]*len(t), [-15]*len(t))
    return {"ready": True, "analysis": "tran", "requested_outputs": NAMES,
            "ready_outputs": NAMES, "results": {
                name: {"output": name, "rows": [list(t), list(v)],
                       "n_points": len(t), "sampled_points": len(t)}
                for name, v in zip(NAMES, signals)}}


class MeasurementTest(unittest.TestCase):
    def test_bounds_and_bad_request(self):
        for patch_spec in ({"frequency_hz": 0}, {"required_vpk": 1.5}, {"step_peak_v": math.inf},
                           {"refine": True}, {"load": "R1"}, {"gain": 0}, {"amplitudes_vpk": [1, 1]},
                           {"probes": NAMES[:2]}, {"probes": NAMES[:3]+NAMES[:1]},
                           {"amplitudes_vpk": [4, 1]}, {"max_settling_us": 60},
                           {"loads_ohm": [1, 2, 3, 4], "load": "R3", "amplitudes_vpk": list(range(1, 11))},
                           {"supplies": {"VCC": {"probe": "V(vcc)", "values_v": [12]}}}):
            with self.subTest(options=patch_spec), self.assertRaises(ValueError):
                LargeSignalPlan(**{**SPEC, **patch_spec})

    def test_partial_rows_axis_polarity_and_source_mismatch(self):
        drive = LargeSignalPlan(**SPEC).drive(1)
        for issue in ("phase", "thin", "input", "rail", "missing", "label", "nan", "gap"):
            d = data(*drive, drive[1])
            vin, out, plus, minus = d["results"].values()
            if issue == "phase":
                out["rows"][0][1] += .01
            if issue == "thin":
                plus["sampled_points"] -= 1
            if issue == "input":
                vin["rows"][1][5] *= 2
            if issue == "rail":
                minus["rows"][1][1] = 15
            if issue == "missing":
                d["ready_outputs"] = NAMES[:3]
            if issue == "label":
                plus["output"] = NAMES[3]
            if issue == "nan":
                out["rows"][1][99] = math.nan
            if issue == "gap":
                for block in d["results"].values():
                    block["rows"][0][1] *= .8
            with self.subTest(issue=issue), self.assertRaises(GainEvidenceError):
                validate_trace(d, NAMES, drive)

    def test_dc_removal_and_signed_gain(self):
        plan = LargeSignalPlan(**SPEC)
        drive = plan.drive(4)
        y = [.01-3*v for v in drive[1]]
        trace = validate_trace(data(*drive, y), NAMES, drive)
        row = sine_metrics(trace, plan, 4)
        self.assertAlmostEqual(row["gain"], 3)
        self.assertEqual(row["failed"], ["polarity"])
        inverted = LargeSignalPlan(**{**SPEC, "gain": -3})
        self.assertTrue(sine_metrics(trace, inverted, 4)["pass"])

    def test_residual_and_early_flat_peak(self):
        plan = LargeSignalPlan(**SPEC)
        drive = plan.drive(4)
        for signal, flag in (([min(11.84, 3*x) for x in drive[1]], "flat_peak"),
                             ([3*x+.5*math.sin(6*math.pi*i/128) for i, x in enumerate(drive[1])], "residual")):
            row = sine_metrics(validate_trace(data(*drive, signal), NAMES, drive), plan, 4)
            self.assertLess(row["gain_error_pct"], 2)
            self.assertIn(flag, row["failed"])

    def test_no_extrapolation_or_reentry(self):
        rows = [{"input_vpk": n, "pass": n != 3} for n in [1, 2, 3, 4]]
        self.assertEqual(amplitude_bracket(rows), (2, rows[2]))
        self.assertEqual(amplitude_bracket(rows[:2]), (2, None))
        self.assertIsNone(amplitude_bracket(rows[2:])[0])

    def test_bidirectional_ramp_and_late_excursion(self):
        plan = LargeSignalPlan(**SPEC)
        t, x = plan.drive(None)
        y = [-3+min(6, max(0, (i-499)*.05))-min(6, max(0, (i-999)*.04)) for i in range(len(t))]
        def measure():
            return step_metrics(validate_trace(data(t, x, y), NAMES, (t, x)), plan)
        row = measure()
        self.assertTrue(row["pass"])
        self.assertAlmostEqual(row["input_rise"]["slew_v_us"], .5)
        self.assertAlmostEqual(row["input_fall"]["slew_v_us"], .4)
        y[945] = 3.6
        changed = measure()["input_rise"]
        self.assertIsNone(changed["settling_us"])
        self.assertAlmostEqual(changed["overshoot_pct"], 10)
        self.assertIn("overshoot", changed["failed"])

    def test_stuck_output_is_not_instant_settling(self):
        plan = LargeSignalPlan(**SPEC)
        t, x = plan.drive(None)
        y = [3]*len(t)
        row = step_metrics(validate_trace(data(t, x, y), NAMES, (t, x)), plan)
        self.assertFalse(row["pass"])
        self.assertIsNone(row["input_fall"]["slew_v_us"])
        self.assertIsNone(row["input_rise"]["settling_us"])


class TransientWorker(FakeWorker):
    def call(self, target, action, *args, rpc_timeout, **kwargs):
        if action in ("connect", "open_circuit", "circuit_info", "get_rlc_value", "set_rlc_value"):
            return super().call(target, action, *args, rpc_timeout=rpc_timeout, **kwargs)
        self.calls.append(action)
        if action == "enum_outputs":
            return NAMES
        if action == "enum_inputs":
            return ["V1"]
        if action == "report_netlist":
            Path(args[0]).write_text("in s R1 1\nout s R1 2\n")
            return ""
        if action == "enum_components":
            return ["R1"]
        if action == "run_dc_operating_point":
            return {"analysis": "dc", "ready": True, "requested_outputs": NAMES[2:],
                    "ready_outputs": NAMES[2:], "results": {
                        name: {"output": name, "rows": [[0], [v]], "n_points": 1, "sampled_points": 1}
                        for name, v in zip(NAMES[2:], (15, -15))}}
        if action == "set_input_data_raw":
            self.drive = args[1:3]
            return {}
        if action == "run_transient_outputs":
            if self.fault == "timeout":
                raise TimeoutError()
            t, x = self.drive
            return data(t, x, [max(-13, min(13, 3*v)) for v in x])
        raise AssertionError(action)


class IsolatedTest(unittest.TestCase):
    def exercise(self, fault=None, **extra):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        src, out = Path(tmp.name)/"source.ms14", Path(tmp.name)/"out"
        src.write_text("1600")
        worker = TransientWorker(fault, False)
        with patch("multisim_mcp.native_gain_task.MultisimWorkerProcess", return_value=worker), \
                patch.object(server, "_WINDOW", ToolWindow(server.PROFILE_TOOL_NAMES["core"], False)), \
                patch.object(server, "client") as shared:
            result = server.run_transient(project_path=str(src), output_dir=str(out), large_signal={**SPEC, **extra})
            self.assertFalse(shared.mock_calls)
        self.assertTrue(worker.closed)
        self.assertEqual(src.read_text(), "1600")
        self.assertNotIn("save_circuit", worker.calls)
        self.assertEqual(len(list(out.glob("*.csv"))), result["transients"])
        self.assertFalse(list(out.glob("trial-*")))
        self.assertEqual(json.loads((out/"evidence.json").read_bytes())["summary"], result)
        return result, worker

    def test_probe_beyond_required_does_not_fail_spec(self):
        result, _ = self.exercise()
        self.assertEqual(result["verdict"], "pass")
        self.assertEqual(result["transients"], 6)
        self.assertEqual(result["common_clean_vpk"], 4.25)
        self.assertEqual(result["cases"][0]["first_fail_vpk"], 4.5)
        self.assertNotIn("rows", json.dumps(result))
        self.assertEqual(self.exercise(required_vpk=5)[0]["verdict"], "fail")

    def test_timeout_no_replay(self):
        result, worker = self.exercise("timeout")
        self.assertTrue(result["timed_out"])
        self.assertEqual(worker.calls.count("run_transient_outputs"), 1)

    def test_never_write_a_feedback_resistor_as_a_load(self):
        result, worker = self.exercise(load="R1", loads_ohm=[100])
        self.assertEqual(result["reason"], "load_mismatch")
        self.assertNotIn("set_rlc_value", worker.calls)

    def test_no_repeat_or_profile_bypass(self):
        with self.assertRaises(ValueError):
            server.run_transient(large_signal=SPEC, repeat_flag=True)
        with patch.object(server, "_WINDOW", ToolWindow({"run_transient"}, False)), self.assertRaises(ValueError):
            server.run_transient(large_signal=SPEC, project_path="x", output_dir="y")
        window = ToolWindow(server.PROFILE_TOOL_NAMES["full"], True)
        self.assertIn("run_transient", window.search("压摆率与削顶")["tools"])
