"""Pin-level contracts for native editable KiCad projects."""

from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
import csv
import hashlib
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

from multisim_mcp.eda_backend import BackendCompatibilityRequest, SchematicRequest
from multisim_mcp.eda_core import CircuitComponent, CircuitDesign, CircuitModule
from multisim_mcp.eda_service import EdaApplicationService
from multisim_mcp.engineering_capabilities import lookup_component_mapping
from multisim_mcp.kicad_backend import KiCadBackend, resolve_kicad_cli, verify_native_netlist
from multisim_mcp.kicad_schematic import KiCadProject
from multisim_mcp.kicad_footprints import PATTERNS
from multisim_mcp.kicad_symbols import symbol_value
from multisim_mcp.ngspice_backend import resolve_ngspice_executable
from multisim_mcp.safety import validate_spice_netlist
from multisim_mcp.conformance import load_ladder


def analog_fixture():
    c = CircuitComponent
    return CircuitDesign("analog", "Collector, base and emitter on distinct nets", (
        c("V1", "V", ("vin", "0"), model="DC 10"),
        c("I1", "I", ("out", "0"), value="1m"),
        c("R1", "R", ("vin", "base"), value="10k"),
        c("C1", "C", ("base", "0"), value="1u"),
        c("L1", "L", ("vin", "collector"), value="1m"),
        c("Q1", "QNPN", ("collector", "base", "0"), model="2N3904"),
        c("D1", "D", ("out", "collector"), model="1N4001GP"),
        c("R2", "R", ("base", "out"), value="1k"),
    ))


def request(design, path, **options):
    return SchematicRequest(design, str(path), file_stem=design.design_id, **options)


def register_fixture(width=8):
    name = "shift-register-bus.json" if width == 8 else "shift-register-bus-16.json"
    path = Path(__file__).resolve().parents[2] / "examples/kicad" / name
    return CircuitDesign.from_dict(json.loads(path.read_text(encoding="utf-8")))


class KiCadContractTest(unittest.TestCase):
    def test_bridge_part_numbers_pin_order_and_land_patterns(self):
        parts = {
            "OPA4192ID": ("OPA4192ID", "D0014A", "OUTA -INA +INA V+ +INB -INB OUTB OUTC -INC +INC V- +IND -IND OUTD"),
            "MCP3201-CI/SN": ("MCP3201-CI_SN", "SOIC8_SN", "VREF IN+ IN- VSS ~{CS}/SHDN DOUT CLK VDD"),
            "OPA4192IDR": ("OPA4192IDR", "D0014A", "OUTA -INA +INA V+ +INB -INB OUTB OUTC -INC +INC V- +IND -IND OUTD"),
            "OPA2192ID": ("OPA2192ID", "D0008A", "OUTA -INA +INA V- +INB -INB OUTB V+"),
            "MCP3201-BI/SN": ("MCP3201-BI_SN", "SOIC8_SN", "VREF IN+ IN- VSS ~{CS}/SHDN DOUT CLK VDD"),
            "MCP3202-CI/SN": ("MCP3202-CI_SN", "SOIC8_SN", "~{CS}/SHDN CH0 CH1 VSS DIN DOUT CLK VDD/VREF"),
            "MCP3202-BI/SN": ("MCP3202-BI_SN", "SOIC8_SN", "~{CS}/SHDN CH0 CH1 VSS DIN DOUT CLK VDD/VREF"),
        }
        for order_code, (symbol_id, footprint, roles) in parts.items():
            signatures = roles.split()
            numbers = [str(i) for i in range(1, len(signatures)+1)]
            ic = CircuitComponent("U1", "IC", tuple("n"+n for n in numbers), model=order_code.lower())
            symbol, value = symbol_value(ic)
            self.assertEqual((symbol.name, value), (symbol_id, order_code))
            self.assertIn(f'(property "Value" "{order_code}"', symbol.definition(embedded=False))
            for version in ("9.0.9", "10.0.8"):
                with self.subTest(part=order_code, version=version):
                    [mapping] = lookup_component_mapping(order_code, "kicad", version)["mappings"]
                    self.assertEqual(mapping["native_name"], "MultisimMCP:"+symbol_id)
                    self.assertEqual(mapping["footprint"], "MultisimMCP:"+footprint)
                    self.assertEqual(mapping["pin_signature"], signatures)
                    self.assertEqual(mapping["pin_numbers"], numbers)
            pattern = PATTERNS[footprint]
            self.assertEqual(len(list(pattern.pads())), len(numbers))
            self.assertEqual((pattern.row_spacing, pattern.pitch, pattern.pad_length, pattern.pad_width),
                             (5.40, 1.27, 1.55, .60))
            with self.assertRaisesRegex(ValueError, "no KiCad symbol"):
                symbol_value(replace(ic, nodes=ic.nodes[:-1]))
        self.assertEqual(lookup_component_mapping("MCP3201-CI/P", "kicad", "10.0.8")["mappings"], [])

    def test_register_part_lookup_and_bus_declarations(self):
        design = register_fixture()
        for part, package in (("SN74HC595DWR", "DW0016A"), ("SN74HC165DBR", "DB0016A")):
            mapping = lookup_component_mapping(part, "kicad", "9.0.9")["mappings"][0]
            self.assertEqual(mapping["footprint"], "MultisimMCP:" + package)
            self.assertEqual(mapping["pin_numbers"], [str(i) for i in range(1, 17)])
        for vectors in (["DATA[7..0]"], ["DATA[0..8]"], ["DATA[0..7]", "DATA[1..4]"],
                        ["data[0..7]"], "DATA[0..7]", ["DATA[0..32]"]):
            with self.subTest(vectors=vectors), self.assertRaises(ValueError):
                KiCadProject(replace(design, annotations={"kicad_buses": vectors}), "invalid")
        typo = replace(design.components[0], model="SN74HC595N")
        with self.assertRaisesRegex(ValueError, "unlisted"):
            KiCadProject(replace(design, components=(typo, *design.components[1:])), "invalid")

    def test_hierarchical_vectors_require_matching_ports_and_ordered_bindings(self):
        design = register_fixture(16)
        project = KiCadProject(design, "registers16")
        root = project.render_sheet("")
        self.assertEqual(root.count('(pin "DATA[0..15]"'), 2)
        for bank in ("writebank", "readbank"):
            sheet = project.render_sheet(bank)
            self.assertEqual(sheet.count('(hierarchical_label "DATA[0..15]"'), 1)
            self.assertEqual(sheet.count("(bus_entry "), 16)
        self.assertEqual(project.nets["/DATA7"], {("U1", "7"), ("U3", "6")})
        self.assertEqual(project.nets["/DATA8"], {("U2", "15"), ("U4", "11")})
        for sheet_buses in (["DATA[0..15]"], {"Missing": ["DATA[0..15]"]}, {"ReadBank": ["DATA[0..16]"]}):
            with self.subTest(declaration=sheet_buses), self.assertRaises(ValueError):
                KiCadProject(replace(design, annotations={**design.annotations, "kicad_sheet_buses": sheet_buses}), "bad")
        writer, reader, *rest = design.components
        swapped = tuple({"DATA7": "DATA8", "DATA8": "DATA7"}.get(n, n) for n in reader.nodes)
        with self.assertRaisesRegex(ValueError, "matching parent lane"):
            bad = replace(design, components=(writer, replace(reader, nodes=swapped), *rest))
            KiCadProject(bad, "bad").render_sheet("")

    def test_offline_generation_is_deterministic_and_preserves_existing_output(self):
        backend = KiCadBackend()
        with TemporaryDirectory() as tmp, patch("multisim_mcp.kicad_backend.resolve_kicad_cli") as cli:
            target = Path(tmp) / "first"
            design = load_ladder()
            options = {"verify": False, "render_image": False}
            first = backend.create_schematic(request(design, target, **options))
            second = backend.create_schematic(request(design, Path(tmp) / "second", **options))
            self.assertTrue(first.success)
            self.assertFalse(first.payload["native_verified"])
            self.assertEqual(first.payload["sheet_files"], 3)
            self.assertEqual([a.sha256 for a in first.artifacts.artifacts], [a.sha256 for a in second.artifacts.artifacts])
            self.assertEqual(len(list(target.glob("*.kicad_sch"))), 3)
            for artifact in first.artifacts.artifacts:
                self.assertEqual(hashlib.sha256(Path(artifact.location).read_bytes()).hexdigest(), artifact.sha256)
            with self.assertRaises(FileExistsError):
                backend.create_schematic(request(design, target, **options))
            self.assertFalse((target / "netlist.xml").exists())
            cli.assert_not_called()

    def test_incomplete_design_and_unavailable_versions_leave_no_project(self):
        backend = KiCadBackend()
        good = analog_fixture()
        for design in (replace(good, parameters={"temp": 85}), replace(good, source_netlist="R1 a b 1k"),
                       replace(good, components=(replace(good.components[6], model="1N4007"),)),
                       replace(good, components=(replace(good.components[2], parameters={"tc": 1}),)),
                       replace(good, components=(replace(good.components[0], model="SIN(0 1 1k)"),)),
                       replace(good, nets=(), components=(replace(good.components[0], nodes=("a/b", "0")),)),
                       replace(good, nets=(), components=(CircuitComponent("U1", "OPAMP5", ("a", "b", "out")),))):
            with self.subTest(design=design), TemporaryDirectory() as tmp:
                self.assertEqual(backend.validate_design(design)[0].severity, "error")
                target = Path(tmp) / "partial"
                with self.assertRaises(ValueError):
                    backend.create_schematic(request(design, target, verify=False, render_image=False))
                self.assertFalse(target.exists())
        with TemporaryDirectory() as tmp, patch.dict(os.environ, {"MULTISIM_MCP_KICAD_CLI": str(Path(tmp)/"absent")}):
            with self.assertRaisesRegex(FileNotFoundError, "9.0.9"):
                KiCadBackend("9.0.9").create_schematic(request(good, Path(tmp) / "partial"))
            self.assertEqual(list(Path(tmp).iterdir()), [])
            self.assertEqual(EdaApplicationService([backend]).compatible_backends(
                BackendCompatibilityRequest(backend_id="kicad", engine_version="11.0.0")), ())
        for name in ("../circuit", "CON", "a.b"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                KiCadProject(good, name)

    def test_repeated_modules_have_local_nets_and_ordered_physical_pins(self):
        project = KiCadProject(load_ladder(), "ladder")
        internal = {net: pins for net, pins in project.nets.items() if net.endswith("/middle")}
        self.assertEqual(len(internal), 34)
        self.assertEqual(len(set.union(*internal.values())), 68)
        self.assertEqual(set(project.components[r]["source"] for r, _ in internal["/XB/X0/middle"]),
                         {"/XB/X0/R1", "/XB/X0/R2"})
        for part, roles, pins in (("2N3904", ["C", "B", "E"], ["3", "2", "1"]),
                                 ("1N4001GP", ["A", "K"], ["2", "1"])):
            for version in ("9.0.9", "10.0.8"):
                record = lookup_component_mapping(part, "kicad", version)["mappings"][0]
                self.assertEqual((record["pin_signature"], record["pin_numbers"]), (roles, pins))
                self.assertEqual(record["status"], "recorded-schematic-pins")
            self.assertEqual(lookup_component_mapping(part, "kicad", "9.0.8")["status"], "version-unlisted")

    def test_readback_detects_wrong_pins_scope_and_duplicate_components_without_a_cli(self):
        project = KiCadProject(CircuitDesign("one", "BJT", (analog_fixture().components[5],)), "one")
        xml = ('<export><design><sheet name="/"/></design><components><comp ref="Q1"><value>2N3904</value>'
               '<libsource lib="MultisimMCP" part="2N3904"/><sheetpath names="/"/></comp></components><nets>'
               '<net name="collector"><node ref="Q1" pin="3"/></net><net name="base"><node ref="Q1" pin="2"/></net>'
               '<net name="0"><node ref="Q1" pin="1"/></net></nets></export>')
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "netlist.xml"
            path.write_text(xml)
            self.assertTrue(verify_native_netlist(project, path)["matched"])
            for before, after in (('pin="3"', 'pin="2"'), ('name="base"', 'name="collector"'),
                                  ('names="/"', 'names="/fake/"'), ('>2N3904<', '>2N3906<'),
                                  ('</components>', '<comp ref="Q1"/></components>'),
                                  ('<sheet name="/"/>', ''), ('<node ref="Q1" pin="1"/>', '')):
                with self.subTest(change=after):
                    path.write_text(xml.replace(before, after))
                    self.assertFalse(verify_native_netlist(project, path)["matched"])
            path.write_text("<export/>")
            with self.assertRaisesRegex(ValueError, "complete XML"):
                verify_native_netlist(project, path)

    def test_kicad_spice_title_only_accepts_first_line_metadata(self):
        validate_spice_netlist(".title KiCad schematic\nR1 in 0 1k\n.end")
        for text in ("R1 in 0 1k\n.title late", ".title", ".title bad|title", ".title ok\n.unknown"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                validate_spice_netlist(text)

    def test_native_process_failure_does_not_publish_partial_sheets(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "project"
            with patch("multisim_mcp.kicad_backend.resolve_kicad_cli", return_value=(Path("test-cli"), "9.0.9")), \
                 patch("multisim_mcp.kicad_backend.subprocess.run",
                       return_value=subprocess.CompletedProcess([], 4, "", "native export failed")):
                with self.assertRaisesRegex(RuntimeError, "native export failed"):
                    KiCadBackend().create_schematic(request(analog_fixture(), target))
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_concurrent_exports_publish_one_complete_project(self):
        backend = KiCadBackend()
        with TemporaryDirectory() as tmp, ThreadPoolExecutor(max_workers=2) as workers:
            target = Path(tmp) / "project"
            req = request(load_ladder(), target, verify=False, render_image=False)
            outcomes = [workers.submit(backend.create_schematic, req) for _ in range(2)]
            completed = [job.result() for job in outcomes if job.exception() is None]
            self.assertEqual(len(completed), 1)
            self.assertIsInstance(next(job.exception() for job in outcomes if job.exception()), OSError)
            self.assertEqual({p.name for p in target.iterdir()}, {a.name for a in completed[0].artifacts.artifacts})


class KiCadNativeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            _, cls.version = resolve_kicad_cli()
        except FileNotFoundError as exc:
            raise unittest.SkipTest(str(exc)) from exc

    def test_native_mixed_signal_order_codes(self):
        # Physical connection signatures are independent of the symbol implementation.
        # Positive and negative rails have distinct nets; every signal has a unique load.
        parts = [CircuitComponent("V1", "V", ("supply", "0"), model="DC 5", annotations={"kicad_power_source": True})]
        order_codes = (("OPA2192ID", 8, (8,), 4), ("OPA4192IDR", 14, (4,), 11),
                       ("MCP3201-BI/SN", 8, (1, 8), 4), ("MCP3202-CI/SN", 8, (8,), 4),
                       ("MCP3202-BI/SN", 8, (8,), 4))
        for n, (code, count, supplies, ground) in enumerate(order_codes, 1):
            nodes = []
            for pin in range(1, count + 1):
                node = "supply" if pin in supplies else "0" if pin == ground else f"sig{n}p{pin}"
                nodes.append(node)
                if node.startswith("sig"):
                    parts.append(CircuitComponent(f"R{n * 100 + pin}", "R", (node, "0"), value="10k"))
            parts.append(CircuitComponent(f"U{n}", "IC", tuple(nodes), model=code))
        design = CircuitDesign("pinbench", "Package and netlist readback", tuple(parts))
        with TemporaryDirectory() as tmp:
            result = KiCadBackend(self.version).create_schematic(request(design, Path(tmp)/"bench"))
            self.assertTrue(result.success, result.to_dict()["payload"])
            self.assertTrue(result.payload["native_verified"])
            self.assertEqual(result.payload["footprint_pads"], {"D0008A": 8, "D0014A": 14, "SOIC8_SN": 8})
            self.assertEqual(result.payload["erc_violations"], {})

    def test_native_netlist_erc_bom_and_sheet_scopes(self):
        for design, counts in ((analog_fixture(), (1, 8, 5, 17)), (load_ladder(), (37, 69, 69, 138))):
            with self.subTest(design=design.design_id), TemporaryDirectory() as tmp:
                target = Path(tmp) / "project"
                result = KiCadBackend(self.version).create_schematic(request(design, target))
                report = result.to_dict()["payload"]
                self.assertTrue(result.success, report)
                self.assertTrue(report["native_verified"])
                self.assertEqual(report["erc_violations"], {})
                self.assertEqual(tuple(report["topology"][k] for k in ("sheet_instances", "components", "nets", "pins")), counts)
                self.assertTrue((target / "schematic.pdf").read_bytes().startswith(b"%PDF"))
                with (target / "bom.csv").open(encoding="utf-8-sig", newline="") as bom:
                    self.assertEqual(len(list(csv.DictReader(bom))), counts[1])
                xml = ET.parse(target / "netlist.xml")
                pins = {n.get("name"): {(p.get("ref"), p.get("pin")) for p in n.findall("node")}
                        for n in xml.findall("nets/net")}
                if design.schema_version == 1:
                    for name, endpoint in (("collector", ("Q1", "3")), ("base", ("Q1", "2")),
                                           ("0", ("Q1", "1")), ("out", ("D1", "2")), ("collector", ("D1", "1"))):
                        self.assertIn(endpoint, pins[name])
                else:
                    origins = json.loads((target / "verification.json").read_text(encoding="utf-8"))["source_components"]
                    expected = {(f"/{bank}/X{i}/R1", "2", f"/{bank}/X{i}/R2", "1")
                                for bank in ("XA", "XB") for i in range(17)}
                    observed = set()
                    for net, endpoints in pins.items():
                        if net.endswith("/middle"):
                            pair = sorted((origins[ref]["source"], pin) for ref, pin in endpoints)
                            observed.add((*pair[0], *pair[1]))
                    self.assertEqual(observed, expected)

    def test_dangling_hierarchical_port_keeps_erc_diagnostics(self):
        c = CircuitComponent
        cell = CircuitModule("cell", ("a", "unused"), (c("R1", "R", ("a", "0"), value="1k"),))
        design = CircuitDesign("open", "Unused port", schema_version=2, modules=(cell,), components=(
            c("V1", "V", ("vin", "0"), value="10"), c("X1", "X", ("vin", "0"), model="cell")))
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "open"
            result = KiCadBackend(self.version).create_schematic(request(design, target, render_image=False))
            self.assertFalse(result.success)
            self.assertTrue(result.payload["topology"]["matched"])
            self.assertGreater(result.payload["erc_violations"]["error"], 0)
            self.assertFalse(result.payload["native_verified"])
            self.assertTrue((target / "erc.json").is_file())

    def test_native_register_bus_and_package_readback(self):
        design = register_fixture()
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "project"
            result = KiCadBackend(self.version).create_schematic(request(design, target))
            self.assertTrue(result.success, result.to_dict()["payload"])
            self.assertEqual(result.payload["footprint_pads"], {"DB0016A": 16, "DW0016A": 16})
            self.assertEqual(result.payload["topology"]["pins"], 52)
            self.assertEqual(result.payload["erc_violations"], {})
            doc = ET.parse(target / "netlist.xml")
            for i, (send, receive) in enumerate(zip((15,1,2,3,4,5,6,7), (11,12,13,14,3,4,5,6))):
                nodes = doc.findall(f"nets/net[@name='/DATA{i}']/node")
                self.assertEqual({(x.get("ref"), x.get("pin")) for x in nodes},
                                 {("U1", str(send)), ("U2", str(receive))})
            for ref, package, xy in (("U1", "DW0016A", (-4.65, -4.445)), ("U2", "DB0016A", (-3.5, -2.275))):
                self.assertEqual(doc.findtext(f"components/comp[@ref='{ref}']/footprint"), f"MultisimMCP:{package}")
                fp = target / "circuit-footprints.pretty" / (package + ".kicad_mod")
                data = fp.read_text(encoding="utf-8")
                self.assertIn(f'(pad "1" smd roundrect (at {xy[0]} {xy[1]})', data)
                self.assertEqual(PATTERNS[package].verify_resaved(fp), 16)
                fp.write_text(data.replace('(pad "1" smd', '(pad "16" smd'), encoding="utf-8")
                with self.assertRaises(ValueError):
                    PATTERNS[package].verify_resaved(fp)
            # A different package with 16 pads must still fail footprint identity.
            doc.find("components/comp[@ref='U1']/footprint").text = "MultisimMCP:DB0016A"
            doc.write(target / "changed.xml")
            self.assertFalse(verify_native_netlist(KiCadProject(design, design.design_id), target / "changed.xml")["matched"])

    def test_native_erc_rejects_wrong_vector_even_with_named_member_wires(self):
        original = KiCadProject.render_sheet

        def changed(project, scope):
            return original(project, scope).replace('(label "DATA[0..7]"', '(label "WRONG[0..7]"')

        with TemporaryDirectory() as tmp, patch.object(KiCadProject, "render_sheet", changed):
            target = Path(tmp) / "broken"
            result = KiCadBackend(self.version).create_schematic(request(register_fixture(), target, render_image=False))
            self.assertFalse(result.success)
            erc = json.loads((target / "erc.json").read_text(encoding="utf-8"))
            self.assertIn("net_not_bus_member", {v["type"] for s in erc["sheets"] for v in s["violations"]})

    def test_native_cross_sheet_register_chain_through_public_export(self):
        from multisim_mcp.server import export_kicad_schematic

        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "chain"
            result = export_kicad_schematic(register_fixture(16).to_dict(), str(target), "chain",
                                            engine_version=self.version, render_pdf=False)
            report = result["payload"]
            self.assertTrue(result["success"], report)
            self.assertTrue(report["native_verified"])
            self.assertEqual(report["erc_violations"], {})
            self.assertEqual(tuple(report["topology"][k] for k in ("sheet_instances", "components", "nets", "pins")),
                             (3, 17, 29, 90))
            doc = ET.parse(target / "netlist.xml")
            nets = {n.get("name"): {(p.get("ref"), p.get("pin")) for p in n.findall("node")}
                    for n in doc.findall("nets/net")}
            for bit in range(16):
                bank, lane = divmod(bit, 8)
                self.assertEqual(nets[f"/DATA{bit}"], {
                    (f"U{1+bank}", str((15, 1, 2, 3, 4, 5, 6, 7)[lane])),
                    (f"U{3+bank}", str((11, 12, 13, 14, 3, 4, 5, 6)[lane])),
                })
            self.assertEqual(nets["/XWRITE/write_next"], {("U1", "9"), ("U2", "14")})
            self.assertEqual(nets["/XREAD/read_next"], {("U3", "9"), ("U4", "10")})

    @unittest.skipUnless(resolve_ngspice_executable(required=False), "ngspice is not installed")
    def test_native_ladder_spice_satisfies_all_node_voltages(self):
        from multisim_mcp import server
        from multisim_mcp.spice_raw import parse_raw

        with TemporaryDirectory() as tmp:
            project = Path(tmp) / "project"
            deck = Path(tmp) / "ladder.cir"
            KiCadBackend().create_schematic(request(load_ladder(), project, verify=False, render_image=False))
            executable, _ = resolve_kicad_cli(self.version)
            subprocess.run([str(executable), "sch", "export", "netlist", "--format", "spice", "-o", str(deck),
                            str(project / "ladder.kicad_sch")], capture_output=True, check=True, timeout=60,
                           env={**os.environ, "KICAD_CONFIG_HOME": str(Path(tmp) / "config")})
            run = server.run_spice_netlist(deck.read_text(encoding="utf-8"), "op",
                                          output_dir=str(Path(tmp) / "op"), backend="ngspice")
            self.assertTrue(run["success"], run)
            raw = parse_raw(run["raw"])
            result = dict(zip(map(str.casefold, raw["columns"]), raw["rows"][0]))
            expected = {"vin": 10.0, **{f"n{i}": 10 * (34 - i) / 34 for i in range(1, 34)}}
            for bank, offset in (("xa", 0), ("xb", 17)):
                for i in range(17):
                    expected[f"/{bank}/x{i}/middle"] = 10 * (67 - 2 * (offset + i)) / 68
            self.assertEqual({k for k in result if k.startswith("v(")}, {f"v({n})" for n in expected})
            for name, voltage in expected.items():
                self.assertAlmostEqual(result[f"v({name})"], voltage, delta=1e-8, msg=name)
            self.assertAlmostEqual(result["i(v1)"], -10/68000, delta=1e-10)
