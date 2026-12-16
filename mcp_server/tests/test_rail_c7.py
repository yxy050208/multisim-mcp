"""C7 fixed input, native board, local model and SAR replay regressions."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from multisim_mcp import opamp_substitution, rail_c7 as z, sar_reference_replay as sr

ROOT = Path(__file__).resolve().parents[2]


class C7Tests(unittest.TestCase):
    def test_fixed_inputs(self):
        for check in z.WARNINGS:
            project = json.loads((ROOT/f"examples/rail-sar-c7-{check}.json").read_bytes())
            self.assertEqual(project, dict(z.FIXED, check=check))
            with patch.object(z, "verify", return_value=check):
                self.assertEqual(opamp_substitution.verify(project, ""), check)
            for extra in (dict(index=-1), dict(index=True), dict(cshunt=1), dict(index=8)):
                with self.assertRaises(ValueError):
                    z.verify(dict(project, **extra), "")

    def test_binding(self):
        for key, mesh in z.geometry().items():
            self.assertEqual(mesh["revision"], "C7")
            self.assertEqual(mesh["mesh"]["pitch_mm"], int(key))
            self.assertTrue(mesh["gseries"]["nh"] > 0)
            for ref in ("C17", "C18"):
                self.assertEqual(mesh["pins"][ref+".1"]["net"], "v3v3")
                self.assertEqual(mesh["pins"][ref+".2"]["net"], "0")
                self.assertEqual(mesh["ldo_loops"][ref]["vias"], 0)
        with patch.object(z, "GEOMETRY", "bad"), self.assertRaises(z.Unverified):
            z.geometry()

    def test_missing_and_untrusted_driver(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
                os.environ, MULTISIM_MCP_U6_IBIS="", MULTISIM_MCP_ARTIFACT_EXPORT_DIR=tmp):
            project = dict(z.FIXED, check="pdn", index=2)
            target = str(Path(tmp)/"evidence")
            result = z.verify(project, target)
            self.assertEqual(result["verdict"], "unverified")
            self.assertFalse(result["purchase_approved"] or result["success"])
            self.assertEqual(result["reason"], "missing_scem299c")
            with self.assertRaises(FileExistsError):
                z.verify(project, target)
            os.environ["MULTISIM_MCP_U6_IBIS"] = str(Path(target)/"evidence.json")
            with self.assertRaisesRegex(z.Unverified, "archive_changed"):
                z.u.load()

    def test_fixture_equations(self):
        a, b = z.u.gains(((1, -1, .3), (1, -2, .2)))
        self.assertAlmostEqual(a, .4)
        self.assertAlmostEqual(b, .1)
        self.assertEqual(z.u.gains(((1, 0, 2), (0, -1, .3))), (1., 0.))
        self.assertAlmostEqual(z.u.interp([(0, 0), (1, 4)], .3), 1.2)
        self.assertEqual(z.u.interp([(0, 0), (1, 4)], 2), 4)

    def test_fixture_distinction(self):
        with patch.object(z.u, "stimulus", return_value="* stimulus"), patch.object(
                z.u, "stage", return_value="* driver"):
            for job in z.PDN + z.STRESS:
                net = z.job_net(z.geometry(), (None, None, "bjt", "fet"), None, job)
                for part in ("LL4 buf gx 680n", "LL3 lc dline 390n", "R5 gy gtrace 97.6", "Cw4", "C17", "C18", "Lseriesgate", "* driver"):
                    self.assertIn(part, net)
                self.assertNotIn("Bup ", net)
                self.assertNotIn("cshunt", net.lower())
                self.assertEqual("Xld rail" in net, job[-1] != "port")
                self.assertEqual("Lskin0 " in net, job[-2] == "skin")
                self.assertEqual("LTC3601" in net, job[-1] == "chain")
        with self.assertRaises(z.Unverified):
            z.summarize(z.STRESS, [])

    def test_complete_pdn_aggregation(self):
        cases = []
        for (v, t, skew), pitch, step, loss, mode in z.PDN:
            cases.append(dict(volts=v, temperature_c=t, skew=skew, pitch_mm=pitch, step_ns=step,
                              loss=loss, mode=mode, pulse_error_mv=11, flat_error_mv=3, edge_energy_nj=1,
                              extended_energy_nj=1.7, rail_pp_mv=.02, ready_us=490, inrush_ma=290,
                              failed=["pulse_error_mv"]))
        metrics = z.summarize(z.PDN, cases)
        self.assertEqual(metrics["failed"], ["pulse_error_mv"])
        self.assertEqual(metrics["max_ready_us"], 490)
        with self.assertRaises(z.Unverified):
            z.summarize(z.PDN, list(reversed(cases)))

    def test_rejection_survives_timeout(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, MULTISIM_MCP_ARTIFACT_EXPORT_DIR=tmp):
            with patch.object(z.u, "load"), patch.object(z.c.plane, "libraries"), patch.object(
                    z, "job_net"), patch.object(z.c.plane, "solve", side_effect=[[], z.Unverified("timeout")]), patch.object(
                    z, "assess", return_value=dict(failed=["pulse_error_mv"])):
                result = z.verify(dict(z.FIXED, check="stress"), str(Path(tmp)/"new"))
            self.assertEqual(result["verdict"], "rejected")
            self.assertTrue(result["incomplete"])
            self.assertEqual(result["completed"], 1)

    def test_sar_static_identity_and_non_linearity(self):
        for code in range(1, 4095):
            v = code*3.3/4096
            self.assertEqual(sr.convert(v, [3.3]*12, 0), code)
            self.assertAlmostEqual(sr.center(code, [3.3]*12), code)
        with self.assertRaises(z.Unverified):
            sr.center(2048, [5.5]+[2.7]*11)
        self.assertLess(sr.convert(.825, [3.3]*12, 1), 1024)
        self.assertGreater(sr.convert(.825, [3.3]*12, -1), 1024)
        self.assertNotEqual(sr.convert(1.651, [3.32]+[3.3]*11, 0), sr.convert(1.651, [3.3]*12, 0))
        for rail in ([3.3]*11, [2.6]*12, [float("nan")]*12):
            with self.assertRaises(z.Unverified):
                sr.convert(.825, rail, 0)

    def test_reference_axis(self):
        with self.assertRaises(z.Unverified):
            sr.sequence([[600, 3.3], [645, 3.4]])
        refs = sr.sequence([[600, 3.3], [650, 3.4]])
        self.assertAlmostEqual(refs[0][0], 3.3+.1*5.625/50)
        self.assertEqual(len(refs[-1]), 12)

    def test_native_c7(self):
        from multisim_mcp.kicad_backend import resolve_kicad_cli
        with patch.object(sys, "path", [str(ROOT/"tools"), *sys.path]):
            import verify_c7_sar as fixture
        try:
            _, version = resolve_kicad_cli()
        except FileNotFoundError as exc:
            self.skipTest(str(exc))
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)/"c7"
            report = fixture.review(dest, [int(version.split(".")[0])])
            self.assertEqual((report["components"], report["pads"], report["nets"]), (43, 126, 31))
            self.assertFalse(report["purchase_approved"])
            with self.assertRaises(FileExistsError):
                fixture.review(dest, [9])
