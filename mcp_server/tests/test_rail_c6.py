"""C6 failure retention, copper, driver and independent SAR validation."""
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from multisim_mcp import opamp_substitution, rail_c6 as c6, sar_edges as adc

ROOT = Path(__file__).resolve().parents[2]


class C6Tests(unittest.TestCase):
    def test_fixed_routes(self):
        for check in ("adc", "pdn", "supply", "stress", "loss"):
            project = json.loads((ROOT/f"examples/rail-sar-c6-{check}.json").read_bytes())
            self.assertEqual(project, dict(c6.FIXED, check=check))
            with patch.object(c6, "verify", return_value=check):
                self.assertEqual(opamp_substitution.verify(project, ""), check)
            with self.assertRaises(ValueError):
                c6.verify(dict(project, cshunt=1), "")

    def test_copper_contract(self):
        for pitch, mesh in c6.geometry().items():
            self.assertEqual(mesh["mesh"]["pitch_mm"], int(pitch))
            self.assertLess(mesh["bank"]["nh"], 1)
            self.assertEqual(mesh["bank"]["vias"], 0)
            self.assertGreater(mesh["buffer"]["nh"], 0)
            self.assertGreater(mesh["series"]["nh"], 0)
            self.assertEqual(mesh["pins"]["U6.3"]["net"], "0")
            self.assertEqual(mesh["pins"]["U6.5"]["net"], "v3v3")
        with patch.object(c6, "GEOMETRY", "bad"), self.assertRaises(c6.Unverified):
            c6.geometry()

    def test_passive_sheet(self):
        dc, r, l = c6.skin_branch(20)
        self.assertAlmostEqual(dc, .01724/35)
        w = 2*math.pi*900e6
        z = dc+1/(1/r+1/(1j*w*l))
        self.assertAlmostEqual(z.real, z.imag, places=7)
        self.assertGreater(z.real, 10*dc)
        self.assertGreater(c6.skin_branch(65)[1], r)
        with self.assertRaises(c6.Unverified):
            c6.copper("V1 x 0 3.3", 65)

    def test_netlist_isolation(self):
        for check in ("loss", "pdn", "stress", "supply"):
            for job in c6.jobs(check):
                net = c6.job_net(c6.geometry()[str(job[1])], (None, None, "bjt", "fet"), job)
                self.assertNotIn("cshunt", net.lower())
                if check == "supply":
                    self.assertIn("Iload ", net)
                    self.assertNotIn("Bup ", net)
                    continue
                for expected in ("Bup ", "Bdown ", "C16 ", "Lbuffer ", "R5 buf gtrace 82",
                                 "LL3 lc dline 330n", "Cwind ", "RL load before 32.4"):
                    self.assertIn(expected, net)
                self.assertEqual("Lskin0 " in net, check == "loss")
                self.assertEqual("Xld rail " in net, job[3] not in ("port", "nonoverlap"))
                self.assertEqual("LTC3601" in net, check != "loss")
                self.assertEqual("Rpar=1.5\n" in net, job[3] == "weak")

    def test_incomplete_stress(self):
        for key in ("loss", "stress", "pdn", "supply"):
            with self.assertRaises(c6.Unverified):
                c6.summarize(key, [])
        case = dict(extended_energy_nj=1.8, pulse_error_mv=10, failed=[])
        c6.screen(case, [[0, 0, 0, 12]])
        self.assertCountEqual(case["failed"], ["extended_energy_nj", "pulse_error_mv", "peak_vds_v"])
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, MULTISIM_MCP_ARTIFACT_EXPORT_DIR=root):
            dest = Path(root)/"run"
            with patch.object(c6.plane, "libraries", return_value=(None, None, "bjt", "fet")), patch.object(
                    c6.plane, "solve", side_effect=[[], c6.Unverified("timeout")]), patch.object(
                    c6, "measure", return_value=case):
                result = c6.verify(dict(c6.FIXED, check="stress"), str(dest))
            self.assertTrue(result["incomplete"])
            self.assertFalse(result["success"] or result["purchase_approved"])
            self.assertEqual(result["verdict"], "rejected")
            with self.assertRaises(FileExistsError):
                c6.verify(dict(c6.FIXED, check="stress"), str(dest))

    def test_calibration_uses_codes(self):
        calls = []

        def sample(levels):
            calls.append(levels)
            return [dict(input_v=v, raw=round(adc.base.cal.ideal(v))) for v in levels]
        anchors = adc.references(sample)
        self.assertEqual(len(calls), 15)
        for item in anchors:
            self.assertAlmostEqual(adc.base.cal.ideal(item["input_v"]), item["mean_code"], delta=.0001)
        with self.assertRaises(c6.Unverified):
            adc.references(lambda vs: [dict(input_v=v, raw=5) for v in vs])
        with self.assertRaises(c6.Unverified):
            adc.evaluate([])
        with self.assertRaises(ValueError):
            adc.curve({t: anchors for t in adc.prior.KNOTS}, 86)

    def test_exclude_holdouts(self):
        def sample(levels):
            return [dict(input_v=v, raw=round(adc.base.cal.ideal(v))) for v in levels]

        def sweep(exe, deadline, amp, temp, levels, *args, **kwargs):
            return sample(levels)

        with patch.object(adc.base, "sweep", sweep), patch.object(adc.base.cal, "raw_code",
                                                               side_effect=lambda x: x["raw"]):
            cases = [adc.run(None, None, None, *key) for key in adc.base.CONDITIONS]
            result = adc.evaluate(cases)
            self.assertEqual((result["calibration_codes"], result["validation_codes"]), (525, 1352))
            self.assertEqual(result["runtime_conversions"], 1)
            self.assertFalse(result["requires_external_dither"])
            table = json.loads(json.dumps(adc.table(cases, 0)))
            _, value = adc.convert(table, 65, 1200)
            self.assertAlmostEqual(value, 1200, delta=.001)
            with self.assertRaises(ValueError):
                adc.convert(table, 65, True)
            table[0][0]["mean_code"] = 4095
            with self.assertRaises(c6.Unverified):
                adc.convert(table, 65, 1200)
            cases[1]["anchors"] = cases[0]["anchors"]
            with self.assertRaises(c6.Unverified):
                adc.evaluate(cases)
            del cases[1]["anchors"]
            cases[1]["validation"][0]["raw"] += 1
            self.assertIn("raw_code_disagreement", adc.evaluate(cases)["failed"])
            cases[1]["validation"].pop()
            with self.assertRaises(c6.Unverified):
                adc.evaluate(cases)

    def test_native_c6(self):
        from multisim_mcp.kicad_backend import resolve_kicad_cli
        with patch.object(sys, "path", [str(ROOT/"tools"), *sys.path]):
            import verify_c6_sar as fixture
        try:
            _, version = resolve_kicad_cli()
        except FileNotFoundError as exc:
            self.skipTest(str(exc))
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)/"c6"
            major = int(version.split(".")[0])
            item = fixture.review(dest, [major])
            self.assertEqual((item["components"], item["pads"], item["nets"]), (40, 120, 30))
            self.assertEqual(item["verdict"], "layout_only")
            with self.assertRaises(FileExistsError):
                fixture.review(dest, [major])
