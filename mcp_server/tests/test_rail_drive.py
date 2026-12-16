"""C4 locked inputs, energy windows, calibration isolation and supply selection."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from multisim_mcp import rail_drive as drive, opamp_substitution

ROOT = Path(__file__).resolve().parents[2]


class DriveTest(unittest.TestCase):
    def setUp(self):
        self.p = drive.plane.source_project()
        self.b = drive.plane.geometry()["8"]
        self.libs = (None, None, "bjt", "mos")

    def test_frozen_inputs_and_dispatch(self):
        project = json.loads((ROOT/"examples/rail-sar-drive.json").read_bytes())
        self.assertEqual(project, drive.FIXED)
        for k in ("max_energy_nj", "max_adc_lsb", "max_pulse_mv", "max_ready_us", "net"):
            with self.assertRaises(ValueError):
                opamp_substitution.verify(dict(project, **{k: 50}), "")
        with patch.object(drive, "verify", return_value="drive"):
            self.assertEqual(opamp_substitution.verify(project, ""), "drive")

    def test_unavailable_models_preserve_inputs(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, MULTISIM_MCP_ARTIFACT_EXPORT_DIR=root):
            dest = Path(root)/"result"
            with patch.object(drive.plane, "libraries", side_effect=drive.Unverified("adp121_digest")):
                result = drive.verify(drive.FIXED, str(dest))
            self.assertEqual(result["verdict"], "unverified")
            self.assertFalse(result["electrical_passed"])
            self.assertFalse(result["purchase_approved"])
            self.assertEqual(json.loads((dest/"evidence.json").read_bytes())["result"], result)
            with self.assertRaises(FileExistsError):
                drive.verify(drive.FIXED, str(dest))

    def test_dynamic_load_at_pads(self):
        net = drive.driven(self.p, self.b, self.libs, (5.25, 65, 1), 160)
        self.assertIn("Rg cmd gate 160", net)
        self.assertIn("Rpd cmd 0 100k", net)
        self.assertIn("Cbank pt12 gt18", net)
        self.assertIn("Rser=7m Lser=0.2n", net)
        self.assertIn("Cdamp rail 0 10n", net)
        self.assertIn("3.3 622u 20n 20n 8u", net)
        self.assertNotIn("temp=27", net)
        with self.assertRaises(ValueError):
            drive.driven(self.p, self.b, self.libs, (5.25, 65, 1), 1)
        with self.assertRaises(drive.Unverified):
            drive.replace("ab ab", "ab", "")

    def test_no_mixing_supply_and_pulse(self):
        for buck in (False, True):
            net = drive.architecture_net(self.p, self.b, self.libs, 4.75, 65, buck)
            self.assertEqual(".lib LTC3601.sub" in net, buck)
            self.assertIn(".lib ADP121.sub", net)
            self.assertIn("Iload rail 0 PULSE(0 .1", net)
            self.assertNotIn("Vgate cmd", net)
            self.assertNotIn("temp=27", net)
            self.assertIn("Cload rail 0 3.87u", net)

    def test_energy_window_and_pulse_gate(self):
        for metric, violation in (("pulse_error_mv", 10.01), ("extended_energy_nj", 2.01)):
            point = dict(failed=[], pulse_error_mv=10., extended_energy_nj=2.)
            point[metric] = violation
            with (patch.object(drive.plane, "solve", return_value=[]),
                  patch.object(drive.plane, "measure", return_value=point),
                  patch.object(drive, "store_wave", return_value="wave")):
                result, _ = drive.pulse(self.p, {"8": self.b}, self.libs, (4.75, 27, 0), 120, None, 0)
            self.assertEqual(result["failed"], [metric])

    def test_cold_corner_overrules_lower_loss(self):
        trials = [dict(gate_ohm=gate, extended_energy_nj=gate/100, pulse_error_mv=8,
                       failed=[], cold_guard={"failed": []}) for gate in (120, 160)]
        self.assertEqual(drive.choose_gate(trials), 120)
        trials[0]["cold_guard"]["failed"] = ["pulse_error_mv"]
        self.assertEqual(drive.choose_gate(trials), 160)
        trials[1]["failed"] = ["extended_energy_nj"]
        with self.assertRaises(drive.Unverified):
            drive.choose_gate(trials)
        with self.assertRaises(drive.Unverified):
            drive.choose_gate(trials[:1])

    def test_power_comparison_filters_before_ranking(self):
        points = [dict(architecture=name, volts=v, temperature_c=t, failed=[], ready_us=310,
                       efficiency_pct=eff, margin_c=15) for name, eff in (("linear", 58), ("buck_ldo", 78))
                  for v, t in drive.SUPPLIES]
        self.assertEqual(drive.select(points)["candidate"], "buck_ldo")
        points[-1].update(failed=["ready_us"], ready_us=None)
        self.assertEqual(drive.select(points)["candidate"], "linear")
        points[0].update(failed=["thermal_margin"])
        self.assertIsNone(drive.select(points)["candidate"])
        with self.assertRaises(drive.Unverified):
            drive.select(points[:-1])

    def test_supply_time_and_probe_checks(self):
        with self.assertRaisesRegex(drive.Unverified, "axis"):
            drive.operating_point([[0.]*12, [780.]*12], 5., 27, False)
        wave = [[i*.03]+[0.]*11 for i in range(26001)]
        with self.assertRaisesRegex(drive.Unverified, "probe"):
            drive.operating_point(wave, 5., 27, True)

    def test_reference_staircase_and_holdout_contract(self):
        cfg = drive.config(self.p, 160)
        seen = []

        class Aperture:
            def at(self, _):
                return 0., 3.3, 0., 4*seen[-1]

        def trace(c, source, amps, ng, deadline, fine, pre):
            self.assertEqual((fine, pre), (True, "low"))
            seen.append(c["input_v"])
            return Aperture()

        with (patch.object(drive.m.closed, "sample_trace", side_effect=trace),
              patch.object(drive.m.closed, "rail_source", return_value="source")):
            fit = drive.calibration(cfg, [], "", None, 0)
        self.assertEqual(len(set(seen)), 32)
        self.assertTrue(set(seen).isdisjoint(drive.HOLDOUT))
        self.assertTrue(set(seen).isdisjoint(cfg["calibration"]["reference_v"]))
        self.assertEqual(drive.HOLDOUT, (cfg["input_v"], *cfg["calibration"]["check_v"]))
        with self.assertRaisesRegex(drive.Unverified, "missing_adc"):
            drive.adc_summary(dict(calibration=fit, cases=[]))
        fit["correction"]["gain_q20"] += 1
        with self.assertRaisesRegex(drive.Unverified, "missing_calibration"):
            drive.adc_summary(dict(calibration=fit, cases=[]))

    def test_offline_replay_rejects_mixed_stimuli_and_external_paths(self):
        with patch.object(sys, "path", [str(ROOT/"tools"), *sys.path]):
            import verify_drive_sar as audit
        with self.assertRaisesRegex(ValueError, "Unexpected trace"):
            audit.read_trace(ROOT, "../not-a-trace.json.gz")
        fit = dict(references=[dict(input_v=.12, samples=[dict(input_v=.333)])])
        with self.assertRaisesRegex(ValueError, "Calibration leakage"):
            audit.verify_adc(dict(calibration=fit))

    def test_power_uses_time_weighted_samples(self):
        tr = drive.Trace([[0., 1.], [.1, 1.1], [.2, 1.2], [4., 5.]])
        self.assertAlmostEqual(drive.average(tr, 0., 4., lambda x: x[1]), 3.)
