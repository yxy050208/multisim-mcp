"""LCEDA Pro native archive, guarded evidence, physical pin and waveform regression cases."""
import asyncio
import base64
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from multisim_mcp.board_revisions import compare_boards, digest, save_json
from multisim_mcp.lceda_board import VERSION, read_board
from multisim_mcp.lceda_rules import RAW_SCHEMA, SCOPE, capture, drc_findings, erc_findings, normalize


def archive(path, value="5.1k", net="CC1"):
    rows = []
    def put(kind, ident, data, ticket=1):
        header = json.dumps({"type": kind, "id": ident, "ticket": ticket})
        payload = json.dumps(data) if data is not None else ""
        rows.append(f"{header}||{payload}|")
    def doc(kind, ident):
        put("DOCHEAD", ident, {"docType": kind, "uuid": ident})
    doc("FOOTPRINT", "pkg")
    put("META", "META", {"title": "R0603"})
    for i in (1, 2):
        put("PAD", f"p{i}", {"num": str(i)})
    put("VIA", "v", {})
    doc("DEVICE", "dev")
    put("META", "META", {"title": "resistor", "attributes": {"Footprint": "pkg", "Value": value}})
    doc("SCH", "sch")
    doc("SCH_PAGE", "p1")
    put("META", "META", {"schematic": "sch"})
    doc("PCB", "pcb")
    put("COMPONENT", "r", {"attrs": {"Device": "dev"}})
    put("ATTR", "des", {"parentId": "r", "key": "Designator", "value": "R1"})
    for num, name in (("1", net), ("2", "GND"), ("v", "GND")):
        put("PAD_NET", json.dumps(["PAD_NET", "r", num, num]), {"padNet": name})
    put("COMPONENT", "gone", None, 4)
    put("COMPONENT", "gone", {"attrs": {}}, 2)
    put("PAD_NET", json.dumps(["PAD_NET", "gone", "1", "old"]), {"padNet": "OLD"})
    with ZipFile(path, "w") as z:
        z.writestr("project2.json", "{}")
        z.writestr("board.epru", "\n".join(rows))


def rules(path, violations=False):
    errors = [{"type": "warn", "rule": "CHECKFLOATPIN", "primitives": [
        {"primitiveId": "pin7", "sheet": "p1", "designator": "U1", "name": "7"}]}] if violations else []
    marks = [{"errorType": "clearance", "ruleName": "Default", "obj1": "pad7", "obj2": "line6",
              "layerIds": [1], "position": {"x": 20, "y": 80}, "globalIndex": "k", "explanation": "clearance"}] if violations else []
    return {"schema": RAW_SCHEMA, "version": VERSION, "scope": SCOPE, "board_sha256": digest(path),
            "erc": {"document": "sch", "pages": ["p1"], "passed": not errors, "violations": errors},
            "drc": {"document": "pcb", "result": {"state": "failed" if marks else "passed", "failedItems": 0,
                    "totalCount": len(marks), "violations": marks}}}


class LcedaTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.before, self.after = (self.root/p for p in ("a.epro2", "b.epro2"))
        archive(self.before)
        archive(self.after, "10k", "CC2")
        self.inputs = [self.before, self.after]

    def test_physical_pins_and_native_locations(self):
        evidence = {}
        for i, (side, path) in enumerate(zip(("baseline", "candidate"), self.inputs)):
            source = self.root/(side+".json")
            save_json(source, rules(path, bool(i)))
            evidence[side] = str(source)
        with patch.dict(os.environ, {"MULTISIM_MCP_PLATFORM": "lceda-pro"}), patch(
                "multisim_mcp.kicad_backend.resolve_kicad_cli", side_effect=AssertionError):
            report = compare_boards(*self.inputs, self.root/"out", review={"rules": evidence}, engine_version=VERSION)
        self.assertEqual(report["baseline"]["named_pins"], 2)
        self.assertEqual(report["delta"]["pin_changes"][0]["ref"], "R1")
        self.assertEqual(report["delta"]["component_changes"][0]["after"], "10k")
        review = report["review"]
        self.assertEqual(review["unassessed_domains"], ["simulation"])
        for k in ("erc", "drc"):
            loc = review[k]["added"][0]["locations"][0]
            raw = json.loads((self.root/"out/candidate"/loc["file"]).read_bytes())
            row = raw
            for token in loc["pointer"].split("/")[1:]:
                row = row[int(token)] if isinstance(row, list) else row[token]
            self.assertIsInstance(row, dict)
        self.assertEqual(review["drc"]["added"][0]["locations"][0]["position_mil"], {"x": 20, "y": 80})
        with self.assertRaises(ValueError):
            normalize(rules(self.before), self.after)
        bad = rules(self.before)
        bad["drc"]["document"] = "other"
        with self.assertRaisesRegex(ValueError, "PCB document"):
            normalize(bad, self.before)
        self.assertEqual(read_board(self.before, pcb_id="pcb").counts()["components"], 1)
        bad = rules(self.before)
        bad["erc"]["pages"] = []
        with self.assertRaisesRegex(ValueError, "page coverage"):
            normalize(bad, self.before)

    def test_usb_external_pullup(self):
        fixture = {"resistors": ["R1"], "ground": "GND", "probe_net": "CC1", "rails_v": {}, "loads_ohm": {},
                   "pullups": {"CC1": {"voltage_v": 5, "resistance_ohm": 56000}}, "tolerance_v": 0.01}
        report = compare_boards(self.before, self.after, self.root/"fixture", review={"dc_fixture": fixture})
        result = report["review"]["simulation"]
        self.assertAlmostEqual(result["baseline"]["voltage_v"], 5 * 5100 / 61100)
        self.assertEqual(result["status"], "not_run")
        self.assertIn("Missing fixture nets", result["candidate"]["reason"])
        archive(self.after, "10k")
        compared = compare_boards(self.before, self.after, self.root/"positive", review={"dc_fixture": fixture})
        native = compared["review"]["simulation"]
        self.assertTrue(native["changed"])
        self.assertAlmostEqual(native["candidate"]["voltage_v"], 5 * 10000 / 66000)

    def test_rule_completeness(self):
        self.assertIsNone(drc_findings({"result": {"state": "incomplete", "failedItems": 1}}))
        self.assertIsNone(drc_findings({"error": {"code": "INCOMPLETE_RESULT"}}))
        self.assertIsNone(erc_findings(None))
        with self.assertRaises(ValueError):
            erc_findings({"passed": False, "violations": []})
        with self.assertRaises(ValueError):
            drc_findings({"result": {"state": "passed", "failedItems": 0, "totalCount": 1, "violations": []}})

    def test_capture_binds_a_stable_editor_export(self):
        start, changed = [base64.b64encode(path.read_bytes()).decode("ascii") for path in self.inputs]
        doctor = {"connected": True, "versionMatch": True, "bridgeVersion": "4.1.105.test"}
        native_reports = rules(self.before, True)
        native_reports["drc"] = {"document": "pcb", "error": {"code": "INCOMPLETE_RESULT"}}
        for label, end in (("stable", start), ("edited", changed)):
            responses = [doctor, start, dict(native_reports), end]
            directory = self.root/label
            with patch("multisim_mcp.lceda_rules.executable", return_value="lceda-pro"), patch(
                    "multisim_mcp.lceda_rules.native", side_effect=responses):
                if label == "edited":
                    with self.assertRaisesRegex(ValueError, "changed during native rule capture"):
                        capture("editor-1", directory, "pcb")
                    self.assertFalse(directory.exists())
                else:
                    result = capture("editor-1", directory, "pcb")
                    raw = json.loads(Path(result["rules"]).read_bytes())
                    self.assertEqual(raw["board_sha256"], digest(Path(result["board"])))
                    normalized = normalize(raw, self.before, "pcb")
                    self.assertEqual(normalized["erc"][0]["rule"], "CHECKFLOATPIN")
                    self.assertIsNone(normalized["drc"])

    def test_exported_waveforms(self):
        spec = {"axis": "t", "axis_unit": "s", "signal": "V(out)", "signal_unit": "V", "absolute_tolerance": 0.1}
        for i, (side, board) in enumerate(zip(("baseline", "candidate"), self.inputs)):
            path = self.root/(side+".csv")
            path.write_text("t,V(out)\n0,0\n1,"+str(1 + i/2)+"\n2,0\n", encoding="utf-8-sig")
            spec[side] = {"file": str(path), "sha256": digest(path), "board_sha256": digest(board),
                          "version": VERSION, "test_condition": "same source and load", "source": "test export",
                          "conditions": {"analysis": "transient", "solver": "test solver", "solver_version": "1",
                                         "stimulus": "3.3 V step", "load": "10k", "probe": "out to GND",
                                         "axis_unit": "s", "signal_unit": "V"}}
        run = lambda folder: compare_boards(*self.inputs, self.root/folder, review={"lceda_waveforms": spec})
        result = run("ok")["review"]["simulation"]
        self.assertEqual((result["samples"],result["worst"]["axis_value"],result["worst"]["delta"]), (3,1,0.5))
        self.assertTrue(result["changed"])
        for key in ("solver", "solver_version", "stimulus", "load", "probe", "signal_unit", "axis_unit"):
            with self.subTest(key=key):
                conditions = spec["candidate"]["conditions"]
                prior = conditions[key]
                conditions[key] += "-different"
                with self.assertRaisesRegex(ValueError, "conditions differ|units differ"):
                    run("incompatible")
                self.assertFalse((self.root/"incompatible").exists())
                conditions[key] = prior
        spec["candidate"]["conditions"]["temperature_C"] = 75
        with self.assertRaisesRegex(ValueError, "temperature_C"):
            run("temperature")
        del spec["candidate"]["conditions"]["temperature_C"]
        source = Path(spec["candidate"]["file"])
        source.write_text("t,V(out)\n0,0\n1.1,1.5\n2,0\n",encoding="utf8")
        with self.assertRaisesRegex(ValueError, "hash"):
            run("tampered")
        spec["candidate"]["sha256"] = digest(source)
        with self.assertRaisesRegex(ValueError, "sample axes"):
            run("mismatched")
        self.assertFalse((self.root/"mismatched").exists())
        for side in ("baseline", "candidate"):
            del spec[side]["conditions"]
        legacy = run("legacy")["review"]["simulation"]
        self.assertEqual(legacy["status"], "not_run")
        self.assertIsNone(legacy["changed"])

    def test_platform_stdio(self):
        from mcp import Client
        from mcp.client.stdio import StdioServerParameters, stdio_client

        async def check():
            env = {**os.environ, "MULTISIM_MCP_PLATFORM": "lceda-pro",
                   "PYTHONPATH":os.pathsep.join(p for p in sys.path if p)}
            param = StdioServerParameters(command=sys.executable, args=["-m", "multisim_mcp.server"], env=env)
            async with Client(stdio_client(param)) as client:
                self.assertEqual({t.name for t in (await client.list_tools()).tools},
                                 {"runtime_status","compare_board_revisions"})
                status = await client.call_tool("runtime_status", {})
                self.assertFalse(status.is_error,status.content)
                payload = status.structured_content or json.loads(status.content[0].text)
                self.assertEqual([b["backend_id"] for b in payload["eda_backends"]],["lceda-pro"])
                compared = await client.call_tool("compare_board_revisions", {
                    "baseline": str(self.before), "candidate": str(self.after), "output_dir": str(self.root/"mcp")})
                self.assertFalse(compared.is_error,compared.content)
                self.assertTrue(json.loads((self.root/"mcp/revision.json").read_bytes())["has_changes"])
        asyncio.run(check())
