"""Routed C4 geometry identity, native board checks and separated studies."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from multisim_mcp import opamp_substitution, rail_board as board, sar_temperature as adc

ROOT = Path(__file__).resolve().parents[2]


class RoutedBoardTests(unittest.TestCase):
    def setUp(self):
        self.p = board.plane.source_project()
        self.b = board.geometry()["8"]
        self.libs = (None, None, "bjt", "fet")

    def test_only_known_studies(self):
        for kind in ("adc", "supply", "pdn"):
            src = json.loads((ROOT/f"examples/rail-sar-board-{kind}.json").read_bytes())
            self.assertEqual(src, dict(board.FIXED, check=kind))
            with patch.object(board, "verify", return_value=kind):
                self.assertEqual(opamp_substitution.verify(src, ""), kind)
        for wrong in (dict(board.FIXED, check="command"), dict(board.FIXED, gate=100),
                      dict(board.FIXED, geometry="../alt")):
            with self.assertRaises(ValueError):
                opamp_substitution.verify(wrong, "")

    def test_no_false_pass_or_overwrite(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, MULTISIM_MCP_ARTIFACT_EXPORT_DIR=root):
            dest = Path(root)/"run"
            with patch.object(board.plane, "libraries", side_effect=board.Unverified("power_models_missing")):
                result = board.verify(board.FIXED, str(dest))
            self.assertEqual(result["verdict"], "unverified")
            self.assertFalse(result["purchase_approved"])
            with self.assertRaises(FileExistsError):
                board.verify(board.FIXED, str(dest))

    def test_geometry_locked(self):
        with patch.object(board, "GEOMETRY", "wrong"), self.assertRaisesRegex(board.Unverified, "geometry_changed"):
            board.geometry()
        with self.assertRaises(ValueError):
            board.routed(self.p, board.plane.geometry()["8"], self.libs, (4.75, 65, 1))

    def test_real_taps_and_series_path(self):
        for geom in board.geometry().values():
            self.assertGreater(geom["bank"]["nh"], 7)
            self.assertGreater(geom["damping"]["nh"], 7)
            net = board.routed(self.p, geom, self.libs, (5.25, 65, 1))
            pins = geom["pins"]
            self.assertIn(f"C13 {pins['C13.1']['pad']} {pins['C13.2']['pad']}", net)
            self.assertIn(f"R21 {pins['R21.1']['pad']} da 2", net)
            self.assertIn(f"C14 db {pins['C14.2']['pad']}", net)
            self.assertIn(f"Ldamp da db {geom['damper_link']['nh']}n", net)
            self.assertIn(f"Lgtrace gtrace gate {geom['gate']['nh']}n", net)
            self.assertNotIn("Cbank", net)
            self.assertNotIn("cshunt", net)
            port = board.port_net(net)
            self.assertNotIn("ADP121", port)
            self.assertIn("CSD13380F3", port)
            self.assertIn("Vrail rail 0 3.3", port)

    def test_port_rejects_bad_time_or_missing_load(self):
        with self.assertRaisesRegex(board.Unverified, "trace"):
            board.port_metrics([[0]*12, [14]*12])
        rows = [[i/100]+[0]*11 for i in range(1401)]
        for x in rows:
            x[6] = 3.3
        with self.assertRaisesRegex(board.Unverified, "load"):
            board.port_metrics(rows)

    def test_direct_buck_uses_actual_entry(self):
        net = board.direct_buck(self.p, self.b, self.libs, 5., 27)
        for part in ("LT3065", "Qpre", "Qcut", "Xfront", "Rimax", "bus bus bus"):
            self.assertNotIn(part, net)
        for part in ("entry entry entry 0 LTC3601", "Lf mid entry 10u Rser=1.5", "ADP121",
                     "Cin entry 0 2.2u", "Ru vbuck fb 59500", "Ridle rail 0 300"):
            self.assertIn(part, net)
        with self.assertRaises(ValueError):
            board.direct_buck(self.p, self.b, self.libs, 5., 27, cin=float("nan"))

    def test_segmentation_and_no_extrapolation(self):
        refs = []
        for v in adc.ANCHORS:
            code = round(adc.cal.ideal(v))
            refs.append(dict(input_v=v, mean_code=code, samples=[dict(raw=code)]*adc.STEPS))
        fit = adc.fit(refs)
        self.assertEqual(len(fit), 4)
        self.assertEqual([adc.corrected(round(adc.cal.ideal(v)), refs, fit)[0] for v in adc.BLIND], [0, 1, 2, 3])
        self.assertTrue(set(adc.BLIND).isdisjoint(adc.HOLDOUT + adc.ANCHORS))
        for x in (0, 4095):
            with self.assertRaisesRegex(board.Unverified, "extrapolation"):
                adc.corrected(x, refs, fit)
        refs[0]["samples"].pop()
        with self.assertRaisesRegex(board.Unverified, "sequence"):
            adc.fit(refs)

    def test_thermal_limits_and_missing_temperatures(self):
        with self.assertRaisesRegex(board.Unverified, "temperature_matrix"):
            adc.summary([])
        self.assertEqual(adc.TEMPS, (-40, 0, 27, 65, 85))
        for temp, ratio in ((-41, 0), (86, 0), (27, 1)):
            with self.assertRaises(ValueError):
                adc.sweep(None, 0, "", temp, [.25], ratio_ppm=ratio)
        with self.assertRaises(ValueError):
            adc.solver._transient(None, 0, "", [], .01, 10, temperature=28)

    def test_native_c4_copy_and_malformed_mesh(self):
        from multisim_mcp.kicad_backend import resolve_kicad_cli
        with patch.object(sys, "path", [str(ROOT/"tools"), *sys.path]):
            import verify_board_sar as fixture
        try:
            _, version = resolve_kicad_cli()
        except FileNotFoundError as exc:
            self.skipTest(str(exc))
        major = int(version.split(".")[0])
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)/"fork"
            report = fixture.review(dest, [major])
            self.assertEqual((report["components"], report["pads"], report["nets"]), (37, 107, 25))
            self.assertEqual(report["verdict"], "layout_only")
            with self.assertRaises(FileExistsError):
                fixture.review(dest, [major])
            tree = ET.parse(dest/f"C4/kicad{major}/fabrication.xml")
            pin = tree.find(".//{*}PinRef[@componentRef='C13']")
            pin.set("componentRef", "orphan")
            tree.write(dest/"bad.xml")
            with self.assertRaises(ValueError):
                fixture.read(dest/"bad.xml", "C4")
