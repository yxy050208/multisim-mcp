"""Regression gates for shared-CS sampling and the separate alternating design."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import xml.etree.ElementTree as ET

from multisim_mcp.bridge_hardware import read_board_netlist
from multisim_mcp.engineering_capabilities import lookup_component_mapping
from multisim_mcp.dual_acquisition import SIMULTANEOUS_PINS, expected_parts
from multisim_mcp.functional_board import generate_board
from multisim_mcp.kicad_backend import resolve_kicad_cli


class SimultaneousSamplingTest(unittest.TestCase):
    def test_explicit_simultaneous_pairs_in_both_languages(self):
        plans = [generate_board(text)["plan"] for text in ("请生成一块双通道同步采样板",
                 "OPA2192ID + AD7866BRUZ 双通道同时采样板", "Generate a dual-channel simultaneous sampling board")]
        self.assertEqual(plans[0], plans[1])
        self.assertEqual(plans[0], plans[2])
        requirements = plans[0]["requirements"]
        self.assertEqual((requirements["adc"], requirements["trigger"]), ("AD7866BRUZ", "falling CS"))
        self.assertEqual(requirements["pairs_per_second"], requirements["per_channel_sps"])
        self.assertIn("10k / 10nF", plans[0]["candidates"][0]["input_filter"])
        self.assertEqual(generate_board("双通道采集板")["plan"]["requirements"]["family"], "dual-sar")
        for conflict in ("同步轮询双通道采样板", "MCP3202-BI/SN 双通道同步采样板",
                         "dual-channel simultaneous sampling board 24-bit"):
            with self.subTest(conflict=conflict), self.assertRaises(ValueError):
                generate_board(conflict)

    def test_adc_package_numbering_and_two_data_outputs(self):
        for version in ("9.0.9", "10.0.8"):
            [chip] = lookup_component_mapping("AD7866BRUZ", "kicad", version)["mappings"]
            self.assertEqual(chip["pin_signature"], list(SIMULTANEOUS_PINS["U2"]))
            self.assertEqual(chip["footprint"], "MultisimMCP:RU20")
        parts = expected_parts("simultaneous-sar")
        pins = dict(enumerate(parts["U2"].nets, 1))
        self.assertEqual([pins[i] for i in (7, 5, 9, 2, 20, 11, 1, 10)],
                         ["ch0", "ch1", "ref25", "ref25", "0", "0", "0", "0"])
        self.assertEqual([pins[i] for i in (19, 18, 15, 16)], list(parts["J1"].nets[-4:]))
        self.assertEqual(parts["J4"].nets, ("ref25", "0"))

    def test_native_pads_and_swapped_data_lanes(self):
        try:
            _, version = resolve_kicad_cli()
        except FileNotFoundError:
            self.skipTest("KiCad native runtime is unavailable")
        with TemporaryDirectory() as tmp:
            dest = Path(tmp)/"sync"
            verified = generate_board("双通道同步采样板", dest, version)["verification"]
            physical = verified["physical"]
            self.assertEqual([physical[k] for k in ("components", "nets", "pads")], [23, 16, 76])
            self.assertEqual(physical["packages"]["U2"]["pitch_mm"], .65)
            self.assertEqual(verified["analog"], "not-run")
            tree = ET.parse(dest/"netlist.xml")
            for node in tree.findall("nets/net/node[@ref='U2']"):
                if node.get("pin") in ("15", "16"):
                    node.set("pin", "16" if node.get("pin") == "15" else "15")
            tree.write(dest/"wrong.xml")
            with self.assertRaisesRegex(ValueError, "datasheet function|physical pin"):
                read_board_netlist(dest/"wrong.xml", expected_parts("simultaneous-sar"), SIMULTANEOUS_PINS)
