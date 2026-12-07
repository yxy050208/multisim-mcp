"""Regression cases for physical witnesses in four-layer manufacturing exports."""
from importlib.util import find_spec
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from multisim_mcp.lceda_fabrication_project import EvidenceGap, MIL, project_geometry


class PlaneProjectTest(unittest.TestCase):
    def test_native_text_exposes_board_summary_without_claiming_a_bound_clean_drc(self):
        from multisim_mcp.lceda_fabrication import read_drc_report

        report = "DRC Check Complete - No issues found\r\nCheck Item\r\n141item(s)\r\nDuration\r\n00:01\r\nTime\r\n2026-11-23 13:37:11"
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "DRC_unit.txt"
            path.write_bytes(report.encode("utf-8-sig"))
            with self.assertRaises(EvidenceGap) as found:
                read_drc_report(path)
            summary = found.exception.issue
            self.assertEqual((summary["code"], summary["checked_items"], summary["reported_findings"]),
                             ("drc_unbound_summary", 141, 0))
            self.assertNotIn("ratlines", summary)
            self.assertNotIn("connection", summary)
            for invalid in (report.replace("141item", "0item"), report.replace("00:01", "00:99"),
                            report + "\r\nAdditional findings"):
                path.write_text(invalid, encoding="utf8")
                with self.assertRaisesRegex(EvidenceGap, "incomplete"):
                    read_drc_report(path)

    def test_bottom_footprint_reflects_local_y_then_rotates_pads_and_slot(self):
        rows = []

        def add(kind, key, value):
            rows.append(json.dumps({"type": kind, "id": key, "ticket": 1}) + "||" + json.dumps(value) + "|")

        def document(kind, key):
            add("DOCHEAD", key, {"docType": kind, "uuid": key})

        document("FOOTPRINT", "pkg")
        add("META", "META", {"title": "fixture"})
        add("PAD", "smd", {"num": "1", "layerId": 1, "centerX": 2, "centerY": 3})
        add("PAD", "slot", {"num": "2", "layerId": 12, "centerX": 5, "centerY": -7,
                            "hole": {"holeType": "SLOT", "width": 8, "height": 4},
                            "plated": True, "padAngle": 20, "relativeAngle": 5})
        document("DEVICE", "dev")
        add("META", "META", {"title": "fixture", "attributes": {"Footprint": "pkg"}})
        document("PCB", "pcb")
        add("CANVAS", "CANVAS", {"originX": 0, "originY": 0})
        for index, (layer, kind) in enumerate(((1, "TOP"), (15, "PLANE"), (16, "PLANE"), (2, "BOTTOM"))):
            add("LAYER", json.dumps(["LAYER", layer]), {"layerType": kind, "use": True})
            add("LAYER_PHYS", json.dumps(["LAYER_PHYS", layer]), {"zIndex": index})
        add("LAYER", '["LAYER",71]', {"layerType": "CUSTOM", "use": False})
        add("COMPONENT", "c", {"attrs": {"Designator": "J1", "Device": "dev"}, "layerId": 2,
                               "x": 100, "y": 200, "angle": 90})
        for key, pin in (("smd", "1"), ("slot", "2")):
            add("PAD_NET", json.dumps(["PAD_NET", "c", pin, key]), {"padNet": "GND"})
        with TemporaryDirectory() as tmp:
            file = Path(tmp) / "unit.epro2"

            def read():
                with ZipFile(file, "w") as arc:
                    arc.writestr("project2.json", json.dumps({"editorVersion": "4.1.105"}))
                    arc.writestr("board.epru", "\n".join(rows))
                return project_geometry(file, "pcb")

            model = read()
            self.assertEqual(model["pads"]["J1", "1"], [((103 * MIL, 202 * MIL), 2)])
            self.assertEqual(model["holes"][True], [(93 * MIL, 205 * MIL, 8 * MIL, 4 * MIL, 65)])
            add("LAYER", '["LAYER",72]', {"layerId": 15, "layerType": "CUSTOM", "use": False})
            with self.assertRaisesRegex(EvidenceGap, "layer identity"):
                read()


@unittest.skipUnless(find_spec("gerbonara") and find_spec("shapely"), "pcb-geometry frontend extra")
class PlaneManufacturingTest(unittest.TestCase):
    def test_removing_one_plane_keeps_the_alternate_and_excludes_preexisting_opens(self):
        import shapely as sh
        from shapely.geometry import Point, box
        from multisim_mcp.copper_artwork import analyse_state

        centres = (2, 6, 10, 14)
        patches = [box(x - 0.7, 1.3, x + 0.7, 2.7) for x in centres]
        holes = [Point(x, 2).buffer(0.22) for x in centres]
        pads = {("5V", "J1", str(i), x, 2): {"F.Cu": patch}
                for i, (x, patch) in enumerate(zip(centres, patches), 1)}
        # The L3 route goes around pad 2 and independently supplies pad 3.
        alternate = sh.union_all([box(1.5, 1.5, 2.5, 4), box(9.5, 1.5, 10.5, 4), box(2, 3.5, 10, 4)])
        layers = {"F.Cu": sh.union_all(patches), "In1.Cu": box(1.5, 1.5, 10.5, 2.5), "In2.Cu": alternate}
        rows, _ = analyse_state(layers, pads, holes, sh.union_all(holes), box(0, 0, 16, 5),
                                [{"net": "5V", "source": ["J1", "1"]}], None,
                                witness_layers=("In1.Cu", "In2.Cu"))
        rail = rows[0]
        self.assertEqual([p["pin"] for p in rail["disconnected_pads"]], ["4"])
        removed = rail["inner_layer_removals"]
        self.assertEqual(removed["In1.Cu"], {"connected_pads": 2, "lost_pads": [{"ref": "J1", "pin": "2", "xy_mm": [6, 2]}]})
        self.assertEqual(removed["In2.Cu"], {"connected_pads": 3, "lost_pads": []})

    def test_empty_native_npth_can_omit_file_and_cannot_omit_copper(self):
        from multisim_mcp.lceda_cam import INNER_MEMBERS, MEMBERS, read_members

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            file = root / "cam.zip"
            with ZipFile(file, "w") as arc:
                for role, name in {**MEMBERS, **INNER_MEMBERS}.items():
                    if role not in ("npth", "In2.Cu"):
                        arc.writestr(name, "fixture")
            with self.assertRaises(EvidenceGap) as missing:
                read_members(file, root, INNER_MEMBERS, require_npth=False)
            self.assertEqual(missing.exception.issue["missing"], ["In2.Cu (Gerber_InnerLayer2.G2)"])
            with ZipFile(file, "a") as arc:
                arc.writestr(INNER_MEMBERS["In2.Cu"], "fixture")
            with self.assertRaises(EvidenceGap) as missing:
                read_members(file, root, INNER_MEMBERS, require_npth=True)
            self.assertEqual(missing.exception.issue["missing"], ["npth (Drill_NPTH_Through.DRL)"])
            files, _ = read_members(file, root, INNER_MEMBERS, require_npth=False)
            self.assertNotIn("npth", files)

    def test_nonclient_drill_header_still_checks_version_and_plating(self):
        from multisim_mcp.lceda_cam import drill_file

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.DRL"
            body = ";TYPE=PLATED\n;Layer: PTH_Through\n;EasyEDA Pro v4.1.105, date\nM48\nMETRIC,LZ,0000.00000\nT01C0.3\n%\nT01\nX1.0Y2.0\nM30\n"
            path.write_text(body, encoding="ascii")
            self.assertEqual(len(drill_file(path, True, "PTH_Through")[0]), 1)
            for wrong in (body.replace("4.1.105", "4.1.1050"), body.replace("=PLATED", "=NON_PLATED")):
                path.write_text(wrong, encoding="ascii")
                with self.assertRaises(EvidenceGap):
                    drill_file(path, True, "PTH_Through")

    def test_slash_alias_needs_independent_names_and_no_collision(self):
        from multisim_mcp.lceda_cam import probe_slash_aliases

        pins = {("J1", "1"): "CTP_/RST", ("U2", "2"): "CTP_/RST"}
        rows = {k: [((0, 0), "CTP_RST")] for k in pins}
        self.assertEqual(probe_slash_aliases(pins, rows), {"CTP_RST": "CTP_/RST"})
        self.assertFalse(probe_slash_aliases(pins, {("J1", "1"): rows["J1", "1"]}))
        for competing in ("CTP/RST", "CTP_RST"):
            self.assertFalse(probe_slash_aliases({**pins, ("J2", "3"): competing}, rows))

    def test_inner_transits_pair_distinct_barrels_in_path_order(self):
        from multisim_mcp.lceda_cam import inner_transits

        path = [
            {"island": "B.Cu/0", "through_hole_mm": [1, 2], "barrel": {"kind": "via", "id": "entry"}},
            {"island": "In1.Cu/7", "through_hole_mm": [8, 2], "barrel": {"kind": "via", "id": "middle"}},
            {"island": "In2.Cu/6", "through_hole_mm": [9, 4], "barrel": {"kind": "plated_through_hole"}},
            {"island": "F.Cu/9"},
        ]
        transits = inner_transits(path, {"In1.Cu", "In2.Cu"})
        self.assertEqual([v["island"] for v in transits], ["In1.Cu/7", "In2.Cu/6"])
        self.assertEqual(transits[0]["entry"]["id"], "entry")
        self.assertEqual(transits[0]["exit"]["xy_mm"], transits[1]["entry"]["xy_mm"])
        self.assertEqual(transits[1]["exit"]["kind"], "plated_through_hole")
        path[0]["through_hole_mm"] = path[1]["through_hole_mm"]
        self.assertEqual([v["island"] for v in inner_transits(path, {"In1.Cu", "In2.Cu"})], ["In2.Cu/6"])
