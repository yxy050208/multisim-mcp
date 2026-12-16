"""C5 board, direct buck, conditional results and temperature compensation."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from multisim_mcp import opamp_substitution, rail_c5 as c5, sar_compensation as adc

ROOT = Path(__file__).resolve().parents[2]


class C5Tests(unittest.TestCase):
    def test_fixed_scopes(self):
        for kind in ("adc", "supply", "pdn", "stress"):
            src = json.loads((ROOT/f"examples/rail-sar-c5-{kind}.json").read_bytes())
            self.assertEqual(src, dict(c5.FIXED, check=kind))
            with patch.object(c5, "verify", return_value=kind):
                self.assertEqual(opamp_substitution.verify(src, ""), kind)
        for extra in (dict(check="wrong"), dict(check="pdn", esl=0), dict(check="adc", net="...")):
            with self.assertRaises(ValueError):
                c5.verify(dict(c5.FIXED, **extra), "")

    def test_mesh_binding(self):
        for pitch, mesh in c5.geometry().items():
            self.assertEqual(mesh["mesh"]["pitch_mm"], int(pitch))
            self.assertLess(mesh["bank"]["nh"], 1)
            self.assertEqual(mesh["bank"]["vias"], 0)
            self.assertIn("C15.2", mesh["pins"])
            self.assertEqual(mesh["revision"], "C5")
        with patch.object(c5, "GEOMETRY", "bad"), self.assertRaises(c5.Unverified):
            c5.geometry()

    def test_switched_branch_and_sustained_fixture_are_distinct(self):
        mesh = c5.geometry()["8"]
        inputs = mesh, (None, None, "bjt", "fet"), c5.CORNERS[1]
        net = c5.controlled(c5.circuit(*inputs))
        for expected in ("LTC3601", "ADP121", "PWL(0 0 622000n", "630020n 3.3", "R5 cmd gtrace 68",
                         "Rpar=0.75", "C15 ", "C13 ", "CSD13380F3", "Rser=1.5"):
            self.assertIn(expected, net)
        for removed in ("cshunt", "lt3065", "qpre", "iload"):
            self.assertNotIn(removed, net.lower())
        self.assertNotIn("Rpar=", c5.controlled(c5.circuit(*inputs), damping=None))
        sustained = c5.circuit(*inputs, sustained=True)
        self.assertNotIn("Xq ", sustained)
        self.assertIn("Iload ", sustained)
        with self.assertRaises(ValueError):
            c5.circuit(c5.board.geometry()["8"], *inputs[1:])

    def test_edge_and_long_window_cannot_hide_violations(self):
        with patch.object(c5.plane, "measure", return_value=dict(extended_energy_nj=2.00001,
                                                              pulse_error_mv=10.00001, failed=[])):
            result = c5.assess([], c5.CORNERS[0])
        self.assertCountEqual(result["failed"], ["extended_energy_nj", "pulse_error_mv"])
        for check in ("pdn", "supply"):
            with self.assertRaises(c5.Unverified):
                c5.summarize(check, [])

    def test_no_success_for_missing_solver(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, MULTISIM_MCP_ARTIFACT_EXPORT_DIR=root):
            dest = Path(root)/"run"
            with patch.object(c5.plane, "libraries", side_effect=c5.Unverified("missing")):
                result = c5.verify(dict(c5.FIXED, check="pdn"), str(dest))
            self.assertFalse(result["success"] or result["purchase_approved"])
            self.assertEqual(result["verdict"], "unverified")
            with self.assertRaises(FileExistsError):
                c5.verify(dict(c5.FIXED, check="pdn"), str(dest))

    def test_temperature_interpolation_and_no_extrapolation(self):
        knots = {t: [dict(input_v=v, mean_code=adc.base.cal.ideal(v)+.01*t)
                     for v in adc.base.ANCHORS] for t in adc.KNOTS}
        for t in (-40, 0, 27, 65, 85):
            refs, coefficients = adc.curve(knots, t)
            self.assertEqual(4, len(coefficients))
            for ref in refs:
                self.assertAlmostEqual(ref["mean_code"], adc.base.cal.ideal(ref["input_v"])+.01*t)
        for t in (-41, 86, float("nan")):
            with self.assertRaises(ValueError):
                adc.curve(knots, t)
        with self.assertRaises(adc.Unverified):
            adc.evaluate([])
        del knots[27]
        with self.assertRaises(ValueError):
            adc.curve(knots, 27)

    def test_stress_cannot_pass_on_incomplete_or_failed_data(self):
        rows = [dict(pulse_error_mv=9.6, extended_energy_nj=1.99, failed=[], pitch_mm=pitch,
                     step_ns=step, local_esl_nh=esl, copper_rpar_ohm=loss)
                for pitch, step, esl, loss in c5.STRESS]
        row = rows[0]
        with self.assertRaises(c5.Unverified):
            c5.stress_summary([row, row])
        over = dict(rows[1], pulse_error_mv=11.3, failed=["pulse_error_mv"])
        self.assertEqual(c5.stress_summary([row, over, rows[2]])["failed"], ["pulse_error_mv"])
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, MULTISIM_MCP_ARTIFACT_EXPORT_DIR=tmp):
            with patch.object(c5.plane, "libraries", return_value=()), patch.object(
                    c5, "run_case", side_effect=[(over, []), c5.Unverified("timeout")]):
                result = c5.verify(dict(c5.FIXED, check="stress"), str(Path(tmp)/"out"))
            self.assertTrue(result["incomplete"])
            self.assertEqual(result["verdict"], "rejected")

    def test_native_c5(self):
        from multisim_mcp.kicad_backend import resolve_kicad_cli
        with patch.object(sys, "path", [str(ROOT/"tools"), *sys.path]):
            import verify_c5_sar as fixture
        try:
            _, version = resolve_kicad_cli()
        except FileNotFoundError as exc:
            self.skipTest(str(exc))
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)/"c5"
            major = int(version.split(".")[0])
            item = fixture.review(dest, [major])
            self.assertEqual((item["components"], item["pads"], item["nets"]), (37, 111, 27))
            self.assertEqual(item["verdict"], "layout_only")
            with self.assertRaises(FileExistsError):
                fixture.review(dest, [major])
