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


def check_netlist(xml):
    design = json.loads((HERE.parent / "shift-register-bus.json").read_text(encoding="utf-8"))
    expected = {part["refdes"]: part for part in design["components"] if part["refdes"] != "V1"}
    expected["J1"] = {"nodes": HOST, "value": "Host_1x09"}
    components = {c.get("ref"): c.findtext("value") for c in xml.findall("components/comp")}
    if components != {ref: part.get("value", part.get("model")) for ref, part in expected.items()}:
        raise ValueError("board component identities or values differ from the fixture")

    actual = {}
    for net in xml.findall("nets/net"):
        for pin in net.findall("node"):
            key = pin.get("ref"), int(pin.get("pin"))
            if key in actual:
                raise ValueError(f"duplicate native connection at {key}")
            actual[key] = net.get("name")
    required = {(ref, i): "/" + net if net.startswith("DATA") else net
                for ref, part in expected.items() for i, net in enumerate(part["nodes"], 1)}
    if actual != required:
        raise ValueError("native netlist differs from the physical pin contract")
    return {"components": len(components), "nets": len(set(actual.values())), "pads": len(actual)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new directory for native JSON and XML reports")
    parser.add_argument("--kicad-cli", default="kicad-cli")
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
        shutil.copytree(HERE / "project", project)
        config = work / "config" / series
        config.mkdir(parents=True)
        for kind in ("sym", "fp"):
            (config / f"{kind}-lib-table").write_text(f"({kind}_lib_table (version 7))\n")
        env = {**os.environ, "KICAD_CONFIG_HOME": str(config.parent), "LC_ALL": "C"}
        sch = project / "registers.kicad_sch"
        board = project / "registers.kicad_pcb"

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
        counts = check_netlist(ET.parse(out / "netlist.xml"))
        run("sch", "erc", "--format", "json", "--severity-all", "--exit-code-violations",
            "-o", out / "erc.json", sch)
        erc = json.loads((out / "erc.json").read_text(encoding="utf-8"))
        if not erc["sheets"] or any(sheet["violations"] for sheet in erc["sheets"]):
            raise ValueError("incomplete or nonempty ERC report")
        report = drc("drc.json")
        if report["kicad_version"] != version or any(report[key] for key in (
                "violations", "unconnected_items", "schematic_parity")):
            raise ValueError("incomplete or nonempty native DRC report")
        digest = hashlib.sha256(board.read_bytes()).hexdigest()

        # Removing one DATA0 track must produce a real unrouted connection.
        source = board.read_text(encoding="utf-8")
        net_id = re.search(r'\(net (\d+) "/DATA0"\)', source).group(1)
        for segment in re.finditer(r'(?ms)^\t\(segment\n.*?^\t\)\n', source):
            if f"(net {net_id})" in segment.group():
                board.write_text(source[:segment.start()] + source[segment.end():], encoding="utf-8")
                break
        else:
            raise ValueError("missing DATA0 track for open-circuit control")
        broken = drc("open-circuit.json", expected=5)
        if not any("/DATA0" in item["description"] for v in broken["unconnected_items"] for item in v["items"]):
            raise ValueError("native DRC failed to detect the deliberate DATA0 open")
        thin = re.sub(r"\(width [\d.]+\)", "(width 0.12)", segment.group(), count=1)
        board.write_text(source[:segment.start()] + thin + source[segment.end():], encoding="utf-8")
        undersized = drc("thin-track.json", expected=5)
        if not any(v["type"] == "track_width" for v in undersized["violations"]):
            raise ValueError("native DRC failed to enforce the minimum trace width")

    result = {"kicad_version": version, **counts, "pcb_sha256": digest, "erc": "pass",
              "drc": "pass", "schematic_parity": "pass", "open_circuit_detected": True,
              "thin_track_detected": True}
    (out / "board-result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
