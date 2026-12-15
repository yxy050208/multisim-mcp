"""Two-point correction of ideal 12-bit codes, checked on independent inputs."""
from __future__ import annotations

import json
import math

from . import rail_sar as rail
from .opamp_substitution import _numbers
from .ti_dual import Unverified

Q = 1 << 20
RC = ("isolation_ohm", "load_pf")
SETTINGS = (*RC, "clock_khz")
PRELOADS = ("low", "high")


def validate(project):
    base = dict(project)
    cfg = base.pop("calibration", None)
    if base.get("kind") != "rail-sar-v2" or not isinstance(cfg, dict):
        raise ValueError("请提供 rail-sar-v2 校准参数。")
    rail.validate(dict(base, kind="rail-sar-v1"))
    if base["alternatives"] or base["delay_options_us"]:
        raise ValueError("先用 v1 选定稳压器和延时，再校准固定电源方案。")
    fields = {"reference_v", "check_v", "max_error_lsb", "min_ksps", "rc_options", "clock_options_khz"}
    steps = cfg.get("reference_steps", 1)
    if type(steps) is not int or steps not in (1, 8):
        raise ValueError("每个参考点可使用 1 或 8 次已知电压激励。")
    if cfg.keys() - {"reference_steps", "correction"} != fields:
        raise ValueError("请核对校准字段。")
    bounds = dict(max_error_lsb=(.01, 32), min_ksps=(.1, 50))
    _numbers({k: cfg[k] for k in bounds}, bounds)
    for key, low, high in (("reference_v", 2, 2), ("check_v", 1, 3),
                           ("rc_options", 0, 2), ("clock_options_khz", 0, 2)):
        if not isinstance(cfg[key], list) or not low <= len(cfg[key]) <= high:
            raise ValueError(key)
    lo, hi = cfg["reference_v"]
    checks = [base["input_v"], *cfg["check_v"]]
    for v in [lo, hi, *checks]:
        _numbers({"input_v": v}, {"input_v": rail.BOUNDS["input_v"]})
    if hi-lo < .1 or not all(lo < v < hi for v in checks) or len(set(checks)) != len(checks):
        raise ValueError("校准跨度至少 0.1 V，所有独立验证点须互异且在两点之间。")
    if steps == 8:
        for v in (lo, hi):
            for level in stimuli(v):
                _numbers({"input_v": level}, {"input_v": rail.BOUNDS["input_v"]})
    for rc in cfg["rc_options"]:
        _numbers(rc, {k: rail.BOUNDS[k] for k in RC})
    for clock in cfg["clock_options_khz"]:
        _numbers({"clock_khz": clock}, {"clock_khz": rail.BOUNDS["clock_khz"]})
    settings = [tuple(c[k] for k in SETTINGS) for c in variants(project)]
    if len(settings) > 6 or len(set(settings)) != len(settings):
        raise ValueError("RC 与时钟组合不得重复，最多六组。")
    if "correction" in cfg:
        coeff = cfg["correction"]
        _numbers(coeff, dict(gain_q20=(Q//2, 2*Q), offset_q20=(-4096*Q, 4096*Q)))
        if len(settings) != 1 or any(type(x) is not int for x in coeff.values()):
            raise ValueError("已校准副本只能复核固定参数和整数系数。")


def variants(project):
    cfg = project["calibration"]
    for rc in [{k: project[k] for k in RC}, *cfg["rc_options"]]:
        for clock in [project["clock_khz"], *cfg["clock_options_khz"]]:
            yield dict(project, **rc, clock_khz=clock)


def ideal(volts):
    return 4096 * 4 * volts / 3.3


def raw_code(run):
    value = 4096 * run["held_v"] / run["rail_sample_v"]
    if not .5 <= value < 4094.5:
        raise Unverified("adc_clipped")
    return math.floor(value + .5)


def stimuli(voltage):
    # Uniform sub-LSB reference offsets, centered around a known DC input.
    for i in range(8):
        yield voltage + (2*i-7)/16 * 3.3/(4*4096)


def reference_codes(config, point, trace):
    samples = []
    for volts in stimuli(point["input_v"]):
        trial = dict(config, input_v=volts)
        wave = trace(trial, "low")
        _, end = rail.solver.acquisition(trial)
        _, v, _, hold, *_ = wave.at(end)
        code = raw_code(dict(rail_sample_v=v, held_v=hold))
        samples.append(dict(input_v=volts, raw_code=code))
    codes = [sample["raw_code"] for sample in samples]
    center = raw_code(point["runs"]["low"])
    if codes != sorted(codes) or codes[-1]-codes[0] > 1 or not codes[0] <= center <= codes[-1]:
        raise Unverified("inconsistent_reference_steps")
    point["reference_samples"] = samples
    return sum(codes)/len(codes)


def fit(references):
    # Fit only the low-preload reference readings. High preload is an extra check.
    a, b = references
    low, high = (p["mean_code"] if "mean_code" in p else raw_code(p["runs"]["low"])
                 for p in references)
    if high <= low:
        raise Unverified("non_monotone_calibration")
    gain = round(Q * (ideal(b["input_v"])-ideal(a["input_v"])) / (high-low))
    if not Q//2 <= gain <= 2*Q:
        raise Unverified("implausible_calibration")
    return dict(gain_q20=gain, offset_q20=round(Q*ideal(a["input_v"])-gain*low))


def correct(code, coeff):
    if type(code) is not int or not 0 <= code <= 4095:
        raise ValueError("需要 12 位原码。")
    return (code*coeff["gain_q20"] + coeff["offset_q20"]) / Q


def frame_rate(config):
    # Conservative no-overlap budget, with a fresh delay on every frame.
    return 1000 / (config["delay_us"] + 18000/config["clock_khz"])


def qualify(config, run, trace=None):
    cfg = config["calibration"]
    row = {k: config[k] for k in SETTINGS}
    row.update(ksps=frame_rate(config), points=[], failed=[], correction=None)
    if row["ksps"] < cfg["min_ksps"]:
        row["failed"].append("throughput")
    for volts in [config["input_v"], *cfg["reference_v"], *cfg["check_v"]]:
        point = run(dict(config, input_v=volts))
        point["input_v"] = volts
        row["points"].append(point)
        for name in point["failed"]:
            if name not in row["failed"]:
                row["failed"].append(name)
        if row["failed"]:
            return row

    coeff = cfg.get("correction")
    if coeff is None:
        refs = row["points"][1:3]
        if cfg.get("reference_steps") == 8:
            for point in refs:
                point["mean_code"] = reference_codes(config, point, trace)
        coeff = fit(refs)
    row["correction"] = coeff
    for point in row["points"]:
        target = ideal(point["input_v"])
        for sample in point["runs"].values():
            code = raw_code(sample)
            value = correct(code, coeff)
            sample.update(raw_code=code, target_lsb=target, corrected_lsb=value,
                          raw_error_lsb=abs(code-target), residual_lsb=abs(value-target))
    for pre in PRELOADS:
        codes = [p["runs"][pre]["raw_code"] for p in sorted(row["points"], key=lambda p: p["input_v"])]
        if any(a >= b for a, b in zip(codes, codes[1:])):
            raise Unverified("unresolved_code_order")
    checks = [row["points"][0], *row["points"][3:]]
    row["before_lsb"] = max(s["raw_error_lsb"] for p in checks for s in p["runs"].values())
    row["after_lsb"] = max(s["residual_lsb"] for p in checks for s in p["runs"].values())
    row["reference_lsb"] = max(s["residual_lsb"] for p in row["points"][1:3] for s in p["runs"].values())
    if max(row["after_lsb"], row["reference_lsb"]) > cfg["max_error_lsb"]:
        row["failed"].append("absolute_error")
    return row


def brief(row):
    nominal = row["points"][0]
    result = {k: row[k] for k in SETTINGS}
    result.update(budget_ksps=round(row["ksps"], 4), failed=row["failed"],
                  nominal_analog_error_lsb=round(max(s["ideal_gain_error_lsb"]
                                                      for s in nominal["runs"].values()), 6),
                  points=len(row["points"]))
    if row["correction"]:
        result.update(correction=row["correction"], check_points=len(row["points"])-2,
                      before_lsb=round(row["before_lsb"], 6),
                      after_lsb=round(row["after_lsb"], 6))
    return result


def consistent(best, replay):
    if replay["failed"] or replay["correction"] != best["correction"]:
        return False
    for a, b in zip(best["points"], replay["points"], strict=True):
        if a["input_v"] != b["input_v"] or not rail._consistent(a, b):
            return False
        if any(a["runs"][pre]["raw_code"] != b["runs"][pre]["raw_code"] for pre in PRELOADS):
            return False
    return True


def search(project, exe, deadline, roots, report, stream):
    def run(config, fine=False):
        point, = rail.evaluate(config, exe, deadline, roots, stream, fine=fine)
        return point

    trials = report["trials"]
    report["rate_exclusions"] = []
    for config in variants(project):
        if trials and frame_rate(config) < project["calibration"]["min_ksps"]:
            report["rate_exclusions"].append({k: config[k] for k in SETTINGS})
            continue
        trace = None
        if project["calibration"].get("reference_steps") == 8 and "correction" not in project["calibration"]:
            trace = rail.trace_runner(config, exe, deadline, roots, stream)
        trials.append(qualify(config, run, trace))
    valid = [row for row in trials if not row["failed"]]
    if not valid:
        raise Unverified("no_feasible_candidate")
    best = min(valid, key=lambda row: (-row["ksps"], row["after_lsb"], row["reference_lsb"]))
    settings = {k: best[k] for k in SETTINGS}
    locked = dict(project["calibration"], rc_options=[], clock_options_khz=[], correction=best["correction"])
    payload = json.dumps(dict(project, **settings, calibration=locked), indent=2, allow_nan=False)
    copy = json.loads(payload)
    validate(copy)
    replay = qualify(copy, lambda c: run(c, fine=True))
    report["replay"] = replay
    if not consistent(best, replay):
        raise Unverified("replay_disagreement")
    return payload
