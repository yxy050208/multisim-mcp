"""Regression cases for shared KiCad sheets, file-only results and located parity."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from multisim_mcp.board_revisions import compare_boards, digest, save_json
from multisim_mcp.cli import main
from multisim_mcp.revision_review import verify_project_inputs
from multisim_mcp.revision_rules import NativeRulesUnavailable, findings, stage_project
from tests.test_revision_review import board_text


class RevisionProjectTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_nested_shared_sheets_and_project_libraries_keep_layout_and_hashes(self):
        project = self.root/"revision"
        pcb = self.write(project/"pcbs/variant/board.kicad_pcb", board_text("10k"))
        relative_sheet = '(sheet (property "Sheetfile" "../../common/left.kicad_sch"))'
        self.write(pcb.with_suffix(".kicad_sch"), f"(kicad_sch {relative_sheet} {relative_sheet})")
        self.write(project/"common/left.kicad_sch", '(kicad_sch (sheet (property "Sheet file" "unused") '
                   '(property "Sheetfile" "nested.kicad_sch")))')
        shared = self.write(project/"common/nested.kicad_sch", "(kicad_sch)")
        self.write(pcb.with_suffix(".kicad_dru"), "(version 1)")
        self.write(pcb.parent/"fp-lib-table", '(fp_lib_table (lib (uri "${KIPRJMOD}/../../libs/Test.pretty")))')
        self.write(project/"libs/Test.pretty/X.kicad_mod", '(footprint "X")')
        with self.assertRaises(NativeRulesUnavailable):
            stage_project(pcb, self.root/"flat")
        explicit = stage_project(pcb, self.root/"explicit", project)
        self.write(project/".git", "gitdir: placeholder")  # Worktrees also use a file marker.
        self.assertEqual(stage_project(pcb, self.root/"detected"), explicit)
        self.assertEqual(explicit["common/nested.kicad_sch"], digest(shared))
        self.assertEqual(set(explicit), {"pcbs/variant/board.kicad_pcb", "pcbs/variant/board.kicad_dru",
                         "pcbs/variant/board.kicad_sch", "pcbs/variant/fp-lib-table", "common/left.kicad_sch",
                         "common/nested.kicad_sch", "libs/Test.pretty/X.kicad_mod"})
        record = {"board_input": "pcbs/variant/board.kicad_pcb", "board_sha256": digest(pcb), "inputs_sha256": explicit}
        verify_project_inputs(record, pcb, project)
        with self.assertRaisesRegex(ValueError, "Project input"):
            verify_project_inputs(record, pcb, pcb.parent)
        shared.write_text("(kicad_sch (changed))", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "common/nested"):
            verify_project_inputs(record, pcb, project)
        self.write(pcb.with_suffix(".kicad_sch"), '(kicad_sch (sheet (property "Sheetfile" "../../../foreign.kicad_sch")))')
        with self.assertRaisesRegex(ValueError, "outside the supplied project root"):
            stage_project(pcb, self.root/"bad", project)

    def test_file_fallback_keeps_false_scoped_and_missing_checks_explicit(self):
        a = self.write(self.root/"a.kicad_pcb", board_text("10k"))
        b = self.write(self.root/"b.kicad_pcb", board_text("10k") + "\n")
        spec = self.root/"conditions.json"
        save_json(spec, {"rules": "kicad"})
        with patch.dict("os.environ", {"MULTISIM_MCP_PLATFORM": "kicad"}), \
                patch("multisim_mcp.board_revisions.resolve_kicad_cli", side_effect=FileNotFoundError("KiCad absent")), \
                patch("multisim_mcp.revision_rules.resolve_kicad_cli", side_effect=FileNotFoundError("KiCad absent")):
            for name, flags, code in (("files", [], 0), ("rules", ["--review", str(spec), "--fail-on-change"], 1)):
                output = self.root/name
                with redirect_stdout(StringIO()) as console:
                    self.assertEqual(main(["board", "compare", str(a), str(b), "--output", str(output), *flags]), code)
                self.assertIn("Unchecked:", console.getvalue())
                result = json.loads((output/"revision.json").read_bytes())
                self.assertFalse(result["has_changes"])
                s = result["summary"]
                self.assertEqual((s["mode"], s["outcome"], s["pcb_file_bytes_differ"]), ("file_only", "incomplete", True))
                self.assertEqual(set(s["checked"]), set(s["has_changes_scope"]))
                self.assertTrue({"erc", "drc", "schematic_pcb_parity", "schematic_components", "simulation",
                                 "copper_routing_geometry", "board_outline_and_holes", "silkscreen",
                                 "functional_behavior"} <= set(s["unassessed"]))
                self.assertEqual(set(s["fallback_reasons"]), {"baseline", "candidate"})
            b.write_text("broken input", encoding="utf-8")
            with self.assertRaises(ValueError):
                compare_boards(a, b, self.root/"broken", review={"rules": "kicad"})
            self.assertFalse((self.root/"broken").exists())

    def test_native_parity_keeps_object_identity_coordinates_and_both_lifecycles(self):
        pcb_files, evidence = [], {}
        for side, old in (("baseline", True), ("candidate", False)):
            folder = self.root/side
            pcb = self.write(folder/"board.kicad_pcb", board_text("10k"))
            pcb_files.append(pcb)
            ref, value = ("J1", "HEADER") if old else ("R9", "22k")
            xml = (f'<export><design/><components><comp ref="{ref}"><value>{value}</value>'
                   '<sheetpath names="/IO/"/></comp></components><nets/></export>')
            self.write(folder/"netlist.xml", xml)
            foot = {"description": "Footprint J1", "uuid": "uuid-1", "pos": {"x": 1.2, "y": -5}}
            def row(rule, desc, items):
                return {"type": rule, "description": desc, "items": items, "severity": "warning"}
            shared = row("net_conflict", "Unchanged issue", [foot])
            if old:
                parity = [shared, shared, row("footprint_symbol_field_mismatch", "Field differs", [foot])]
            else:
                parity = [row("missing_footprint", "Missing footprint R9 (22k)", []),
                          row("extra_footprint", "Extra footprint", [foot]), shared,
                          {**shared, "excluded": True}]
            settings = {"kicad_version":"10.0.8", "included_severities":["error", "warning"]}
            raw = {**settings, "$schema":"drc.v1.json", "violations":[], "unconnected_items":[],
                   "schematic_parity":parity, "coordinate_units":"mm"}
            save_json(folder/"drc.json", raw)
            save_json(folder/"erc.json", {**settings, "$schema":"erc.v1.json", "sheets":[{"path":"/","violations":[]}]})
            rules = folder/"evidence.json"
            save_json(rules, {"schema":"eda-review-evidence-v1", "board_sha256":digest(pcb), "engine":"KiCad",
                              "version":"10.0.8", "scope":"error+warning", "erc":[], "drc":findings(raw, "drc"),
                              "board_input":pcb.name, "inputs_sha256":{pcb.name:digest(pcb)},
                              "reports_sha256":{key:digest(folder/fn) for key, fn in
                                                (("drc","drc.json"), ("erc","erc.json"), ("netlist","netlist.xml"))}})
            evidence[side] = str(rules)
        result = compare_boards(*pcb_files, self.root/"comparison", review={"rules": evidence})
        self.assertFalse(result["has_changes"])
        self.assertEqual(result["summary"]["outcome"], "changes_detected")
        parity = result["summary"]["schematic_pcb_parity"]
        self.assertEqual([r["ref"] for r in parity["schematic_changes"]], ["J1", "R9"])
        self.assertEqual((len(parity["added"]), len(parity["resolved"]), len(parity["retained"])), (2, 2, 1))
        missing, extra = parity["added"]
        self.assertEqual(missing["components"][0]["schematic"]["value"], "22k")
        self.assertIsNone(missing["components"][0]["pcb"])
        self.assertEqual(missing["items"], [])
        self.assertEqual(extra["components"][0]["pcb"]["value"], "HEADER")
        self.assertIsNone(extra["components"][0]["schematic"])
        self.assertEqual((extra["coordinate_units"], extra["items"][0]["pos"]), ("mm", {"x": 1.2, "y": -5}))
        self.assertEqual(extra["source"], "candidate/drc.json#/schematic_parity/1")
        self.assertEqual(parity["retained"][0]["baseline_source"], "baseline/drc.json#/schematic_parity/0")
        self.write(self.root/"candidate/netlist.xml", "<wrong/>")
        with self.assertRaisesRegex(ValueError, "netlist report digest"):
            compare_boards(*pcb_files, self.root/"stale", review={"rules": evidence})
        self.assertFalse((self.root/"stale").exists())
        for path in map(Path, evidence.values()):
            legacy = json.loads(path.read_bytes())
            del legacy["board_input"], legacy["reports_sha256"]["netlist"]
            save_json(path, legacy)
        archived = compare_boards(*pcb_files, self.root/"legacy", review={"rules": evidence})["summary"]
        located = archived["schematic_pcb_parity"]
        self.assertEqual(located["added"][1]["components"][0]["ref"], "J1")
        self.assertNotIn("schematic", located["added"][1]["components"][0])
        self.assertIsNone(located["schematic_changes"])
        self.assertIn("schematic_components", archived["unassessed"])
        self.assertIn("schematic_pcb_parity", archived["checked"])
