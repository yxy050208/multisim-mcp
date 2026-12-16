"""Generate an isolated C5 fork and compare KiCad IPC-2581 readbacks."""
from __future__ import annotations

import argparse
import json
import shutil
import tempfile
from pathlib import Path

from verify_board_sar import PARTS as C4, IC as C4_IC, EXAMPLES, Part, prepare
from verify_inrush_sar import PARTS as BUCK, IC as BUCK_IC

PARTS = {k: v for k, v in C4.items() if k not in {
    "C11", "Q2", "Q3", "U5", "R12", "R13", "R14", "R15", "R17", "R18", "R19", "R20"}}
PARTS.update({k: BUCK[k] for k in ("U4", "C7", "C8", "C9", "C10", "L1", "R9", "R10", "R11", "R16")})
PARTS.update(L2=Part("10uH", ("filter", "bus"), "Inductor_3030"), R22=Part("1.5", ("v5", "filter")),
             C6=Part("2.2u", ("0", "bus")), R7=Part("33", ("v3v3", "drain"), "Pulse_0402"),
             R5=Part("68", ("gate", "cmd")), C13=Part("470n", ("v3v3", "0"), "Local_0603"),
             C15=Part("470n", ("v3v3", "0"), "Local_0603"))
IC = {k: v for k, v in C4_IC.items() if k in PARTS}
IC["U4"] = BUCK_IC["U4"]


def create(output, majors):
    src = EXAMPLES/"plane-sar/c5"
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        target = Path(temp)/"c5"
        shutil.copytree(EXAMPLES/"plane-sar/project", target)
        mods = target/"circuit-footprints.pretty"
        for name in ("UD16", "Inductor_3030"):
            shutil.copyfile(EXAMPLES/f"inrush-sar/project/circuit-footprints.pretty/{name}.kicad_mod",
                            mods/f"{name}.kicad_mod")
        for path in src.iterdir():
            if path.suffix == ".kicad_mod":
                shutil.copyfile(path, mods/path.name)
            elif path.suffix in (".kicad_sch", ".kicad_pcb", ".kicad_sym"):
                shutil.copyfile(path, target/path.name)
        return prepare(output, majors, target, parts=PARTS, ic=IC, local_loop=False)


def review(output, majors):
    from multisim_mcp import rail_c5
    from plane_geometry import read

    output.mkdir(parents=True, exist_ok=False)
    report = create(output/"C5", majors)
    reference = rail_c5.geometry()
    for major in sorted(set(majors)):
        xml = output/f"C5/kicad{major}/fabrication.xml"
        for pitch in (8, 6):
            if json.loads(json.dumps(read(xml, "C5", pitch))) != reference[str(pitch)]:
                raise ValueError("C5 fabrication does not match the electrical model")
    report.update(geometry_sha256=rail_c5.GEOMETRY, verdict="layout_only", purchase_approved=False)
    (output/"mesh.json").write_text(json.dumps(reference, sort_keys=True, separators=(",", ":")), encoding="ascii")
    (output/"layout.json").write_text(json.dumps(report, indent=2), encoding="utf8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--major", type=int, nargs="+", choices=(9, 10), default=[9, 10])
    args = parser.parse_args()
    print(review(args.output, args.major)["kicad"])
