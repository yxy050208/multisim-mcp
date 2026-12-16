"""C7 fixture. Keep impedance, driver, rail and code-error evidence separate."""
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
import time

from . import logic_ibis as u
from . import rail_c6 as c
from . import sar_reference_replay as replay

Unverified = c.Unverified
GEOMETRY = "47adce2b8db31f7c77d9a7c1c46824006fe2e3cf9e64944714b6e083a8387d62"
FIXED = dict(kind="rail-sar-v13", revision="C7")
WARNINGS = {
    "pdn": "原厂 IBIS 典型曲线的近似。固定 1.5 Ω 阻尼，另查 stress。",
    "stress": "独立支路及单频铜损敏感性。局部试验不证明整链通过。",
    "impedance": "仅测 ADP121 宏模型小信号阻抗和 IBIS 测试负载复现误差，非实板。",
    "adc": "固定前端保持值，叠加动态参考和假设非线性。非实测。",
}


def geometry():
    package = Path(__file__).parent/"plane_reference/c7.json"
    source = Path(__file__).resolve().parents[2]/"examples/plane-sar/c7/mesh.json"
    try:
        data = (package if package.exists() else source).read_bytes()
    except OSError as exc:
        raise Unverified("missing_c7_geometry") from exc
    if hashlib.sha256(data).hexdigest() != GEOMETRY:
        raise Unverified("c7_geometry_changed")
    return json.loads(data)


def circuit(mesh, libs, corner, model, step=35, *, fixture=False, loss="weak"):
    if mesh["revision"] != "C7" or loss not in ("weak", "strong", "skin"):
        raise ValueError("Expected C7 copper and a supported loss fixture")
    net = c.circuit(dict(mesh, revision="C6"), libs, corner, step)
    if fixture:
        net = c.board.port_net(net)
    pins = {k: v["pad"] for k, v in mesh["pins"].items()}
    scale = c.board.m.factors(*corner[1:])["capacitance_scale"]
    # Same footprint, distinct Coilcraft inductors in the load and gate paths.
    net = c.drive.replace(net, "lc dline 330n Rser=1.0036", "lc dline 390n Rser=1.1099")
    net = c.drive.replace(net, f"Cwind lc dline {1e9/((2*math.pi*770)**2*330)}p",
                          f"Cwind lc dline {1e9/((2*math.pi*700)**2*390)}p")
    branch = mesh["gseries"]
    resistance = branch["mohm"]*(1+.00393*(corner[1]-20))/1000
    high, low = pins["U6.5"], pins["U6.3"]
    cap = f"C17 {pins['C17.1']} {pins['C17.2']} {100*scale}n Rser=.012 Lser=.6n"
    cap += f"\nC18 {pins['C18.1']} {pins['C18.2']} {100*scale}n Rser=.012 Lser=.6n"
    net = c.drive.replace(net, f"Bup {high} out I=V({high},out)*(V(cmd)/3.3)**2/18", cap)
    net = c.drive.replace(net, f"Bdown out {low} I=V(out,{low})*(1-V(cmd)/3.3)**2/18",
                          u.stimulus(model, 1 if fixture else 622)+"\n"+u.stage(model, high, low, "out"))
    net = c.drive.replace(net, "R5 buf gtrace 82", "\n".join((
        "LL4 buf gx 680n Rser=2.3554", f"Cw4 buf gx {1e9/((2*math.pi*535)**2*680)}p",
        f"Lseriesgate gx gy {branch['nh']}n Rser={resistance}", "R5 gy gtrace 97.6")))
    return c.copper(net, corner[1]) if loss == "skin" else c.legacy(net, 1.5 if loss == "weak" else .75)


def impedance(libs, load, deadline):
    """Bare model output Z. Positive AC current injected into VOUT."""
    net = f"""* ADP121 small signal
Vvin vin 0 4
Xld rail nca 0 vin ncb vin ADP121 K=1/4125
.lib ADP121.sub
Iprobe 0 rail DC {-load} AC 1
.temp 65
.options plotwinsize=0 threads=1
.save V(rail)
.ac dec 80 100 3G
.end
"""
    with tempfile.TemporaryDirectory(prefix="adp-z-") as work:
        path = Path(work)/"probe.cir"
        (path.parent/"ADP121.sub").write_bytes(libs[-1])
        path.write_text(net, encoding="ascii")
        version, tr = c.plane.m.c1.lt.run_native(libs[0], path, c.board.m.ti.remaining(deadline))
    if (version != "26.1.1" or tr["columns"] != ["frequency", "V(rail)"]
            or tr["value_representation"] != "magnitude"):
        raise Unverified("wrong_ac_trace")
    rows = [[a[0], a[1], b[1]] for a, b in zip(tr["real_rows"], tr["imaginary_rows"])]
    if (len(rows) != 600 or rows[0][0] != 100 or not math.isclose(rows[-1][0], 3e9)
            or any(y[0] <= x[0] for x, y in zip(rows, rows[1:]))
            or not all(math.isfinite(v) for row in rows for v in row)):
        raise Unverified("ac_axis")
    return dict(dc_load_a=load, vin_v=4., temp_c=65, columns=["hz", "real_ohm", "imag_ohm"],
                near_900mhz=min(rows, key=lambda row: abs(row[0]-9e8)), rows=rows)


def probe(libs, model, report, deadline):
    records = report["fixtures"] = u.validate(model, libs[0], deadline)
    for load in (.011, .11):
        report["cases"].append(impedance(libs, load, deadline))
    return dict(peak_mv=max(row["peak_mv"] for row in records),
                crossing_ps=max(abs(row["crossing_ps"]) for row in records),
                near_900mhz=[row["near_900mhz"] for row in report["cases"]],
                failed=[])


def isolate(net):
    net = c.drive.replace(net, "Vrail rail 0 3.3", "Xld rail nca 0 vin ncb vin ADP121 K=1/4125\n.lib ADP121.sub")
    return c.drive.replace(net, "14u 0 10n", "1.3u 0 5n")


def measure(rows, corner, step):
    return c.screen(c.c5.assess(rows, corner, step), rows)


# Ordered entries enable a complete run, or a bounded replay of one corner.
PDN = tuple((key, 8, 35, "weak", "chain") for key in c.CORNERS)
STRESS = tuple((c.CORNERS[2], 8, 35, loss, mode)
               for loss in ("weak", "skin") for mode in ("active", "port")) + (
    (c.CORNERS[2], 6, 17.5, "weak", "chain"), (c.CORNERS[2], 8, 35, "strong", "chain"))


def job_net(meshes, libs, model, job):
    key, pitch, step, loss, mode = job
    net = circuit(meshes[str(pitch)], libs, key, model, step, fixture=mode != "chain", loss=loss)
    if "cshunt" in net.lower():
        raise Unverified("unexpected_c7_shunt")
    return isolate(net) if mode == "active" else net


def assess(job, rows):
    key, pitch, step, loss, mode = job
    if mode == "chain":
        case = measure(rows, key, step)
    else:
        case = c.diagnostic(rows, mode == "active")
        step = 5 if mode == "active" else 10
    return dict(case, mode=mode, loss=loss, pitch_mm=pitch, step_ns=step,
                temperature_c=key[1], skew=key[2])


def summarize(jobs, cases):
    expected = [(k[1], k[2], pitch, step if mode == "chain" else 5 if mode == "active" else 10, loss, mode)
                for k, pitch, step, loss, mode in jobs]
    if not expected or expected != [(x["temperature_c"], x["skew"], x["pitch_mm"], x["step_ns"],
                                     x["loss"], x["mode"]) for x in cases]:
        raise Unverified("c7_incomplete")
    if any(mode == "chain" and row["volts"] != key[0]
           for (key, _, _, _, mode), row in zip(jobs, cases)):
        raise Unverified("c7_supply_mismatch")
    if jobs == PDN:
        return c.c5.summarize("pdn", cases)
    summary = dict(failed=sorted({k for x in cases for k in x["failed"]}))
    for mode in ("chain", "active", "port"):
        rows = [x for x in cases if x["mode"] == mode]
        if rows:
            summary[mode+"_error_mv"] = max(x["pulse_error_mv"] for x in rows)
    return summary


def metadata(check):
    return dict(source=dict(FIXED, check=check), cases=[], ltspice="26.1.1",
                ibis_sha256=u.DIGEST, geometry_sha256=GEOMETRY, cshunt_pf=0,
                columns=["time_us", *c.plane.COLUMNS[1:]],
                model_sha256=dict(ADP121=c.plane.ADP121, LTC3601=c.board.m.closed.DIGEST,
                                  CSD13380F3=c.board.m.solver.MODELS["CSD13380F3"][2]))


def verify(project, output_dir, *, timeout=600, engine_version=None, models=None):
    from . import rail_c7

    return verify_board(rail_c7, project, output_dir, timeout, engine_version, models)


def verify_board(board, project, output_dir, timeout, engine_version, models):
    revision = board.FIXED["revision"]
    check = project.get("check") if isinstance(project, dict) else None
    if not isinstance(check, str) or check not in board.WARNINGS:
        raise ValueError(f"请使用 {revision} 固定复验输入。")
    if check == "supply":
        jobs = board.SUPPLY
    elif check == "pdn":
        jobs = board.PDN
    elif check == "stress":
        jobs = board.STRESS
    else:
        jobs = (board.ADC_JOB if hasattr(board, "ADC_JOB") else board.PDN[2],)
    fixed = dict(board.FIXED, check=check)
    if "index" in project and check in ("pdn", "stress", "supply"):
        i = project["index"]
        if type(i) is not int or not 0 <= i < len(jobs):
            raise ValueError(f"{revision} 工况序号超出范围。")
        jobs, fixed["index"] = (jobs[i],), i
    if project != fixed:
        raise ValueError(f"{revision} 不接受自定义网表或测量门限。")
    budget = getattr(board, 'MAX_TIMEOUT', 600)
    target = c.board.m._new_target(output_dir, timeout, maximum=budget)
    deadline = time.monotonic()+timeout
    result = dict(check=check, verdict="unverified", success=False, purchase_approved=False,
                  output_dir=str(target), warning=board.WARNINGS[check])
    report = board.metadata(check)
    report.update(source=fixed, result=result)
    try:
        model = None if check == "supply" else u.load()
        meshes = board.geometry()
        libs = getattr(board, "libraries", c.plane.libraries)(models=models)
        if check == "impedance":
            metrics = probe(libs, model, report, deadline)
        else:
            options = board.solve_options(libs)
            sampler = board.replay
            for i, job in enumerate(jobs):
                net = board.job_net(meshes, libs, model, job)
                rows = c.plane.solve(libs, net, deadline, buck=job[-1] in ("chain", "supply"),
                                     limit_s=budget-20, **options)
                case = board.assess(job, rows)
                if hasattr(board, "net_evidence"):
                    case.update(board.net_evidence(job, net, libs))
                case["trace"] = c.drive.store_wave(target, f"{check}-{i}.json.gz", rows)
                report["cases"].append(case)
                if check == "adc":
                    report["references"] = sampler.sequence(rows)
                del rows
            metrics = board.summarize(jobs, report["cases"])
            if check == "adc":
                ti = c.board.m.ti
                exe, report["ngspice"] = ti.solver(deadline, engine_version)
                amp = ti.load_model("TLV9062IDR", os.getenv("MULTISIM_MCP_TI_MODELS") or models)
                report["model_sha256"]["TLV9062"] = ti.MODELS["TLV9062IDR"][2]
                data = report["samples"] = []
                for t, ppm in getattr(board, "ADC_CONDITIONS", sampler.adc.base.CONDITIONS):
                    data.append(board.run_adc(exe, deadline, amp, t, ppm))
                extra, report["timings"] = sampler.evaluate(data, report["references"])
                extra["failed"] = sorted(set(extra["failed"]+metrics["failed"]))
                metrics.update(extra)
        c.board.m.ti.remaining(deadline)
        result.update(metrics, verdict="rejected" if metrics["failed"] else "partial")
    except (Unverified, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        reason = str(exc) if isinstance(exc, Unverified) else f"{revision.lower()}_solver_or_data_error"
        result.update(reason=reason, completed=len(report["cases"]))
        failed = sorted({k for case in report["cases"] for k in case.get("failed", ())})
        if failed:
            result.update(verdict="rejected", failed=failed, incomplete=True)
    (target/"evidence.json").write_text(json.dumps(report, allow_nan=False, ensure_ascii=False), encoding="utf8")
    return result


def solve_options(libs):
    return {}


run_adc = replay.adc.run
