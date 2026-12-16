"""C10 board, full-edge and ADC acceptance contracts."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from multisim_mcp import opamp_substitution, rail_c10 as board, sar_dither as adc

ROOT = Path(__file__).resolve().parents[2]


class C10Tests(unittest.TestCase):
    def test_dispatch_and_closed_inputs(self):
        for check in board.WARNINGS:
            project = json.loads((ROOT/f"examples/rail-sar-c10-{check}.json").read_bytes())
            self.assertEqual(project, dict(board.FIXED, check=check))
            with patch.object(board, "verify", return_value=check):
                self.assertEqual(opamp_substitution.verify(project, ""), check)
            for extra in (dict(index=True), dict(index=99), dict(revision="C9"),
                          dict(ready_us=450), dict(check="impedance"), dict(damping=1)):
                with self.assertRaises(ValueError):
                    board.verify(dict(project, **extra), "")

    def test_copper_and_joint_bounds(self):
        for pitch, mesh in board.geometry().items():
            self.assertEqual(mesh["revision"], "C10")
            self.assertEqual(mesh["mesh"]["pitch_mm"], int(pitch))
        self.assertEqual({j[3] for j in board.STRESS if j[-1] == "chain"}, {"skin", "bounded"})
        self.assertEqual({j[0][1] for j in board.SUPPLY if j[3] == "joint"}, {0, 27, 65})
        factors = board.factors((5.25, 65, 1))
        self.assertAlmostEqual(factors["capacitance_scale"], .9*.95*.8)
        self.assertLess(factors["timing_scale"], .96)
        self.assertGreater(factors["divider_scale"], 1)
        with patch.object(board, "GEOMETRY", "bad"), self.assertRaises(board.Unverified):
            board.geometry()

    def test_strict_limits(self):
        for ready, pct, failed in [(429.99, 70.01, []), (430, 70, ["ready_us", "efficiency_pct"])]:
            case = dict(ready_us=ready, reference_ready_us=429, inrush_ma=275, efficiency_pct=pct, failed=[])
            with patch.object(board.prior, "assess", return_value=case):
                actual = board.assess(board.SUPPLY[0], [])
            self.assertEqual(actual["failed"], failed)
            self.assertEqual(actual["inrush_margin_ma"], 25)

    def test_turnoff_ringing_must_fail(self):
        rows = [[t+i/100, 0, 0, 0, 0, 0, 3.3] for t in (622., 630.02) for i in range(101)]
        rows[130][6] += .12
        with patch.object(board.prior, "assess", return_value=dict(failed=[])):
            case = board.assess(board.PDN[0], rows)
        self.assertEqual(case["failed"], ["u3_ringing"])
        self.assertAlmostEqual(case["edges"][1]["peak_mv"], 120)
        self.assertAlmostEqual(case["edges"][1]["recovery_ns"], 300)
        with self.assertRaises(board.Unverified):
            board.ringing(rows[:105], 630.02, 631.02)

    def test_joint_cannot_replace_base(self):
        case = dict(volts=4.75, temperature_c=65, skew=-1, step_ns=17.5, loss="joint", mode="supply")
        with self.assertRaises(board.Unverified):
            board.summarize(board.SUPPLY[:1], [case])
        with self.assertRaises(board.Unverified):
            board.summarize(board.SUPPLY, [])

    def test_dither_schedule(self):
        frames = adc.sequence([[i, 3.3] for i in range(531, 622)])
        adc.validate(frames)
        for a, b in zip(frames, frames[1:]):
            self.assertLess(a["end_us"], b["start_us"])
        for broken in (frames[:-1], frames[::-1], [frames[0]]*4):
            with self.assertRaises(board.Unverified):
                adc.validate(broken)
        for patch0 in (dict(span_v=.001), dict(references_v=[3.3]*11), dict(end_us=621.)):
            with self.assertRaises(board.Unverified):
                adc.validate([dict(frames[0], **patch0), *frames[1:]])

    def test_subtractive_dither(self):
        frames = adc.sequence([[i, 3.3] for i in range(531, 622)])
        cal = adc.adc
        anchors = [dict(input_v=v, mean_code=cal.base.cal.ideal(v)) for v in cal.base.ANCHORS]
        tables = [anchors]*3
        for shape, levels in adc.previous.model_edges().items():
            for target in (730.49, 1080.36, 2500.66, 3551.85):
                codes = [adc.sar.convert((target+v)*3.3/4096, [3.3]*12, shape) for v in adc.DITHER]
                self.assertLess(abs(adc.correct(codes, frames, levels, tables, 27)-target), .2)
            for bad in ([1234]*3, [1234, 1240, 1234, 1234], [4095]*4):
                with self.assertRaises(board.Unverified):
                    adc.correct(bad, frames, levels, tables, 27)

    def test_native_board(self):
        from multisim_mcp.kicad_backend import resolve_kicad_cli
        with patch.object(sys, "path", [str(ROOT/"tools"), *sys.path]):
            import verify_c10_sar as fixture
        try:
            _, version = resolve_kicad_cli()
        except FileNotFoundError as exc:
            self.skipTest(str(exc))
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)/"c10"
            report = fixture.review(dest, [int(version.split(".")[0])])
            self.assertEqual((report["components"], report["pads"], report["nets"]), (52, 150, 41))
            self.assertFalse(report["purchase_approved"])
            with self.assertRaises(FileExistsError):
                fixture.review(dest, [9])
