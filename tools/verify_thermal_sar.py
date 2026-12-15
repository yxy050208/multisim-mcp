"""Check the fixed thermal SAR reference against native KiCad outputs."""
import argparse
import csv
import hashlib
import json
import shutil
import tempfile
from pathlib import Path

from multisim_mcp.analog_board_checks import verify_board
from multisim_mcp.board_revisions import kicad_environment
from multisim_mcp.bridge_hardware import Part
from multisim_mcp.dual_acquisition import PINS
from multisim_mcp.kicad_backend import resolve_kicad_cli
from multisim_mcp import thermal_design as thermal

EXAMPLES = Path(__file__).resolve().parents[1]/"examples"
IC = {**PINS, "U3": ("IN", "GND", "EN", "NC", "OUT"), "Q1": ("G", "S", "D")}
PARTS = {
    "U1": Part("TLV9062IDR", ("drive", "inv", "sig", "0", "sig", "spare", "spare", "v3v3"), "D0008A"),
    "U2": Part("MCP3202-BI/SN", ("cs_n", "ain", "0", "0", "din", "dout", "clk", "v3v3"), "SOIC8_SN"),
    "U3": Part("TLV73333PDBVR", ("vin", "0", "vin", "unconnected-(U3-NC-Pad4)", "v3v3"), "DBV0005A"),
    "Q1": Part("CSD13380F3", ("gate", "0", "drain"), "F3"),
    "J1": Part("Host_1x08", ("vin", "0", "cmd", "0", "cs_n", "clk", "dout", "din"), "Host_1x08_P2.54"),
    "J2": Part("Analog_1x02", ("sig", "0"), "Analog_1x02_P2.54"),
    "R1": Part("30k", ("drive", "inv")), "R2": Part("10k", ("inv", "0")),
    "R3": Part("100", ("ain", "drive")), "R4": Part("100k", ("ain", "0")),
    "R5": Part("47", ("gate", "cmd")), "R6": Part("330", ("v3v3", "0")),
    "R7": Part("33", ("v3v3", "drain"), "Load_2512"), "R8": Part("100k", ("cmd", "0")),
    "C1": Part("1u", ("vin", "0")), "C2": Part("820n", ("0", "v3v3")),
    "C3": Part("100n", ("0", "v3v3")), "C4": Part("100n", ("0", "v3v3")),
    "C5": Part("1.2n", ("ain", "0")),
}


def check_copy(path):
    expected = json.loads((EXAMPLES/"rail-sar-thermal.json").read_bytes())
    expected["power"]["supply_v"], = expected["thermal"]["supply_options_v"]
    expected["thermal"]["supply_options_v"] = []
    project = json.loads(path.read_bytes())
    thermal.power.validate(project)
    if project != expected or thermal.screen(project, project["power"]["supply_v"])["failed"]:
        raise ValueError("This PCB only maps the frozen 4.0–4.2 V thermal example")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("copy", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--major", type=int, choices=[9, 10], required=True)
    args = parser.parse_args()
    digest = check_copy(args.copy)
    cli, version = resolve_kicad_cli(required_major=args.major)
    stage = args.output.resolve()
    stage.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(dir=stage) as work:
        folder = Path(work)
        project = folder/"project"
        shutil.copytree(EXAMPLES/"thermal-sar"/"project", project)
        results = verify_board(cli, kicad_environment(folder, version), stage, project/"rail.kicad_sch",
                               project/"rail.kicad_pcb", PARTS, IC)
    with (stage/"bom.csv").open("x", encoding="utf8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("reference", "value", "package", "nets_in_pin_order"))
        for ref, part in PARTS.items():
            writer.writerow((ref, part.value, part.footprint, " ".join(part.nets)))
    results.update(kicad=version, copy_sha256=digest, purchase_approved=False)
    (stage/"board.json").write_text(json.dumps(results, indent=2), encoding="utf8")
    print(version, results["components"], "components,", results["pads"], "pads, ERC/DRC/parity clean")


if __name__ == "__main__":
    main()
