"""Verify the routed bridge, physical top-view pad map and negative controls in native KiCad."""
import argparse
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

from hardware import IC_PINS, PROJECT, STEM, read_board_netlist, sha256


def inspect_fabrication(path, parts):
    root = ET.parse(path).getroot()
    for element in root.iter():
        element.tag = element.tag.rsplit("}", 1)[-1]
    step = root.find(".//Step")
    standard = root.find(".//DictionaryStandard")
    if standard.get("units") != "MILLIMETER":
        raise ValueError("Expected millimetres in board fabrication export")
    components = {c.get("refDes"): c for c in step.findall("Component")}
    if components.keys() != parts.keys():
        raise ValueError("IPC-2581 component references differ from the native schematic")
    top = step.find("LayerFeature[@layerRef='F.Cu']")
    pads = {}
    for group in top.findall("Set"):
        for land in group.findall("Pad"):
            pin = land.find("PinRef")
            if pin is None:
                continue
            key = (pin.attrib["componentRef"], int(pin.attrib["pin"]))
            if key in pads:
                raise ValueError(f"Repeated physical pad {key}")
            pads[key] = (group.attrib["net"], land)
    pin_nets = {(r, i): net for r,p in parts.items() for i,net in enumerate(p.nets, 1)}
    if {key: value[0] for key,value in pads.items()} != pin_nets:
        raise ValueError("Physical PCB pad nets disagree with the schematic")
    profiles = {}
    for ref, functions in IC_PINS.items():
        c = components[ref]
        part = parts[ref]
        pkg_ref = c.attrib["packageRef"]
        pkg = step.find(f"Package[@name='{pkg_ref}']")
        if (c.attrib["layerRef"] != "F.Cu" or pkg_ref.rsplit("_", 1)[0] != part.footprint
                or pkg.get("pinOne") != "1" or c.get("part") != f"MultisimMCP_{part.footprint}_{part.value}"):
            raise ValueError(f"{ref}: wrong top-side package, order code or pin-one designation")
        # Manufacturer land patterns, top view. IPC-2581's positive Y points upwards.
        pin_count = len(functions)
        pkg_pins = {int(pin.attrib["number"]): pin for pin in pkg.findall("Pin")}
        if set(pkg_pins) != set(range(1, pin_count + 1)):
            raise ValueError(f"{ref}: incorrect set of package pads")
        origin = c.find("Location")
        transform = c.find("Xform")
        angle = math.radians(float(transform.get("rotation", 0))) if transform is not None else 0.
        if transform is not None and transform.get("mirror", "false") != "false":
            raise ValueError(f"{ref}: package is mirrored")
        half = pin_count // 2
        for number, pin in pkg_pins.items():
            left = number <= half
            x = -2.70 if left else 2.70
            y = ((half-1)/2 - (number-1 if left else pin_count-number)) * 1.27
            land = pads[ref, number][1]
            for item, expected in ((pin, (x, y)), (land, (float(origin.get("x")) + x*math.cos(angle)-y*math.sin(angle),
                                                         float(origin.get("y")) + x*math.sin(angle)+y*math.cos(angle)))):
                loc = item.find("Location")
                if any(not math.isclose(float(loc.get(axis)), target, abs_tol=.001)
                       for axis,target in zip(("x", "y"), expected, strict=True)):
                    raise ValueError(f"{ref}.{number}: wrong pad position for the top-view drawing")
                primitive = item.find("StandardPrimitiveRef").attrib["id"]
                rect = standard.find(f"EntryStandard[@id='{primitive}']/RectRound")
                if rect is None or (float(rect.get("width")), float(rect.get("height"))) != (1.55, .60):
                    raise ValueError(f"{ref}.{number}: wrong copper land dimensions")
                if ref == "U1" and not math.isclose(float(rect.get("radius")), .05, abs_tol=.001):
                    raise ValueError(f"{ref}.{number}: wrong TI copper corner radius")
            if pin.get("type") != "SURFACE":
                raise ValueError(f"{ref}.{number}: expected a surface-mount pad")
        profiles[ref] = {"part": part.value, "package": part.footprint, "pin_count": pin_count,
                         "pitch_mm": 1.27, "row_centers_mm": 5.40, "land_mm": [1.55, .60]}
    layers = {layer.attrib["name"] for layer in root.findall(".//Layer") if layer.get("layerFunction") == "CONDUCTOR"}
    if layers != {"F.Cu", "In1.Cu", "In2.Cu", "B.Cu"}:
        raise ValueError(f"Unexpected copper stackup {layers}")
    for name, net in (("In1.Cu", "0"), ("In2.Cu", "v3v3")):
        features = step.find(f"LayerFeature[@layerRef='{name}']")
        planes = {g.get("net") for g in features.findall("Set") if g.find(".//Contour/Polygon") is not None}
        if planes != {net}:
            raise ValueError(f"{name}: expected filled {net} plane, got {planes}")
    return {"components": len(components), "nets": len(set(pin_nets.values())), "pads": len(pads), "packages": profiles}


def verify(cli, out):
    out.mkdir(parents=True)
    version = subprocess.check_output([cli, "version"], text=True, timeout=15).strip()
    series = ".".join(version.split(".")[:2])
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        proj = work / STEM
        shutil.copytree(PROJECT, proj)
        sch, board = (proj/(STEM+ext) for ext in (".kicad_sch", ".kicad_pcb"))
        config = work/"config"/series
        config.mkdir(parents=True)
        for kind in ("fp", "sym"):
            (config/f"{kind}-lib-table").write_text(f"({kind}_lib_table (version 7))\n", encoding="ascii")
        env = {**os.environ, "KICAD_CONFIG_HOME": str(config.parent), "LC_ALL": "C"}

        def run(*args, expected=0):
            proc = subprocess.run([cli, *args], env=env, timeout=120)
            if proc.returncode != expected:
                raise RuntimeError(f"{args[:2]} exited {proc.returncode}, expected {expected}")

        def drc(name, expected=0, refill=False):
            run("pcb", "drc", "--format", "json", "--severity-all", "--all-track-errors",
                "--schematic-parity", "--exit-code-violations", *(["--refill-zones"] if refill else []),
                "-o", out/name, board, expected=expected)
            return json.loads((out/name).read_text(encoding="utf-8"))

        run("sch", "export", "netlist", "--format", "kicadxml", "-o", out/"netlist.xml", sch)
        parts = read_board_netlist(out/"netlist.xml")
        run("sch", "erc", "--format", "json", "--severity-all", "--exit-code-violations", "-o", out/"erc.json", sch)
        erc = json.loads((out/"erc.json").read_text(encoding="utf-8"))
        if ([sheet["path"] for sheet in erc["sheets"]] != ["/"] or any(sheet["violations"] for sheet in erc["sheets"])
                or erc["kicad_version"] != version):
            raise ValueError("Incomplete or nonempty ERC report")
        reports = [drc("drc.json")]
        if int(version.split(".")[0]) >= 10:
            reports.append(drc("refilled-drc.json", refill=True))
        for good in reports:
            if good["kicad_version"] != version or any(good[k] for k in ("violations", "unconnected_items", "schematic_parity")):
                raise ValueError("Incomplete or nonempty DRC report")
        run("pcb", "export", "ipc2581", "-o", out/"fabrication.xml", board)
        result = inspect_fabrication(out/"fabrication.xml", parts)

        # Change only the ADC-end clock and data labels on the disposable schematic.
        source = sch.read_text(encoding="utf-8")
        swapped = source
        for a,b in (("sclk","SPI_SWAP"), ("dout","sclk"), ("SPI_SWAP","dout")):
            swapped = swapped.replace(f'(global_label "{a}"', f'(global_label "{b}"', 1)
        sch.write_text(swapped, encoding="utf-8")
        run("sch", "export", "netlist", "--format", "kicadxml", "-o", out/"crossed.xml", sch)
        try:
            read_board_netlist(out/"crossed.xml")
        except ValueError as exc:
            if str(exc) != "Wrong physical pin connections: U2.6, U2.7":
                raise
        else:
            raise ValueError("Pin audit missed the ADC clock/data swap")
        crossed = drc("crossed-drc.json", expected=5)["schematic_parity"]
        if len(crossed) != 2 or any(v["type"] != "net_conflict" for v in crossed):
            raise ValueError("Native schematic parity missed the two crossed nets")
        sch.write_text(source, encoding="utf-8")

        source = board.read_text(encoding="utf-8")
        net_id = re.search(r'\(net (\d+) "ain"\)', source).group(1)
        segment = next(m for m in re.finditer(r'(?ms)^\t\(segment\n.*?^\t\)\n', source) if f"(net {net_id})" in m[0])
        board.write_text(source[:segment.start()] + source[segment.end():], encoding="utf-8")
        unconnected = drc("open-drc.json", expected=5)["unconnected_items"]
        if not any("ain" in item["description"] for problem in unconnected for item in problem["items"]):
            raise ValueError("Native DRC missed the ADC input open circuit")

    result.update({"kicad_version": version, "erc_violations": 0, "drc_violations": 0,
                   "unconnected_items": 0, "schematic_parity_issues": 0,
                   "crossed_adc_pins_detected": [6, 7], "adc_input_open_detected": True,
                   "source_sha256": {p.relative_to(PROJECT).as_posix(): sha256(p) for p in sorted(PROJECT.rglob("*"))
                                     if p.is_file() and (p.suffix.startswith(".kicad_") or p.name.endswith("-lib-table"))
                                     and p.suffix != ".kicad_prl"},
                   "export_sha256": {n: sha256(out/n) for n in ("netlist.xml", "fabrication.xml", "erc.json", "drc.json")}})
    (out/"board-result.json").write_text(json.dumps(result, indent=2)+"\n", encoding="utf-8")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new directory for native reports")
    parser.add_argument("--kicad-cli", default="kicad-cli")
    args = parser.parse_args()
    verify(args.kicad_cli, args.output.resolve())
