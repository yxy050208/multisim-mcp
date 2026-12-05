"""Portable revision checks, native evidence integrity and model boundaries."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from multisim_mcp.board_revisions import Board, compare_boards, digest, save_json
from multisim_mcp.cli import main
from multisim_mcp.revision_dc import UnmodeledFixture, dc_operating_point, resistance
from multisim_mcp.revision_review import load_review, metric_change, rule_change
from multisim_mcp.revision_rules import findings

FIXTURE = {"resistors":["R1"], "ground":"GND", "probe_net":"RESET", "rails_v":{"3V3":3.3},
           "loads_ohm":{"RESET":10000}, "tolerance_v":0.01}


def board_text(value):
    return f'''(kicad_pcb (footprint "R" (property "Reference" "R1") (property "Value" "{value}")
      (pad "1" smd (net 1 "3V3")) (pad "2" smd (net 2 "RESET")))
      (footprint "J" (property "Reference" "J1") (property "Value" "HEADER") (pad "1" smd (net "GND")))
      (footprint "art" (property "Reference" "G***"))
      (footprint "art" (property "Reference" "G***")))'''


class RevisionReviewTest(unittest.TestCase):
    def test_bom_resistor_units_and_model_boundary(self):
        for label, ohms in (("4K7",4700),("4.7M",4.7e6),("1M",1e6),("470m",.47),("R22",.22),
                            ("4.7kΩ",4700),("1Meg",1e6),("10 Ω",10)):
            self.assertAlmostEqual(resistance(label), ohms)
        for invalid in ("nan", "-2", "0R", "unknown"):
            with self.assertRaises(ValueError):
                resistance(invalid)
        board = Board({"R1":{"value":"10k"}}, {("R1","1"):"3V3",("R1","2"):"RESET",("J1","1"):"GND"})
        data, deck = dc_operating_point(board,FIXTURE)
        self.assertEqual(data["voltage_v"],1.65)
        self.assertIn(".op",deck)
        with self.assertRaises(UnmodeledFixture):
            dc_operating_point(board,{**FIXTURE,"resistors":["R2"]})
        for invalid in ({"tolerance_v":-1}, {"loads_ohm":{"RESET":float("nan")}}, {"rails_v":{4:3.3}}):
            with self.assertRaises(ValueError):
                dc_operating_point(board,{**FIXTURE,**invalid})

    def test_archived_evidence_is_revision_bound_and_cannot_imply_missing_results(self):
        with TemporaryDirectory() as tmp, patch.dict("os.environ",{"MULTISIM_MCP_PLATFORM":"ltspice"}), patch(
                "multisim_mcp.board_revisions.resolve_kicad_cli", side_effect=AssertionError("unexpected KiCad")):
            root = Path(tmp)
            boards = {}
            rules = {}
            for side, value in (("baseline","10k"),("candidate","20k")):
                folder=root/side
                folder.mkdir()
                file=folder/"board.kicad_pcb"
                boards[side]=file
                file.write_text(board_text(value), encoding="utf-8")
                sch=folder/"board.kicad_sch"
                sch.write_text(value, encoding="utf-8")
                record={"schema":"eda-review-evidence-v1","board_sha256":digest(file),"engine":"archived-EDA",
                        "scope":"warnings+errors","version":"1","inputs_sha256":{sch.name:digest(sch)},
                        "erc":[], "drc":None}
                save_json(folder/"rules.json",record)
                rules[side]=str(folder/"rules.json")
            save_json(root/"conditions.json", {"rules":{k:f"{k}/rules.json" for k in rules},"dc_fixture":FIXTURE})
            spec=load_review(root/"conditions.json")
            def compare(dest, contract=spec):
                return compare_boards(boards["baseline"],boards["candidate"],root/dest,review=contract)
            result=compare("diff")
            self.assertEqual(result["baseline"]["reader"],"kicad-file")
            review=result["review"]
            self.assertFalse(review["complete"])
            self.assertEqual(review["unassessed_domains"],["drc"])
            self.assertEqual(review["changed_domains"],["bom","simulation"])
            self.assertEqual(review["erc"]["added"],[])
            self.assertEqual(review["drc"]["missing"],["baseline","candidate"])
            self.assertTrue(review["simulation"]["changed"])
            self.assertAlmostEqual(review["simulation"]["candidate"]["voltage_v"],1.1)
            swapped={**spec,"rules":{"baseline":rules["candidate"],"candidate":rules["baseline"]}}
            with self.assertRaisesRegex(ValueError,"another board"):
                compare("swapped",swapped)
            (root/"candidate/board.kicad_sch").write_text("changed",encoding="utf-8")
            with self.assertRaisesRegex(ValueError,"Project input"):
                compare("stale")
            self.assertFalse((root/"stale").exists())
            for forbidden in ({"rules":"kicad"}, {"dc_engine":"ngspice","dc_fixture":FIXTURE}):
                with self.assertRaisesRegex(ValueError,"platform"):
                    compare("forbidden",forbidden)

    def test_unknown_fixture_keeps_physical_diff(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            a,b=root/"a.kicad_pcb",root/"b.kicad_pcb"
            a.write_text(board_text("10k"),encoding="utf-8")
            b.write_text(board_text("DNP"),encoding="utf-8")
            result=compare_boards(a,b,root/"output",review={"dc_fixture":FIXTURE})
            self.assertEqual(result["delta"]["component_changes"][0]["after"],"DNP")
            self.assertIn("reason",result["review"]["simulation"]["candidate"])
            self.assertEqual(result["review"]["simulation"]["status"],"not_run")
            b.write_text(board_text("10k").replace('(property "Value" "HEADER")',""), encoding="utf-8")
            partial=compare_boards(a,b,root/"no_value",review={"dc_fixture":FIXTURE})
            self.assertEqual(partial["missing_bom_values"]["candidate"],["J1"])
            self.assertIn("bom",partial["review"]["unassessed_domains"])

    def test_cli_can_gate_changes_and_requires_all_five_domains(self):
        with TemporaryDirectory() as tmp, redirect_stdout(StringIO()):
            root = Path(tmp)
            before, after = (root/f"{name}.kicad_pcb" for name in ("a","b"))
            rules = {}
            for key, path, value in (("baseline",before,"10k"),("candidate",after,"20k")):
                path.write_text(board_text(value), encoding="utf-8")
                evidence = root/f"{key}.json"
                save_json(evidence, {"schema":"eda-review-evidence-v1","board_sha256":digest(path),"engine":"EDA",
                                     "version":"1","scope":"rules","erc":[],"drc":[]})
                rules[key] = evidence.name
            spec = root/"spec.json"
            save_json(spec, {"rules":rules,"dc_fixture":FIXTURE})
            args = ["board","compare",str(before),str(after),"--json","--review",str(spec)]
            self.assertEqual(main([*args,"--output",str(root/"observe")]),0)
            self.assertEqual(main([*args,"--output",str(root/"gate"),"--fail-on-change"]),1)
            save_json(spec, {"dc_fixture":FIXTURE})
            self.assertEqual(main([*args,"--output",str(root/"incomplete")]),1)

    def test_rule_occurrences_use_pins_multiplicity_and_exclusions(self):
        def erc(pins):
            entries=[{"type":"pin_not_connected","severity":"warning","description":"unconnected",
                      "items":[{"uuid":"abc","description":f"Symbol U1 Pin {n} [in]"}]} for n in pins]
            return {"$schema":"https://schemas.kicad.org/erc.v1.json",
                    "sheets":[{"path":"/","violations":[*entries,{**entries[0],"excluded":True}]}]}
        a={"erc":findings(erc([1,1,2]),"erc")}; b={"erc":findings(erc([3,2,1]),"erc")}
        diff=rule_change(a,b,"erc")
        self.assertEqual(diff["retained"],2)
        self.assertEqual(diff["added"][0]["objects"],["abc:pin=3"])
        self.assertEqual(diff["resolved"][0]["objects"],["abc:pin=1"])

    def test_native_metric_units_conditions_tolerance_and_missing_channel(self):
        a={"test_condition":"3.3V, 10k load","metrics":{"bias":{"unit":"V","value":1.0}}}
        b={**a,"metrics":{"bias":{"unit":"V","value":1.125}}}
        tolerance={"bias":{"unit":"V","absolute":.125}}
        self.assertFalse(metric_change((a,b),tolerance)["changed"])
        self.assertTrue(metric_change((a,b),{"bias":{"unit":"V","absolute":.124}})["changed"])
        self.assertEqual(metric_change((a,{**b,"metrics":{}}),tolerance)["status"],"not_run")
        for bad in ({**b,"test_condition":"open circuit"},{**b,"metrics":{"bias":{"unit":"mV","value":1125}}}):
            with self.assertRaises(ValueError):
                metric_change((a,bad),tolerance)

    def test_archives_verified_solver_files_and_rejects_tampering(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            pcb=root/"board.kicad_pcb"
            pcb.write_text(board_text("10k"),encoding="utf-8")
            raw=root/"original.raw"
            raw.write_bytes(b"captured by test adapter\n")
            record={"schema":"eda-review-evidence-v1","board_sha256":digest(pcb),"engine":"layout","version":"1",
                    "scope":"rules","erc":[],"drc":[],"test_condition":"DC 3.3 V",
                    "metrics":{"bias":{"unit":"V","value":1.65}},
                    "simulation_source":{"engine":"solver","version":"1.2","file":raw.name,"sha256":digest(raw)}}
            evidence=root/"observation.json"
            save_json(evidence,record)
            spec={"rules":dict.fromkeys(("baseline","candidate"),str(evidence)),
                  "metric_tolerances":{"bias":{"unit":"V","absolute":.01}}}
            result=compare_boards(pcb,pcb,root/"ok",review=spec)["review"]
            self.assertEqual((result["outcome"],result["simulation"]["method"]),("no_changes_detected","supplied_native_metrics"))
            archived=root/"ok/baseline"
            metadata=json.loads((archived/"evidence.json").read_bytes())
            self.assertEqual((archived/metadata["simulation_source"]["file"]).read_bytes(),raw.read_bytes())
            self.assertEqual((archived/"source-evidence.json").read_bytes(),evidence.read_bytes())
            raw.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError,"digest differs"):
                compare_boards(pcb,pcb,root/"bad",review=spec)
