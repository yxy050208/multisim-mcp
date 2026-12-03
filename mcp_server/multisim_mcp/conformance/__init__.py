"""Portable acceptance checks for the hierarchical DC resistor ladder."""

from __future__ import annotations

from collections import Counter
import hashlib
from importlib.resources import files
import json
import math

from ..eda_backend import BackendCompatibilityRequest
from ..eda_core import CircuitDesign


ABS_TOL_V = 5e-6
VOLTAGES = {f"n{i}": 10 * (34 - i) / 34 for i in range(1, 34)}


def load_ladder() -> CircuitDesign:
    resource = files(__package__).joinpath("resistor-ladder.json")
    return CircuitDesign.from_dict(json.loads(resource.read_text(encoding="utf-8")))


def design_sha256(design: CircuitDesign) -> str:
    """Hash the normalized CircuitDesign, independent of file formatting and platform."""
    encoded = json.dumps(design.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _expect_members(label, actual, expected):
    missing = expected - actual
    extra = actual - expected
    if missing or extra:
        raise ValueError(f"{label}: missing {sorted(missing)[:4]}, unexpected {sorted(extra)[:4]}")


def _check_voltages(voltages: dict) -> dict:
    _expect_members("voltage nodes", set(voltages), VOLTAGES.keys())
    errors = {}
    for node, expected in VOLTAGES.items():
        reading = voltages[node]
        value = reading["value"]
        if reading["unit"] != "V" or type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError(f"{node}: expected a finite voltage in V")
        errors[node] = abs(value - expected)
        if errors[node] > ABS_TOL_V:
            raise ValueError(f"{node}: measured {value} V, expected {expected} V within {ABS_TOL_V} V")
    return {"nodes": len(errors), "midpoint_v": voltages["n17"]["value"],
            "max_abs_error_v": max(errors.values()), "abs_tol_v": ABS_TOL_V}


def _check_connectivity(observed: dict) -> dict:
    # Independent of a backend's annotation, port bindings or netlist generator.
    sheets = ["/", "/XA/", "/XB/"]
    components = ["/V1"]
    nets = {"/vin": [("/V1", "1")], "0": [("/V1", "2")]}
    junctions = ["/vin", *(f"/n{i}" for i in range(1, 34)), "0"]
    for i, (left, right) in enumerate(zip(junctions, junctions[1:])):
        bank = "XA" if i < 17 else "XB"
        sheet = f"/{bank}/X{i % 17}/"
        sheets.append(sheet)
        r1, r2 = sheet + "R1", sheet + "R2"
        components.extend((r1, r2))
        nets.setdefault(left, []).append((r1, "1"))
        nets[sheet + "middle"] = [(r1, "2"), (r2, "1")]
        nets.setdefault(right, []).append((r2, "2"))

    _expect_members("sheet paths", Counter(observed["sheets"]), Counter(sheets))
    _expect_members("component paths", Counter(observed["components"]), Counter(components))
    actual = observed["nets"]
    _expect_members("net names", set(actual), set(nets))
    for net, expected in nets.items():
        _expect_members(f"physical pins on {net}", Counter(map(tuple, actual[net])), Counter(expected))
    return {"sheets": len(sheets), "components": len(components), "nets": len(nets),
            "physical_pins": sum(len(pins) for pins in nets.values())}


def verify_observation(report: dict) -> dict:
    """Check one backend's normalized native readback and out-of-capability response."""
    if type(report["schema_version"]) is not int or report["schema_version"] != 1:
        raise ValueError("Unsupported observation schema_version")
    if report["design_sha256"] != design_sha256(load_ladder()):
        raise ValueError("design_sha256 differs from the shared resistor ladder")
    backend = report["backend"]
    version = report["engine_version"]
    if not isinstance(backend, str) or not backend.strip() or not isinstance(version, str) or not version.strip():
        raise ValueError("An observed backend and engine_version are required")
    refusal = report["unsupported"]
    request = BackendCompatibilityRequest.from_dict(refusal["request"])
    diagnostic = refusal["diagnostic"]
    fields = {"operation-unsupported": "operation", "platform-unsupported": "required_platform",
              "analysis-unsupported": "analysis"}
    field = fields.get(diagnostic["code"])
    if (request.backend_id != backend or request.engine_version != version or request.design_schema_version != 2
            or not field or diagnostic["severity"] != "error"
            or not isinstance(diagnostic["message"], str) or not diagnostic["message"].strip()):
        raise ValueError("Expected a diagnostic for this backend's unsupported request")
    requested = getattr(request, field)
    details = diagnostic["details"]
    if (not requested or details["requested"] != requested or not isinstance(details["supported"], list)
            or requested in details["supported"]):
        raise ValueError(f"Unsupported request and {diagnostic['code']} diagnostic disagree")

    operation = report["operation"]
    if field == "operation" and {"op": "simulate", "connectivity": "schematic"}.get(operation) not in details["supported"]:
        raise ValueError("Diagnostic omits the operation reported as successful")
    if operation == "op" and field == "analysis" and "op" not in details["supported"]:
        raise ValueError("Diagnostic omits the measured operating point")
    if operation == "op":
        return _check_voltages(report["observed"]["voltages"])
    if operation == "connectivity":
        return _check_connectivity(report["observed"])
    raise ValueError(f"Unknown ladder acceptance operation {operation!r}")
