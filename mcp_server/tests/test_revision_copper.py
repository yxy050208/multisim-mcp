"""PCB geometry and physical connectivity regressions for revision review."""

from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import math
import unittest

from multisim_mcp.board_revisions import compare_boards, digest
from multisim_mcp.revision_cut import validate_cut_fixture
from multisim_mcp.revision_geometry import collect_geometry


class GeometryTest(unittest.TestCase):
    @staticmethod
    def board(index, start, end, width, label, hole):
        return f"""(kicad_pcb (net {index} "VDD")
          (segment (start {start}) (end {end}) (width {width}) (layer "F.Cu") (net {index}))
          (gr_circle (center 0 2) (end 1 2) (layer "Edge.Cuts"))
          (gr_text "{label}" (at 2 3) (layer "B.SilkS"))
          (footprint "Switch" (property "Reference" "SW1") (property "Value" "test")
            (layer "F.Cu") (at 10 20 90)
            (pad "1" thru_hole oval (at {hole} 2 90) (drill oval 0.4 0.8 (offset 0.1 0)) (net {index} "VDD"))))"""

    def test_geometry_only_change_keeps_legacy_bom_gate_and_links_actual_objects(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            a, b = root / "left.kicad_pcb", root / "right.kicad_pcb"
            a.write_text(self.board(3, "4 5", "6 7", 0.25, "SCL", 1), encoding="utf8")
            b.write_text(self.board(8, "6 7", "4 5", 0.25, "SCL", 1), encoding="utf8")
            self.assertEqual(collect_geometry(a), collect_geometry(b))
            b.write_text(self.board(8, "6 7", "4 5", 0.3, "SDA", 2), encoding="utf8")
            result = compare_boards(a, b, root / "report", review={"geometry": True})
            self.assertFalse(result["has_changes"])
            self.assertEqual(result["summary"]["outcome"], "changes_detected")
            self.assertIn("zone_fill_differences", result["summary"]["unassessed"])
            summary = result["review"]["layout_geometry"]
            file = root / "report" / summary["file"]
            self.assertEqual(digest(file), summary["sha256"])
            payload = json.loads(file.read_bytes())
            self.assertEqual(payload["board_sha256"], {"baseline": digest(a), "candidate": digest(b)})
            domains = payload["domains"]
            self.assertEqual(domains["routing"]["added"][0]["net"], "VDD")
            self.assertEqual(domains["holes"]["added"][0]["pad_xy_mm"], [12, 18])
            self.assertEqual(domains["holes"]["added"][0]["drill_mm"], [0.4, 0.8])
            self.assertEqual(domains["holes"]["added"][0]["offset_mm"], [0.1, 0])
            self.assertEqual(domains["silkscreen"]["removed"][0]["text"], "SCL")
            self.assertEqual(domains["outline"], {"added": [], "removed": []})

    def test_cut_contract_rejects_ambiguous_source_or_coordinates(self):
        rail = {"net": "GND", "source": ["J1", "2"]}
        spec = {"retain_x_mm": [1, 6], "slot_width_mm": 0.8, "rails": [rail]}
        validate_cut_fixture(spec)
        for patch in (
            {"retain_x_mm": [6, 1]},
            {"retain_x_mm": [False, 3]},
            {"slot_width_mm": math.nan},
            {"rails": [rail, rail]},
            {"rails": [{"net": "GND", "source": ["J1"]}]},
        ):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                validate_cut_fixture({**spec, **patch})


@unittest.skipUnless(find_spec("shapely") and find_spec("gerbonara"), "pcb-geometry frontend extra")
class ArtworkConnectivityTest(unittest.TestCase):
    def setUp(self):
        from shapely.geometry import Point, box

        self.board = box(-2, -2, 10, 10)
        self.rail = [{"net": "VDD", "source": ["J1", "1"]}]
        self.disk = lambda x, y: Point(x, y).buffer(0.18, quad_segs=64)

    def analyse(self, images, pads, holes=(), voids=(), cuts=None):
        import shapely
        from multisim_mcp.copper_artwork import analyse_state

        rows, features = analyse_state(
            images, pads, list(holes), shapely.union_all([*holes, *voids]), self.board, self.rail, cuts
        )
        return rows[0], features

    def test_cutting_external_detour_opens_named_net_without_refilling(self):
        from shapely import union_all
        from shapely.geometry import box

        copper = union_all([box(0.5, 0.8, 7, 1.2), box(0.5, 4.8, 7, 5.2), box(6.8, 1, 7, 5)])
        pads = {
            ("VDD", "J1", "1", 1, 1): {"F.Cu": self.disk(1, 1)},
            ("VDD", "J2", "1", 1, 5): {"F.Cu": self.disk(1, 5)},
        }
        self.assertEqual(self.analyse({"F.Cu": copper}, pads)[0]["status"], "connected")
        cut, islands = self.analyse({"F.Cu": copper}, pads, cuts=[0, 5])
        self.assertEqual(cut["status"], "open")
        self.assertEqual([p["ref"] for p in cut["disconnected_pads"]], ["J2"])
        self.assertEqual({c["source_reachable"] for c in cut["cut_contacts"]}, {False, True})
        self.assertEqual(len(islands), 2)
        with self.assertRaisesRegex(ValueError, "partial-pad"):
            self.analyse({"F.Cu": copper}, pads, cuts=[1, 5])

    def test_interlayer_connection_requires_plating_and_shorts_are_independent(self):
        from shapely.geometry import box

        layers = {"F.Cu": box(0, 0, 4, 1), "B.Cu": box(1, 0, 5, 1)}
        pads = {
            ("VDD", "J1", "1", 0.5, 0.5): {"F.Cu": self.disk(0.5, 0.5)},
            ("VDD", "J2", "1", 4.5, 0.5): {"B.Cu": self.disk(4.5, 0.5)},
            ("GND", "J3", "1", 4, 0.5): {"B.Cu": self.disk(4, 0.5)},
        }
        hole = self.disk(2, 0.5)
        plain, _ = self.analyse(layers, pads, voids=[hole])
        self.assertEqual((plain["status"], plain["other_nets"]), ("open", ["GND"]))
        bridge, _ = self.analyse(layers, pads, holes=[hole])
        self.assertEqual((bridge["status"], bridge["isolation"]), ("connected", "shorted"))
        self.assertEqual(bridge["connected_pads"][1]["path"][0]["through_hole_mm"], [2, 0.5])
        with self.assertRaisesRegex(ValueError, "plated barrel"):
            self.analyse(layers, pads, holes=[hole], cuts=[2, 6])

    def test_rotated_aperture_does_not_short_its_bounding_box(self):
        from gerbonara.graphic_primitives import Rectangle
        from multisim_mcp.copper_artwork import artwork_shape
        from shapely.geometry import Point

        rectangle = artwork_shape(Rectangle(0, 0, 2, 0.2, rotation=math.pi / 4))
        self.assertAlmostEqual(rectangle.area, 0.4)
        self.assertFalse(rectangle.covers(Point(0.65, -0.65)))
        self.assertTrue(rectangle.covers(Point(0.65, 0.65)))
