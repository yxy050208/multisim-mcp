"""Regression tests for physical ECOs, bounded requirements and deliverable board variants."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from multisim_mcp.board_revisions import Board, board_delta, check_contract, compare_boards, ipc_board
from multisim_mcp.cli import main
from multisim_mcp.functional_board import generate_board
from multisim_mcp.kicad_backend import resolve_kicad_cli
from multisim_mcp.kicad_records import replace_values


EAGLE = """<eagle><drawing><board><libraries><library name="passives"><packages><package name="R0805">
<smd name="1"/><smd name="2"/></package></packages></library></libraries><elements>
<element name="R1" library="passives" package="R0805" value="10k"/></elements>
<signals><signal name="A"><contactref element="R1" pad="1"/></signal>
<signal name="B"><contactref element="R1" pad="2"/></signal></signals></board></drawing></eagle>"""


class BoardWorkflows(unittest.TestCase):
    def test_bridge_plans_match_in_both_languages_and_rank_actual_part_values(self):
        requests = ("生成一块350 Ω电桥采集板，带宽1 kHz，增益81倍，10 kHz衰减至少18 dB，ADC用MCP3201-BI/SN，运放选用OPA4192IDR",
                    "Generate a 350 ohm bridge board, 1 kHz bandwidth, gain 81, at 10 kHz attenuation at least 18 dB, MCP3201-BI/SN and OPA4192IDR")
        a, b = [generate_board(text)["plan"] for text in requests]
        self.assertEqual(a, b)
        self.assertEqual((a["searched"], a["feasible"]), (6902, 2))
        best, second = a["candidates"]
        self.assertEqual((best["C1"], best["R9"], second["R9"]), ("68n", "249", "255"))
        self.assertGreater(best["adc_range_v"][0], .1)
        self.assertLess(best["adc_range_v"][1], 3.2)

    def test_unknown_and_conflicting_requirements(self):
        for text in ("", "generate a radio", "电桥带宽1kHz，带宽2kHz", "电桥 CRC 保护",
                     "bridge MCP3202-CI/SN", "电桥 120欧姆", "电桥带宽0Hz", "电桥不要12位",
                     "16位移位寄存器电桥板", "shift register board with 5 GHz clock", "0-bit shift register"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                generate_board(text)
        with self.assertRaisesRegex(ValueError, "Digital timing"):
            generate_board("bridge", digital_timing=True)
        with self.assertRaisesRegex(ValueError, "op-amp model"):
            generate_board("shift register", opamp_model="invalid")

    def test_infer_the_circuit_from_function_without_naming_its_topology(self):
        bridge = generate_board("采集350欧应变片的信号，放大81倍，带宽为1千赫")
        self.assertEqual(bridge["plan"]["candidates"][0]["R9"], "249")
        serial = generate_board("将串行输入数据转为16路并行输出，锁存后可串行读回")
        self.assertEqual(serial["plan"]["candidates"][0]["register_ics"], 4)
        with self.assertRaises(ValueError):
            generate_board("将串行输入数据转为16路并行输出，锁存后可串行读回，自动调光")

    def test_infeasible_does_not_start_eda_or_write_output(self):
        with TemporaryDirectory() as tmp, patch("multisim_mcp.functional_board.resolve_kicad_cli") as native:
            for text in ("bridge bandwidth 1 kHz, at 10 kHz attenuation 40 dB", "32位移位寄存器板", "12位移位寄存器板"):
                result = generate_board(text, Path(tmp)/"out")
                self.assertEqual((result["status"], result["plan"]["candidates"]), ("infeasible", []))
            self.assertEqual(list(Path(tmp).iterdir()), [])
            native.assert_not_called()

    def test_register_selection_keeps_minimum_and_exact_width_distinct(self):
        for text, widths in (("generate an 8-bit shift-register board", [8]), ("至少12位移位寄存器板", [16]),
                             ("at least 8 bits shift register", [8,16]), ("移位寄存器板", [8])):
            self.assertEqual([c["width_bits"] for c in generate_board(text)["plan"]["candidates"]], widths)
        self.assertEqual(generate_board("移位寄存器板")["plan"]["requirements"]["specified_fields"], [])

    def test_cli_and_eagle_detect_bom_and_two_crossed_pins(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            baseline, candidate = directory/"a.brd", directory/"b.brd"
            baseline.write_text(EAGLE)
            changed = EAGLE.replace('value="10k"', 'value="1k"').replace('name="A"', 'name="temp"')
            candidate.write_text(changed.replace('name="B"', 'name="A"').replace('name="temp"', 'name="B"'))
            contract = directory/"contract.json"
            contract.write_text(json.dumps({"pins": [{"ref": "R1", "pin": "1", "net": "A"}]}))
            out = directory/"diff"
            with redirect_stdout(StringIO()) as stdout:
                code = main(["board", "compare", str(baseline), str(candidate), "--contract", str(contract),
                             "--output", str(out), "--json"])
            report = json.loads(stdout.getvalue())
            self.assertEqual(code, 1)
            self.assertEqual(report, json.loads((out/"revision.json").read_text()))
            self.assertFalse(report["contract_passed"])
            self.assertEqual(report["delta"]["component_changes"], [{"ref": "R1", "field": "value", "before": "10k", "after": "1k"}])
            self.assertEqual([(p["ref"], p["pin"], p["after"]) for p in report["delta"]["pin_changes"]], [("R1", "1", "B"), ("R1", "2", "A")])
            with self.assertRaises(FileExistsError):
                compare_boards(candidate, baseline, out)
            equal = compare_boards(baseline, baseline, directory/"same")
            self.assertFalse(equal["has_changes"])
            self.assertIsNone(equal["contract_passed"])
            self.assertEqual(baseline.read_text(), EAGLE)
            candidate.write_text(EAGLE.replace(' value="10k"', ""))
            incomplete = compare_boards(baseline, candidate, directory/"missing-bom")
            self.assertEqual(incomplete["missing_bom_values"]["candidate"], ["R1"])

    def test_missing_pad_vs_explicitly_disconnected_and_invalid_contract(self):
        before = Board({"R1": {"value": "10k", "package": "R"}}, {("R1", "1"): None})
        after = Board(before.components, {("R1", "2"): None})
        self.assertEqual([p["after_present"] for p in board_delta(before, after)["pin_changes"]], [False, True])
        expected = {"ref": "R1", "pin": "1", "net": None}
        self.assertTrue(check_contract(before, {"pins": [expected]})[0]["pass"])
        self.assertFalse(check_contract(after, {"pins": [expected]})[0]["pass"])
        for contract in ({"pins": [expected, expected]}, {"pins": ["1"]}, {"pins": [{"ref": "R1", "pin": "1"}]}, {"unknown": []}):
            with self.assertRaises(ValueError):
                check_contract(before, contract)

    def test_ipc_without_physical_records_does_not_report_pins_as_disconnected(self):
        empty = ('<IPC-2581 xmlns="http://webstds.ipc.org/2581"><Ecad><CadData><Layer name="top" layerFunction="CONDUCTOR"/>'
                 '<Step><Package name="so8"><Pin number="1"/></Package><Component refDes="U1" packageRef="so8"/>'
                 '</Step></CadData></Ecad></IPC-2581>')
        with TemporaryDirectory() as tmp:
            file = Path(tmp)/"board.xml"
            file.write_text(empty)
            with self.assertRaisesRegex(ValueError, "physical copper"):
                ipc_board(file)
            actual = '<LayerFeature layerRef="top"><Set><Pad><PinRef componentRef="U1" pin="1"/></Pad></Set></LayerFeature>'
            file.write_text(empty.replace("</Step>", actual+"</Step>"))
            self.assertEqual(ipc_board(file).pins, {("U1", "1"): None})

    def test_value_changes_target_only_the_named_instance(self):
        raw = '(kicad_pcb (note "fake (footprint)") (footprint "x" (property "Reference" "C1") (property "Value" "100n")))'
        self.assertEqual(replace_values(raw, "kicad_pcb", {"C1": ("100n", "68n")}), raw.replace('"100n"', '"68n"'))
        with self.assertRaises(ValueError):
            replace_values(raw, "kicad_pcb", {"C1": ("100", "68n")})

    def test_failed_generation_leaves_parent_and_source_intact(self):
        with TemporaryDirectory() as tmp, patch("multisim_mcp.functional_board.resolve_kicad_cli", return_value=("cli", "10.0.8")), \
                patch("multisim_mcp.analog_board_checks.native", side_effect=ValueError("native failure")):
            with self.assertRaisesRegex(ValueError, "native failure"):
                generate_board("bridge", Path(tmp)/"out")
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_native_generated_bridge_and_ipc_pad_comparison(self):
        try:
            _, version = resolve_kicad_cli()
        except FileNotFoundError as exc:
            self.skipTest(str(exc))
        with TemporaryDirectory() as tmp:
            out = Path(tmp)/"generated"
            report = generate_board("电桥采集板 带宽1kHz 增益81倍", out, version)
            self.assertEqual(report["verification"]["physical"]["pads"], 82)
            self.assertEqual(report["verification"]["analog"], "not-run")
            self.assertEqual(report["delta"]["pin_changes"], [])
            self.assertEqual({c["ref"] for c in report["delta"]["component_changes"]}, {"C1","R9"})
            result = compare_boards((out/report["project"]).with_suffix(".kicad_pcb"), out/"fabrication.xml",
                                    Path(tmp)/"review", {"components": [{"ref":"C1","value":"68n"}]}, version)
            self.assertFalse(result["has_changes"])
            self.assertTrue(result["contract_passed"])

    def test_native_minimum_width_produces_only_the_selected_register_board(self):
        try:
            _, version = resolve_kicad_cli()
        except FileNotFoundError as exc:
            self.skipTest(str(exc))
        timing = bool(which("iverilog") and which("vvp"))
        with TemporaryDirectory() as tmp:
            out = Path(tmp)/"generated"
            report = generate_board("至少12位移位寄存器板", out, version, digital_timing=timing)
            self.assertEqual(sorted(p.name for p in (out/"project").glob("*.kicad_pro")), ["registers16.kicad_pro"])
            checks = report["verification"]
            self.assertEqual((checks["components"], checks["nets"], checks["pads"]), (17, 29, 98))
            self.assertEqual(checks["swapped_lanes_detected"], ["U3.6", "U4.11"])
            self.assertEqual(checks["digital_timing"], "passed" if timing else "not-run")
            if timing:
                measured = json.loads((out/checks["measurements"]).read_text())
                self.assertEqual(measured["corners"]["maximum"]["board_words"], 40)
                self.assertTrue(measured["short_setup_detected"])
