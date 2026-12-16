"""C9 regression coverage for construction, limits and measured SAR edges."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from multisim_mcp import opamp_substitution, rail_c9 as board, sar_linearized as adc

ROOT = Path(__file__).resolve().parents[2]


class C9Tests(unittest.TestCase):
    def test_dispatch_and_limits(self):
        for check in board.WARNINGS:
            project = json.loads((ROOT/f"examples/rail-sar-c9-{check}.json").read_bytes())
            self.assertEqual(project, dict(board.FIXED, check=check))
            with patch.object(board, "verify", return_value=check):
                self.assertEqual(opamp_substitution.verify(project, ""), check)
            for extra in (dict(index=True), dict(index=8), dict(check="impedance"),
                          dict(revision="C8"), dict(ready_us=500), dict(cshunt=1)):
                with self.assertRaises(ValueError):
                    board.verify(dict(project, **extra), "")

    def test_readback(self):
        for pitch, mesh in board.geometry().items():
            self.assertEqual(mesh["revision"], "C9")
            self.assertEqual(mesh["mesh"]["pitch_mm"], int(pitch))
            self.assertEqual(mesh["pins"]["R24.1"]["net"], "v3v3")
            self.assertEqual(mesh["pins"]["U6.5"]["net"], "drv")
            self.assertEqual(mesh["pins"]["U2.8"]["net"], "vref")
            self.assertTrue(mesh["ramp"]["nh"] > 0 and mesh["drive_feed"]["mohm"] > 0)
        with patch.object(board, "GEOMETRY", "bad"), self.assertRaises(board.Unverified):
            board.geometry()
        self.assertEqual(board.metadata("pdn")["columns"][2], "driver_supply_v")
        self.assertNotEqual(board.metadata("supply")["columns"][2], "driver_supply_v")

    def test_start_and_buffer_gates(self):
        for voltage, main, reference, failed in [
                (1.65, 449.99, 440, []), (1.649, 449, 430, ["driver_supply"]),
                (3., 450., 450., ["ready_us", "reference_ready_us"])]:
            sample = dict(ready_us=main, reference_ready_us=reference, failed=[])
            with patch.object(board.prior, "assess", return_value=sample):
                got = board.assess(board.PDN[0], [[0., 0., 0.], [622., 3.3, voltage]])
            self.assertEqual(failed, got["failed"])

    def test_supply_steps(self):
        cases = [dict(volts=v, temperature_c=t, skew=s, mode="supply", ready_us=430,
                      inrush_ma=250, reference_ready_us=402, margin_c=20, step_ns=step,
                      efficiency_pct=66, failed=[]) for (v, t, s), _, step, *_ in board.SUPPLY]
        self.assertEqual(board.summarize(board.SUPPLY, cases)["max_reference_ready_us"], 402)
        cases[1]["step_ns"] = 35
        with self.assertRaises(board.Unverified):
            board.summarize(board.SUPPLY, cases)

    def test_transition_table(self):
        rails = [3.3]*12
        edges = adc.calibrate(lambda fraction: adc.sar.convert(fraction*3.3, rails, 1))
        self.assertEqual(len(edges), 4095)
        self.assertAlmostEqual(adc.reconstruct(1024, rails, edges), 1025, places=4)
        self.assertAlmostEqual(adc.reconstruct(3072, rails, edges), 3071, places=4)
        for code, refs in [(0, rails), (4095, rails), (1, rails[:-1]), (105, [float("nan")]*12)]:
            with self.assertRaises(adc.Unverified):
                adc.reconstruct(code, refs, edges)

    def test_bad_transition_sweep(self):
        for read in (lambda v: 12, lambda v: True, lambda v: round(v*4096/2)*2):
            with self.assertRaises(adc.Unverified):
                adc.calibrate(read)
        old = adc.adc.base
        seen = old.ANCHORS+old.BLIND+old.HOLDOUT+adc.adc.FRESH+adc.prior.NEW
        self.assertTrue(set(adc.NEW).isdisjoint(seen))

    def test_invalid_unused_boundary(self):
        values = [i-.5 for i in range(1, 4096)]
        for bad in (float("nan"), 0., 999., 3.5):
            with self.assertRaises(adc.Unverified):
                adc.reconstruct(3000, [3.3]*12, values[:2]+[bad]+values[3:])

    def test_native_board(self):
        from multisim_mcp.kicad_backend import resolve_kicad_cli
        with patch.object(sys, "path", [str(ROOT/"tools"), *sys.path]):
            import verify_c9_sar as fixture
        try:
            _, version = resolve_kicad_cli()
        except FileNotFoundError as exc:
            self.skipTest(str(exc))
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)/"c9"
            report = fixture.review(dest, [int(version.split(".")[0])])
            self.assertEqual((report["components"], report["pads"], report["nets"]), (51, 148, 40))
            self.assertFalse(report["purchase_approved"])
            with self.assertRaises(FileExistsError):
                fixture.review(dest, [9])
