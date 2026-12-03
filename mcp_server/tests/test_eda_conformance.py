"""Regressions that a solver value, graph count or self-reported pass could miss."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from multisim_mcp.conformance import ABS_TOL_V, VOLTAGES, design_sha256, load_ladder, verify_observation
from multisim_mcp.conformance.__main__ import check
from multisim_mcp.conformance.native import read_kicad, read_op
from multisim_mcp.kicad_schematic import KiCadProject, project_uuid


def report(operation, observed):
    supported, rejected = ("schematic", "simulate") if operation == "connectivity" else ("simulate", "schematic")
    return {
        "schema_version": 1, "backend": "candidate", "engine_version": "1.2",
        "design_sha256": design_sha256(load_ladder()), "operation": operation, "observed": observed,
        "unsupported": {
            "request": {"backend_id": "candidate", "engine_version": "1.2",
                        "design_schema_version": 2, "operation": rejected},
            "diagnostic": {"severity": "error", "code": "operation-unsupported", "message": "Unsupported operation",
                           "details": {"requested": rejected, "supported": ["validate", supported]}},
        },
    }


def raw_text(offset=0.0):
    variables = [f"{i} n{i + 1} voltage V({node.upper()})" for i, node in enumerate(VOLTAGES)]
    values = [str(value + offset) for value in VOLTAGES.values()]
    return "\n".join(["Title: Ladder", "Plotname: DC Operating Point", "Flags: real",
                      "No. Variables: 33", "No. Points: 1", "Variables:", *variables,
                      "Values:", "0 " + values[0], *values[1:]])


class LadderConformanceTest(unittest.TestCase):
    def test_named_voltage_units_tolerance_and_input_identity(self):
        valid = report("op", {"voltages": {n: {"value": v, "unit": "V"} for n, v in VOLTAGES.items()}})
        self.assertEqual(verify_observation(valid)["midpoint_v"], 5)
        for reading in ({"value": 5.0, "unit": "mV"}, {"value": float("nan"), "unit": "V"},
                        {"value": True, "unit": "V"}, {"value": 5.0 + 2 * ABS_TOL_V, "unit": "V"}):
            bad = deepcopy(valid)
            bad["observed"]["voltages"]["n17"] = reading
            with self.subTest(reading=reading), self.assertRaisesRegex(ValueError, "n17"):
                verify_observation(bad)
        del valid["observed"]["voltages"]["n17"]
        with self.assertRaisesRegex(ValueError, "missing.*n17"):
            verify_observation(valid)
        with self.assertRaisesRegex(ValueError, "design_sha256"):
            verify_observation({**valid, "design_sha256": "0" * 64})

    def test_rejection_is_from_the_same_profile_and_matches_the_request(self):
        valid = report("op", {"voltages": {n: {"value": v, "unit": "V"} for n, v in VOLTAGES.items()}})
        for field, value in (("backend_id", "other"), ("engine_version", "9"), ("operation", "simulate")):
            bad = deepcopy(valid)
            bad["unsupported"]["request"][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                verify_observation(bad)
        valid["unsupported"]["diagnostic"]["details"]["supported"] = ["schematic"]
        with self.assertRaisesRegex(ValueError, "disagree"):
            verify_observation(valid)

    def test_native_column_identity_and_units(self):
        text = raw_text()
        with TemporaryDirectory() as tmp:
            raw = Path(tmp) / "result.raw"
            for invalid, message in ((text.replace("V(N2)", "V(N1)"), "n1"),
                                     (text.replace("voltage V(N2)", "current V(N2)"), "n2"),
                                     (text.replace("DC Operating Point", "Transient Analysis"), "operating point")):
                raw.write_text(invalid, encoding="utf-8")
                with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                    read_op(raw)

    def test_fourth_solver_evidence_is_replayed_and_compared(self):
        with TemporaryDirectory() as tmp:
            paths = []
            for i, offset in enumerate((0.75 * ABS_TOL_V, -0.75 * ABS_TOL_V)):
                raw = Path(tmp) / f"op{i}.raw"
                raw.write_text(raw_text(offset), encoding="utf-8")
                data = report("op", read_op(raw))
                data["artifact"] = {"format": "spice3-ascii", "path": raw.name,
                                    "sha256": hashlib.sha256(raw.read_bytes()).hexdigest()}
                path = Path(tmp) / f"report{i}.json"
                path.write_text(json.dumps(data), encoding="utf-8")
                self.assertEqual(check([path])["reports"][0]["nodes"], 33)
                paths.append(path)
            with self.assertRaisesRegex(ValueError, "solver spread"):
                check(paths)
            data["observed"]["voltages"]["n17"]["value"] = 5
            path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "differ from the native"):
                check([path])
            raw.write_text(raw_text(), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                check([path])

    def test_kicad_annotation_is_independent_of_sheet_and_local_symbol_identity(self):
        design = load_ladder()
        uid = project_uuid(design.design_id, "item", "cell", "R2")
        xml = f'''<export><design><sheet name="/XB/X0/"/></design><components>
          <comp ref="R187"><sheetpath names="/XB/X0/"/><tstamps>{uid}</tstamps></comp></components>
          <nets><net name="/n18"><node ref="R187" pin="2"/></net></nets></export>'''
        with TemporaryDirectory() as tmp:
            native = Path(tmp) / "netlist.xml"
            native.write_text(xml, encoding="utf-8")
            observed = read_kicad(native, design)
            self.assertEqual(observed["nets"], {"/n18": [["/XB/X0/R2", "2"]]})
            native.write_text(xml.replace(uid, "unknown"), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "symbol identity"):
                read_kicad(native, design)

    def test_equal_counts_expose_swapped_pins_repeated_scopes_and_wrong_ground(self):
        project = KiCadProject(load_ladder(), "ladder")
        origins = {ref: item["source"] for ref, item in project.components.items()}
        observed = {
            "sheets": [i.sheet_path for group in project.instances.values() for i in group],
            "components": list(origins.values()),
            "nets": {name: sorted([origins[ref], pin] for ref, pin in pins) for name, pins in project.nets.items()},
        }
        valid = report("connectivity", observed)
        self.assertEqual(verify_observation(valid), {"sheets": 37, "components": 69, "nets": 69, "physical_pins": 138})
        for left, right in (("/XA/X0/middle", "/XB/X0/middle"), ("/vin", "0"), ("/n16", "/n18")):
            bad = deepcopy(valid)
            nets = bad["observed"]["nets"]
            nets[left][0], nets[right][0] = nets[right][0], nets[left][0]
            with self.subTest(left=left), self.assertRaisesRegex(ValueError, "physical pins"):
                verify_observation(bad)
        for field in ("sheets", "components"):
            bad = deepcopy(valid)
            bad["observed"][field][0] = bad["observed"][field][1]
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "paths"):
                verify_observation(bad)
