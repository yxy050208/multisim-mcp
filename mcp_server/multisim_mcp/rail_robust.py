"""Bounded C1 to C2 search. Hot compatibility results never release hardware."""
from __future__ import annotations

import gzip
import hashlib
import itertools
import json
import os
import time

from . import inrush as c1
from .opamp_substitution import _new_target

ti, closed, solver = c1.ti, c1.closed, c1.solver
BASE = (1150, 4990, 10)
# The sign is positive for a higher current limit and lower effective capacitance.
LOADS = [(v, t, 0) for t in (65, 27, 0) for v in (4.75, 5.25)]
CORNERS = LOADS + [(v, t, s) for t in (65, 0) for v in (4.75, 5.25) for s in (-1, 1)]


def validate(p):
    if p.get("kind") != "rail-sar-v7":
        raise ValueError("请提供 C1 电源改版输入。")
    c1.validate(dict(p, kind="rail-sar-v6"))
    if p["thermal"]["max_ambient_c"] != 65:
        raise ValueError("仅支持 65 °C 热预算。")


def rank():
    """Screen standard values by charge time subject to conservative floors."""
    rows = []
    for r12, r19, c6 in itertools.product((1150, 1240, 1270, 1300, 1330),
                                         (4420, 4640, 4750, 4990), (4.7, 5.6, 6.8, 10)):
        # 0.32 A*kOhm IMAX approximation, 15 mA board allowance, 10% gain error.
        estimate = 320000*1.10/(r12*.9862)+15
        # Q3 onset proxy at Vbe=0.72 V with divider errors in opposition.
        off = .72*(1+r19*1.0138/(1000*.9862))
        floor = c6*.9*.95*.8
        if estimate <= 290 and off <= 4.05 and floor >= 3.3:
            rows.append((r12, r19, c6))
    return sorted(rows, key=lambda x: (x[0]*x[2], -x[1]))


def clamp_compatibility(ldo, clamp_c=27):
    # Only the output clamp of the pinned SBVM471 behavioral model.
    # Avoid extrapolating its N=0.01 fit. No change to the vendor file or TNOM.
    marker = ".subckt d_d 1 2\nd1 1 2 dd\n.model dd d\n+ is=1e-015\n+ n=0.01\n"
    if ldo.count(marker) != 1 or clamp_c not in (0, 27):
        raise ti.Unverified("unexpected_tlv733_clamp")
    return ldo.replace(marker, marker.replace("d1 1 2 dd", f"d1 1 2 dd temp={clamp_c}"))


def factors(temp, sign):
    if sign not in (-1, 0, 1) or temp not in (0, 27, 65):
        raise ValueError("Unsupported C2 corner")
    drift = abs(temp-27)*100e-6
    cap_temp = .05*abs(temp-27)/38
    scale = (1-sign*.1)*(1-sign*cap_temp)*(.8 if sign > 0 else 1)
    return dict(tolerance_pct=sign, resistor_drift_pct=sign*drift*100,
                resistor_skew=sign*(.01+drift), imax_scale=1+sign*.1,
                capacitance_scale=scale, capacitance_tolerance_pct=-10*sign,
                capacitance_drift_pct=-100*sign*cap_temp, bias_loss_pct=20 if sign > 0 else 0)


def circuit(p, ldo, bjt, parts, corner, step=35, stop=650, clamp_c=27, *, resistor_signs=None):
    v, temp, sign = corner
    r12, r19, c6 = parts
    f = factors(temp, sign)
    k, cap = f["resistor_skew"], f["capacitance_scale"]
    if temp == 65 and clamp_c is not None:
        ldo = clamp_compatibility(ldo, clamp_c)
    net = closed.circuit(p["loop"], v, None, ldo, step, front=c1.inlet(bjt),
                         temperature=temp, stop_us=stop)
    values = {"Rimax imax 0 1150": r12*(1-k)/f["imax_scale"], "Rpre term base 390": 390*(1-k),
              "Rp2 base 0 560": 560*(1+k), "Roff term off 4990": r19*(1+k), "Ro2 off 0 1000": 1000*(1-k),
              "Cin bus 0 10u": c6*cap, "Cbulk vbuck 0 10u": 10*cap, "C1 vin 0 2.2u": 2.2*cap,
              "C2 rail 0 1u": cap, "C3 rail 0 100n": .1*cap, "C4 rail 0 100n": .1*cap,
              "Cfront term 0 .1u": .1*cap}
    if resistor_signs is not None:
        if (temp != 0 or sign != -1 or len(resistor_signs) != 5
                or any(x not in (-1, 1) for x in resistor_signs)):
            raise ValueError("Unsupported independent corner")
        for key, nominal, direction in zip(list(values)[:5], (r12/1.10, 390, 560, r19, 1000), resistor_signs):
            values[key] = nominal*(1+direction*abs(k))
    for key, value in values.items():
        if net.count("\n"+key) != 1:
            raise ti.Unverified("unexpected_c2_component")
        suffix = "u" if key.startswith("C") else ""
        net = net.replace("\n"+key, "\n"+key.rsplit(" ", 1)[0]+f" {value:.12g}{suffix}")
    return net


def simulate(p, libs, parts, corner, deadline, *, step=35, stop=650, clamp_c=27):
    exe, buck, limiter, bjt, ldo = libs
    net = circuit(p, ldo, bjt, parts, corner, step, stop, clamp_c)
    raw = closed.run_lt(exe, buck, net, deadline, limiter=limiter, columns=c1.COLUMNS)
    for row in raw:
        row[0] *= 1e6
    return raw


def screen(p, libs, report, deadline):
    # Verify the proxy with a native early transient before each candidate can advance.
    for parts in rank():
        peaks = []
        for v in (4.75, 5.25):
            raw = simulate(p, libs, parts, (v, 0, 1), deadline, step=8.75, stop=175)
            c1.check_source(raw, v, 8.75, 175)
            peak = min(raw, key=lambda x: x[-1])
            if peak[-1] > -.1 or not 0 < peak[0] < 175:
                raise ti.Unverified("c2_missing_peak")
            peaks.append(-1000*peak[-1])
        report["screen"].append(dict(parts=parts, peak_ma=peaks))
        if max(peaks) <= min(295, p["power"]["max_inrush_ma"]):
            return parts
    raise ti.Unverified("no_candidate_with_reserve")


def inputs(p, models=None):
    exe = c1.lt.executable()
    if not exe:
        raise ti.Unverified("ltspice_missing")
    power = models or os.getenv("MULTISIM_MCP_POWER_MODELS") or os.getenv("MULTISIM_MCP_TI_MODELS")
    return exe, closed.library(exe), *c1.models_from(exe), solver.library(p["regulator"], power)


def run(p, libs, parts, corner, target, deadline, label):
    v, temp, sign = corner
    raw = simulate(p, libs, parts, corner, deadline)
    case, rows = c1.analyze(dict(p, kind="rail-sar-v6"), raw, v, 35, temp)
    case.update(skew=sign, factors=factors(temp, sign), clamp_c=27 if temp == 65 else None,
                trace=f"{label}-{v}-{temp}-{sign}.json.gz")
    with gzip.open(target/case["trace"], "xt", compresslevel=1, encoding="ascii") as stream:
        json.dump(raw, stream, allow_nan=False, separators=(",", ":"))
    return case, rows


def summarize(result, report):
    cases = report["cases"]
    if (len(cases) != len(CORNERS)
            or [(c["volts"], c["temperature_c"], c["skew"]) for c in cases] != CORNERS):
        raise ti.Unverified("c2_missing_corner")
    samples = [run for case in cases for s in case.get("sampling", []) for run in s["runs"].values()]
    if len(samples) != 40:
        raise ti.Unverified("c2_missing_adc")
    failed = sorted(set(report["thermal"]["failed"]).union(*(c["failed"] for c in cases)))
    worst = max((c["ready_us"] for c in cases), key=lambda v: float("inf") if v is None else v)
    result.update(verdict="rejected" if failed else "partial", modeled_limits_met=not failed,
                  failed=failed, cases=len(cases), ready_us=None if worst is None else round(worst, 4),
                  baseline_hot_us=report["baseline"]["ready_us"],
                  hot_us=round(cases[0]["ready_us"], 4) if cases[0]["ready_us"] is not None else None,
                  inrush_ma=round(max(c["inrush_ma"] for c in cases), 4),
                  rail_pp_mv=round(max(c["rail_pp_mv"] for c in cases), 6),
                  residual_lsb=round(max(x["residual_lsb"] for x in samples), 6),
                  margin_c=round(report["thermal"]["margin_c"], 4), change=report["change"])


def verify(project, output_dir, *, timeout=600, engine_version=None, models=None):
    validate(project)
    target = _new_target(output_dir, timeout, maximum=600)
    deadline = time.monotonic()+timeout
    result = dict(success=False, purchase_approved=False, verdict="unverified", output_dir=str(target),
                  unmodified_hot_verified=False,
                  warning="65 °C 仅为兼容仿真，TLV733 输出钳位单独保持 27 °C。采样仅 27 °C，未放行生产。")
    report = dict(source=project, screen=[], cases=[], columns=["time_us", *c1.COLUMNS],
                  thermal=c1.thermal(project), models=dict(LT3065=c1.LT3065, BC817=c1.BC817,
                  LTC3601=closed.DIGEST, TLV733=solver.MODELS[project["regulator"]][2],
                  CSD13380F3=solver.MODELS["CSD13380F3"][2], TLV9062=ti.MODELS["TLV9062IDR"][2]))
    try:
        libs = inputs(project, models)
        report["models"]["compatibility_sha256"] = hashlib.sha256(
            clamp_compatibility(libs[-1]).encode("ascii")).hexdigest()
        ng, result["ngspice"] = ti.solver(deadline, engine_version)
        opamps = models or os.getenv("MULTISIM_MCP_TI_MODELS")
        power = models or os.getenv("MULTISIM_MCP_POWER_MODELS") or opamps
        amps = solver.library("CSD13380F3", power)+"\n"+ti.load_model("TLV9062IDR", opamps)
        parts = screen(project, libs, report, deadline)
        report["change"] = dict(zip(("R12_ohm", "R19_ohm", "C6_uf"), parts), resistor_pct=1)
        report["baseline"], rows = run(project, libs, BASE, CORNERS[0], target, deadline, "C1")
        del rows
        result["ltspice"] = "26.1.1"
        for corner in CORNERS:
            case, rows = run(project, libs, parts, corner, target, deadline, "C2")
            report["cases"].append(case)
            if corner[1] == 27:
                closed.replay(project, rows, case, amps, ng, deadline)
            del rows
        ti.remaining(deadline)
        summarize(result, report)
    except ti.Unverified as exc:
        result["reason"] = str(exc)
    (target/"evidence.json").write_text(json.dumps(dict(report, result=result), indent=2,
                                                   allow_nan=False), encoding="utf8")
    return result
