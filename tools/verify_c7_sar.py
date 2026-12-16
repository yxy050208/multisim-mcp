"""Create a checked C7 copy with local U3 bypass and inductive gate shaping."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from verify_c6_sar import PARTS as C6, Part, prepare_buffer_board

PARTS = dict(C6, R5=Part("97.6", ("gate", "gseries"), "Local_0603"), L3=Part("390nH", ("series", "drain"), "RF_0805"),
             L4=Part("680nH", ("gseries", "buf"), "RF_0805"),
             C17=Part("100n", ("v3v3", "0"), "Local_0603"), C18=Part("100n", ("v3v3", "0"), "Local_0603"))


def create(output, majors):
    return prepare_buffer_board(output, majors, "c7", PARTS)


def review(output, majors):
    from multisim_mcp import rail_c7
    from plane_geometry import read

    output.mkdir(parents=True, exist_ok=False)
    report = create(output/"C7", majors)
    reference = rail_c7.geometry()
    for major in sorted(set(majors)):
        xml = output/f"C7/kicad{major}/fabrication.xml"
        for pitch in (8, 6):
            if json.loads(json.dumps(read(xml, "C7", pitch))) != reference[str(pitch)]:
                raise ValueError("C7 fabrication does not match the electrical model")
    report.update(geometry_sha256=rail_c7.GEOMETRY, verdict="layout_only", purchase_approved=False)
    (output/"mesh.json").write_text(json.dumps(reference, sort_keys=True, separators=(",", ":")), encoding="ascii")
    (output/"layout.json").write_text(json.dumps(report, indent=2), encoding="utf8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--major", type=int, nargs="+", choices=(9, 10), default=[9, 10])
    args = parser.parse_args()
    print(review(args.output, args.major)["kicad"])
