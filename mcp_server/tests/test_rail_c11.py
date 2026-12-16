"""C11 fixtures, boundary failures and two-bit GPIO acquisition."""
import json
import math
import sys
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from multisim_mcp import opamp_substitution, rail_c11 as board, sar_gpio as gpio

ROOT = Path(__file__).resolve().parents[2]


class C11Tests(unittest.TestCase):
    def test_closed_inputs(self):
        for mode in board.WARNINGS:
            project = json.loads((ROOT/f"examples/rail-sar-c11-{mode}.json").read_bytes())
            self.assertEqual(project, dict(board.FIXED, check=mode))
            with patch.object(board, "verify", return_value=mode):
                self.assertEqual(opamp_substitution.verify(project, ""), mode)
            for extra in (dict(index=True), dict(index=7), dict(revision="C10"),
                          dict(ready_us=500), dict(clamp=27), dict(check="impedance")):
                with self.assertRaises(ValueError):
                    board.verify(dict(project, **extra), "")

    def test_geometry(self):
        for pitch, mesh in board.geometry().items():
            self.assertEqual(mesh["revision"], "C11")
            self.assertEqual(mesh["mesh"]["pitch_mm"], int(pitch))
            self.assertGreater(mesh["damper_link"]["nh"], 0.)
        with patch.object(board, "GEOMETRY", "changed"), self.assertRaises(board.Unverified):
            board.geometry()

    def test_no_silent_fallback(self):
        self.assertFalse(board.compatible(board.STRESS[0]))
        self.assertFalse(board.compatible(board.PDN[0]))
        self.assertTrue(board.compatible(board.PDN[1]))
        self.assertNotIn("ADP121", board.metadata("stress")["model_sha256"])
        with self.assertRaises(board.Unverified):
            board.summarize(board.STRESS, [dict(clamp_compatibility=True)])

    def test_strict_bounds(self):
        record = dict(ready_us=420., reference_ready_us=420., inrush_ma=290., failed=[])
        with patch.object(board.prior, "assess", return_value=record):
            result = board.assess(board.SUPPLY[0], [])
        self.assertEqual(set(result["failed"]), {"ready_us", "reference_ready_us", "inrush_ma"})
        with self.assertRaises(board.Unverified):
            board.summarize(board.PDN, [])

    def test_last_edge_cannot_be_dropped(self):
        record = dict(ready_us=400., reference_ready_us=350., inrush_ma=280., failed=[], edges=[{}])
        with patch.object(board.prior, "assess", return_value=record), self.assertRaises(board.Unverified):
            board.assess(board.PDN[0], [])

    def test_gpio_kcl(self):
        for target in (300., 1000.1, 2100., 3711.9):
            values = []
            for code in gpio.PACKET:
                g = 1/105+1/100000
                load = sum(1/(r+20) for r in gpio.OHMS)
                injected = sum(4096*((code >> i) & 1)/(r+20) for i, r in enumerate(gpio.OHMS))
                observed = (g*target+injected)/(g+load)
                values.append(observed)
                self.assertAlmostEqual(gpio.undither(observed, code), target)
            self.assertEqual(len(set(values)), 4)
            self.assertAlmostEqual(max(values)-min(values), .75, delta=.003)

    def test_independent_tones_and_timing(self):
        self.assertEqual(set(gpio.TONES), {1000, 2500})
        self.assertNotIn(2000, gpio.TONES)
        self.assertEqual(len(set(gpio.grid())), 56)
        self.assertEqual(gpio.APERTURES, (533., 557., 581., 605., 629.))
        self.assertFalse(gpio.prev.previous.prior.allowed(gpio.APERTURES[-1]))
        self.assertTrue(all(gpio.prev.previous.prior.allowed(x) for x in gpio.APERTURES[:-1]))
        self.assertAlmostEqual(gpio.voltage(1000, 0, 250), .64)

    def test_missing_or_bad_reference(self):
        refs = gpio.sequence([[i, 3.3] for i in range(530, 650)])
        refs["diagnostic"]["references_v"][6] = math.nan
        with self.assertRaisesRegex(board.Unverified, "c11_switch_reference"):
            gpio.evaluate([], refs)
        with self.assertRaises(board.Unverified):
            gpio.sequence([[i, 3.3] for i in range(530, 622)])

    def test_training_cannot_replace_holdout(self):
        refs = gpio.sequence([[i, 3.3] for i in range(530, 650)])
        records = [dict(hz=h, phase=p, step=s, scale=g, held=[1.5]*5) for h, p, s, g in gpio.grid()]
        row = dict(temperature_c=27, ratio_ppm=0, dynamic=records)
        records[-1] = records[0]
        with self.assertRaisesRegex(board.Unverified, "c11_grid"):
            gpio.evaluate([row], refs)

    def test_native_board(self):
        from multisim_mcp.kicad_backend import resolve_kicad_cli
        with patch.object(sys, "path", [str(ROOT/"tools"), *sys.path]):
            import verify_c11_sar as fixture
        try:
            _, version = resolve_kicad_cli()
        except FileNotFoundError as exc:
            self.skipTest(str(exc))
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)/"c11"
            report = fixture.review(dest, [int(version.split(".")[0])])
            self.assertEqual((report["components"], report["pads"], report["nets"]), (55, 156, 43))
            self.assertFalse(report["purchase_approved"])
            with self.assertRaises(FileExistsError):
                fixture.review(dest, [9])
