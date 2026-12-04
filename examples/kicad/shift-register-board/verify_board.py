"""Check the complete editable board and its source-bus wiring with native KiCad."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET

HERE = Path(__file__).resolve().parent
HOST = ["vcc", "0", "serial", "sclk", "latch", "load", "rclk", "q", "qbar"]


class PinMismatch(ValueError):
    def __init__(self, pins):
        self.pins = pins
        super().__init__(f"native netlist differs at physical pins {sorted(pins)}")


def check_netlist(xml, width=8):
    filename = "shift-register-bus.json" if width == 8 else "shift-register-bus-16.json"
    design = json.loads((HERE.parent / filename).read_text(encoding="utf-8"))
    modules = {m["name"]: m for m in design.get("modules", [])}
    sheets = {"/"}
    components, required = {}, {}

    def add(part, sheet, ports):
        ref = part["refdes"]
        if ref in components:
            raise ValueError(f"duplicate fixture reference {ref}")
        value = part.get("value", part.get("model"))
        if ref.startswith("U"):
            package = {"SN74HC595DWR": "DW0016A", "SN74HC165DBR": "DB0016A"}[value]
        elif ref == "J1":
            package = value + "_P2.54"
        else:
            package = "Chip_0805"
        components[ref] = (value, sheet, "MultisimMCP:" + package)
        for pin, node in enumerate(part["nodes"], 1):
            required[ref, pin] = "0" if node == "0" else ports.get(node, sheet + node)

    for part in design["components"]:
        if part["kind"] == "X":
            module = modules[part["model"]]
            ports = dict(zip(module["ports"], (n if n == "0" else "/" + n for n in part["nodes"]), strict=True))
            sheet = f"/{part['refdes']}/"
            sheets.add(sheet)
            for child in module["components"]:
                add(child, sheet, ports)
        elif part["refdes"] != "V1":
            add(part, "/", {})
    header = HOST if width == 8 else [*HOST, "qbar_low"]
    add({"refdes": "J1", "nodes": header, "value": f"Host_1x{len(header):02d}"}, "/", {})
    actual_sheets = [s.get("name") for s in xml.findall("design/sheet")]
    if sorted(actual_sheets) != sorted(sheets):
        raise ValueError(f"unexpected native sheet paths {actual_sheets}")
    parts = xml.findall("components/comp")
    identities = {c.get("ref"): (c.findtext("value"), c.find("sheetpath").get("names"), c.findtext("footprint"))
                  for c in parts}
    if len(parts) != len(components) or identities != components:
        raise ValueError("board component values, footprints or sheet assignments differ from the fixture")

    actual, names = {}, set()
    for net in xml.findall("nets/net"):
        name = net.get("name")
        if not name:
            raise ValueError("empty native net name")
        name = name if name == "0" or name.startswith("/") else "/" + name
        if name in names:
            raise ValueError(f"duplicate native net {name}")
        names.add(name)
        for pin in net.findall("node"):
            key = pin.get("ref"), int(pin.get("pin"))
            if key in actual:
                raise ValueError(f"duplicate native connection at {key}")
            actual[key] = name
    if actual != required:
        raise PinMismatch({pin for pin in required.keys() | actual.keys() if required.get(pin) != actual.get(pin)})
    if names != set(required.values()):
        raise ValueError("unexpected nets without board pads")
    return {"components": len(components), "nets": len(names), "pads": len(actual),
            "sheets": sorted(sheets)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new directory for native JSON and XML reports")
    parser.add_argument("--kicad-cli", default="kicad-cli")
    parser.add_argument("--project", type=Path, default=HERE / "project", help="source project to verify")
    parser.add_argument("--width", type=int, choices=(8, 16), default=8)
    args = parser.parse_args()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    version = subprocess.check_output([args.kicad_cli, "version"], text=True, timeout=15).strip()
    series = ".".join(version.split(".")[:2])
    if series not in {"9.0", "10.0"}:
        raise ValueError(f"unverified KiCad series {series}")

    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        project = work / "project"
        shutil.copytree(args.project, project)
        config = work / "config" / series
        config.mkdir(parents=True)
        for kind in ("sym", "fp"):
            (config / f"{kind}-lib-table").write_text(f"({kind}_lib_table (version 7))\n")
        env = {**os.environ, "KICAD_CONFIG_HOME": str(config.parent), "LC_ALL": "C"}
        stem = "registers" if args.width == 8 else "registers16"
        sch = project / (stem + ".kicad_sch")
        board = project / (stem + ".kicad_pcb")

        def run(*command, expected=0):
            result = subprocess.run([args.kicad_cli, *command], env=env, timeout=120)
            if result.returncode != expected:
                raise RuntimeError(f"{command[:2]} exited {result.returncode}, expected {expected}")

        def drc(report, expected=0):
            run("pcb", "drc", "--format", "json", "--severity-all", "--all-track-errors",
                "--schematic-parity", "--exit-code-violations", "-o", out / report, board,
                expected=expected)
            return json.loads((out / report).read_text(encoding="utf-8"))

        run("sch", "export", "netlist", "--format", "kicadxml", "-o", out / "netlist.xml", sch)
        counts = check_netlist(ET.parse(out / "netlist.xml"), args.width)
        run("sch", "erc", "--format", "json", "--severity-all", "--exit-code-violations",
            "-o", out / "erc.json", sch)
        erc = json.loads((out / "erc.json").read_text(encoding="utf-8"))
        if (sorted(s["path"] for s in erc["sheets"]) != counts["sheets"]
                or any(sheet["violations"] for sheet in erc["sheets"])):
            raise ValueError("incomplete or nonempty ERC report")
        report = drc("drc.json")
        if report["kicad_version"] != version or any(report[key] for key in (
                "violations", "unconnected_items", "schematic_parity")):
            raise ValueError("incomplete or nonempty native DRC report")
        digest = hashlib.sha256(board.read_bytes()).hexdigest()

        faults = {}
        if args.width == 16:
            reader = project / "registers16-2-ReadBank.kicad_sch"
            good = reader.read_text(encoding="utf-8")
            swapped, changes = re.subn(r'\(label "(DATA7|DATA8)"',
                lambda m: '(label "DATA8"' if m[1] == "DATA7" else '(label "DATA7"', good)
            if changes != 2:
                raise ValueError("expected one read-bank entry on each side of the byte boundary")
            reader.write_text(swapped, encoding="utf-8")
            run("sch", "export", "netlist", "--format", "kicadxml", "-o", out / "swapped.xml", sch)
            try:
                check_netlist(ET.parse(out / "swapped.xml"), args.width)
            except PinMismatch as exc:
                if exc.pins != {("U3", 6), ("U4", 11)}:
                    raise
            else:
                raise ValueError("missed swapped DATA7/DATA8 reader pins")
            parity = drc("swapped-parity.json", expected=5)["schematic_parity"]
            if len(parity) != 2 or any(item["type"] != "net_conflict" for item in parity):
                raise ValueError(f"expected two pad-net conflicts for the crossed schematic inputs: {parity}")
            faults["swapped_lanes_detected"] = ["U3.6", "U4.11"]
            reader.write_text(good, encoding="utf-8")

        # Cut one member and narrow it in a separate copy of the good copper.
        source = board.read_text(encoding="utf-8")
        cut_net = "/DATA0" if args.width == 8 else "/DATA8"
        net_id = re.search(r'\(net (\d+) "' + cut_net + r'"\)', source).group(1)
        for segment in re.finditer(r'(?ms)^\t\(segment\n.*?^\t\)\n', source):
            if f"(net {net_id})" in segment.group():
                board.write_text(source[:segment.start()] + source[segment.end():], encoding="utf-8")
                break
        else:
            raise ValueError(f"missing {cut_net} track for open-circuit control")
        broken = drc("open-circuit.json", expected=5)
        if not any(cut_net in item["description"] for v in broken["unconnected_items"] for item in v["items"]):
            raise ValueError(f"native DRC failed to detect the deliberate {cut_net} open")
        thin = re.sub(r"\(width [\d.]+\)", "(width 0.12)", segment.group(), count=1)
        board.write_text(source[:segment.start()] + thin + source[segment.end():], encoding="utf-8")
        undersized = drc("thin-track.json", expected=5)
        if not any(v["type"] == "track_width" for v in undersized["violations"]):
            raise ValueError("native DRC failed to enforce the minimum trace width")

    result = {"kicad_version": version, **counts, "pcb_sha256": digest, "erc": "pass",
              "drc": "pass", "schematic_parity": "pass", "open_circuit_detected": True,
              "thin_track_detected": True, "cut_net": cut_net, **faults}
    (out / "board-result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
