"""Verify the C1 LT3065/LTC3601 front end in a fresh KiCad output directory."""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import shutil
import tempfile

from multisim_mcp.analog_board_checks import verify_board
from multisim_mcp.board_revisions import kicad_environment
from multisim_mcp.bridge_hardware import Part
from multisim_mcp.kicad_backend import resolve_kicad_cli
from rail_return import extract
from verify_buck_sar import EXAMPLES, IC as B0_IC, PARTS as B0_PARTS, feed

IC = {
    **B0_IC,
    "U4": ("MODE", "PGOOD", "SW", "SW", "NC", "BOOST", "INTVCC", "VON",
           "SGND", "RT", "FB", "ITH", "TRACK", "RUN", "VIN", "VIN", "PGND"),
    "U5": ("IN", "IN", "SHDN", "PWRGD", "IMAX", "REFBYP", "GND", "ADJ", "OUT", "OUT", "GND"),
    "Q2": ("B", "E", "C"), "Q3": ("B", "E", "C"),
}
PARTS = {
    **B0_PARTS,
    "U4": Part("LTC3601IUD", ("0", "pg", "sw", "sw", "unconnected-(U4-NC-Pad5)",
               "boost", "vcc", "vbuck", "0", "vcc", "fb", "vcc", "vcc",
               "bus", "bus", "bus", "0"), "UD16"),
    "U5": Part("LT3065IDD", ("v5", "v5", "v5", "pg2", "imax", "unconnected-(U5-REFBYP-Pad6)",
               "0", "adj", "bus", "bus", "0"), "DD10"),
    "Q2": Part("BC817-40", ("base", "bus", "v5"), "BJT23"),
    "Q3": Part("BC817-40", ("off", "0", "base"), "BJT23"),
    "C1": Part("2.2u", ("vin", "0")),
    "C2": Part("1u", ("0", "v3v3")),
    "C6": Part("10u", ("0", "bus")),
    "C9": Part("100n", ("boost", "sw")),
    "C10": Part("1u", ("0", "vcc")),
    "C11": Part("100n", ("v5", "0")),
    "R3": Part("105", ("ain", "drive")),
    "R9": Part("220m", ("vin", "vbuck")),
    "R10": Part("59.5k", ("fb", "vbuck")),
    "R12": Part("1.15k", ("imax", "0")),
    "R13": Part("68.1k", ("adj", "bus")),
    "R14": Part("10k", ("0", "adj")),
    "R15": Part("150k", ("pg2", "bus")),
    "R16": Part("100k", ("pg", "vcc")),
    "R17": Part("390", ("base", "v5")),
    "R18": Part("560", ("0", "base")),
    "R19": Part("4.99k", ("off", "v5")),
    "R20": Part("1k", ("0", "off")),
}


def prepare(output, majors, source=None, *, parts=PARTS, tolerance="0.1%", ic=IC, local_loop=True):
    majors = sorted(set(majors))
    if not majors or any(v not in (9, 10) for v in majors):
        raise ValueError("Choose KiCad 9 or 10")
    output.mkdir(parents=True, exist_ok=False)
    shutil.copytree(source or EXAMPLES/"inrush-sar/project", output/"project")
    readings = {}
    for major in majors:
        cli, version = resolve_kicad_cli(required_major=major)
        stage = output/f"kicad{major}"
        stage.mkdir()
        with tempfile.TemporaryDirectory(dir=stage) as work:
            project = Path(work)/"project"
            shutil.copytree(output/"project", project)
            result = verify_board(cli, kicad_environment(Path(work), version), stage, project/"rail.kicad_sch",
                                  project/"rail.kicad_pcb", parts, ic)
        xml = stage/"fabrication.xml"
        if local_loop:
            result["loop"] = extract(xml, feed(xml))
        readings[version] = result
        (stage/"board.json").write_text(json.dumps(result, indent=2), encoding="utf8")
    first = next(iter(readings.values()))
    if any(x != first for x in readings.values()):
        raise ValueError("Native fabrication or return geometry disagrees")
    with (output/"bom.csv").open("w", encoding="utf8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["Reference", "Value", "Footprint", "Pin_nets", "Required_tolerance"])
        for ref, part in parts.items():
            spec = tolerance if ref in ("R12", "R17", "R18", "R19", "R20") else ""
            writer.writerow([ref, part.value, part.footprint, " ".join(part.nets), spec])
    return dict(kicad=list(readings), **first)


def review(output, majors, *, simulate=False, stress=False, timeout=600):
    from multisim_mcp import inrush
    result = prepare(output, majors)
    project = json.loads((EXAMPLES/"rail-sar-inrush.json").read_bytes())
    loop = dict(nh=round(result["loop"]["loop_nh"], 6), mohm=round(result["loop"]["loop_mohm"], 6))
    project.update(loop=loop, architecture=dict(project["architecture"], path_nh=loop["nh"], path_mohm=loop["mohm"]))
    inrush.validate(project)
    (output/"input.json").write_text(json.dumps(project, indent=2), encoding="utf8")
    summary = dict(kicad=result["kicad"], components=result["components"], pads=result["pads"],
                   nets=result["nets"], loop=loop, purchase_approved=False)
    if simulate:
        summary["electrical"] = inrush.verify(project, str(output/"electrical"), timeout=timeout, engine_version="47")
    if stress:
        summary["stress"] = inrush.stress(project, str(output/"stress"), timeout=timeout)
    (output/"review.json").write_text(json.dumps(summary, indent=2), encoding="utf8")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--major", type=int, choices=(9, 10), nargs="+", required=True)
    parser.add_argument("--simulate", action="store_true")
    parser.add_argument("--stress", action="store_true", help="check five paired resistor corners per supply and temperature")
    parser.add_argument("--timeout", type=int, default=600)
    args = parser.parse_args()
    summary = review(args.output.resolve(), args.major, simulate=args.simulate, stress=args.stress, timeout=args.timeout)
    print(json.dumps(summary, ensure_ascii=False))
    if ((args.simulate and not summary["electrical"].get("modeled_limits_met"))
            or (args.stress and summary["stress"]["verdict"] != "partial")):
        raise SystemExit(1)
