"""Create a checked C6 copy with a logic buffer and load inductor."""
from __future__ import annotations

import argparse
import json
import shutil
import tempfile
from pathlib import Path

from verify_c5_sar import PARTS as C5, IC as PREVIOUS, EXAMPLES, Part, prepare

PARTS = dict(C5, R5=Part("82", ("gate", "buf")), R7=Part("32.4", ("v3v3", "series"), "Pulse_0402"),
             U6=Part("SN74LVC1G17DBVR", ("unconnected-(U6-NC-Pad1)", "cmd", "0", "buf", "v3v3"), "DBV0005A"),
             C16=Part("100n", ("0", "v3v3")), L3=Part("330nH", ("series", "drain"), "RF_0805"))
IC = dict(PREVIOUS, U6=("NC", "A", "GND", "Y", "VCC"))


def create(output, majors):
    return prepare_buffer_board(output, majors, "c6", PARTS)


def prepare_buffer_board(output, majors, revision, parts, ic=IC, *, symbols=None):
    src = EXAMPLES/"plane-sar"/revision
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        target = Path(temp)/revision
        shutil.copytree(EXAMPLES/"plane-sar/project", target)
        mods = target/"circuit-footprints.pretty"
        for name in ("UD16", "Inductor_3030"):
            shutil.copyfile(EXAMPLES/f"inrush-sar/project/circuit-footprints.pretty/{name}.kicad_mod",
                            mods/f"{name}.kicad_mod")
        for path in (EXAMPLES/"plane-sar/c6").iterdir():
            if path.suffix == ".kicad_mod":
                shutil.copyfile(path, mods/path.name)
            elif path.suffix == ".kicad_sym":
                symbols_file = (src.parent/symbols if symbols else src)/path.name
                shutil.copyfile(symbols_file if symbols_file.exists() else path, target/path.name)
        for name in ("rail.kicad_sch", "rail.kicad_pcb"):
            shutil.copyfile(src/name, target/name)
        return prepare(output, majors, target, parts=parts, ic=ic, local_loop=False)


def review(output, majors):
    from multisim_mcp import rail_c6
    from plane_geometry import read

    output.mkdir(parents=True, exist_ok=False)
    report = create(output/"C6", majors)
    reference = rail_c6.geometry()
    for major in sorted(set(majors)):
        xml = output/f"C6/kicad{major}/fabrication.xml"
        for pitch in (8, 6):
            if json.loads(json.dumps(read(xml, "C6", pitch))) != reference[str(pitch)]:
                raise ValueError("C6 fabrication does not match the electrical model")
    report.update(geometry_sha256=rail_c6.GEOMETRY, verdict="layout_only", purchase_approved=False)
    (output/"mesh.json").write_text(json.dumps(reference, sort_keys=True, separators=(",", ":")), encoding="ascii")
    (output/"layout.json").write_text(json.dumps(report, indent=2), encoding="utf8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--major", type=int, nargs="+", choices=(9, 10), default=[9, 10])
    args = parser.parse_args()
    print(review(args.output, args.major)["kicad"])
