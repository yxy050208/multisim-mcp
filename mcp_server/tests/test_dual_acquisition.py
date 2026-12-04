"""Cover bilingual requirements, ADC command bits and native physical pin verification."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import xml.etree.ElementTree as ET

from multisim_mcp.bridge_hardware import read_board_netlist
from multisim_mcp.dual_acquisition import PINS, expected_parts
from multisim_mcp.dual_sampling import CLOCK, spi_schedule
from multisim_mcp.functional_board import generate_board
from multisim_mcp.kicad_backend import resolve_kicad_cli


class DualAcquisitionTest(unittest.TestCase):
    def test_two_channels_require_a_reviewed_specification(self):
        descriptions = ("请用OPA2192ID和MCP3202-BI/SN生成双通道轮询采集板",
                        "Generate a 12-bit dual-channel alternating acquisition board using OPA2192ID and MCP3202-BI/SN")
        plans = [generate_board(text)["plan"] for text in descriptions]
        self.assertEqual(*plans)
        self.assertEqual(plans[0]["requirements"]["per_channel_sps"], 10000)
        for extra in (" simultaneous", " 1 MSPS", " MCP3202-CI/SN", " 24-bit", " 4 channels"):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                generate_board(descriptions[1]+extra)
        with self.assertRaises(ValueError):
            generate_board(descriptions[0], digital_timing=True)

    def test_spi_command_and_aperture(self):
        signals, frames = spi_schedule()
        def value_at(signal, t):
            return [v for ts, v in signals[signal] if ts <= t][-1]
        for ch, base, start, end in frames:
            bits = [value_at("din", base+(j+.51)*CLOCK) for j in range(24)]
            self.assertEqual(int("".join(map(str, bits)), 2), (0x01A000, 0x01E000)[ch])
            self.assertEqual(value_at("cs", base+.1e-6), 0)
            self.assertEqual(value_at("cs", base+48.3e-6), 1)
            self.assertAlmostEqual(start-base, 19e-6)
            self.assertAlmostEqual(end-start, 3e-6)
            self.assertEqual([value_at(f"track{k}", (start+end)/2) for k in (0, 1)], [int(i==ch) for i in (0,1)])

    def test_native_project_and_swapped_adc_inputs(self):
        try:
            _, version = resolve_kicad_cli()
        except FileNotFoundError:
            self.skipTest("KiCad native runtime is unavailable")
        with TemporaryDirectory() as tmp:
            dest = Path(tmp)/"board"
            result = generate_board("双通道采集板", str(dest), version)
            physical = result["verification"]["physical"]
            self.assertEqual([physical[k] for k in ("components", "nets", "pads")], [18, 15, 54])
            self.assertEqual(result["verification"]["analog"], "not-run")
            tree = ET.parse(dest/"netlist.xml")
            for node in tree.findall("nets/net/node[@ref='U2']"):
                if node.get("pin") in ("2", "3"):
                    node.set("pin", "3" if node.get("pin") == "2" else "2")
            tree.write(dest/"wrong.xml")
            with self.assertRaisesRegex(ValueError, "datasheet function|physical pin"):
                read_board_netlist(dest/"wrong.xml", expected_parts(), PINS)
