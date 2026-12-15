"""Physical limits, time-domain evidence and opt-in cascade robustness."""
from __future__ import annotations

import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from multisim_mcp import server, native_cascade, native_robust
from multisim_mcp.active_filter import response
from multisim_mcp.cascade_filter import request, design, circuit
from multisim_mcp.cascade_robust import cases, noise, parts, shift, shifted, spectral
from multisim_mcp.cascade_transient import disturbance, measure, stimulus, trace
from multisim_mcp.gain_acceptance import GainEvidenceError


def spec(**cfg):
    return request(dict(order=4, gain=-1, cutoff_hz=1000, robustness=cfg))


class RobustCascadeTests(unittest.TestCase):
    def test_reject_nonphysical_or_unhandled_settings(self):
        for cfg in (None, [], dict(cold_c=25), dict(hot_c=200), dict(input_vpk=11),
                    dict(resistor_pct=-.01), dict(resistor_ppm_c=float("nan")), dict(max_noise_uv=True),
                    dict(max_settling_us=7000), dict(unknown=0), dict(opamp_nv_sqrt_hz=-1)):
            with self.assertRaises(ValueError):
                request(dict(order=4, cutoff_hz=1000, robustness=cfg))

    def test_cases_exercise_both_directions_and_actual_heavy_load(self):
        g = spec(resistor_pct=1, resistor_ppm_c=100, capacitor_pct=2, capacitor_ppm_c=-200)
        cfg = g["robustness"]
        profiles = cases(g)
        self.assertEqual([x["load_ohm"] for x in profiles], [1e5, 1000, 1e4]+[1000]*4)
        values = dict(R1=1., R2=1., C1=1., C2=1.)
        self.assertEqual(shift(values, "mfb", profiles[0], cfg), values)
        hot = shift(values, "mfb", profiles[-1], cfg)
        self.assertAlmostEqual(hot["R1"], .99*1.0045, delta=5.1e-6)
        self.assertAlmostEqual(hot["R2"], 1.01*1.0045, delta=5.1e-6)
        self.assertAlmostEqual(hot["C1"], .98*.991, delta=5.1e-6)
        self.assertAlmostEqual(hot["C2"], 1.02*.991, delta=5.1e-6)
        self.assertEqual(values["R1"], 1.)

    def test_nominal_design_preserved_and_scored(self):
        original = design(request(dict(cutoff_hz=1000, order=4, gain=-1)))
        g = spec()
        plan = design(g)
        self.assertEqual(plan["baseline"], original["selected"])
        self.assertLessEqual(plan["robust_score"], plan["baseline_score"])
        self.assertLessEqual(plan["screened"], 36)
        for key in ("baseline", "selected"):
            actual = shifted(plan, key, cases(g)[0], g["robustness"])
            self.assertEqual(parts(actual, 100000.), circuit(plan, key)[1])

    def test_noise_transfers_match_independent_pole_model(self):
        g = spec()
        plan = design(g)
        for stage, target in zip(plan["selected"], plan["targets"]):
            kind, v = target["topology"], stage["values"]
            model = response(kind, v)
            for f in (0, 500, 1000, 10000):
                h, r, op = spectral(kind, v, f, 25, g["robustness"])
                u = f/model["pole_hz"]
                self.assertAlmostEqual(abs(h-model["gain"]/(1-u*u+1j*u/model["q"])), 0)
                self.assertGreater(min(r, op), 0)

    def test_resistor_noise_density_at_dc_and_temperature(self):
        cfg = spec(opamp_nv_sqrt_hz=0, opamp_pa_sqrt_hz=0)["robustness"]
        v = dict(R1=1e4, R2=2e4, C1=1e-8, C2=1e-8, R3=1e4, R4=1e4)
        for temp in (-20, 70):
            _, r, op = spectral("sallen_key", v, 0, temp, cfg)
            self.assertEqual(op, 0)
            self.assertAlmostEqual(r/(4*1.380649e-23*(temp+273.15)), 4*(1e4+2e4+5e3))

    def test_independent_noise_power_propagates_downstream(self):
        result = noise([10, 110], [[1, 1], [3, 3]], [[(1, 1e-12, 0)]*2, [(3, 0, 1e-12)]*2])
        self.assertAlmostEqual(result["resistor_uv"], 30)
        self.assertAlmostEqual(result["opamp_uv"], 10)
        self.assertAlmostEqual(result["total_uv"], math.sqrt(1000))

    def test_disturbance_uses_last_complete_period(self):
        t, x = stimulus(1000, 1.)
        result = disturbance(t, [3*v+.01 for v in x], 1000, [10, 10000], [3, 3])
        self.assertAlmostEqual(result["output_rms_mv"], 30.)
        self.assertAlmostEqual(result["discrepancy_pct"], 0.)

    def test_saturation_of_hidden_stage_blocks_good_output(self):
        g = spec(input_vpk=8.)
        t, x = stimulus(1000, 8.)
        y = [max(-14., min(13.5, v*2)) for v in x]
        signals = [x, y, [-v for v in x], [15.]*len(t), [-15.]*len(t)]
        result = measure(t, signals, g, [10., 10000.], [[1., 1.], [2., 2.], [-1., -1.]])
        self.assertIn("疑似饱和", result["failed"])
        self.assertTrue(result["stages"][0]["saturation_suspected"])
        self.assertFalse(result["stages"][1]["saturation_suspected"])

    def test_wrong_rails_or_misaligned_interstage_rejected(self):
        t, x = stimulus(1000, .5)
        names = ["in", "link", "out", "vp", "vn"]
        data = dict(analysis="tran", ready=True, requested_outputs=names, ready_outputs=names,
                    results={k: dict(output=k, rows=[t, y], n_points=len(t), sampled_points=len(t))
                             for k, y in zip(names, [x, x, x, [15.]*len(t), [-15.]*len(t)])})
        trace(data, names, (t, x))
        data["results"]["vp"]["rows"][1] = [14.]*len(t)
        with self.assertRaises(GainEvidenceError):
            trace(data, names, (t, x))
        data["results"]["vp"]["rows"][1] = [15.]*len(t)
        data["results"]["link"]["sampled_points"] -= 1
        with self.assertRaises(GainEvidenceError):
            trace(data, names, (t, x))

    def test_missing_corner_never_passes(self):
        with self.assertRaises(GainEvidenceError):
            native_robust.summarize(spec(), dict(robust_cases=[], corner_loops=[]), {})

    def test_weak_hot_loop_overrides_good_nominal_result(self):
        g = spec()
        rows = cases(g)
        edge = dict(overshoot_pct=10., settling_us=50.)
        case = dict(ac=dict(errors_pct=dict(cutoff_hz=1.), shape_error_db=.1),
                    noise_estimate=dict(total_uv=2.), failed=[],
                    transient=dict(stages=[dict(headroom_v=10.)], rise=edge, fall=edge,
                                   disturbance=dict(discrepancy_pct=.1)))
        ev = dict(robust_cases=[dict(case, design=key, name=x["name"])
                                for key in ("baseline", "selected") for x in rows],
                  corner_loops=[dict(stage=i, name=x["name"], phase_margin_deg=55., gain_margin_db=20.)
                                for i in (1, 2) for x in rows if x["sign"]])
        ev["corner_loops"][-1]["phase_margin_deg"] = 35.
        status = dict(min_phase_deg=50., min_gain_db=17., failed=[], loop_count=6)
        native_robust.summarize(g, ev, status)
        self.assertEqual(status["verdict"], "fail")
        self.assertIn("环路裕度", status["failed"])
        self.assertEqual(status["min_phase_deg"], 35.)
        self.assertEqual(status["loop_count"], 14)

    def test_preview_is_offline(self):
        with patch.object(native_cascade, "MultisimWorkerProcess") as worker:
            preview = server.run_ac_sweep([], active_filter=dict(order=4, cutoff_hz=1000, robustness={}))
            self.assertFalse(preview["native_verified"])
            self.assertIn("robustness", preview["goal"])
            worker.assert_not_called()

    def test_incomplete_task_never_delivers(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(
                native_cascade, "_fixture", side_effect=TimeoutError()) as fixture:
            out = Path(folder)/"new"
            result = native_cascade.design_cascade(dict(order=4, cutoff_hz=1000, robustness={}), str(out), 30, None)
            self.assertEqual(result["verdict"], "unverified")
            fixture.assert_called_once()
            self.assertFalse(list(out.glob("*.ms14")))
