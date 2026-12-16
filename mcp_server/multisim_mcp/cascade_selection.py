"""Matched passive Monte Carlo samples and explicit amplifier purchasing assumptions."""
from __future__ import annotations

from collections import Counter
from decimal import Decimal
import math
import random

from .active_filter import errors, response
from .cascade_filter import _passband_edge, design, request, shape
from .cascade_robust import noise, spectral
from .gain_acceptance import _finite
from .multisim_catalog import NATIVE_OPAMP_MODELS


def parse(options):
    opts = options.copy()
    query = opts.pop("selection")
    defaults = dict(samples=128, seed=1, min_yield_pct=90., max_cost=None, max_idle_mw=None,
                    prefer="cost", parts=[])
    if not isinstance(query, dict) or query.keys()-defaults.keys():
        raise ValueError("请核对 selection 选型参数。")
    cfg = {**defaults, **query}
    if (type(cfg["samples"]) is not int or not 32 <= cfg["samples"] <= 512
            or type(cfg["seed"]) is not int or not 0 <= cfg["seed"] < 2**32
            or not _finite(cfg["min_yield_pct"]) or not 0 <= cfg["min_yield_pct"] <= 100
            or cfg["prefer"] not in ("cost", "power", "noise")
            or not isinstance(cfg["parts"], list) or not 1 <= len(cfg["parts"]) <= 2
            or any(v is not None and (not _finite(v) or not 0 < v <= 1e9)
                   for v in (cfg["max_cost"], cfg["max_idle_mw"]))):
        raise ValueError("请提供 1–2 款运放、32–512 次抽样、有效种子及预算。")
    seen = set()
    fields = {"model", "unit_cost", "package_iq_ma", "opamp_nv_sqrt_hz", "opamp_pa_sqrt_hz"}
    robust = opts.setdefault("robustness", {})
    if not isinstance(robust, dict) or {"opamp_nv_sqrt_hz", "opamp_pa_sqrt_hz"} & robust.keys():
        raise ValueError("选型时请在各候选器件中分别指定噪声密度。")
    for part in cfg["parts"]:
        if (not isinstance(part, dict) or part.keys() != fields or not isinstance(part["model"], str)
                or part["model"] not in NATIVE_OPAMP_MODELS or part["model"] in seen
                or any(not _finite(part[k]) or not 0 < part[k] <= 1e6 for k in fields-{"model"})):
            raise ValueError("仅支持不同的 LM324AJ、LF356BN，每款都须提供单价、整封装静态电流及两项噪声密度。")
        seen.add(part["model"])
    return cfg, [(part, request({**opts, "robustness": dict(
        robust, opamp_nv_sqrt_hz=part["opamp_nv_sqrt_hz"],
        opamp_pa_sqrt_hz=part["opamp_pa_sqrt_hz"])})) for part in cfg["parts"]]


def wilson(passed, n):
    """Two-sided 95% Wilson score interval, expressed in percent."""
    z = 1.959963984540054
    p = passed/n
    center = p+z*z/(2*n)
    radius = z*math.sqrt((p*(1-p)+z*z/(4*n))/n)
    return [max(0., 100*(center-radius)/(1+z*z/n)), min(100., 100*(center+radius)/(1+z*z/n))]


def sample_values(plan, cfg, deviations, temp):
    result = []
    for i, item in enumerate(plan["selected"]):
        values = {}
        for ref, v in item["values"].items():
            part = "resistor" if ref.startswith("R") else "capacitor"
            offset = deviations[i][ref]*cfg[part+"_pct"]/100
            drift = (temp-25)*cfg[part+"_ppm_c"]*1e-6
            values[ref] = float(f"{v*(1+offset)*(1+drift):.6g}")
        result.append(values)
    return result


def _trial(goal, plan, local, temp, grid, refs, axis):
    cfg, fc = goal["robustness"], goal["cutoff_hz"]
    targets = plan["targets"]
    try:
        models = [response(t["topology"], v) for t, v in zip(targets, local)]
    except ValueError:
        return {"damping": 2.}
    lo, hi = 0., 10*fc
    for _ in range(26):
        f = (lo+hi)/2
        if shape(models, f) > -10*math.log10(2):
            lo = f
        else:
            hi = f
    gain = math.prod(m["gain"] for m in models)
    ratios = dict(gain=100*abs(gain/goal["gain"]-1)/goal["tolerance_pct"],
                  cutoff=100*abs(hi/fc-1)/goal["tolerance_pct"],
                  stage=max(max(errors(t, m).values()) for t, m in zip(targets, models))/goal["tolerance_pct"],
                  shape=max(abs(shape(models, f)-v) for f, v in zip(grid, refs))/goal["max_shape_error_db"])
    if goal["max_ripple_db"] is not None:
        edge = _passband_edge(goal)
        band = [shape(models, edge*i/100) for i in range(101)]
        ratios["ripple"] = (max(band)-min(band))/goal["max_ripple_db"]
    terms = [[spectral(t["topology"], v, f, temp, cfg) for f in axis] for t, v in zip(targets, local)]
    transfers = [[x[0] for x in stage] for stage in terms]
    ratios["noise"] = noise(axis, transfers, terms)["total_uv"]/cfg["max_noise_uv"]
    return ratios


def simulate(goal, plan, cfg):
    robust, fc = goal["robustness"], goal["cutoff_hz"]
    rng = random.Random(cfg["seed"])
    grid = [fc*i/50 for i in range(1, 101)]
    refs = [shape(plan["targets"], f) for f in grid]
    axis = [fc*.01*10**(i/20) for i in range(61)]
    records = []
    counts = Counter()
    for index in range(cfg["samples"]):
        # One assembled board per draw. Retain its deviations at all temperatures.
        dev = [{key: rng.uniform(-1., 1.) for key in sorted(item["values"])} for item in plan["selected"]]
        trials = []
        bad = set()
        for temp in (robust["cold_c"], 25., robust["hot_c"]):
            local = sample_values(plan, robust, dev, temp)
            ratios = _trial(goal, plan, local, temp, grid, refs, axis)
            bad.update(k for k, v in ratios.items() if v > 1)
            trials.append((max(ratios.values()), temp, ratios))
        risk, temp, ratios = max(trials)
        counts.update(bad)
        records.append(dict(index=index, risk=risk, temp_c=temp, failed=sorted(bad),
                            ratios=ratios, deviations=dev))
    n = len(records)
    passed = sum(not x["failed"] for x in records)
    return dict(samples=n, passed=passed, yield_pct=100*passed/n, wilson95_pct=wilson(passed, n),
                failures=dict(counts), records=records)


def screen(part, goal, cfg):
    plan = design(goal)
    plan["model"] = part["model"]
    result = simulate(goal, plan, cfg)
    packages = len(plan["targets"])
    # Each section has a separate physical reference. Unused sections are
    # included in the caller's package current, not counted as free channels.
    # Compare budgets at the caller's decimal precision, e.g. 3 x 0.1 = 0.3.
    cost = float(packages*Decimal(str(part["unit_cost"])))
    idle = float(30*packages*Decimal(str(part["package_iq_ma"])))
    failed = [key for key, value in (("max_cost", cost), ("max_idle_mw", idle))
              if cfg[key] is not None and value > cfg[key]]
    if result["wilson95_pct"][0] < cfg["min_yield_pct"]:
        failed.append("min_yield_pct")
    return dict(model=part["model"], macro=NATIVE_OPAMP_MODELS[part["model"]], goal=goal, plan=plan,
                assumptions=part, packages=packages, cost=cost, idle_mw=idle, monte_carlo=result, failed=failed)


def summary(candidate):
    mc = candidate["monte_carlo"]
    return dict(model=candidate["model"], cost=candidate["cost"], idle_mw=candidate["idle_mw"],
                estimated_yield_pct=round(mc["yield_pct"], 4), lower95_pct=round(mc["wilson95_pct"][0], 4),
                failed=candidate["failed"])


def ranking(candidate, prefer):
    key = {"cost": candidate["cost"], "power": candidate["idle_mw"],
           "noise": candidate["worst_noise_uv"]}[prefer]
    return key, -candidate["monte_carlo"]["wilson95_pct"][0], candidate["cost"], candidate["model"]
