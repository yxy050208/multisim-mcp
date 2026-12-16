"""Fixed C6 coupled supply, logic driver and switched load verification."""
import cmath
import hashlib
import json
import math
import os
from pathlib import Path
import time

from . import rail_c5 as c5

board = c5.board
drive = board.drive
plane = board.plane
Unverified = board.Unverified
CORNERS = c5.CORNERS
GEOMETRY = "38e5036eda40e84bb8c1a7da39155738a84ffd50450fe9bc91fccc644649e699"
FIXED = dict(kind="rail-sar-v12", revision="C6")
DIAGNOSTICS = ("adp121", "port", "nonoverlap")
WARNINGS = {
    "adc": "单次转换，需温度输入、出厂直流标定。采样保持等效模型，非实测。",
    "pdn": "沿用 C5 强阻尼，板载驱动为行为模型。须另查 stress、loss。",
    "supply": "持续等效负载和热阻估算，未计全部损耗。",
    "stress": "弱阻尼及细网格完整链路，另查 loss 的铜损与驱动敏感性。",
    "loss": "900 MHz 单频匹配，分开测稳压器前沿与刚性端口全脉冲，非宽频提取。",
}


def geometry():
    packaged = Path(__file__).parent/"plane_reference/c6.json"
    path = packaged if packaged.exists() else Path(__file__).resolve().parents[2]/"examples/plane-sar/c6/mesh.json"
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise Unverified("missing_c6_geometry") from exc
    if hashlib.sha256(data).hexdigest() != GEOMETRY:
        raise Unverified("c6_changed_copper")
    return json.loads(data)


def circuit(mesh, libs, corner, step=35, *, sustained=False):
    if mesh["revision"] != "C6":
        raise ValueError("C6 required")
    net = c5.circuit(dict(mesh, revision="C5"), libs, corner, step,
                     gate=82, rise=3, fall=3, sustained=sustained)
    if sustained:
        return net
    pins = {k: v["pad"] for k, v in mesh["pins"].items()}
    scale = board.m.factors(*corner[1:])["capacitance_scale"]

    def trace(key, nodes):
        t = mesh[key]
        return f"L{key} {nodes} {t['nh']}n Rser={t['mohm']*(1+.00393*(corner[1]-20))/1000}"

    # Quadratic push-pull approximation with overlap. Charge the gate from the routed U6 pins.
    hi, lo = pins["U6.5"], pins["U6.3"]
    net = drive.replace(net, "R5 cmd gtrace 82", "\n".join((
        f"C16 {pins['C16.2']} {pins['C16.1']} {100*scale}n Rser=.012 Lser=.6n",
        f"Bup {hi} out I=V({hi},out)*(V(cmd)/3.3)**2/18",
        f"Bdown out {lo} I=V(out,{lo})*(1-V(cmd)/3.3)**2/18",
        trace("buffer", "out buf"), "R5 buf gtrace 82")))
    winding_pf = 1e9/((2*math.pi*770)**2*330)
    return drive.replace(net, "RL load dline 33", "\n".join((
        "RL load before 32.4", trace("series", "before lc"),
        "LL3 lc dline 330n Rser=1.0036", f"Cwind lc dline {winding_pf}p")))


def legacy(net, loss):
    return "\n".join(line+f" Rpar={loss}" if line.startswith(
        ("Lgrid", "Lpad", "Ldamp", "Ldrain", "Lgtrace", "Lbuffer", "Lseries")) else line
        for line in net.splitlines())


def skin_branch(temp, hz=900e6):
    """Return DC sheet resistance and a passive one-pole *increment* in SI."""
    rho = 1.724e-8*(1+.00393*(temp-20))
    if not (rho > 0 and hz > 0):
        raise ValueError("Positive resistivity and frequency required")
    omega = 2*math.pi*hz
    depth = math.sqrt(2*rho/(omega*4e-7*math.pi))
    dc = rho/35e-6
    k = (1+1j)/depth
    delta = rho*k/cmath.tanh(k*35e-6)-dc
    # Fit the incremental impedance of a parallel RL at one frequency.
    return dc, abs(delta)**2/delta.real, abs(delta)**2/(omega*delta.imag)


def copper(net, temp):
    dc, resistance, inductance = skin_branch(temp)
    lines = []
    count = 0
    for line in net.splitlines():
        if line.startswith(("Lgrid", "Lpad", "Ldamp", "Ldrain", "Lgtrace", "Lbuffer", "Lseries")):
            name, start, end, value, loss = line.split()
            squares = float(loss.removeprefix("Rser="))/dc
            if not squares > 0:
                raise Unverified("invalid_c6_copper")
            node = f"skin{count}"
            lines.append(f"L{node} {start} {node} {inductance*squares} Rser=0 Rpar={resistance*squares}")
            line = f"{name} {node} {end} {value} {loss}"
            count += 1
        lines.append(line)
    if not count:
        raise Unverified("missing_c6_copper")
    return "\n".join(lines)


def screen(result, rows):
    result["peak_vds_v"] = max(x[3] for x in rows)
    for key, limit in (("peak_vds_v", 12), ("extended_energy_nj", 1.8), ("pulse_error_mv", 10)):
        if result[key] >= limit and key not in result["failed"]:
            result["failed"].append(key)
    return result


def diagnostic(rows, active):
    if not active:
        return screen(dict(board.port_metrics(rows), failed=[]), rows)
    # Short leading-edge fixture only. Do not infer full-pulse energy.
    if (not rows or rows[0][0] != 0 or abs(rows[-1][0]-1.3) > 1e-6
            or any(len(x) != len(plane.COLUMNS) or not all(map(math.isfinite, x)) for x in rows)
            or any(not 0 < y[0]-x[0] <= .0051 for x, y in zip(rows, rows[1:]))
            or any(abs(x[9]-4) > .00001 for x in rows)
            or abs(rows[0][11]) > .001 or rows[-1][5] < 3 or not .097 <= rows[-1][11] <= .103):
        raise Unverified("c6_isolation_trace")
    rail = [x[6] for x in rows if x[0] > 1.12]
    error = 1000*max(abs(x[7]-3.3) for x in rows if x[0] >= 1)
    return dict(pulse_error_mv=error, u3_pp_mv=1000*(max(rail)-min(rail)),
                failed=["pulse_error_mv"] if error >= 10 else [])


def isolation(net, temp, active, deadtime):
    net = copper(board.port_net(net), temp)
    if deadtime:
        net = drive.replace(net, "(V(cmd)/3.3)**2", "max(0,2*V(cmd)/3.3-1)")
        net = drive.replace(net, "(1-V(cmd)/3.3)**2", "max(0,1-2*V(cmd)/3.3)")
    if active:
        net = drive.replace(net, "Vrail rail 0 3.3", "Xld rail nca 0 vin ncb vin ADP121 K=1/4125\n.lib ADP121.sub")
        net = drive.replace(net, "14u 0 10n", "1.3u 0 5n")
    return net


# Each job is a fixed input tuple, including the solver step and the model.
def jobs(check):
    if check == "supply":
        return [((v, t, 0), 8, 35, "steady") for v, t in drive.SUPPLIES]
    if check == "loss":
        return [(CORNERS[2], 8, step, label) for step, label in
                ((5, "adp121"), (10, "port"), (10, "nonoverlap"))]
    if check == "stress":
        return [(CORNERS[2], 8, 35, "weak"), (CORNERS[2], 6, 17.5, "fine")]
    if check == "pdn":
        return [(key, 8, 35, "distributed") for key in CORNERS]
    raise ValueError("Unknown C6 check")


def job_net(mesh, libs, job):
    corner, _, step, label = job
    net = circuit(mesh, libs, corner, 35 if label in DIAGNOSTICS else step, sustained=label == "steady")
    if label == "steady":
        if corner == (5.25, 65, 0):
            net = drive.replace(net, "method=gear", "method=gear bypass=0 reltol=.0005")
    elif label in DIAGNOSTICS:
        net = isolation(net, corner[1], label == "adp121", label == "nonoverlap")
    else:
        net = legacy(net, 1.5 if label == "weak" else .75)
    if "cshunt" in net.lower():
        raise Unverified("unexpected_c6_shunt")
    return net


def measure(job, rows):
    corner, pitch, step, label = job
    if label == "steady":
        case = drive.operating_point(rows, *corner[:2], True)
    elif label in DIAGNOSTICS:
        case = diagnostic(rows, label == "adp121")
    else:
        case = screen(c5.assess(rows, corner, step), rows)
        case["copper_rpar_ohm"] = 1.5 if label == "weak" else .75
    return dict(case, variant=label, pitch_mm=pitch, step_ns=step, temperature_c=corner[1], skew=corner[2])


def summarize(check, cases):
    if [(x["variant"], x["pitch_mm"], x["step_ns"], x["temperature_c"], x["skew"])
        for x in cases] != [(label, pitch, step, key[1], key[2]) for key, pitch, step, label in jobs(check)]:
        raise Unverified("missing_c6_cases")
    if check in ("supply", "pdn"):
        return c5.summarize(check, cases)
    if check == "stress" and any(x["volts"] != CORNERS[2][0] for x in cases):
        raise Unverified("c6_wrong_host")
    out = dict(failed=sorted({k for x in cases for k in x["failed"]}),
               pulse_error_mv=max(x["pulse_error_mv"] for x in cases))
    if check == "stress":
        out["extended_energy_nj"] = max(x["extended_energy_nj"] for x in cases)
    else:
        out.update(u3_pp_mv=cases[0]["u3_pp_mv"], port_error_mv=cases[1]["pulse_error_mv"],
                   active_error_mv=cases[0]["pulse_error_mv"])
    return out


def verify(project, output_dir, *, timeout=600, engine_version=None, models=None):
    check = project.get("check") if isinstance(project, dict) else None
    if check not in tuple(WARNINGS) or project != dict(FIXED, check=check):
        raise ValueError("请使用 C6 固定复验输入。")
    target = board.m._new_target(output_dir, timeout, maximum=600)
    deadline = time.monotonic()+timeout
    result = dict(check=check, success=False, verdict="unverified", purchase_approved=False,
                  output_dir=str(target), warning=WARNINGS[check])
    report = dict(source=project, cases=[], result=result)
    try:
        if check == "adc":
            from . import sar_edges as adc
            ti = board.m.ti
            exe, report["ngspice"] = ti.solver(deadline, engine_version)
            amp = ti.load_model("TLV9062IDR", models or os.getenv("MULTISIM_MCP_TI_MODELS"))
            report["model"] = ti.MODELS["TLV9062IDR"][2]
            for t, ppm in adc.base.CONDITIONS:
                report["cases"].append(adc.run(exe, deadline, amp, t, ppm))
            metrics = adc.evaluate(report["cases"])
            report["tables"] = {str(ppm): adc.table(report["cases"], ppm) for ppm in (-10, 0, 10)}
        else:
            meshes, libs = geometry(), plane.libraries(models=models)
            metadata(report, check)
            for i, job in enumerate(jobs(check)):
                net = job_net(meshes[str(job[1])], libs, job)
                rows = plane.solve(libs, net, deadline, buck=check != "loss", limit_s=540)
                case = measure(job, rows)
                case["trace"] = drive.store_wave(target, f"{check}-{i}.json.gz", rows)
                report["cases"].append(case)
                del rows
            metrics = summarize(check, report["cases"])
        board.m.ti.remaining(deadline)
        result.update(metrics, verdict="rejected" if metrics["failed"] else "partial")
    except Unverified as exc:
        result.update(reason=str(exc), completed=len(report["cases"]))
        failed = sorted({k for case in report["cases"] for k in case.get("failed", ())})
        if failed:
            result.update(verdict="rejected", failed=failed, incomplete=True)
    (target/"evidence.json").write_text(json.dumps(report, allow_nan=False, ensure_ascii=False), encoding="utf8")
    return result


def metadata(report, check):
    columns = ["time_us", *plane.COLUMNS[1:]]
    if check == "supply":
        columns = ["time_us", "out_v", "bus_v", "out_a", "entry_v", "ldo_in_a",
                   "rail_v", "sink_v", "term_v", "vin_v", "source_a", "sense_a"]
    if check == "loss":
        report.update(anchor_hz=900e6, thickness_um=35, fixture_vin_v=4)
    report.update(geometry_sha256=GEOMETRY, ltspice="26.1.1", columns=columns, cshunt_pf=0,
                  model_sha256=dict(ADP121=plane.ADP121, LTC3601=board.m.closed.DIGEST,
                                    CSD13380F3=board.m.solver.MODELS["CSD13380F3"][2]))
