"""Fail closed on incomplete measurements or unrepeatable corner qualifications."""
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from multisim_mcp import opamp_substitution as sub
from multisim_mcp import ti_corner_metrics as metrics, ti_corner_solver as solver
from multisim_mcp import ti_dual as ti
from multisim_mcp.part_sourcing import review_bom

EXAMPLES = Path(__file__).resolve().parents[2]/"examples"
PROJECT = EXAMPLES/"dual-opamp-corners.json"


def trace(exe, deadline, mpn, model, circuit, temp, pf, cfg):
    gain = 1 + circuit["rf_ohm"]/circuit["rg_ohm"]
    lo, hi = gain*.1, gain
    noise = 35 if mpn == "TLV9002IDR" else 20
    peak = hi + (.5 if not cfg["isolation_ohm"] and pf else 0)
    return dict(dc=[[.1, lo], [1., hi]], ac=[[10, gain], [1e6, gain], [2e6, gain/2]],
                tran=[[0, lo], [2e-6, lo], [2.1e-6, peak], [2.2e-6, hi], [20e-6, hi],
                      [20.1e-6, hi], [20.2e-6, lo], [40e-6, lo]],
                noise=[[10., 1e-7]], noise_uv=noise, recovered_operating_points=0)


class Corners(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.target = self.root/"out"
        self.project = json.loads(PROJECT.read_bytes())
        self.cfg = self.project["qualification"]
        for mock in (patch.dict(os.environ, MULTISIM_MCP_ARTIFACT_EXPORT_DIR=tmp.name),
                     patch.object(ti, "solver", return_value=("ng", "47")),
                     patch.object(ti, "load_model", return_value="fixture")):
            mock.start()
            self.addCleanup(mock.stop)

    def run_case(self, callback=trace):
        with patch.object(metrics, "simulate", callback):
            return sub.verify(self.project, str(self.target))

    def test_joint_search_and_reopen(self):
        self.cfg["load_pf"] = [0, 470]
        self.cfg["temperatures_c"] = [-20, 70, 25]
        before = deepcopy(self.project)
        result = self.run_case()
        self.assertTrue(result["success"])
        self.assertEqual(before, self.project)
        self.assertEqual(result["selected"]["mpn"], "TLV9062IDR")
        self.assertEqual(result["selected"]["operating_points"], 6)
        self.assertFalse(result["offset_drift_verified"])
        self.assertLess(len(json.dumps(result)), 1800)
        self.assertNotIn("corners", result["selected"])
        project = json.loads(Path(result["project"]).read_bytes())
        self.assertEqual(project["qualification"]["isolation_ohm"], 150)
        self.assertEqual(project["qualification"]["isolation_options_ohm"], [0])

    def test_guard_does_not_disappear_at_zero_model_shift(self):
        self.cfg["max_drift_mv"] = .1
        self.assertEqual(self.run_case()["verdict"], "rejected")
        self.assertFalse((self.target/"verified-project.json").exists())

    def test_wrong_temperature_and_truncated_noise(self):
        with self.assertRaisesRegex(ti.Unverified, "temperature"):
            solver._collect(self.root, "analysis at temp = 27\n"*4, .1, 1, 25)
        with self.assertRaisesRegex(ti.Unverified, "noise_integral"):
            solver.noise_rms([[10, 1e-6], [110, 1e-6]], 1e-6)
        self.assertAlmostEqual(solver.noise_rms([[10, 1e-6], [110, 1e-6]], 1e-5), 10)

    def test_transient_undershoot_and_late_ring(self):
        edges = metrics.step_metrics([[0, 1], [3e-6, 2], [19.9e-6, 1.95],
                                      [21e-6, .9], [22e-6, 1], [40e-6, 1]], 1, 2)
        self.assertAlmostEqual(edges["fall"]["overshoot_pct"], 10)
        self.assertIsNone(edges["rise"]["settling_us"])

    def test_unrepeatable_noise_and_transient(self):
        for key in ("noise", "tran"):
            a = dict(corners=[dict(temp_c=25, load_pf=470, noise_uv=10, dc=[], ac=[],
                                   noise=[[1, 1e-8]], tran=[[1, 1e-8]])])
            b = deepcopy(a)
            b["corners"][0][key][0][1] += .01
            with self.assertRaisesRegex(ti.Unverified, "replay_drift"):
                metrics.compare(a, b)

    def test_timeout_is_not_retried(self):
        calls = []

        def timeout(*args):
            calls.append(1)
            raise ti.Unverified("timeout")

        self.assertEqual(self.run_case(timeout)["reason"], "timeout")
        self.assertEqual(len(calls), 1)

    def test_fixed_commands_only_and_bounded_search(self):
        for fields in [{"load_pf": ["1p\n.end"]}, {"temperatures_c": [20, 70]},
                       {"temperatures_c": [25, 25]}, {"offset_allowance_uv_c": False},
                       {"isolation_options_ohm": [100, 200, 300], "load_pf": [1, 2, 3]}]:
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                sub._validate(dict(self.project, qualification=dict(self.cfg, **fields)))

    def test_fixture_senses_before_isolator(self):
        self.cfg["isolation_ohm"] = 150
        text = solver._fixture(self.project["circuit"], "TLV9062", 25, 470, self.cfg)
        self.assertIn("RISO drive out 150", text)
        self.assertIn("RF drive inv", text)
        self.assertIn("CLOAD out 0 470p", text)


class OperatingPoints(unittest.TestCase):
    def setUp(self):
        self.request = json.loads((EXAMPLES/"part-operating.json").read_bytes())
        self.ldo, self.mos, self.adc = (x["operating"] for x in self.request["items"])

    def test_joint_operating_limits(self):
        result = review_bom(self.request)
        self.assertEqual(result["selection"]["U2"], "TLV75533PDBVR")
        self.assertEqual(result["selection"]["U3"], "ADS1015IDGSR")
        self.assertEqual(result["candidates"]["U3"][1]["operating"]["lsb_uv"], 3000)
        self.assertFalse(result["simulation_verified"] or result["purchase_approved"])

    def test_ldo_headroom_and_loss(self):
        self.ldo.update(vin_low_v=3.4, max_load_loss_mw=250)
        row = review_bom(self.request)["candidates"]["U2"][1]
        self.assertEqual(row["failed"], ["dropout_budget", "load_loss"])

    def test_unqualified_drive_and_temperature(self):
        self.mos["vgs_on_v"] = 3.3
        self.ldo["tj_c"] = 100
        self.assertEqual(review_bom(self.request)["status"], "unresolved")
        self.mos["vds_peak_v"] = 60
        self.assertEqual(review_bom(self.request)["status"], "rejected")

    def test_adc_range_rate_and_bad_fields(self):
        self.adc["fsr_v"] = 4.096
        self.assertEqual(review_bom(self.request)["status"], "rejected")
        self.adc["channels"] = True
        with self.assertRaises(ValueError):
            review_bom(self.request)


@unittest.skipUnless(os.getenv("MULTISIM_MCP_TI_MODELS") and os.getenv("MULTISIM_MCP_NGSPICE"),
                     "requires ngspice and pinned local TI libraries")
class RealCorners(unittest.TestCase):
    def test_native_noise_thermal_and_capacitive_load(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, MULTISIM_MCP_ARTIFACT_EXPORT_DIR=temp):
            project = json.loads(PROJECT.read_bytes())
            result = sub.verify(project, str(Path(temp)/"qualify"), timeout=240)
            self.assertTrue(result["success"], result)
            self.assertEqual(result["selected"]["mpn"], "TLV9062IDR")
            self.assertEqual(result["selected"]["isolation_ohm"], 150)
            self.assertLess(result["selected"]["settling_us"], 2)
            self.assertGreater(result["baseline"]["noise_uv"], 25)
            self.assertEqual(len(json.loads((Path(temp)/"qualify/evidence.json").read_bytes())["replay"]["corners"]), 3)
