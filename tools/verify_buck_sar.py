"""Revise the fixed 5 V example on a copy and replay its measured feed geometry."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import tempfile
import xml.etree.ElementTree as ET

from multisim_mcp import buck_design
from multisim_mcp.analog_board_checks import verify_board
from multisim_mcp.board_revisions import kicad_environment
from multisim_mcp.bridge_hardware import Part
from multisim_mcp.kicad_backend import resolve_kicad_cli
from verify_thermal_sar import EXAMPLES, IC as BASE_IC, PARTS as BASE_PARTS

IC = {**BASE_IC, "U4": ("SW", "MODE", "FB", "EN", "VIN", "GND", "EP")}
PARTS = {
    **BASE_PARTS,
    "J1": Part("Host_1x08", ("v5", *BASE_PARTS["J1"].nets[1:]), "Host_1x08_P2.54"),
    "U4": Part("TPS62290DRVR", ("sw", "v5", "fb", "v5", "v5", "0", "0"), "DRV0006D"),
    "L1": Part("2.2uH", ("sw", "vbuck"), "Inductor_3030"),
    "C6": Part("4.7u", ("0", "v5")),
    "C7": Part("10u", ("vbuck", "0")),
    "C8": Part("22p", ("fb", "vbuck")),
    "R9": Part("10m", ("vin", "vbuck")),
    "R10": Part("57.6k", ("fb", "vbuck")),
    "R11": Part("10k", ("fb", "0")),
}


def feed(path, temperature=65):
    """Extract the top-layer R9.1 -> C1.1 -> U3.1 chain, excluding U3.3."""
    root = ET.parse(path)
    for element in root.iter():
        element.tag = element.tag.split("}")[-1]
    if root.find(".//DictionaryStandard").get("units") != "MILLIMETER":
        raise ValueError("feed units")
    graph, pads = {}, {}
    for layer in root.findall(".//Step/LayerFeature"):
        for group in layer.findall("Set[@net='vin']"):
            lines = group.findall("Features/UserSpecial/Line")
            if (lines and layer.get("layerRef") != "F.Cu") or any(
                    x.tag != "Line" for x in group.findall("Features/UserSpecial/*")):
                raise ValueError("Only straight F.Cu feed segments are supported")
            for pad in group.findall("Pad"):
                pin, loc = pad.find("PinRef"), pad.find("Location")
                if pin is None or layer.get("layerRef") != "F.Cu":
                    raise ValueError("Unexpected via or layer on vin")
                pads[pin.get("componentRef")+"."+pin.get("pin")] = tuple(float(loc.get(k)) for k in "xy")
            for line in lines:
                start, end = [tuple(float(line.get(side+k)) for k in "XY") for side in ("start", "end")]
                width = float(line.find("LineDesc").get("lineWidth"))
                if start == end or not .14 <= width <= 1 or end in graph.get(start, {}):
                    raise ValueError("Invalid or duplicate feed segment")
                graph.setdefault(start, {})[end] = width
                graph.setdefault(end, {})[start] = width
    if set(pads) != {"R9.1", "C1.1", "U3.1", "U3.3"}:
        raise ValueError("Wrong vin pins")
    a, b = pads["R9.1"], pads["U3.1"]
    if not set(pads.values()) <= set(graph) or len(set(pads.values())) != 4:
        raise ValueError("Missing feed connection")
    if sum(map(len, graph.values())) != 2*(len(graph)-1):
        raise ValueError("Unexpected parallel or broken feed path")
    paths = {a: []}
    queue = [a]
    for u in queue:
        for v, width in sorted(graph.get(u, {}).items()):
            if v not in paths:
                paths[v] = paths[u]+[(u, v, width)]
                queue.append(v)
    if (paths.keys() != graph.keys() or not set(pads.values()) <= paths.keys()
            or pads["C1.1"] not in {u for u, _, _ in paths[b]}):
        raise ValueError("Broken vin path or missing LDO decoupling tap")
    # 35 um copper assumption. Sum straight segment partial self inductances,
    # without return-plane or mutual terms. Do not report extracted impedance.
    thick = .035
    rho = .01724*(1+.00393*(temperature-20))
    length = resistance = inductance = 0.
    for start, end, width in paths[b]:
        mm = math.dist(start, end)
        length += mm
        resistance += rho*mm/(width*thick)
        ratio = mm/(width+thick)
        inductance += .2*mm*(math.log(2*ratio)+.5+.2235/ratio)
    if not 0 < length < 60 or not 0 < inductance <= 50:
        raise ValueError("Feed geometry outside the example")
    return dict(length_mm=round(length, 6), copper_um=35, temperature_c=temperature,
                path_mohm=round(resistance, 6), path_nh=round(inductance, 6), segments=paths[b])


def revise(folder, candidate):
    """Change only the approved load filter, damping, divider and feed on this copy."""
    buck_design.validate(candidate)
    cfg = candidate["architecture"]
    if cfg["ldos"] != ["TLV73333PDBVR"] or any(len(cfg[key]) != 1 for key in buck_design.CHOICES):
        raise ValueError("Board requires a single DBV733 configuration")
    values = {"R9": "220m" if cfg["damping_ohm"] == [.22] else "10m",
              "R10": f"{cfg['upper_ohm'][0]/1000:g}k"}
    if cfg["filter_id"] == ["fast"]:
        values.update(L1="1.5uH", C7="4.7u")
    parts = dict(PARTS)
    for ext in ("sch", "pcb"):
        file = folder/("rail.kicad_"+ext)
        text = file.read_text(encoding="utf8")
        for ref, value in values.items():
            old = PARTS[ref]
            pattern = rf'(\(property "Reference" "{ref}"(?:(?!\(property "Reference").)*?\(property "Value" "){re.escape(old.value)}"'
            text, count = re.subn(pattern, lambda m: m[1]+value+'"', text, flags=re.S)
            if count != 1:
                raise ValueError(f"Unexpected {ref} in {ext}")
            parts[ref] = Part(value, old.nets, old.footprint)
        if ext == "pcb":
            net, = set(re.findall(r'\(net (\d+) "vin"\)', text))
            pattern = rf'(\(segment\s+\(start [^)]+\)\s+\(end [^)]+\)\s+\(width )0\.16(?=\)\s+\(layer "F.Cu"\)\s+\(net {net}\))'
            text, count = re.subn(pattern, lambda m: m[1]+"0.45", text)
            if count != 5:
                raise ValueError("Unexpected feed copper in reference copy")
        file.write_text(text, encoding="utf8")
    return parts


def inspect(folder, parts, majors):
    readings = {}
    for major in majors:
        cli, version = resolve_kicad_cli(required_major=major)
        stage = folder/("kicad"+str(major))
        stage.mkdir()
        with tempfile.TemporaryDirectory(dir=stage) as work:
            project = Path(work)/"project"
            shutil.copytree(folder/"project", project)
            result = verify_board(cli, kicad_environment(Path(work), version), stage, project/"rail.kicad_sch",
                                  project/"rail.kicad_pcb", parts, IC)
        result["feed"] = feed(stage/"fabrication.xml")
        readings[version] = result
        (stage/"board.json").write_text(json.dumps(result, indent=2), encoding="utf8")
    first = next(iter(readings.values()))
    if any(other != first for other in readings.values()):
        raise ValueError("KiCad versions disagree on fabrication or geometry")
    return dict(kicad=list(readings), feed=first["feed"], components=first["components"], pads=first["pads"])


def prepare(example, candidate, output, majors):
    buck_design.validate(candidate)
    a = example["architecture"]
    locked = candidate["architecture"]
    expected = dict(example, architecture=dict(a, **{k: locked[k] for k in buck_design.CHOICES}))
    if expected != candidate or any(not set(locked[k]) <= set(a[k]) for k in buck_design.CHOICES):
        raise ValueError("Calibration, limits or fixed inputs differ from this board")
    output.mkdir(parents=True, exist_ok=False)
    cases = {}
    for revision in ("before", "after"):
        folder = output/revision
        project = folder/"project"
        shutil.copytree(EXAMPLES/"buck-sar/project", project)
        if revision == "after":
            parts = revise(project, candidate)
            arch = dict(locked)
        else:
            parts = PARTS
            arch = dict(a, upper_ohm=[57600], damping_ohm=[.01], filter_id=["standard"], ldos=["TLV73333PDBVR"])
        case = cases[revision] = inspect(folder, parts, majors)
        case["sha256"] = {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in project.glob("rail.*")}
        arch.update({k: case["feed"][k] for k in ("path_mohm", "path_nh")})
        model = dict(example, architecture=arch)
        buck_design.validate(model)
        (folder/"input.json").write_text(json.dumps(model, indent=2), encoding="utf8")
        (folder/"bom.csv").write_text("Reference,Value,Footprint,Pin_nets\n"+"".join(
            f"{ref},{p.value},{p.footprint},{' '.join(p.nets)}\n" for ref, p in parts.items()), encoding="utf8")
    return cases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path, nargs="?", help="Optional locked candidate. Omit for automatic selection.")
    parser.add_argument("output", type=Path)
    parser.add_argument("--major", type=int, nargs="+", choices=[9, 10], required=True)
    parser.add_argument("--timeout", type=int, default=600)
    args = parser.parse_args()
    output = args.output.resolve()
    example = json.loads((EXAMPLES/"rail-sar-buck.json").read_bytes())
    if output.exists():
        raise FileExistsError(output)
    if args.candidate is None:
        selection = output.with_name(output.name+"-selection")
        result = buck_design.verify(example, str(selection), timeout=args.timeout)
        if not result.get("steady_state_passed"):
            raise ValueError(f"No supported candidate. See {selection}")
        args.candidate = Path(result["candidate"])
    candidate = json.loads(args.candidate.read_bytes())
    cases = prepare(example, candidate, output, sorted(set(args.major)))
    for revision, case in cases.items():
        folder = output/revision
        model = json.loads((folder/"input.json").read_bytes())
        case["simulation"] = buck_design.verify(model, str(folder/"simulation"), timeout=args.timeout)
        evidence = json.loads((folder/"simulation/evidence.json").read_bytes())
        # Compare the same host endpoint, stimulus, precharge, and solver grid.
        for row in evidence["trials"]:
            if row.get("passes") and row["passes"][0] and row["passes"][0][0]["points"]:
                corner = row["passes"][0][0]
                point = corner["points"][0]
                sample = point["runs"]["low"]
                case["matched_point"] = dict(source_v=corner["source_v"], input_v=point["input_v"],
                    preload="low", step_ns=5, code_shift_lsb=sample["code_shift_lsb"],
                    rail_pp_mv=sample["switching"]["rail_pp_mv"])
    (output/"comparison.json").write_text(json.dumps(cases, indent=2), encoding="utf8")
    print(json.dumps({k: dict(mohm=v["feed"]["path_mohm"], nh=v["feed"]["path_nh"],
                              verdict=v["simulation"]["verdict"]) for k, v in cases.items()}))
    if not cases["after"]["simulation"].get("steady_state_passed"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
