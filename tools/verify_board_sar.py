"""Materialize the fixed routed C4 fork. Only simulate the exact two-pitch readback."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import tempfile

from multisim_mcp import rail_board
from plane_geometry import read
from verify_plane_sar import EXAMPLES, IC, PARTS as BASE, Part, prepare

PARTS = dict(BASE, R5=Part("160", ("gate", "cmd")), C13=Part("470n", ("v3v3", "0")),
             C14=Part("10n", ("damp", "0")), R21=Part("2", ("v3v3", "damp")))


def review(output, majors):
    output.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        src = Path(tmp)/"c4"
        shutil.copytree(EXAMPLES/"plane-sar/project", src)
        for name in ("rail.kicad_sch", "rail.kicad_pcb"):
            shutil.copyfile(EXAMPLES/"plane-sar/c4"/name, src/name)
        checked = prepare(output/"C4", majors, src, parts=PARTS, ic=IC, tolerance="1%", local_loop=False)
    meshes = []
    for major in majors:
        xml = output/"C4"/f"kicad{major}"/"fabrication.xml"
        meshes.append({str(n): read(xml, "C4", n) for n in (8, 6)})
    if not meshes or any(x != meshes[0] for x in meshes):
        raise ValueError("C4 IPC-2581 mesh mismatch")
    (output/"mesh.json").write_text(json.dumps(meshes[0], sort_keys=True, separators=(",", ":")), encoding="ascii")
    if json.loads((output/"mesh.json").read_bytes()) != rail_board.geometry():
        raise ValueError("Layout differs from the C4 electrical input")
    summary = dict(checked, verdict="layout_only", purchase_approved=False, geometry_sha256=rail_board.GEOMETRY)
    (output/"review.json").write_text(json.dumps(summary, indent=2), encoding="utf8")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--major", type=int, nargs="+", choices=(9, 10), default=[9, 10])
    parser.add_argument("--simulate", action="store_true", help="Run each electrical study with a 600 s budget")
    args = parser.parse_args()
    report = review(args.output, args.major)
    print(report["kicad"])
    if args.simulate:
        results = {}
        for check in ("pdn", "adc", "supply"):
            results[check] = rail_board.verify(dict(rail_board.FIXED, check=check), str(args.output/check),
                                               engine_version="47")
        (args.output/"electrical.json").write_text(json.dumps(results, indent=2), encoding="utf8")
        print(json.dumps({k: v["verdict"] for k, v in results.items()}))
        if any(x["verdict"] != "partial" for x in results.values()):
            raise SystemExit(1)
