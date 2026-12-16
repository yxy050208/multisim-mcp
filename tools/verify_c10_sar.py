"""Rebuild the C10 split-supply board and compare the two extracted grids."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from verify_c6_sar import Part, prepare_buffer_board
from verify_c9_sar import IC, PARTS as C9

PARTS = dict(
    C9,
    U4=Part("LTC3601IUD", C9["U4"].nets[:9]+("rt",)+C9["U4"].nets[10:], "UD16"),
    L1=Part("4.7uH", C9["L1"].nets, "Inductor_3030"),
    C6=Part("1.5u", C9["C6"].nets),
    C7=Part("3.3u", C9["C7"].nets),
    R22=Part("2.8", C9["R22"].nets),
    R23=Part("44.2", C9["R23"].nets),
    C22=Part("15n", C9["C22"].nets),
    R26=Part("330k", ("rt", "0"), "Pulse_0402"),
)


def create(output, majors):
    return prepare_buffer_board(output, majors, "c10", PARTS, IC, symbols="c8")


def review(output, majors):
    from multisim_mcp import rail_c10
    from plane_geometry import read

    output.mkdir(parents=True, exist_ok=False)
    report = create(output/"C10", majors)
    reference = rail_c10.geometry()
    for major in sorted(set(majors)):
        xml = output/f"C10/kicad{major}/fabrication.xml"
        for pitch in (8, 6):
            if json.loads(json.dumps(read(xml, "C10", pitch))) != reference[str(pitch)]:
                raise ValueError("C10 fabrication does not match the electrical model")
    report.update(geometry_sha256=rail_c10.GEOMETRY, verdict="layout_only", purchase_approved=False)
    (output/"mesh.json").write_text(json.dumps(reference, sort_keys=True, separators=(",", ":")), encoding="ascii")
    (output/"layout.json").write_text(json.dumps(report, indent=2), encoding="utf8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--major", type=int, nargs="+", choices=(9, 10), default=[9, 10])
    args = parser.parse_args()
    print(review(args.output, args.major)["kicad"])
