"""Fixed-host cold start. ADI closed-loop buck and TI LDO in LTspice, local libraries only."""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
import time
import zipfile

from . import buck_design, ltspice_backend as lt, rail_sar_solver as solver, ti_dual as ti
from . import sar_calibration as cal
from .opamp_substitution import _new_target, _numbers
from .rail_sar_metrics import Trace, assess, measure

DIGEST = "f2f2cfa79d08d95937604049101d4fafc32f47acbdede418e5ff7d889961b6f9"
COLUMNS = ["time", "V(bus)", "V(fb)", "V(rail)", "V(sw)", "V(vbuck)", "V(vin)", "I(Vs)"]
# The limiting stage is a requirement on the board, not a vendor switch model.
CASES = ((4.75, .270), (5.25, .290), (4.75, .290), (5.25, .270))


def validate(project):
    loop = project.get("loop")
    base = {k: v for k, v in project.items() if k != "loop"}
    if project.get("kind") != "rail-sar-v5" or not isinstance(loop, dict):
        raise ValueError("请提供 rail-sar-v5 闭环复验工程。")
    _numbers(loop, {"mohm": (1, 300), "nh": (.1, 100)})
    buck_design.validate(dict(base, kind="rail-sar-v4"))
    a, p = project["architecture"], project["power"]
    if (loop != {"nh": a["path_nh"], "mohm": a["path_mohm"]}
            or project["input_v"] != .55 or project["calibration"]["reference_v"] != [.12, .64]
            or project["calibration"]["check_v"] != [.333, .334443]
            or project["calibration"]["min_ksps"] > cal.frame_rate(project)
            or project["calibration"]["max_error_lsb"] > .5 or project["limits"]["max_static_mv"] > 10
            or a["max_rail_pp_mv"] > .5 or a["max_input_pp_mv"] > 10
            or p["ramp_us"] != 100 or p["source_ohm"] != .2 or p["max_ready_us"] > 500
            or p["max_inrush_ma"] > 300 or project["load_ohm"] != 33 or project["cout_uf"] != 3.3
            or a["ldos"] != ["TLV73333PDBVR"] or a["upper_ohm"] != [57600]
            or a["damping_ohm"] != [.22] or a["filter_id"] != ["standard"]
            or project["isolation_ohm"] not in (100, 105) or project["delay_us"] != 15
            or project["clock_khz"] != 800 or project["load_pf"] != 1200
            or project["calibration"]["correction"] != {"gain_q20": 1049530, "offset_q20": -534982}):
        raise ValueError("闭环夹具的供电、负载、采样时序或校准参数不匹配。")


def library(exe):
    try:
        with zipfile.ZipFile(Path(exe).parent/"lib.zip") as z, z.open("lib/sub/LTC3601.sub") as f:
            data = f.read(65537)
    except (OSError, zipfile.BadZipFile, KeyError, RuntimeError) as exc:
        raise ti.Unverified("ltc3601_library_missing") from exc
    if hashlib.sha256(data).hexdigest() != DIGEST:
        raise ti.Unverified("ltc3601_digest_mismatch")
    return data


def circuit(loop, volts, limit, ldo, step_ns, *, front=None, temperature=27, stop_us=650):
    # Pin order of the 17-terminal ADI model, including repeated SW and VIN.
    inlet = front if front is not None else f"Blimit term bus I=limit((V(term)-V(bus))/.12,-{limit},{limit})"
    upper, cout, fifth = (59500, 1, "nc") if front is not None else (57600, 3.3, "sw")
    bypass = "C3 rail 0 100n\nC4 rail 0 100n\n" if front is not None else ""
    probes = " V(term) V(base) V(off) V(imax)" if front is not None else ""
    return f"""* LTC3601 forced continuous, internal compensation
Vs src 0 PWL(0 0 1u 0 101u {volts})
Rs src term .2
{inlet}
Cin bus 0 10u Rser=0.01
Xb 0 pg sw sw {fifth} boost vcc vbuck 0 vcc fb vcc vcc bus bus bus 0 LTC3601
Rpg vcc pg 100k
Cint vcc 0 1u
Cboost boost sw 100n
L1 sw vbuck 2.2u Rser=0.06
Cbulk vbuck 0 10u Rser=0.01
Ru vbuck fb {upper}
Rd fb 0 10000
Cff vbuck fb 22p
Rdamp vbuck lin {0.22+loop['mohm']/1000}
Lpath lin vin {loop['nh']}n
C1 vin 0 2.2u
Xld vin vin rail 0 TLV73333P_TRANS
C2 rail 0 {cout}u
{bypass}Ridle rail 0 300
Ipulse rail 0 PULSE(0 .100 622u 20n 20n 8u 100u)
{ldo}
.lib LTC3601.sub
.save V(rail) V(vin) V(bus) V(vbuck) I(Vs) V(fb) V(sw){probes}
.options plotwinsize=0 threads=1
.temp {temperature}
.tran 0 {stop_us}u 0 {step_ns}n
.end"""


def run_lt(exe, data, net, deadline, *, limiter=None, columns=COLUMNS):
    try:
        with tempfile.TemporaryDirectory(prefix="eda-closed-") as tmp:
            root = Path(tmp)
            (root/"LTC3601.sub").write_bytes(data)
            if limiter is not None:
                (root/"LT3065.sub").write_bytes(limiter)
            path = root/"fixture.cir"
            path.write_text(net, encoding="ascii")
            version, raw = lt.run_native(exe, path, min(150, ti.remaining(deadline)))
            log = lt._text(path.with_suffix(".log")).lower()
            if (version != "26.1.1" or "total elapsed time:" not in log
                    or any(s in log for s in ("undefined symbol", "timestep too small", "error:"))):
                raise ti.Unverified("ltspice_version_or_model")
            if raw["columns"] != columns or raw["value_representation"] != "real":
                raise ti.Unverified("closed_trace_columns")
            return raw["rows"]
    except subprocess.TimeoutExpired as exc:
        raise ti.Unverified("timeout") from exc
    except (OSError, ValueError, OverflowError) as exc:
        raise ti.Unverified("closed_solver_error") from exc


def metrics(project, rows, volts, limit, step_ns):
    if (not rows or rows[0][0] != 0 or abs(rows[-1][0]-650) > 1e-6
            or any(len(x) != 8 or not all(map(math.isfinite, x)) for x in rows)
            or any(not 0 < y[0]-x[0] <= step_ns*.00101 for x, y in zip(rows, rows[1:]))):
        raise ti.Unverified("closed_time_axis")
    if limit is None:
        if project["kind"] != "rail-sar-v6":
            raise ti.Unverified("missing_limiter")
    else:
        _check_ideal_source(rows, volts, limit)
    if abs(rows[0][3]) > .01 or abs(rows[0][5]) > .01 or min(x[7] for x in rows) > -.1:
        raise ti.Unverified("closed_precharged_or_idle")
    return _loaded_metrics(project, rows, volts, limit, step_ns)


def _check_ideal_source(rows, volts, limit):
    for t, bus, _, _, _, _, _, current in rows:
        drive = volts*min(1, max(0, (t-1)/100))
        expected = max(-limit, min(limit, (drive-bus)/.32))
        if abs(current+expected) > .001:
            raise ti.Unverified("closed_wrong_source")


def _loaded_metrics(project, rows, volts, limit, step_ns):
    end = next(i for i, x in enumerate(rows) if x[0] >= 620)
    band = project["limits"]["max_static_mv"]/1000
    last = max(i for i in range(end) if abs(rows[i][3]-3.3) > band)
    ready = rows[last+1][0]-1 if last+1 < end else None
    tail = rows[end:]
    stable = [x for x in tail if x[0] >= 645]
    edges = sum(a[4] < 2 <= b[4] for a, b in zip(stable, stable[1:]))
    if (not 6 <= edges <= 14 or not all(.56 < x[2] < .64 and 3.85 < x[5] < 4.20 for x in stable)
            or not any(x[3] < 3.299 for x in tail if 622 < x[0] < 630)):
        raise ti.Unverified("closed_feedback_or_pulse")
    def pp(i):
        values = [x[i] for x in stable]
        return 1000*(max(values)-min(values))
    cfg, arch = project["power"], project["architecture"]
    measures = dict(ready_us=ready, inrush_ma=-1000*min(x[7] for x in rows),
                    startup_overshoot_mv=1000*(max(x[3] for x in rows[:end])-3.3),
                    rail_pp_mv=pp(3), buck_pp_mv=pp(5), intermediate_pp_mv=pp(6),
                    peak_path_mv=1000*max(abs(x[5]-x[6]) for x in tail),
                    headroom_mv=1000*(min(x[6] for x in tail)-3.3-.270))
    bounds = dict(ready_us=cfg["max_ready_us"], inrush_ma=cfg["max_inrush_ma"],
                  startup_overshoot_mv=cfg["max_startup_overshoot_mv"],
                  rail_pp_mv=arch["max_rail_pp_mv"], intermediate_pp_mv=arch["max_input_pp_mv"])
    failed = [k for k, v in bounds.items() if measures[k] is None or measures[k] > v]
    if measures["headroom_mv"] < cfg["min_headroom_mv"]:
        failed.append("headroom_mv")
    return dict(volts=volts, limit_a=limit, step_ns=step_ns, failed=failed, **measures)


def rail_source(rows, tolerance_uv):
    """Retain actual knots, including both endpoints; bound error at every original knot."""
    pts = [(x[0]-620, x[3]) for x in Trace(rows).window(620, 650)]
    keep = {0, len(pts)-1}
    stack = [(0, len(pts)-1)]
    while stack:
        a, b = stack.pop()
        t, v = pts[a]
        slope = (pts[b][1]-v)/(pts[b][0]-t)
        error, split = max(((abs(y-v-slope*(x-t)), i)
                            for i in range(a+1, b) for x, y in [pts[i]]), default=(0, a))
        if error > tolerance_uv*1e-6:
            keep.add(split)
            stack.extend(((a, split), (split, b)))
    if len(keep) > 4000:
        raise ti.Unverified("rail_replay_oversized")
    return "Vrail rail 0 PWL("+" ".join(f"{pts[i][0]:.14g}u {pts[i][1]:.14g}" for i in sorted(keep))+")"


def sample_trace(c, source, models, exe, deadline, fine, pre):
    net = solver.fixture(c, pre).replace(solver.supply(c), source, 1)+models
    if c.get("kind") in ("rail-sar-v8", "rail-sar-v9"):
        gate = 1500 if c["kind"] == "rail-sar-v8" else c["gate_ohm"]
        if net.count("Rgk cmd gs 47") != 1 or gate not in (120, 160, 1500):
            raise ti.Unverified("plane_gate_changed")
        net = net.replace("Rgk cmd gs 47", f"Rgk cmd gs {gate}\nRpd cmd 0 100k", 1)
    return Trace(solver._transient(exe, deadline, net, solver.COLUMNS, .0025 if fine else .005, 30))


def sample(c, source, models, exe, deadline, fine):
    runs = {}
    for pre in (None, "low", "high"):
        tr = sample_trace(c, source, models, exe, deadline, fine, pre)
        if pre is None:
            ref = tr
            continue
        run = measure(c, ref, tr, pre)
        code = cal.raw_code(run)
        run.update(raw=code, boundary_lsb=.5-abs(code-4096*run["held_v"]/run["rail_sample_v"]),
                   residual_lsb=abs(cal.correct(code, c["calibration"]["correction"])-cal.ideal(c["input_v"])))
        runs[pre] = run
    record = assess(c, runs)
    if c.get("kind") in ("rail-sar-v8", "rail-sar-v9"):
        record["regulator"] = "ADP121-AUJZ33R7"
    if any(x["residual_lsb"] > c["calibration"]["max_error_lsb"] for x in runs.values()):
        record["failed"].append("absolute_error")
    return dict(record, input_v=c["input_v"], isolation_ohm=c["isolation_ohm"], fine=fine)


def replay(p, rows, case, models, exe, deadline):
    # One-way waveform replay. The LT fixture already drew the 100 mA load.
    rows[-1][0] = 650.
    cfg = p["calibration"]
    values = [*cfg["reference_v"], p["input_v"], *cfg["check_v"]]
    case.update(baseline=[], sampling=[])
    first = {}
    for fine in (False, True):
        source = rail_source(rows, .5 if fine else 1)
        c = dict(p, source_v=case["volts"])
        if p["isolation_ohm"] == 100:
            case["baseline"].append(sample(dict(c, input_v=.334443), source, models, exe, deadline, fine))
        for v in values:
            point = sample(dict(c, isolation_ohm=105, input_v=v), source, models, exe, deadline, fine)
            case["sampling"].append(point)
            case["failed"].extend(point["failed"])
            codes = [run["raw"] for run in point["runs"].values()]
            if fine and codes != first[v]:
                raise ti.Unverified("closed_replay_disagreement")
            first[v] = codes


def thermal(p, upper=57600):
    # Same DBV heat/headroom budget as v4. Replace the old front-end package.
    t = p["thermal"]
    row = buck_design.screen(p, upper, p["regulator"], .22, "standard")
    tj = t["max_ambient_c"]+row["buck_loss_mw"]*.001*45*t["theta_scale"]
    margin = p["power"]["max_junction_c"]-max(tj, row["ldo_tj_c"])
    failed = [x for x in row["failed"] if x != "thermal_margin"]
    if margin < t["min_margin_c"]:
        failed.append("thermal_margin")
    return dict(buck_tj_c=tj, ldo_tj_c=row["ldo_tj_c"], margin_c=margin, failed=failed)


def verify(project, output_dir, *, timeout=120, engine_version=None, models=None):
    validate(project)
    target = _new_target(output_dir, timeout, maximum=600)
    deadline = time.monotonic()+timeout
    opamps = models or os.getenv("MULTISIM_MCP_TI_MODELS")
    power = models or os.getenv("MULTISIM_MCP_POWER_MODELS") or opamps
    heat = thermal(project)
    result = dict(success=False, verdict="unverified", purchase_approved=False,
                  output_dir=str(target), buck="LTC3601", limit_ma=[270, 290],
                  warning="行为限流，单向波形回放，沿用 B0 局部寄生。未验证实物、全板或器件误差。",
                  margin_c=round(heat["margin_c"], 4))
    report = dict(source=project, thermal=heat, cases=[], columns=["time_us", *COLUMNS[1:]],
                  models={"LTC3601": DIGEST, "TLV9062IDR": ti.MODELS["TLV9062IDR"][2],
                          **{k: solver.MODELS[k][2] for k in ("CSD13380F3", project["regulator"])}})
    try:
        exe = lt.executable()
        if not exe:
            raise ti.Unverified("ltspice_missing")
        data = library(exe)
        ng, result["ngspice"] = ti.solver(deadline, engine_version)
        ldo = solver.library(project["regulator"], power)
        amps = solver.library("CSD13380F3", power)+"\n"+ti.load_model("TLV9062IDR", opamps)
        cases = report["cases"]
        for i, (v, limit) in enumerate(CASES):
            step = 35 if i < 2 else 17.5
            rows = run_lt(exe, data, circuit(project["loop"], v, limit, ldo, step), deadline)
            result["ltspice"] = "26.1.1"
            for x in rows:
                x[0] *= 1e6
            case = metrics(project, rows, v, limit, step)
            cases.append(case)
            case["trace"] = f"startup-{i}.json.gz"
            with gzip.open(target/case["trace"], "xt", compresslevel=1, encoding="ascii") as stream:
                json.dump(rows, stream, allow_nan=False, separators=(",", ":"))
            replay(project, rows, case, amps, ng, deadline)
            del rows
        ti.remaining(deadline)
        failed = sorted(set(heat["failed"]).union(*(x["failed"] for x in cases)))
        samples = [run for x in cases for pt in x["sampling"] for run in pt["runs"].values()]
        ready = [x["ready_us"] for x in cases]
        result.update(failed=failed, verdict="rejected" if failed else "partial",
                      modeled_limits_met=not failed, cases=len(cases), isolation_ohm=105,
                      ready_us=None if None in ready else round(max(ready), 4),
                      residual_lsb=round(max(x["residual_lsb"] for x in samples), 6),
                      boundary_lsb=round(min(x["boundary_lsb"] for x in samples), 6),
                      **{k: round(max(x[k] for x in cases), 6)
                         for k in ("inrush_ma", "rail_pp_mv", "buck_pp_mv", "intermediate_pp_mv")})
        if not failed:
            path = target/"candidate-project.json"
            path.write_text(json.dumps(dict(project, isolation_ohm=105), indent=2), encoding="utf8")
            result["candidate"] = str(path)
    except ti.Unverified as exc:
        result["reason"] = str(exc)
    (target/"evidence.json").write_text(json.dumps(dict(report, result=result), indent=2,
                                                   allow_nan=False), encoding="utf8")
    return result
