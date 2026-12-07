"""Read native artifacts for the reference adapters."""

from __future__ import annotations

from pathlib import Path
import re
from xml.etree import ElementTree as ET

from ..eda_core import CircuitDesign
from ..gnucap_backend import GnucapBackend, read_gnucap_op
from ..kicad_schematic import project_uuid
from ..spice_raw import parse_raw


def read_op(raw_path: Path, *, gnucap_version: str | None = None) -> dict:
    if gnucap_version is None:
        raw = parse_raw(str(raw_path))
    else:
        raw = read_gnucap_op(raw_path)
        if raw["header"]["engine_version"] != gnucap_version:
            raise ValueError("GNUCAP version in the native transcript differs from the report")
    if (raw["header"]["plotname"].strip().casefold() not in {"operating point", "dc operating point"}
            or raw["n_points"] != 1 or raw["value_representation"] != "real"
            or "real" not in raw["header"].get("flags", "").casefold().split()):
        raise ValueError("Expected one real DC operating point in the native raw file")

    voltages = {}
    for variable, value in zip(raw["variables"], raw["rows"][0]):
        # Multisim's variable name is an internal index; its plot label is the circuit node.
        match = re.fullmatch(r"v\((n[0-9]+)\)", variable["plot"].casefold())
        if match:
            name = match.group(1)
            if variable["type"].casefold() != "voltage" or name in voltages:
                raise ValueError(f"{name}: expected one native voltage column")
            voltages[name] = {"value": value, "unit": "V"}
    return {"voltages": voltages}


def read_kicad(xml_path: Path, design: CircuitDesign) -> dict:
    # The symbol UUID identifies the local R1/R2 in each repeated sheet. KiCad's
    # sheetpath supplies the instance, even when native references are renumbered.
    scopes = {"": design.components, **{m.name.casefold(): m.components for m in design.modules}}
    local_refs = {project_uuid(design.design_id, "item", scope, part.refdes): part.refdes
                  for scope, parts in scopes.items() for part in parts if part.kind != "X"}
    root = ET.parse(xml_path).getroot()
    sheets = [sheet.attrib["name"] for sheet in root.findall("design/sheet")]
    origins = {}
    for component in root.findall("components/comp"):
        ref = component.attrib["ref"]
        local = local_refs.get(component.findtext("tstamps"))
        sheet = component.find("sheetpath")
        if not local or sheet is None or ref in origins:
            raise ValueError(f"{ref}: missing symbol identity, missing sheet path or repeated reference")
        origins[ref] = sheet.attrib["names"] + local

    nets = {}
    for net in root.findall("nets/net"):
        name = net.attrib["name"]
        name = name if name == "0" or name.startswith("/") else "/" + name
        if name in nets:
            raise ValueError(f"Duplicate native net {name}")
        nets[name] = [[origins[node.attrib["ref"]], node.attrib["pin"]] for node in net.findall("node")]
    return {"sheets": sheets, "components": list(origins.values()), "nets": nets}


def probe_solver_version(backend: str) -> str | None:
    from ..ngspice_backend import NgspiceBackend
    from ..spice_provenance import parse_solver_version

    if backend == "gnucap":
        return GnucapBackend().probe_version()
    if backend == "ltspice":
        from ..ltspice_backend import LtspiceBackend
        return LtspiceBackend().probe_version()
    if backend == "ngspice":
        return parse_solver_version(backend, NgspiceBackend().probe_runtime()["version"])[0]
    if backend == "multisim":
        from .. import server
        return parse_solver_version(backend, server.client.connect()["version"])[0]
    raise ValueError(f"Unknown simulation backend {backend!r}")


def run_native(backend: str, design: CircuitDesign, target: Path, required_version: str | None):
    from .. import server

    if backend == "kicad":
        result = server.export_kicad_schematic(design.to_dict(), str(target), design.design_id,
                                               verify=True, engine_version=required_version)
        if not result["success"] or not result["payload"]["native_verified"]:
            raise ValueError(f"KiCad native verification failed: {result['diagnostics']}")
        version = result["payload"]["engine_version"]
        artifact = target / "netlist.xml"
        operation, observed = "connectivity", read_kicad(artifact, design)
        negative = {"operation": "simulate"}
    else:
        version = probe_solver_version(backend)
        if backend == "multisim":
            negative = {"operation": "simulate", "analysis": "op", "required_platform": "linux"}
        elif backend in ("gnucap", "ltspice"):
            negative = {"operation": "simulate", "analysis": "tran"}
        else:
            negative = {"operation": "schematic"}
        if not version or (required_version is not None and version != required_version):
            raise ValueError(f"{backend}: observed engine version {version!r}, requested {required_version!r}")
        result = server.run_spice_netlist(design.to_dict(), "op", output_dir=str(target),
                                          backend=backend, engine_version=version)
        if not result["success"]:
            raise ValueError(f"{backend} OP failed: {result.get('error') or result.get('diagnostics')}")
        # Multisim also returns its private working path. Read the published copy.
        artifact = Path(result["native_output"]) if backend == "gnucap" else target / "result.raw"
        if backend == "ltspice":
            artifact = Path(result["raw"])
        operation, observed = "op", read_op(artifact, gnucap_version=version if backend == "gnucap" else None)

    request = {"backend_id": backend, "engine_version": version, "design_schema_version": design.schema_version,
               **negative}
    selection = server.runtime_status(backend_requirements=request)["backend_selection"]
    if selection["selected"] is not None:
        raise ValueError(f"{backend} accepted an unsupported request: {request}")
    diagnostics = selection["diagnostics"].get(backend, [])
    if len(diagnostics) != 1:
        raise ValueError(f"{backend}: expected a single capability mismatch, received {diagnostics}")
    return version, operation, artifact, observed, {"request": request, "diagnostic": diagnostics[0]}
