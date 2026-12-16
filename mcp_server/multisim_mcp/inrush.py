"""C1 front end. Local, digest-pinned vendor models only. No ideal current clamp."""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import time
from pathlib import Path
import zipfile

from . import closed_buck as closed, ltspice_backend as lt, rail_sar_solver as solver, ti_dual as ti
from .opamp_substitution import _new_target

LT3065 = "f3c50f6c44977c90b0b70f018c4e65f38f279a7f0d0b5a477cd64e639f3c03ee"
BC817 = "1ef3a0a7d6ca3c0180cfd4768d80d327eae871f1a0889d8d769302d019902a78"
COLUMNS = ["time", "V(base)", "V(bus)", "V(fb)", "V(imax)", "V(off)", "V(rail)",
           "V(sw)", "V(term)", "V(vbuck)", "V(vin)", "I(Vs)"]
ORDER = tuple(COLUMNS.index(name) for name in closed.COLUMNS)


def validate(p):
    # v6 locks the populated board BOM. Apply the common host and SAR constraints
    # without opening the v4 search space to the C1-only divider.
    if (p.get("kind") != "rail-sar-v6" or not isinstance(p.get("architecture"), dict)
            or p["architecture"].get("upper_ohm") != [59500] or p.get("isolation_ohm") != 105
            or type(p.get("cout_uf")) not in (int, float) or p["cout_uf"] != 1):
        raise ValueError("请使用 C1 板 59.5 kΩ、1 µF 和 105 Ω 的固定配置。")
    closed.validate(dict(p, kind="rail-sar-v5", architecture=dict(p["architecture"], upper_ohm=[57600]),
                         cout_uf=3.3))


def models_from(exe):
    try:
        with zipfile.ZipFile(Path(exe).parent/"lib.zip") as z:
            with z.open("lib/sub/LT3065.sub") as f:
                limiter = f.read(65537)
            with z.open("lib/cmp/standard.bjt") as f:
                text = f.read(2_000_000).decode("utf-16-le")
            line, = (x for x in text.splitlines() if x.startswith(".model BC817-40 "))
    except (OSError, KeyError, zipfile.BadZipFile, ValueError, RuntimeError) as exc:
        raise ti.Unverified("inrush_library_missing_or_ambiguous") from exc
    if hashlib.sha256(limiter).hexdigest() != LT3065 or hashlib.sha256(line.encode()).hexdigest() != BC817:
        raise ti.Unverified("inrush_model_changed")
    return limiter, line


def inlet(bjt, skew=0.):
    if skew not in (-.01, -.001, 0., .001, .01):
        raise ValueError("Unsupported precharge resistor corner")
    # Model terminals differ from DD10 physical pad numbers. OUT is collapsed.
    return f"""Cfront term 0 .1u
Xfront term term term pg2 imax byp 0 adj bus LT3065
Rimax imax 0 {1150*(1-skew):.8g}
Rtop bus adj 68.1k
Qpre term base bus BC817-40
Qcut base off 0 BC817-40
Rpre term base {390*(1-skew):.8g}
Rp2 base 0 {560*(1+skew):.8g}
Roff term off {4990*(1+skew):.8g}
Ro2 off 0 {1000*(1-skew):.8g}
{bjt}
Rbot adj 0 10k
Rpg2 bus pg2 150k
.lib LT3065.sub"""


def check_source(raw, volts, step_ns, stop_us):
    if not raw or any(len(x) != len(COLUMNS) or not all(map(math.isfinite, x)) for x in raw):
        raise ti.Unverified("inrush_invalid_trace")
    for row in raw:
        drive = volts*min(1, max(0, (row[0]-1)/100))
        if abs(row[8]-drive-.2*row[11]) > .0001:
            raise ti.Unverified("inrush_wrong_source")
    if (raw[0][0] != 0 or abs(raw[-1][0]-stop_us) > 1e-6
            or any(not 0 < b[0]-a[0] <= step_ns*.00101 for a, b in zip(raw, raw[1:]))):
        raise ti.Unverified("closed_time_axis")


def analyze(p, raw, volts, step_ns, temperature):
    check_source(raw, volts, step_ns, 650)
    rows = [[x[k] for k in ORDER] for x in raw]
    case = closed.metrics(p, rows, volts, None, step_ns)
    del case["limit_a"]
    early = [x for x in raw if 40 < x[0] < 72]
    limiting = [x for x in raw if 110 < x[0] < 150]
    if (not early or not limiting or max(x[1]-x[2] for x in early) < .5
            or not .5 < max(x[4] for x in limiting) < .70 or max(x[1] for x in raw if x[0] > 200) > .4
            or not 4.3 < raw[-1][2] < 4.95):
        raise ti.Unverified("inrush_precharge_or_regulation")
    case.update(temperature_c=temperature, peak_us=max(raw, key=lambda x: -x[11])[0]-1,
                reverse_eb_v=max(x[2]-x[1] for x in raw), peak_imax_v=max(x[4] for x in limiting))
    if case["reverse_eb_v"] >= 5:
        case["failed"].append("precharge_reverse_voltage")
    return case, rows


def run_case(project, exe, libs, ldo, v, temperature, step, target, deadline):
    buck, limiter, bjt = libs
    net = closed.circuit(project["loop"], v, None, ldo, step, front=inlet(bjt), temperature=temperature)
    raw = closed.run_lt(exe, buck, net, deadline, limiter=limiter, columns=COLUMNS)
    for x in raw:
        x[0] *= 1e6
    case, rows = analyze(project, raw, v, step, temperature)
    case["trace"] = f"input-{temperature}-{v}-{step}.json.gz"
    with gzip.open(target/case["trace"], "xt", compresslevel=1, encoding="ascii") as stream:
        json.dump(raw, stream, allow_nan=False, separators=(",", ":"))
    return case, rows


def stress(project, output_dir, *, timeout=600):
    """Paired early-start corners only. No statistical or worst-case claim."""
    validate(project)
    target = _new_target(output_dir, timeout, maximum=600)
    deadline = time.monotonic()+timeout
    cases = []
    summary = dict(verdict="unverified", purchase_approved=False, window_us=175,
                   direction={"R12": -1, "R17": -1, "R18": 1, "R19": 1, "R20": -1})
    try:
        exe = lt.executable()
        if not exe:
            raise ti.Unverified("ltspice_missing")
        buck = closed.library(exe)
        limiter, bjt = models_from(exe)
        ldo = solver.library(project["regulator"], os.getenv("MULTISIM_MCP_POWER_MODELS")
                             or os.getenv("MULTISIM_MCP_TI_MODELS"))
        for temp in (0, 27):
            for v in project["power"]["supply_v"]:
                for skew in (-.01, -.001, 0., .001, .01):
                    net = closed.circuit(project["loop"], v, None, ldo, 8.75,
                                         front=inlet(bjt, skew), temperature=temp, stop_us=175)
                    rows = closed.run_lt(exe, buck, net, deadline, limiter=limiter, columns=COLUMNS)
                    for row in rows:
                        row[0] *= 1e6
                    check_source(rows, v, 8.75, 175)
                    peak = min(rows, key=lambda x: x[-1])
                    if peak[-1] > -.1 or not 0 < peak[0] < 175:
                        raise ti.Unverified("inrush_missing_peak")
                    name = f"start-{temp}-{v}-{skew}.json.gz"
                    with gzip.open(target/name, "xt", compresslevel=1, encoding="ascii") as stream:
                        json.dump(rows, stream, allow_nan=False, separators=(",", ":"))
                    cases.append(dict(volts=v, temperature_c=temp, skew=skew, trace=name,
                                      peak_ma=-1000*peak[-1], peak_us=peak[0]-1))
        peaks = {k: max(c["peak_ma"] for c in cases if abs(c["skew"]) <= fraction)
                 for k, fraction in (("precision_ma", .001), ("standard_ma", .01))}
        limit = project["power"]["max_inrush_ma"]
        summary.update(verdict="partial" if peaks["precision_ma"] <= limit else "rejected",
                       standard_exceeded=peaks["standard_ma"] > limit, limit_ma=limit, **peaks)
    except ti.Unverified as exc:
        summary["reason"] = str(exc)
    report = dict(summary=summary, source=project, cases=cases, step_ns=8.75,
                  columns=["time_us", *COLUMNS[1:]])
    (target/"stress.json").write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf8")
    return summary


def thermal(project):
    t = project["thermal"]
    heat = closed.thermal(project, 59500)
    # Independent conservative dissipation bound for the input LDO. 150 mA
    # sustained budget plus 2 mA bias allowance. No heatsinking credit.
    tj = t["max_ambient_c"]+31*t["theta_scale"]*((5.25-4.3)*.150+5.25*.002)
    heat.update(limiter_tj_c=tj, margin_c=min(heat["margin_c"], project["power"]["max_junction_c"]-tj))
    if heat["margin_c"] < t["min_margin_c"] and "thermal_margin" not in heat["failed"]:
        heat["failed"].append("thermal_margin")
    return heat


def summarize(result, cases, heat):
    expected = {(v, temp) for v in (4.75, 5.25) for temp in (0, 27)}
    if len(cases) != 4 or {(c["volts"], c["temperature_c"]) for c in cases} != expected:
        raise ti.Unverified("inrush_missing_case")
    samples = [run for c in cases for pt in c.get("sampling", []) for run in pt["runs"].values()]
    if len(samples) != 40:
        raise ti.Unverified("inrush_sampling_incomplete")
    failed = sorted(set(heat["failed"]).union(*(c["failed"] for c in cases)))
    ready = [c["ready_us"] for c in cases]
    result.update(verdict="rejected" if failed else "partial", failed=failed,
                  modeled_limits_met=not failed, cases=len(cases), sampling_temperature_c=27,
                  ready_us=None if None in ready else round(max(ready), 4),
                  residual_lsb=round(max(x["residual_lsb"] for x in samples), 6),
                  boundary_lsb=round(min(x["boundary_lsb"] for x in samples), 6),
                  **{k: round(max(x[k] for x in cases), 6)
                     for k in ("inrush_ma", "rail_pp_mv", "buck_pp_mv", "intermediate_pp_mv", "reverse_eb_v")})


def verify(project, output_dir, *, timeout=120, engine_version=None, models=None):
    validate(project)
    target = _new_target(output_dir, timeout, maximum=600)
    deadline = time.monotonic()+timeout
    opamps = models or os.getenv("MULTISIM_MCP_TI_MODELS")
    power = models or os.getenv("MULTISIM_MCP_POWER_MODELS") or opamps
    heat = thermal(project)
    result = dict(success=False, purchase_approved=False, verdict="unverified", output_dir=str(target),
                  parts=["LT3065IDD", "BC817-40", "LTC3601IUD", project["regulator"]],
                  warning="仅 0/27 °C 供电、27 °C 采样。高温波形、容差和实板均未放行。",
                  margin_c=round(heat["margin_c"], 4))
    report = dict(source=project, thermal=heat, cases=[], columns=["time_us", *COLUMNS[1:]],
                  models={"LTC3601": closed.DIGEST, "LT3065": LT3065, "BC817-40": BC817,
                          "TLV9062IDR": ti.MODELS["TLV9062IDR"][2],
                          **{k: solver.MODELS[k][2] for k in ("CSD13380F3", project["regulator"])}})
    try:
        exe = lt.executable()
        if not exe:
            raise ti.Unverified("ltspice_missing")
        libs = (closed.library(exe), *models_from(exe))
        ng, result["ngspice"] = ti.solver(deadline, engine_version)
        ldo = solver.library(project["regulator"], power)
        amps = solver.library("CSD13380F3", power)+"\n"+ti.load_model("TLV9062IDR", opamps)
        for temp in (27, 0):
            for v in project["power"]["supply_v"]:
                case, rows = run_case(project, exe, libs, ldo, v, temp, 35, target, deadline)
                result["ltspice"] = "26.1.1"
                report["cases"].append(case)
                if temp == 27:
                    closed.replay(project, rows, case, amps, ng, deadline)
                del rows
        ti.remaining(deadline)
        summarize(result, report["cases"], heat)
    except ti.Unverified as exc:
        result["reason"] = str(exc)
    (target/"evidence.json").write_text(json.dumps(dict(report, result=result), indent=2,
                                                   allow_nan=False), encoding="utf8")
    return result
