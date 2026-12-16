"""Routed C4 power distribution, thermal ADC replay and front-end comparison."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import time

from . import rail_drive as drive
from .rail_sar_metrics import Trace, energy

plane = drive.plane
m = drive.m
Unverified = drive.Unverified


def routed(p, board, libs, corner, step=35):
    if board["revision"] != "C4":
        raise ValueError("Expected C4 copper")
    # The base design still uses the C3 precharge, LDO and C12.
    net = plane.circuit(p, dict(board, revision="C3"), libs[2], libs[3], "", corner, step)
    factor = 1+.00393*(corner[1]-20)
    scale = m.factors(*corner[1:])["capacitance_scale"]
    nodes = {k: x["pad"] for k, x in board["pins"].items()}
    gate, link = board["gate"], board["damper_link"]
    branch = f"""R5 cmd gtrace 160
Lgtrace gtrace gate {gate['nh']}n Rser={gate['mohm']*factor/1000}
C13 {nodes['C13.1']} {nodes['C13.2']} {.47*scale}u Rser=.007 Lser=.6n
R21 {nodes['R21.1']} da 2
Ldamp da db {link['nh']}n Rser={link['mohm']*factor/1000}
C14 db {nodes['C14.2']} {10*scale}n Rser=.012 Lser=.6n"""
    return drive.replace(net, "Rg cmd gate 1500", branch)


def direct_buck(p, board, libs, volts, temp, cin=2.2, upper=59500, filtered=True):
    if cin not in (2.2, 3.3, 4.7) or upper not in (54900, 57600, 59500):
        raise ValueError("Unknown direct regulator fixture")
    net = drive.architecture_net(p, dict(board, revision="C3"), libs, volts, temp, True)
    # Use the same 0.2 ohm host, ramp, copper and test load. The C4 buck test
    # reused V(bus) for the output of the old linear pre-regulator.
    start = net.index("Cfront entry")
    end = net.index("Xb 0")
    net = "* C4 direct synchronous buck and ADP121\n"+net[:start].split("\n", 1)[1]+f"Cin entry 0 {cin}u Rser=.01\nEbus bus 0 entry 0 1\n"+net[end:]
    net = drive.replace(net, "vcc bus bus bus 0 LTC3601", "vcc entry entry entry 0 LTC3601")
    if filtered:
        net = drive.replace(net, "Lhost term entry", "Lhost term mid")
        net = drive.replace(net, "Cin entry", "Lf mid entry 10u Rser=1.5\nCin entry")
    return drive.replace(net, "Ru vbuck fb 59500", f"Ru vbuck fb {upper}")


GEOMETRY = "86238e0075b259036544ba6d486d62afb6a755d6f75fad7f3bed0c76d49cfe6b"
PORTS = ((5.25, 65, 1), (5.25, 0, -1), (4.75, 27, 0))
FIXED = dict(kind="rail-sar-v10", revision="C4", check="pdn")


def geometry():
    bundled = Path(__file__).parent/"plane_reference/c4.json"
    source = Path(__file__).resolve().parents[2]/"examples/plane-sar/c4/mesh.json"
    try:
        data = (bundled if bundled.is_file() else source).read_bytes()
    except OSError as exc:
        raise Unverified("c4_missing_geometry") from exc
    if hashlib.sha256(data).hexdigest() != GEOMETRY:
        raise Unverified("c4_geometry_changed")
    return json.loads(data)


def port_net(net):
    # Independent short-window test, stiff port at U3 and no solver shunts.
    # Only load, gate and ADC port signals are meaningful in this fixture.
    body = net[net.index("Lgrid0"):]
    body = drive.replace(body, "622u", "1u")
    body = drive.replace(body, "650u 0 35n", "14u 0 10n")
    return """* C4 stiff port
Vrail rail 0 3.3
Vbus bus 0 4
Vs term 0 5
Ventry entry 0 5
Vvin vin 0 4
"""+body


def port_metrics(rows):
    if (not rows or any(len(x) != len(plane.COLUMNS) or not all(map(math.isfinite, x)) for x in rows)
            or rows[0][0] != 0 or abs(rows[-1][0]-14) > 1e-6
            or any(not 0 < y[0]-x[0] <= .0101 for x, y in zip(rows, rows[1:]))
            or any(abs(x[6]-3.3) > 1e-5 for x in rows)):
        raise Unverified("port_trace_mismatch")
    return load_metrics(rows)


def load_metrics(rows):
    """Shared load checks after the caller validates time and rail topology."""
    rows[-1][0] = 14.
    tr = Trace(rows)
    flat = list(tr.window(2, 8))
    charge = 1000*13*drive.average(tr, 1, 14, lambda x: x[11])
    if (abs(tr.at(.5)[11]) > .001 or abs(tr.at(13)[11]) > .001 or tr.at(8)[5] < 3
            or abs(tr.at(13)[5]) > .1 or not 760 <= charge <= 850
            or not all(.097 <= x[11] <= .103 for x in flat)):
        raise Unverified("port_load_mismatch")
    edge = sum(energy(tr, t, 3, 11) for t in (1, 9.02))
    wide = 1000*sum(drive.average(tr, t, t+1, lambda x: x[3]*x[11]) for t in (1, 9.02))
    if min(edge, wide) <= 0:
        raise Unverified("port_energy_mismatch")
    return dict(flat_error_mv=max(abs(x[7]-3.3) for x in flat)*1000,
                pulse_error_mv=max(abs(x[7]-3.3) for x in tr.window(1, 14))*1000,
                charge_nc=charge, edge_energy_nj=edge, extended_energy_nj=wide)


def distribution(report, boards, libs, p, target, deadline):
    report.update(columns=["time_us", *plane.COLUMNS[1:]], ports=[], sensitivity=[],
                  bank_loop_nh=boards["8"]["bank"]["nh"], damping_loop_nh=boards["8"]["damping"]["nh"],
                  shunt_pf=1, package_esl_nh=.6)
    for pitch in (8, 6):
        for key in PORTS:
            net = routed(p, boards[str(pitch)], libs, key)
            rows = plane.solve(libs, port_net(net), deadline)
            case = port_metrics(rows)
            name = f"port-{pitch}-{key[1]}.json.gz"
            case.update(pitch_mm=pitch, temperature_c=key[1], skew=key[2],
                        trace=drive.store_wave(target, name, rows))
            report["ports"].append(case)
    # The full chain is numerically sensitive. A shunted sensitivity run
    # can corroborate a failure but must never qualify the unshunted board.
    for key in PORTS:
        net = routed(p, boards["8"], libs, key)
        net = drive.replace(net, "method=gear", "method=gear cshunt=1p")
        rows = plane.solve(libs, net, deadline)
        case = plane.measure(rows, key, 35)
        case["trace"] = drive.store_wave(target, f"shunted-{key[1]}.json.gz", rows)
        report["sensitivity"].append(case)
    cases = report["ports"]+report["sensitivity"]
    worst = {k: max(c[k] for c in cases) for k in ("pulse_error_mv", "flat_error_mv", "edge_energy_nj",
                                                   "extended_energy_nj")}
    failed = sorted({key for c in report["sensitivity"] for key in c["failed"]})
    for k, limit in (("pulse_error_mv", 10), ("extended_energy_nj", 2), ("edge_energy_nj", 2)):
        if worst[k] > limit and k not in failed:
            failed.append(k)
    delta = max(abs(x["pulse_error_mv"]-y["pulse_error_mv"])
                for x, y in zip(report["ports"][:3], report["ports"][3:]))
    if delta > .5:
        failed.append("mesh_disagreement")
    return dict(**worst, mesh_delta_mv=delta, failed=failed, unshunted_chain_verified=False)


def supplies(report, boards, libs, p, target, deadline):
    report.update(power=[], input_uf=2.2, filter_uh=10, series_ohm=1.5, upper_ohm=59500,
                  columns=["time_us", "out_v", "bus_v", "out_a", "entry_v", "ldo_in_a",
                           "rail_v", "sink_v", "term_v", "vin_v", "source_a", "sense_a"])
    for buck in (False, True):
        for v, t in drive.SUPPLIES:
            board = boards["8"]
            if buck:
                net = direct_buck(p, board, libs, v, t)
            else:
                net = drive.architecture_net(p, dict(board, revision="C3"), libs, v, t, False)
            rows = plane.solve(libs, net, deadline, buck=buck)
            point = drive.operating_point(rows, v, t, buck)
            point["trace"] = drive.store_wave(target, f"supply-{int(buck)}-{v}.json.gz", rows)
            report["power"].append(point)
            del rows
    selection = drive.select(report["power"])
    return dict(selection, failed=[] if selection["candidate"] else ["no_qualified_supply"],
                routed_buck=False)


def verify(project, output_dir, *, timeout=600, engine_version=None, models=None):
    check = project.get("check") if isinstance(project, dict) else None
    if check not in ("pdn", "adc", "supply") or project != dict(FIXED, check=check):
        raise ValueError("请使用 C4 实板布线复核的固定配置。")
    target = m._new_target(output_dir, timeout, maximum=600)
    deadline = time.monotonic()+timeout
    result = dict(success=False, purchase_approved=False, verdict="unverified", check=check,
                  output_dir=str(target), warning={
                      "pdn": "理想端口和数值并联电容敏感性复验。无附加电容的整链未判定。",
                      "supply": "同负载电源方案比较。直接降压尚未布板。",
                      "adc": "固定 3.3 V、采样等效电路和电阻比温漂假设，非实测全温精度。"}[check])
    report = dict(source=project)
    try:
        if check == "adc":
            from .sar_temperature import campaign
            metrics = campaign(report, deadline, engine_version, models)
        else:
            libs = plane.libraries(models=models)
            report.update(geometry_sha256=GEOMETRY, models=dict(ADP121=plane.ADP121, LT3065=m.c1.LT3065,
                          BC817=m.c1.BC817, LTC3601=m.closed.DIGEST if check == "supply" else None,
                          CSD13380F3=m.solver.MODELS["CSD13380F3"][2] if check == "pdn" else None))
            run = distribution if check == "pdn" else supplies
            metrics = run(report, geometry(), libs, plane.source_project(), target, deadline)
            report["ltspice"] = "26.1.1"
        m.ti.remaining(deadline)
        result.update(metrics, verdict="rejected" if metrics["failed"] else "partial")
    except Unverified as exc:
        result["reason"] = str(exc)
    (target/"evidence.json").write_text(json.dumps(dict(report, result=result), indent=2,
                                                   allow_nan=False), encoding="utf8")
    return result
