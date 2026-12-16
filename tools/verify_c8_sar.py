"""Check the C8 fixture with separate ADC reference and local pulse bypass."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from verify_c6_sar import IC as PREVIOUS, Part, prepare_buffer_board
from verify_c7_sar import PARTS as C7

IC = dict(PREVIOUS, U7=("NIC", "VIN", "NIC", "GND", "NIC", "VOUT", "NIC", "DNC"))
PARTS = dict(
    C7,
    U2=Part(C7["U2"].value, C7["U2"].nets[:-1]+("vref",), C7["U2"].footprint),
    C4=Part("100n", ("0", "vref")),
    U7=Part("ADR4533BRZ", tuple({2: "vrefin", 4: "0", 6: "vref"}.get(
        i, f"unconnected-(U7-{name}-Pad{i})") for i, name in enumerate(IC["U7"], 1)), "SOIC8_SN"),
    R22=Part("2.2", ("v5", "filter")),
    R23=Part("56", ("vrefin", "v5")),
    C19=Part("100n", ("vrefin", "0"), "Local_0603"),
    C20=Part("2.2u", ("0", "vref"), "Local_0603"),
    C21=Part("100n", ("v3v3", "0"), "Pulse_0402"),
)


def create(output, majors):
    return prepare_buffer_board(output, majors, "c8", PARTS, IC)


def review(output, majors):
    from multisim_mcp import rail_c8
    from plane_geometry import read

    output.mkdir(parents=True, exist_ok=False)
    report = create(output/"C8", majors)
    reference = rail_c8.geometry()
    for major in sorted(set(majors)):
        xml = output/f"C8/kicad{major}/fabrication.xml"
        for pitch in (8, 6):
            if json.loads(json.dumps(read(xml, "C8", pitch))) != reference[str(pitch)]:
                raise ValueError("C8 fabrication does not match the electrical model")
    report.update(geometry_sha256=rail_c8.GEOMETRY, verdict="layout_only", purchase_approved=False)
    (output/"mesh.json").write_text(json.dumps(reference, sort_keys=True, separators=(",", ":")), encoding="ascii")
    (output/"layout.json").write_text(json.dumps(report, indent=2), encoding="utf8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--major", type=int, nargs="+", choices=(9, 10), default=[9, 10])
    args = parser.parse_args()
    print(review(args.output, args.major)["kicad"])
