"""C3 native geometry, bounded input and independent electrical gates."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from multisim_mcp import rail_plane as plane
from multisim_mcp import opamp_substitution as dispatch

ROOT = Path(__file__).resolve().parents[2]


class PlaneTests(unittest.TestCase):
    def test_only_fixed_profile(self):
        p = json.loads((ROOT/"examples/rail-sar-plane.json").read_bytes())
        self.assertEqual(p, plane.FIXED)
        for key in ("revision", "gate_ohm", "max_flat_mv", "path"):
            with self.assertRaises(ValueError):
                dispatch.verify(dict(p, **{key: "unsafe"}), "")
        with patch.object(plane, "verify", return_value="plane"):
            self.assertEqual(dispatch.verify(p, ""), "plane")

    def test_unmodified_hot_library_and_load(self):
        for pitch, count in (("8", 235), ("6", 459)):
            board = plane.geometry()[pitch]
            net = plane.circuit(plane.source_project(), board, "bjt", "fet", "", (5.25, 65, 1))
            self.assertEqual(net.count("Lgrid"), count)
            for marker in (".lib ADP121.sub", ".temp 65", "CSD13380F3", "Rg cmd gate 1500",
                           "Rpd cmd 0 100k", "Rtop bus adj 56.2k", "C12 ", "Xld rail nca 0 vin ncb vin ADP121 K=1/4125"):
                self.assertIn(marker, net)
            for marker in ("temp=27", ".lib LTC3601", "TLV73333", "Iload "):
                self.assertNotIn(marker, net)
            self.assertNotIn("C12 ", plane.network(board, 65, 1., "fet", False))

    def test_geometry_digest(self):
        with patch.object(plane, "GEOMETRY", "0"*64), self.assertRaisesRegex(
                plane.m.ti.Unverified, "c3_geometry_changed"):
            plane.geometry()

    def test_malformed_trace_and_false_load(self):
        with self.assertRaisesRegex(plane.m.ti.Unverified, "plane_time_axis"):
            plane.measure([[0]*12, [650]*12], plane.CHECKS[0], 35)
        rows = [[n]+[0]*11 for n in range(651)]
        for row in rows:
            row[8] = 4.75*min(1, max(0, (row[0]-1)/100))
        with self.assertRaisesRegex(plane.m.ti.Unverified, "missing_load"):
            plane.measure(rows, plane.CHECKS[0], 1000)
        rows[10][8] = 3.3
        with self.assertRaisesRegex(plane.m.ti.Unverified, "plane_wrong_host"):
            plane.measure(rows, plane.CHECKS[0], 1000)

    def test_incomplete_matrix(self):
        with self.assertRaisesRegex(plane.m.ti.Unverified, "incomplete_cases"):
            plane.summarize(dict(cases=[]), {})
        with self.assertRaisesRegex(plane.m.ti.Unverified, "incomplete_refinement"):
            plane.summarize(dict(cases=[dict(volts=v, temperature_c=t, skew=s, revision="C3",
                                               local_cap=True, pitch_mm=8, step_ns=35)
                                        for v, t, s in plane.m.CORNERS], controls=[]), {})

    def test_peak_and_energy_are_independent(self):
        def point(corner, pitch=8, near=True):
            v, t, s = corner
            return dict(volts=v, temperature_c=t, skew=s, revision="C3", local_cap=near,
                        pitch_mm=pitch, step_ns=35 if pitch == 8 else 17.5, failed=["edge_energy_nj"],
                        flat_error_mv=3., pulse_error_mv=9.9, ready_us=350., inrush_ma=290.,
                        flat_min_ma=99., edge_energy_nj=4., extended_energy_nj=8., rail_pp_mv=.005)

        cases = list(map(point, plane.m.CORNERS))
        controls = [point(corner, 6) for corner in plane.CHECKS]
        report = dict(cases=cases, controls=controls, thermal=plane.thermal())
        with self.assertRaisesRegex(plane.m.ti.Unverified, "missing_control"):
            plane.summarize(report, {})
        controls.append(dict(point(plane.CHECKS[-1], near=False), pulse_error_mv=12))
        with self.assertRaisesRegex(plane.m.ti.Unverified, "missing_adc"):
            plane.summarize(report, {})
        for c in cases:
            if c["temperature_c"] == 27:
                c["sampling"] = [dict(runs=dict(low=dict(residual_lsb=.25),
                                                high=dict(residual_lsb=.5))) for _ in range(10)]
        result = {}
        plane.summarize(report, result)
        self.assertEqual(result["verdict"], "rejected")
        self.assertTrue(result["load_screen_passed"])
        controls[0]["pulse_error_mv"] = 10.01
        plane.summarize(report, result)
        self.assertIn("pulse_error_mv", result["failed"])
        self.assertFalse(result["load_screen_passed"])
        controls[0]["pulse_error_mv"] = 8.
        plane.summarize(report, result)
        self.assertIn("mesh_disagreement", result["failed"])

    def test_native_projection_and_missing_ground(self):
        from multisim_mcp.kicad_backend import resolve_kicad_cli
        with patch.object(sys, "path", [str(ROOT/"tools"), *sys.path]):
            import verify_plane_sar as board
        try:
            _, version = resolve_kicad_cli()
        except FileNotFoundError as exc:
            self.skipTest(str(exc))
        major = int(version.split(".")[0])
        with tempfile.TemporaryDirectory() as work:
            dest = Path(work)/"review"
            report = board.review(dest, [major])
            self.assertEqual(report["C3"]["components"], 34)
            self.assertLess(report["C3"]["pulse"]["nh"], 13)
            self.assertFalse(report["purchase_approved"])
            with self.assertRaises(FileExistsError):
                board.review(dest, [major])
            tree = ET.parse(dest/f"C3/kicad{major}/fabrication.xml")
            tree.find(".//{*}LayerFeature[@layerRef='In1.Cu']").set("layerRef", "missing")
            tree.write(dest/"bad.xml")
            with self.assertRaises(ValueError):
                board.read(dest/"bad.xml", "C3")
