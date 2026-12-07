"""AD7866 reference selection, manufactured pinout and waveform qualification."""
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import xml.etree.ElementTree as ET

from multisim_mcp.bridge_fabrication import inspect_fabrication
from multisim_mcp.bridge_hardware import read_board_netlist
from multisim_mcp.dual_acquisition import SIMULTANEOUS_PINS, expected_parts, requirements
from multisim_mcp.functional_board import generate_board
from multisim_mcp.kicad_backend import resolve_kicad_cli
from multisim_mcp.sar_reference import PIN_FUNCTIONS, reference_lines, split_base
from multisim_mcp.sar_reference_validation import HALF_LSB, settling_us


class ProtectedReferenceTest(unittest.TestCase):
    def test_selects_a_single_source_in_both_languages(self):
        for text, source in (("双通道同步采样板，带板载 REF3125 2.5 V 基准和输入保护", "onboard"),
                             ("双通道同步采样板，J4 外接 2.50 V 基准", "j4"),
                             ("dual-channel simultaneous sampling board with on-board 2.5 V reference", "onboard"),
                             ("two-channel simultaneous sampling board with external reference on J4", "j4"),
                             ("双通道同步采样板，输入保护", "j4")):
            with self.subTest(text=text):
                req = requirements(text)
                self.assertEqual(req["reference_source"], source)
                self.assertEqual(req["buffered_reference_v"], 2.5)
        legacy = requirements("双通道同步采样板")
        self.assertNotIn("reference_source", legacy)
        self.assertEqual(legacy["external_reference_v"], 2.5)
        for text in ("双通道同步采样板，板载基准或J4外接基准", "双通道同步采样板，板载2.55V基准",
                     "双通道轮询采样板，板载基准"):
            with self.assertRaises(ValueError):
                requirements(text)
        with self.assertRaisesRegex(ValueError,"Solver comparison"):
            generate_board("双通道同步采样板，板载基准", compare_solvers=True)

    def test_one_shunt_orients_the_buffer_and_series_sum(self):
        parts = expected_parts("simultaneous-sar", True)
        for shunt, selected, inactive in (("SHUNT_1-2","board_ref","j4_ref"),("SHUNT_2-3","j4_ref","board_ref")):
            parts["JP1"] = replace(parts["JP1"], value=shunt)
            lines = reference_lines(parts)
            self.assertEqual([l for l in lines if l.startswith("Rshunt")], [f"Rshunt {selected} ref_sel 20m"])
            self.assertNotIn(f"Rshunt {inactive} ref_sel 20m",lines)
            self.assertIn("Xbuf ref_sel ref_fb v5 0 ref_drive OPAx192",lines)
        sample = split_base({"R1":"9764.5","R6":"243","C1":"10n"})
        self.assertAlmostEqual(float(sample["R1"]) + float(sample["R8"]), 9764.5)
        self.assertEqual(sample["R6"],"243")

    def test_settling_uses_last_crossing_and_requires_a_tail(self):
        t = [i*1e-6 for i in range(11)]
        ripple = [HALF_LSB*i for i in (0, 3, .5, .2, 3, 2, 0, 0, 0, 0, 0)]
        self.assertAlmostEqual(settling_us(t, ripple, 0, t[-1], 0), 5.5)
        with self.assertRaisesRegex(ValueError,"did not settle"):
            settling_us(t, ripple[:-1]+[2*HALF_LSB], 0, t[-1], 0)
        with self.assertRaisesRegex(ValueError,"Incomplete"):
            settling_us(t, ripple, 0, 20e-6, 0)

    def test_native_external_population_and_reversed_clamp(self):
        try:
            _, version = resolve_kicad_cli()
        except FileNotFoundError:
            self.skipTest("KiCad native runtime is unavailable")
        with TemporaryDirectory() as tmp:
            out = Path(tmp)/"protected"
            result = generate_board("双通道同步采样板，J4外接基准", out, version)
            pop = json.loads((out/"reference-assembly.json").read_bytes())
            self.assertEqual(pop["short_pins"], [2,3])
            physical = result["verification"]["physical"]
            self.assertEqual([physical[k] for k in ("components","nets","pads")],[39,25,115])
            self.assertEqual(physical["packages"]["JP1"]["part"], "SHUNT_2-3")
            parts = expected_parts("simultaneous-sar", True)
            parts["JP1"] = replace(parts["JP1"],value="SHUNT_2-3")
            pins = {**SIMULTANEOUS_PINS, **PIN_FUNCTIONS}
            xml = ET.parse(out/"netlist.xml")
            for node in xml.findall("nets/net/node[@ref='D1']"):
                if node.get("pin") in ("1","2"):
                    node.set("pin","1" if node.get("pin") == "2" else "2")
            xml.write(out/"wrong-diode.xml")
            with self.assertRaises(ValueError):
                read_board_netlist(out/"wrong-diode.xml", parts, pins)
            pcb = ET.parse(out/"fabrication.xml")
            components = {c.get("refDes"):c for c in pcb.findall(".//{*}Step/{*}Component")}
            pkg = pcb.find(".//{*}Package[@name='" + components["U4"].get("packageRef") + "']")
            pkg.find("{*}Pin[@number='5']/{*}Location").set("y", "0")
            pcb.write(out/"wrong-package.xml")
            with self.assertRaisesRegex(ValueError,"wrong pad position"):
                inspect_fabrication(out/"wrong-package.xml",parts,pins)
