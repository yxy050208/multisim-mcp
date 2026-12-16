"""Local, fixed C3 design fork. Preserve the original C2 input and verify every copy."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import tempfile
import time

from multisim_mcp import rail_plane as plane
from multisim_mcp.bridge_hardware import Part
from plane_geometry import read
from verify_inrush_sar import EXAMPLES, IC as BASE_IC, PARTS as BASE_PARTS, prepare
from verify_robust_sar import revision


DROP = {"U4", "L1", "R10", "R11", "R16", "C7", "C8", "C9", "C10"}
IC = {k: v for k, v in BASE_IC.items() if k not in DROP}
IC["U3"] = ("VIN", "GND", "EN", "NC", "VOUT")
PARTS = {k: v for k, v in BASE_PARTS.items() if k not in DROP}
for ref, value in {"R12": "1.3k", "R19": "4.42k", "R13": "56.2k", "C6": "5.6u",
                   "R5": "1.5k", "C2": "2.2u", "C1": "1.5u", "U3": "ADP121-AUJZ33R7"}.items():
    PARTS[ref] = Part(value, PARTS[ref].nets, PARTS[ref].footprint)
PARTS["R9"] = Part("220m", ("vin", "bus"))
PARTS["C12"] = Part("1u", ("0", "v3v3"))


def review(output, majors, *, simulate=False, compare=False, timeout=600):
    output.mkdir(parents=True, exist_ok=False)
    assemblies = {"C3": prepare(output/"C3", majors, EXAMPLES/"plane-sar/project",
                                parts=PARTS, tolerance="1%", ic=IC, local_loop=False)}
    if compare:
        with tempfile.TemporaryDirectory(dir=output) as tmp:
            src = Path(tmp)/"c2"
            parts = revision(EXAMPLES/"inrush-sar/project", src, plane.m.rank()[0])
            assemblies["C2"] = prepare(output/"C2", majors, src, parts=parts, tolerance="1%")
    summary = dict(geometry_sha256=plane.GEOMETRY, purchase_approved=False, verdict="layout_only")
    meshes = {}
    for rev, assembly in assemblies.items():
        for major in majors:
            xml = output/rev/f"kicad{major}"/"fabrication.xml"
            measured = {str(n): read(xml, rev, n) for n in (8, 6)}
            measured = json.loads(json.dumps(measured))
            if measured != meshes.setdefault(rev, measured):
                raise ValueError("Native plane meshes disagree")
        if rev == "C3" and meshes[rev] != plane.geometry():
            raise ValueError("C3 differs from the simulated layout")
        (output/rev/"mesh.json").write_text(json.dumps(meshes[rev]), encoding="ascii")
        summary[rev] = {k: assembly[k] for k in ("kicad", "components", "pads", "nets")}
        summary[rev].update({k: meshes[rev]["8"][k] for k in ("host", "supply", "pulse")})
    if simulate:
        summary["electrical"] = plane.verify(plane.FIXED, str(output/"electrical"),
                                             timeout=timeout, engine_version="47")
        summary["verdict"] = summary["electrical"]["verdict"]
        if compare:
            summary["baseline_hot_clamp_c"] = 27
            src, libs = plane.source_project(), plane.libraries(True)
            deadline = time.monotonic()+timeout
            summary["baseline"] = [
                plane.evaluate(src, libs, meshes["C2"]["8"], corner, output/"C2",
                               deadline, near=False)[0] for corner in plane.CHECKS]
    (output/"review.json").write_text(json.dumps(summary, indent=2), encoding="utf8")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--major", nargs="+", type=int, choices=(9, 10), default=[9, 10])
    parser.add_argument("--simulate", action="store_true")
    parser.add_argument("--compare", action="store_true")
    args = parser.parse_args()
    report = review(args.output, args.major, simulate=args.simulate, compare=args.compare)
    print(json.dumps(report.get("electrical", {"checked": args.major, "verdict": report["verdict"]}), ensure_ascii=False))
    if args.simulate and report["electrical"]["verdict"] != "partial":
        raise SystemExit(1)
