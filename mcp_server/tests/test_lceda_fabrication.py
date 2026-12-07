"""Coverage boundaries for single-EDA manufacturing and native DRC review."""

import hashlib
from importlib.util import find_spec
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from multisim_mcp.lceda_fabrication import compare_drc, review_fabrication, validate_rails
from multisim_mcp.lceda_fabrication_project import EvidenceGap, MIL

RAILS = [{"net": "VCC", "source": ["J1", "1"]}]


class FabricationContractTest(unittest.TestCase):
    def test_scope_and_source_are_explicit(self):
        validate_rails(RAILS)
        for bad in ([], RAILS * 2, [{"net": "VCC", "source": "J1.1"}], [{"net": "", "source": ["J1", "1"]}]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_rails(bad)
        with patch.dict("os.environ", {"MULTISIM_MCP_PLATFORM": "ngspice"}), self.assertRaisesRegex(
            ValueError, "LCEDA"
        ):
            review_fabrication("unused.epro", "unused.zip", RAILS, "unused")

    def test_release_drc_binds_both_exports_and_board(self):
        digest = lambda b: hashlib.sha256(b).hexdigest()
        hashes = {"project": digest(b"project"), "artwork": digest(b"gerber")}
        model = {"pcb": "pcb-id", "name": "test"}
        source = {
            "project": "test",
            "pcbUuid": "pcb-id",
            "strictPass": True,
            "totalErrors": 0,
            "connectionDrcCount": 0,
            "nonConnectionDrcCount": 0,
            "exports": {
                "eproArchive": {"sha256": hashes["project"]},
                "gerberZip": {"sha256": hashes["artwork"]},
            },
        }
        self.assertTrue(compare_drc(source, None, model, hashes)["counts_only"])
        for changes in (
            {"pcbUuid": "wrong"},
            {"exports": {}},
            {"exports": {"gerberZip": None}},
            {"totalErrors": 1},
            {"strictPass": False},
            {"connectionDrcCount": False},
            {"nonConnectionDrcCount": -1},
        ):
            with self.subTest(changes=changes), self.assertRaises(EvidenceGap):
                compare_drc({**source, **changes}, None, model, hashes)


@unittest.skipUnless(find_spec("shapely") and find_spec("gerbonara"), "pcb-geometry frontend extra")
class ManufacturingRegistrationTest(unittest.TestCase):
    def test_missing_layers_and_duplicate_members_remain_unassessed(self):
        from multisim_mcp.lceda_cam import MEMBERS, read_members

        with TemporaryDirectory() as temp:
            root = Path(temp)
            art = root / "art.zip"
            with ZipFile(art, "w") as z:
                z.writestr(MEMBERS["F.Cu"], b"top")
            with self.assertRaises(EvidenceGap) as error:
                read_members(art, root)
            self.assertEqual(error.exception.issue["code"], "missing_manufacturing_files")
            self.assertTrue(any("B.Cu" in s for s in error.exception.issue["missing"]))
            with ZipFile(art, "a") as z:
                z.writestr("other/" + MEMBERS["F.Cu"], b"other top")
            with self.assertRaisesRegex(EvidenceGap, "Multiple"):
                read_members(art, root)

    def test_probe_registration_requires_label_column_and_noncollinear_points(self):
        from multisim_mcp.lceda_cam import probe_rows

        pads = {
            ("J", str(i)): [((x * MIL, y * MIL), 1)]
            for i, (x, y) in enumerate(((10, 20), (50, 20), (10, 60)), 1)
        }
        rows = [
            [f"J_{i}", x + 100, y - 10, "VCC", "SMD", "T", 0, 0]
            for i, (x, y) in enumerate(((10, 20), (50, 20), (10, 60)), 1)
        ]
        fields = ["PIN_NAME", "PIN_X", "PIN_Y", "NET_NAME", "PIN_TYPE", "LAYER", "HOLE_SIZE", "HOLE_LEN"]
        with TemporaryDirectory() as temp:
            file = Path(temp) / "probe.json"

            def read(names):
                file.write_text(
                    json.dumps({"lengthUnit": "mil", "pins": {"fields": names, "rows": rows}}),
                    encoding="utf8",
                )
                return probe_rows(file, {"pads": pads, "origin_mm": (0, 0)})

            _, offset, reg = read(fields)
            self.assertAlmostEqual(offset[0], 2.54)
            self.assertAlmostEqual(offset[1], -0.254)
            self.assertLess(reg["native_to_probe_max_mm"], 1e-10)
            with self.assertRaisesRegex(EvidenceGap, "fields"):
                read(fields[:3] + fields[4:])
            rows[2][1] += 10
            with self.assertRaisesRegex(EvidenceGap, "disagree"):
                read(fields)

    def test_unassigned_native_terminal_has_no_invented_rail(self):
        from shapely.geometry import Point
        from multisim_mcp.lceda_cam import register_pads

        key = ("U1", "4")
        model = {"pads": {key: [((1, 2), 1)]}, "pins": {key: None}, "free_nets": set()}
        flashes = {"F.Cu": {(1, 2): Point(1, 2).buffer(0.2)}, "B.Cu": {}}
        for name in ("", "NET_8"):
            rows = {key: {((1, 2), name, "T", "SMD", 0, 0)}}
            pads, issues, stats = register_pads(model, rows, (0, 0), flashes, [])
            self.assertFalse(issues)
            self.assertEqual(stats["unassigned_native_terminals"][0]["status"], "unassessed")
            self.assertEqual(stats["unassigned_native_terminals"][0]["probe_name"], name)
            self.assertTrue(next(iter(pads))[0].startswith("<NC "))

    def test_missing_and_ambiguous_net_names_are_reported_per_net(self):
        from shapely.geometry import Point
        from multisim_mcp.lceda_cam import register_pads

        locs = {("J", "1"): [((1, 1), 1)], ("J", "2"): [((2, 1), 1)], ("J", "3"): [((3, 1), 1)]}
        model = {
            "pads": locs,
            "pins": {("J", "1"): "VCC", ("J", "2"): "GND", ("J", "3"): "GND"},
            "free_nets": set(),
        }
        flashes = {"F.Cu": {p: Point(p).buffer(0.2) for (p, _), in locs.values()}, "B.Cu": {}}
        rows = {
            key: {(pos[0][0], name, "T", "SMD", 0, 0)}
            for (key, pos), name in zip(locs.items(), ("NET_1", "", "GND"))
        }
        _, issues, stats = register_pads(model, rows, (0, 0), flashes, [])
        self.assertIn("GND", issues)
        self.assertNotIn("VCC", issues)
        self.assertEqual(stats["net_aliases"]["NET_1"], "VCC")
        rows["J", "2"] = {((2, 1), "NET_1", "T", "SMD", 0, 0)}
        _, issues, _ = register_pads(model, rows, (0, 0), flashes, [])
        self.assertTrue(all(any("Ambiguous" in msg for msg in issues[net]) for net in ("VCC", "GND")))

    def test_plating_and_hole_diameter_are_independent_of_foil(self):
        from shapely.geometry import Point
        from multisim_mcp.lceda_cam import match_drills

        shape = Point(8, 3).buffer(0.25, quad_segs=64)
        self.assertEqual(match_drills([(6, 5, 0.5)], [shape], (2, -2), "PTH")["count"], 1)
        with self.assertRaisesRegex(EvidenceGap, "wrong-size"):
            match_drills([(6, 5, 0.4)], [shape], (2, -2), "PTH")
        with self.assertRaisesRegex(EvidenceGap, "count"):
            match_drills([], [shape], (2, -2), "NPTH")
