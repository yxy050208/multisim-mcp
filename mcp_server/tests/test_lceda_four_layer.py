"""Four-layer stack, plated-barrel and missing-evidence regressions."""
import json
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from multisim_mcp.lceda_fabrication_project import EvidenceGap, copper_stack


class CopperStackTest(unittest.TestCase):
    def test_release_index_keeps_other_drc_errors_distinct_and_rejects_wrong_revision(self):
        from multisim_mcp.lceda_fabrication import compare_drc
        source = {"nativeSaved": True, "pcbUuid": "pcb", "projectUuid": "project",
                  "result": {"state": "failed", "failedItems": 0, "totalCount": 1,
                             "violations": [{"errorType": "Netlist Error"}], "groups": [{"name": "Connection Error", "count": 0}]},
                  "ratlines": {"total": 0, "hasMore": False, "items": []}}
        release = {"current_deliverables": {"native_project": {"sha256": "a"}, "gerber": {"sha256": "b"}},
                   "native_origin": {"saved": True, "pcb_uuid": "pcb", "project_uuid": "project"},
                   "checks": {"pcb_complete_drc": {"reports": [{"sha256": "c"}], "raw_native_state": "failed", "raw_total_items": 1}}}
        hashes = {"project": "a", "artwork": "b", "drc": "c"}
        result = compare_drc(source, None, {"pcb": "pcb"}, hashes, release)
        self.assertEqual((result["total"], result["connection"], result["other"], result["ratlines"]), (1, 0, 1, 0))
        for key in hashes:
            with self.subTest(key=key), self.assertRaises(EvidenceGap):
                compare_drc(source, None, {"pcb": "pcb"}, {**hashes, key: "wrong"}, release)
        source["ratlines"]["hasMore"] = True
        with self.assertRaises(EvidenceGap):
            compare_drc(source, None, {"pcb": "pcb"}, hashes, release)

    def test_circular_cutout_is_a_nonplated_drill_only_within_export_limit(self):
        from multisim_mcp.lceda_fabrication_project import MIL, cutout_drill
        cut = {"layerId": 12, "fillStyle": "SOLID", "path": [["CIRCLE", 12, -3, 11.811]]}
        self.assertEqual(cutout_drill(cut), (12, -3, 23.622 * MIL))
        self.assertIsNone(cutout_drill({**cut, "layerId": 1}))
        with self.assertRaises(EvidenceGap):
            cutout_drill({**cut, "path": [["CIRCLE", 12, -3, 4/MIL]]})

    def test_match_declared_and_physical_stack_in_order(self):
        pcb = {}
        for level, (layer, kind) in enumerate(((1, "TOP"), (15, "SIGNAL"), (16, "PLANE"), (2, "BOTTOM"))):
            pcb["LAYER", str(layer)] = {"layerId": layer, "layerType": kind, "use": True}
            pcb["LAYER_PHYS", json.dumps(["LAYER_PHYS", layer])] = {"zIndex": level}
        self.assertEqual([s["layer"] for s in copper_stack(pcb)], ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"])
        key = ("LAYER_PHYS", json.dumps(["LAYER_PHYS", 15]))
        for wrong in ({"zIndex": 3}, {"zIndex": 2}):
            with self.subTest(wrong=wrong), self.assertRaises(EvidenceGap):
                copper_stack({**pcb, key: wrong})
        del pcb[key]
        with self.assertRaises(EvidenceGap):
            copper_stack(pcb)


@unittest.skipUnless(find_spec("shapely") and find_spec("gerbonara"), "64-bit geometry extra")
class FourLayerCamTest(unittest.TestCase):
    def test_power_ground_antipad_npth_and_inner_short(self):
        from shapely import union_all
        from shapely.geometry import Point, box
        from multisim_mcp.copper_artwork import analyse_state

        holes, pads = [], {}
        for net, y in (("P", 3), ("G", 7)):
            for ref, x in (("J1", 2), ("J2", 8)):
                key = (net, ref, "1" if net == "P" else "2", x, y)
                pads[key] = {"F.Cu": Point(x, y).buffer(.6)}
                holes.append(Point(x, y).buffer(.15))
        surface = union_all([patch["F.Cu"] for patch in pads.values()])
        rails = [{"net": "P", "source": ["J1", "1"]}, {"net": "G", "source": ["J1", "2"]}]
        inner_power, inner_ground = box(1, 2, 9, 4), box(1, 6, 9, 8)
        for mode in ("clean", "antipad", "npth", "inner-short"):
            with self.subTest(mode=mode):
                power = inner_power
                plated = holes.copy()
                if mode == "antipad":
                    power = power.difference(Point(8, 3).buffer(.7))
                elif mode == "npth":
                    plated.pop(1)
                elif mode == "inner-short":
                    power = power.union(box(1.5, 3, 2.5, 7.5))
                images = {"F.Cu": surface, "In1.Cu": power, "In2.Cu": inner_ground, "B.Cu": surface}
                out, _ = analyse_state(images, pads, plated, union_all(holes), box(0, 0, 10, 10),
                                       rails, None, witness_layers=("In1.Cu", "In2.Cu"))
                p, g = out
                self.assertEqual(g["status"], "connected")
                self.assertEqual(p["status"], "open" if mode in ("antipad", "npth") else "connected")
                self.assertEqual(p["other_nets"], ["G"] if mode == "inner-short" else [])
                if mode == "clean":
                    inner = p["source_reachable_inner_islands"]
                    self.assertTrue(inner[0]["island"].startswith("In1.Cu/"))
                    self.assertEqual(len(inner[0]["barrels"]), 2)
                    path = p["connected_pads"][1]["path"]
                    self.assertEqual([step["through_hole_mm"] for step in path[:-1]], [[2, 3], [8, 3]])

    def test_missing_second_inner_or_undeclared_third_film(self):
        from multisim_mcp.lceda_cam import INNER_MEMBERS, MEMBERS, read_members
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root/"cam.zip"
            with ZipFile(path, "w") as z:
                for n in (*MEMBERS.values(), INNER_MEMBERS["In1.Cu"]):
                    z.writestr(n, "fixture")
            with self.assertRaises(EvidenceGap) as gap:
                read_members(path, root, INNER_MEMBERS)
            self.assertEqual(gap.exception.issue["missing"], ["In2.Cu (Gerber_InnerLayer2.G2)"])
            with ZipFile(path, "a") as z:
                z.writestr("Gerber_InnerLayer3.G3", "fixture")
            with self.assertRaisesRegex(EvidenceGap, "differ"):
                read_members(path, root, INNER_MEMBERS)

    def test_slot_orientation_and_rounded_outline_coordinates(self):
        from shapely.geometry import LineString
        from multisim_mcp.lceda_cam import match_drills, outline_polygon
        from multisim_mcp.lceda_fabrication_project import MIL
        slot = LineString([(2, 3), (4, 3)]).buffer(.3, quad_segs=64)
        self.assertEqual(match_drills([(3, 3, 2.6, .6, 0)], [slot], (0, 0), "PTH")["straight_slots"], 1)
        with self.assertRaises(EvidenceGap):
            match_drills([(3, 3, 2.6, .6, 90)], [slot], (0, 0), "PTH")
        contour = outline_polygon(["R", 0, 400, 600, 400, 0, 30], (1, 2))
        self.assertEqual(contour.bounds, (1, 2, 1+600*MIL, 2+400*MIL))
