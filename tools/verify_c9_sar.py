"""Rebuild the C9 split-supply board and compare the two extracted grids."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from verify_c6_sar import Part, prepare_buffer_board
from verify_c8_sar import IC, PARTS as C8

PARTS = dict(
    C8,
    U6=Part(C8["U6"].value, C8["U6"].nets[:-1]+("drv",), C8["U6"].footprint),
    C2=Part("1.5u", C8["C2"].nets),
    C13=Part("4.7u", C8["C13"].nets, C8["C13"].footprint),
    C7=Part("4.7u", C8["C7"].nets),
    R10=Part("52.3k", C8["R10"].nets),
    R23=Part("47", C8["R23"].nets),
    R24=Part("46.4", ("v3v3", "drv"), "Pulse_0402"),
    R25=Part("6.8k", ("ramp", "fb")),
    C22=Part("10n", ("0", "ramp")),
)


def create(output, majors):
    return prepare_buffer_board(output, majors, "c9", PARTS, IC, symbols="c8")


def review(output, majors):
    from multisim_mcp import rail_c9
    from plane_geometry import read

    output.mkdir(parents=True, exist_ok=False)
    report = create(output/"C9", majors)
    reference = rail_c9.geometry()
    for major in sorted(set(majors)):
        xml = output/f"C9/kicad{major}/fabrication.xml"
        for pitch in (8, 6):
            if json.loads(json.dumps(read(xml, "C9", pitch))) != reference[str(pitch)]:
                raise ValueError("C9 fabrication does not match the electrical model")
    report.update(geometry_sha256=rail_c9.GEOMETRY, verdict="layout_only", purchase_approved=False)
    (output/"mesh.json").write_text(json.dumps(reference, sort_keys=True, separators=(",", ":")), encoding="ascii")
    (output/"layout.json").write_text(json.dumps(report, indent=2), encoding="utf8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--major", type=int, nargs="+", choices=(9, 10), default=[9, 10])
    args = parser.parse_args()
    print(review(args.output, args.major)["kicad"])
