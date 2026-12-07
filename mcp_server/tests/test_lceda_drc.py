"""Keep native positions, physical units, scoped reports and differential-pair polarity."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from multisim_mcp.board_revisions import compare_boards, digest, save_json
from multisim_mcp.lceda_board import VERSION
from multisim_mcp.lceda_drc import DETAILED, SCHEMA, VERBOSE, import_drc
from multisim_mcp.lceda_erc import import_report
from multisim_mcp.lceda_rules import drc_findings


class NativePcbReportTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.project = self.root/"project.json"
        save_json(self.project, {"projectName": "demo", "projectUuid": "rev", "pcbUuid": "pcb"})
        self.spacing = {"errorType": "Safe Spacing", "name": "CLK", "obj1": "pad", "obj2": "line",
                        "globalIndex": "err1", "layerIds": [1], "position": {"x": 100, "y": -2}}
        self.pair = {"errorType": "Differential Pair Error", "name": "differentialPair",
                     "net_P": "DP", "net_N": "DM", "position": {"x": 100, "y": -2}}
        self.report = {"project": "demo", "nonConnDrcCount": 2,
                       "nonConnDrcErrors": [{"explanation": {"errData": row}, "pos_mm": {"x": 25.4, "y": -0.51}}
                                            for row in (self.spacing, self.pair)]}

    def manifest(self, raw, name="source", interface=VERBOSE, **overrides):
        report = self.root/(name + "-original.json")
        save_json(report, raw)
        path = self.root/(name + ".json")
        save_json(path, {"schema": SCHEMA, "interface": interface, "version": VERSION,
                         "version_source": "fixture export record", "board_sha256": digest(self.project),
                         "pcb_document": "pcb", "report": report.name, "report_sha256": digest(report), **overrides})
        return path

    def test_units_by_interface_and_original_pointers(self):
        result = import_report(self.project, self.manifest(self.report), self.root/"export", importer=import_drc)
        self.assertEqual(result["scope"], "non-connection PCB DRC")
        spaced, pair = [h["location"] for h in result["drc"]]
        self.assertEqual(spaced["position_unit"], "10mil")
        self.assertAlmostEqual(spaced["position_mm"]["x"], 25.4)
        self.assertAlmostEqual(spaced["max_axis_residual_mm"], 0.002)
        self.assertEqual(spaced["pointer"], "/nonConnDrcErrors/0/explanation/errData")
        self.assertEqual(pair["granularity"], "differential_net_pair")
        self.assertEqual(pair["net_pair"], {"positive": "DP", "negative": "DM"})
        self.assertEqual(pair["object_ids"], [])
        original = self.root/"export"/pair["file"]
        self.assertEqual(original.read_bytes(), (self.root/"source-original.json").read_bytes())
        native = {"state": "failed", "failedItems": 0, "totalCount": 1, "violations": [self.spacing]}
        detailed = import_report(self.project, self.manifest(native, "full", DETAILED), self.root/"full", importer=import_drc)
        loc = detailed["drc"][0]["location"]
        self.assertEqual((loc["position_unit"], loc["position_mm"]["x"], loc["pointer"]), ("mil", 2.54, "/violations/0"))
        self.assertEqual(detailed["scope"], "full PCB DRC")

    def test_scoped_compare_and_incomplete_native_result(self):
        left = self.manifest(self.report)
        right = deepcopy(self.report)
        hit = right["nonConnDrcErrors"][1]
        hit["explanation"]["errData"].update(net_P="DM", net_N="DP")
        del hit["explanation"]["errData"]["position"], hit["pos_mm"]
        manifests = {"baseline": str(left), "candidate": str(self.manifest(right, "swapped"))}
        result = compare_boards(self.project, self.project, self.root/"comp", review={"scope":"drc","rules":manifests})
        diff = result["review"]["drc"]
        self.assertEqual((diff["retained"], len(diff["added"]), len(diff["resolved"])), (1, 1, 1))
        only_nets = diff["added"][0]["locations"][0]
        self.assertNotIn("position_mm", only_nets)
        self.assertEqual(only_nets["net_pair"]["positive"], "DM")
        incomplete = self.manifest({"state": "incomplete", "failedItems": 1}, "incomplete", DETAILED)
        result = compare_boards(self.project, self.project, self.root/"partial",
                                review={"scope": "drc", "rules": dict.fromkeys(manifests, str(incomplete))})
        self.assertFalse(result["review"]["complete"])
        self.assertIsNone(result["has_changes"])
        self.assertEqual(result["review"]["drc"]["status"], "not_run")

    def test_reject_inconsistent_units_scope_board_or_pair(self):
        for field, raw in (("units", deepcopy(self.report)), ("count", deepcopy(self.report)),
                           ("pair", deepcopy(self.report)), ("finite", deepcopy(self.report)),
                           ("project", deepcopy(self.report)), ("schema", deepcopy(self.report))):
            with self.subTest(field=field):
                if field == "units":
                    raw["nonConnDrcErrors"][0]["pos_mm"]["x"] /= 10
                elif field == "count":
                    raw["nonConnDrcCount"] = 0
                elif field == "pair":
                    del raw["nonConnDrcErrors"][1]["explanation"]["errData"]["net_N"]
                elif field == "finite":
                    raw["nonConnDrcErrors"][0]["explanation"]["errData"]["position"]["x"] = False
                elif field == "project":
                    raw["project"] = "other"
                else:
                    del raw["nonConnDrcErrors"]
                with self.assertRaises(ValueError):
                    import_report(self.project, self.manifest(raw, field), self.root/"bad", importer=import_drc)
                self.assertFalse((self.root/"bad").exists())
        with self.assertRaisesRegex(ValueError, "another board"):
            import_report(self.project, self.manifest(self.report, board_sha256="0"*64), self.root/"bad", importer=import_drc)
        with self.assertRaisesRegex(ValueError, "subset"):
            import_drc(self.manifest(self.report), self.project, self.root, whole=True)
        with self.assertRaisesRegex(ValueError, "count"):
            drc_findings({"document": "pcb", "result": {"state": "passed", "failedItems": True}})
