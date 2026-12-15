"""Bounded passive corners, white-noise budget and cascade candidate ranking."""
from __future__ import annotations

import itertools
import math

from .active_filter import errors, response
from .cascade_filter import _choices, shape
from .gain_acceptance import GainEvidenceError, _finite


def settings(options, fc):
    # These are design assumptions, not specifications of a particular vendor model.
    cfg = dict(resistor_pct=.5, capacitor_pct=1., resistor_ppm_c=50., capacitor_ppm_c=100.,
               cold_c=-20., hot_c=70., input_vpk=.5, min_headroom_v=1.,
               max_overshoot_pct=30., max_settling_us=5e6/fc, max_noise_uv=20.,
               opamp_nv_sqrt_hz=40., opamp_pa_sqrt_hz=.05)
    if not isinstance(options, dict) or options.keys()-cfg.keys() or not all(map(_finite, options.values())):
        raise ValueError("请核对 robustness 工况参数，所有值须为有限数。")
    cfg.update(options)
    if (not -55 <= cfg["cold_c"] < 25 < cfg["hot_c"] <= 125
            or any(not 0 <= cfg[k+"_pct"] <= 10 or abs(cfg[k+"_ppm_c"]) > 2000
                   for k in ("resistor", "capacitor"))
            or not .05 <= cfg["input_vpk"] <= 10 or not 0 <= cfg["min_headroom_v"] < 15
            or not 0 < cfg["max_settling_us"] <= 6e6/fc
            or not 0 < cfg["max_overshoot_pct"] <= 100 or not 0 < cfg["max_noise_uv"] <= 1e6
            or not 0 <= cfg["opamp_nv_sqrt_hz"] <= 1e4 or not 0 <= cfg["opamp_pa_sqrt_hz"] <= 1e4):
        raise ValueError("请核对温区、阻容偏差、阶跃幅度、建立时间或噪声上限。")
    return cfg


def cases(goal):
    cfg = goal["robustness"]
    loads = goal["loads_ohm"]
    rows = [dict(name=f"nominal{i}", temp_c=25., sign=0, mismatch=False, load_ohm=load)
            for i, load in enumerate(loads)]
    for sign, key in ((-1, "cold"), (1, "hot")):
        for mixed in (False, True):
            rows.append(dict(name=key+("_mixed" if mixed else ""), temp_c=cfg[key+"_c"],
                             sign=sign, mismatch=mixed, load_ohm=min(loads)))
    return rows


def shift(values, kind, case, cfg):
    """Uniform limits and opposing gain/damping errors. Temperature is passive-only."""
    positive = {"C1", "R1", "R3"} if kind == "sallen_key" else {"C2", "R2", "R3"}
    out = {}
    for key, v in values.items():
        part = "resistor" if key.startswith("R") else "capacitor"
        sign = case["sign"] * (-1 if case["mismatch"] and key not in positive else 1)
        drift = (case["temp_c"]-25)*cfg[part+"_ppm_c"]*1e-6
        raw = v*(1+sign*cfg[part+"_pct"]/100)*(1+drift)
        # Quantize before both screening and native replay. Multisim rounds
        # RLC property writes. Keep strict readback against the actual target.
        out[key] = float(f"{raw:.6g}") if case["sign"] else v
    return out


def shifted(plan, key, case, cfg):
    return [shift(x["values"], t["topology"], case, cfg) for x, t in zip(plan[key], plan["targets"])]


def parts(values, load):
    return {**{k[0]+(str(i) if i else "")+k[1:]: v for i, stage in enumerate(values)
               for k, v in stage.items()}, "R9": load}


def spectral(kind, v, hz, temp, cfg):
    """Ideal op amp nodal transfers. One-sided independent noise sources, V²/Hz."""
    s = 2j*math.pi*hz
    g1, g2 = 1/v["R1"], 1/v["R2"]
    y1, y2 = s*v["C1"], s*v["C2"]
    thermal = 4*1.380649e-23*(273.15+temp)
    en2 = (cfg["opamp_nv_sqrt_hz"]*1e-9)**2
    in2 = (cfg["opamp_pa_sqrt_hz"]*1e-12)**2
    if kind == "sallen_key":
        k = 1+v.get("R3", 0.)/v.get("R4", 1.)
        a = g1+g2+y1
        det = a*(g2+y2)-g2*(g2+k*y1)
        mid, pos = k*g2/det, k*a/det
        # Voltage created at the output by the amplifier and divider
        # also drives the C1 positive-feedback branch.
        feed = 1+mid*y1
        req = v.get("R3", 0.)/k
        resistor = thermal*(g1*abs(mid)**2+g2*abs(mid-pos)**2+req*abs(k*feed)**2)
        amp = en2*abs(k*feed)**2+in2*(abs(pos)**2+abs(req*k*feed)**2)
    else:
        g3 = 1/v["R3"]
        a = g1+g2+g3+y2
        det = a*y1+g2*g3
        mid, inv = -g3/det, -a/det
        feed = (a*(g3+y1)-g3*g3)/det
        resistor = thermal*((g1+g2)*abs(mid)**2+g3*abs(mid-inv)**2)
        amp = en2*abs(feed)**2+in2*abs(inv)**2
    return g1*mid, resistor, amp


def _integrate(axis, power):
    return sum((b-a)*(u+v)/2 for a, b, u, v in zip(axis, axis[1:], power, power[1:]))


def noise(axis, ratios, spectra):
    # Propagate each local stage's noise through downstream voltage gains only.
    psd = [[0.]*len(axis) for _ in range(2)]
    for transfer, local in zip(ratios, spectra):
        for k in range(2):
            psd[k] = [prev*abs(h)**2+term[k+1] for prev, h, term in zip(psd[k], transfer, local)]
    r, a = [_integrate(axis, p) for p in psd]
    return dict(resistor_uv=1e6*math.sqrt(r), opamp_uv=1e6*math.sqrt(a),
                total_uv=1e6*math.sqrt(r+a), band_hz=[axis[0], axis[-1]])


def _step(models, fc, peak):
    """Bilinear sections at 80 samples per cutoff period, for screening only."""
    samples = [1.]*481
    gain = 1.
    worst = 0.
    for model in models:
        w = math.tan(math.pi*model["pole_hz"]/(80*fc))
        norm = 1+w/model["q"]+w*w
        b = w*w/norm
        a1, a2 = 2*(w*w-1)/norm, (1-w/model["q"]+w*w)/norm
        x1 = x2 = y1 = y2 = 0.
        for i, x in enumerate(samples):
            y = b*(x+2*x1+x2)-a1*y1-a2*y2
            samples[i] = y
            x1, x2, y1, y2 = x, x1, y, y1
        gain *= model["gain"]
        worst = max(worst, abs(gain)*peak*max(abs(2*u-1) for u in samples))
    last = max((i for i, x in enumerate(samples) if abs(1-x) > .01), default=0)
    return worst, max(0., max(samples)-1)*100, (last+1)*1e6/(80*fc)


def _score(models, spectra, grid, expected, axis, goal, targets):
    cfg = goal["robustness"]
    ratios = [[x[0] for x in stage] for stage in spectra]
    uv = noise(axis, ratios, spectra)["total_uv"]
    swing, overshoot, settling = _step(models, goal["cutoff_hz"], cfg["input_vpk"])
    relative = max([100*abs(math.prod(m["gain"] for m in models)/goal["gain"]-1)]
                   + [max(errors(t, m).values()) for t, m in zip(targets, models)])
    db = max(abs(shape(models, f)-ref) for f, ref in zip(grid, expected))
    metrics = [relative/goal["tolerance_pct"], db/goal["max_shape_error_db"],
               swing/(15-cfg["min_headroom_v"]), overshoot/cfg["max_overshoot_pct"],
               settling/cfg["max_settling_us"], uv/cfg["max_noise_uv"]]
    return max(metrics)+.1*sum(metrics)


def optimize(goal, plan):
    """Retain the nominal solution as the tie-breaker and native control."""
    targets = plan["targets"]
    cfg, fc = goal["robustness"], goal["cutoff_hz"]
    grid = [fc*i/20 for i in range(1, 41)]
    expected = [shape(targets, f) for f in grid]
    axis = [fc*.01*10**(i/20) for i in range(61)]
    profiles = [row for row in cases(goal) if row["sign"] or row["name"] == "nominal0"]
    cache = {}

    def score(combo):
        worst = 0.
        for row in profiles:
            models, spectra = [], []
            for item, target in zip(combo, targets):
                kind = target["topology"]
                key = row["name"], kind, tuple(sorted(item["values"].items()))
                if key not in cache:
                    values = shift(item["values"], kind, row, cfg)
                    model = response(kind, values)
                    cache[key] = model, [spectral(kind, values, f, row["temp_c"], cfg) for f in axis]
                model, terms = cache[key]
                models.append(model)
                spectra.append(terms)
            worst = max(worst, _score(models, spectra, grid, expected, axis, goal, targets))
        return worst

    baseline = plan["selected"]
    best = None
    count = 0
    for combo in itertools.chain([baseline], itertools.product(*map(_choices, targets))):
        try:
            value = score(combo)
        except ValueError:
            continue
        if combo is baseline:
            plan["baseline_score"] = value
        elif list(combo) == baseline:
            continue
        count += 1
        if best is None or value < best[0]:
            best = value, list(combo)
    if not best:
        raise GainEvidenceError("no_robust_design", "所有候选在所选工况下均缺少有效阻尼。")
    plan.update(baseline=baseline, selected=best[1], robust_score=best[0], screened=count)
    return plan
