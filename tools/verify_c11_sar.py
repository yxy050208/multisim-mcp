"""Rebuild the C11 split-supply board and compare the two extracted grids."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from verify_c6_sar import Part, prepare_buffer_board
from verify_c10_sar import IC as PREVIOUS, PARTS as C10

IC = dict(PREVIOUS, U3=("IN", "GND", "EN", "NC", "OUT"))
PARTS = dict(
    C10,
    U3=Part("TLV73333PDBVR", C10["U3"].nets, "DBV0005A"),
    C1=Part("1.8u", C10["C1"].nets),
    R9=Part("510m", C10["R9"].nets),
    R21=Part("100m", C10["R21"].nets),
    C14=Part("470n", C10["C14"].nets),
    R22=Part("3.3", C10["R22"].nets),
    R23=Part("43", C10["R23"].nets),
    C22=Part("10n", C10["C22"].nets),
    J3=Part("Dither_1x02", ("d0", "d1"), "Analog_1x02_P2.54"),
    R27=Part("1.72M", ("ain", "d0")),
    R28=Part("860k", ("ain", "d1")),
)


def create(output, majors):
    return prepare_buffer_board(output, majors, "c11", PARTS, IC, symbols="c11")


def damping_screen(output):
    """Screen physical R21/C14 substitutions with a stiff 4 V input to U3."""
    import math
    import time
    from multisim_mcp import rail_c11 as board

    c, job = board.c, board.prior.STRESS[0]
    libs, mesh = board.libraries(None), board.geometry()
    driver = board.prior.runner.u.load()
    common = board.prior.job_net({"8": dict(mesh["8"], revision="C10")}, libs, driver, job)
    replace = c.drive.replace
    common = replace(common, "Xld rail nca 0 vin ncb vin ADP121 K=1/4125\n.lib ADP121.sub",
                     "Xld vin vin rail 0 TLV73333P_TRANS\n"+c.board.m.clamp_compatibility(libs[4]))
    common = replace(common, "R23 refa refr 44.2", "R23 refa refr 43")
    pins = mesh["8"]["pins"]
    scale = board.prior.factors(job[0])["capacitance_scale"]
    report = board.metadata("damping")
    report.update(input_v=4., temperature_c=65, clamp_compatibility=True,
                  scope="local_dual_edge", purchase_approved=False)
    deadline = time.monotonic()+600
    for index, (ohm, nf, step) in enumerate(((2, 10, 8), (.47, 100, 8), (.1, 470, 8), (.1, 470, 4))):
        net = replace(common, "1.3u 0 5n", f"14u 0 {step}n")
        rp = f"R21 {pins['R21.1']['pad']} da "
        cp = f"C14 db {pins['C14.2']['pad']} "
        net = replace(net, rp+"2", rp+str(ohm))
        net = replace(net, cp+f"{10*scale}n", cp+f"{nf*scale}n")
        rows = c.plane.solve(libs, net, deadline, **board.solve_options(libs))
        if (not rows or rows[0][0] != 0 or abs(rows[-1][0]-14) > 1e-6
                or any(len(x) != 12 or not all(map(math.isfinite, x)) or abs(x[9]-4) > 1e-5 for x in rows)
                or any(not 0 < b[0]-a[0] <= step*.00101 for a, b in zip(rows, rows[1:]))):
            raise ValueError("C11 local power fixture mismatch")
        edges = [board.prior.ringing(rows, t, t+1) for t in (1., 9.02)]
        case = c.screen(dict(c.board.load_metrics(rows), failed=[]), rows)
        case.update(ohm=ohm, nf=nf, max_step_ns=step, edges=edges,
                    u3_peak_mv=max(abs(x[6]-3.3)*1000 for x in rows),
                    trace=c.drive.store_wave(output, f"damping-{index}.json.gz", rows),
                    **board.net_evidence(job, net, libs))
        if case["u3_peak_mv"] >= 10 or any(x["tail_pp_mv"] >= 10 for x in edges):
            case["failed"].append("u3_ringing")
        report["cases"].append(case)
    choices = [case for case in report["cases"][:3] if not case["failed"]]
    pick = min(choices, key=lambda x: x["u3_peak_mv"]) if choices else None
    match = pick and pick["ohm"] == .1 and not report["cases"][-1]["failed"]
    report.update(selected_ohm=pick["ohm"] if pick else None, selected_nf=pick["nf"] if pick else None,
                  verdict="partial" if match else "rejected")
    (output/"damping.json").write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf8")
    return report


def review(output, majors):
    from multisim_mcp import rail_c11
    from plane_geometry import read

    output.mkdir(parents=True, exist_ok=False)
    report = create(output/"C11", majors)
    reference = rail_c11.geometry()
    for major in sorted(set(majors)):
        xml = output/f"C11/kicad{major}/fabrication.xml"
        for pitch in (8, 6):
            if json.loads(json.dumps(read(xml, "C11", pitch))) != reference[str(pitch)]:
                raise ValueError("C11 fabrication does not match the electrical model")
    report.update(geometry_sha256=rail_c11.GEOMETRY, verdict="layout_only", purchase_approved=False)
    (output/"mesh.json").write_text(json.dumps(reference, sort_keys=True, separators=(",", ":")), encoding="ascii")
    (output/"layout.json").write_text(json.dumps(report, indent=2), encoding="utf8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--major", type=int, nargs="+", choices=(9, 10), default=[9, 10])
    parser.add_argument("--damping", action="store_true")
    args = parser.parse_args()
    print(review(args.output, args.major)["kicad"])
    if args.damping:
        print(damping_screen(args.output)["verdict"])
