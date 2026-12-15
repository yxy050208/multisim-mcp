"""Low-pass pole allocation, bounded E-series search and multistage frequency evidence."""
from __future__ import annotations

import cmath
import itertools
import math

from .active_filter import _ratio, _seeds, errors, response
from .gain_acceptance import GainEvidenceError, _finite

# (radius, Q) of the upper-half-plane roots of the reverse Bessel polynomials,
# coefficients in ascending powers: 105,105,45,10,1 and 10395,10395,4725,1260,210,21,1.
_BESSEL = {
    4: [(3.023264938817, .521934581669), (3.389365792722, .805538281842)],
    6: [(4.336027051296, .510317824749), (4.566489152226, .611194546878), (5.149177152135, 1.023313953827)],
}


def request(options):
    goal = dict(order=4, family="butterworth", cutoff_hz=None, gain=1., tolerance_pct=5.,
                loads_ohm=[1000., 10000.], max_loading_db=.25, max_shape_error_db=1.,
                min_phase_deg=45., min_gain_db=12., ripple_db=None, max_ripple_db=None)
    robust = isinstance(options, dict) and "robustness" in options
    if robust:
        options = options.copy()
        params = options.pop("robustness")
    if not isinstance(options, dict) or options.keys()-goal.keys():
        raise ValueError("请核对四阶或六阶 active_filter 参数。")
    goal.update(options)
    family = goal["family"]
    if type(goal["order"]) is not int or goal["order"] not in (4, 6) or family not in (
            "butterworth", "bessel", "chebyshev1", "matched"):
        raise ValueError("支持 4、6 阶 butterworth、bessel、chebyshev1 或 matched 低通。")
    if family == "chebyshev1":
        if "ripple_db" not in options:
            goal["ripple_db"] = .5
        if not _finite(goal["ripple_db"]) or not .1 <= goal["ripple_db"] <= 1:
            raise ValueError("切比雪夫 I 型纹波须为 0.1 至 1 dB。")
        if "max_ripple_db" in options and (not _finite(goal["max_ripple_db"]) or goal["max_ripple_db"] <= 0):
            raise ValueError("通带纹波上限须为正数。")
    elif "ripple_db" in options or "max_ripple_db" in options:
        raise ValueError("仅切比雪夫 I 型支持纹波参数。")
    if (not all(_finite(v) and v > 0 for k, v in goal.items()
                if k not in {"loads_ohm", "family", "gain", "ripple_db", "max_ripple_db"})
            or not _finite(goal["gain"]) or not 1 <= abs(goal["gain"]) <= 8
            or not 100 <= goal["cutoff_hz"] <= 5000 or goal["tolerance_pct"] > 20
            or goal["min_phase_deg"] >= 180):
        raise ValueError("截止频率须为 100 至 5000 Hz，增益绝对值 1 至 8，正误差上限 ≤20%。")
    loads = goal["loads_ohm"]
    if (not isinstance(loads, list) or len(loads) > 3 or
            any(not _finite(v) or not 500 <= v <= 1e6 for v in loads) or len(set(loads)) != len(loads)):
        raise ValueError("最多附加三个不同的 500 Ω 至 1 MΩ 末级负载。")
    goal["loads_ohm"] = [100000., *sorted(set(loads)-{100000.})]
    if robust:
        from .cascade_robust import settings
        goal["robustness"] = settings(params, goal["cutoff_hz"])
    return goal


def _prototype(n, family, ripple):
    if family == "bessel":
        return list(_BESSEL[n])
    if family == "matched":
        return [(1., 1/math.sqrt(2))]*(n//2)
    sections = []
    for k in range(1, n//2+1):
        angle = (2*k-1)*math.pi/(2*n)
        if family == "chebyshev1":
            a = math.asinh(1/math.sqrt(10**(ripple/10)-1))/n
            real, imag = math.sinh(a)*math.sin(angle), math.cosh(a)*math.cos(angle)
        else:
            real, imag = math.sin(angle), math.cos(angle)
        radius = math.hypot(real, imag)
        sections.append((radius, radius/(2*real)))
    return sorted(sections, key=lambda pair: pair[1])


def shape(sections, hz):
    """Magnitude in dB relative to DC, for the complete cascade."""
    db = 0.
    for stage in sections:
        u = hz/stage["pole_hz"]
        db -= 10*math.log10((1-u*u)**2+(u/stage["q"])**2)
    return db


def allocate(goal):
    poles = _prototype(goal["order"], goal["family"], goal["ripple_db"])
    raw = [dict(pole_hz=f, q=q) for f, q in poles]
    # Even-order Chebyshev DC is a ripple minimum. Normalize all prototypes
    # to the same half-power definition, not to their passband edge.
    lo, hi = 0., 4*max(f for f, _ in poles)
    for _ in range(60):
        mid = (lo+hi)/2
        if shape(raw, mid) > -10*math.log10(2):
            lo = mid
        else:
            hi = mid
    gain = abs(goal["gain"])**(1/len(poles))
    stages = []
    for i, (f, q) in enumerate(poles):
        invert = goal["gain"] < 0 and i == len(poles)-1
        pole = goal["cutoff_hz"]*f/hi
        stages.append(dict(topology="mfb" if invert else "sallen_key", gain=-gain if invert else gain,
                           pole_hz=pole, cutoff_hz=pole*_ratio(q), q=q))
    return stages


def _choices(target, *, extended=False):
    candidates = []
    spec = dict(**target, tolerance_pct=20.)
    for resistors, caps1, caps2 in _seeds(spec, max_cap="1u" if extended else "220n"):
        # With the capacitors approximately shorted, C1 drives R1 || R2
        # (SK) or R3 (MFB). Avoid low-impedance feedback injection points.
        arm = (1/(1/resistors["R1"]+1/resistors["R2"])
               if target["topology"] == "sallen_key" else resistors["R3"])
        if arm < 2000:
            continue
        for c1, c2 in itertools.product(caps1, caps2):
            values = dict(**resistors, C1=c1, C2=c2)
            try:
                model = response(target["topology"], values)
            except ValueError:
                continue
            error = max(errors(target, model).values())
            if error <= 20:
                # Prefer moderate impedances on a nominal tie.
                scale = sum(abs(math.log(v/10000)) for v in resistors.values())
                candidates.append((round(error, 9), scale, values, model))
    unique = {}
    for err, _, values, model in sorted(candidates, key=lambda row: row[:2]):
        key = tuple(round(v, 8) for v in model.values())
        unique.setdefault(key, dict(values=values, ideal=model, error_pct=err))
        if len(unique) == 6:
            break
    # Low-frequency, high-Q sections can require more than 220 nF.
    if not extended and sum(item["error_pct"] <= 5. for item in unique.values()) < 6:
        return _choices(target, extended=True)
    if not unique:
        raise GainEvidenceError("no_design", "有限 E24/E12 搜索未找到可用的二阶滤波级。")
    return list(unique.values())


def _passband_edge(goal):
    eps2 = 10**(goal["ripple_db"]/10)-1
    return goal["cutoff_hz"]/math.cosh(math.acosh(math.sqrt(2+1/eps2))/goal["order"])


def design(goal):
    stages = allocate(goal)
    fc = goal["cutoff_hz"]
    grid = [fc*k/20 for k in range(1, 41)]
    expected = [shape(stages, f) for f in grid]
    pools = [_choices(stage) for stage in stages]
    band = []
    if goal["family"] == "chebyshev1":
        edge = _passband_edge(goal)
        band = [edge*k/100 for k in range(101)]
    combinations = 0
    best = None
    for combo in itertools.product(*pools):
        combinations += 1
        models = [item["ideal"] for item in combo]
        gain_err = abs(math.prod(m["gain"] for m in models)/goal["gain"]-1)*100
        curve_err = max(abs(shape(models, f)-v) for f, v in zip(grid, expected))
        edge_err = abs(shape(models, fc)+10*math.log10(2))
        score = max(gain_err/goal["tolerance_pct"], curve_err/goal["max_shape_error_db"],
                    max(x["error_pct"] for x in combo)/goal["tolerance_pct"])+edge_err
        if band:
            ripple = [shape(models, f) for f in band]
            limit = min(goal["ripple_db"], goal["max_ripple_db"] or goal["ripple_db"])
            score += 2*max(0., max(ripple)-min(ripple)-limit)
        if best is None or score < best[0]:
            best = score, combo
    # Reference design: same signed gains and topology, but each stage independently
    # targets the final cutoff with a second-order Butterworth response.
    naive = []
    for stage in stages:
        ref = dict(stage, cutoff_hz=fc, pole_hz=fc, q=1/math.sqrt(2))
        naive.append(_choices(ref)[0])
    plan = dict(targets=stages, selected=list(best[1]), reference=naive, combinations=combinations)
    if "robustness" in goal:
        from .cascade_robust import optimize
        return optimize(goal, plan)
    return plan


def circuit(plan, key="selected", injection=None):
    model = plan.get("model", "LM324AJ")
    lines = [f"* {model} cascaded low pass", "VCC vcc 0 DC 15", "VSS vss 0 DC -15",
             "V1 in 0 DC 0 AC "+("1" if injection is None else "0")+" SIN(0 0.01 1000)"]
    nodes = ["in"]
    values = {}
    for i, section in enumerate(plan[key]):
        v = section["values"]
        prefix = str(i) if i else ""
        mid, pos, fb = f"mid{i}", f"pos{i}", f"fb{i}"
        out = "out" if i+1 == len(plan[key]) else f"link{i}"
        def part(name, a, b):
            ref = name[0]+prefix+name[1:]
            values[ref] = v[name]
            lines.append(f"{ref} {a} {b} {v[name]:.12g}")
        # Inject into the feedback network only. The next stage and the
        # output termination stay on the physical op-amp output, so their
        # load current does not flow through the feedback test source.
        part("R1", "driver" if injection == i-1 else nodes[-1], mid)
        if plan["targets"][i]["topology"] == "sallen_key":
            part("R2", mid, pos)
            part("C1", mid, out)
            part("C2", pos, "0")
            if "R4" in v:
                part("R3", out, fb)
                part("R4", fb, "0")
            else:
                fb = out
        else:
            pos = "0"
            part("R2", mid, out)
            part("R3", mid, fb)
            part("C1", fb, out)
            part("C2", mid, "0")
        driver = "driver" if injection == i else out
        lines.append(f"XU{i+1} {pos} {fb} vcc vss {driver} {model}")
        if injection == i:
            lines.append(f"V2 {out} driver DC 0 AC 1")
        nodes.append(out)
    values["R9"] = 1e5
    load_node = "driver" if injection == len(plan[key])-1 else "out"
    lines += [f"R9 {load_node} 0 100k", ".end"]
    return "\n".join(lines)+"\n", values, nodes


def _cross(freq, samples, key):
    indices = [i for i in range(1, len(samples)) if samples[i-1] > 0 >= samples[i]]
    if len(indices) != 1 or samples[0] <= 0 or samples[-1] >= 0:
        raise GainEvidenceError("crossing", "交越缺失或不唯一，请检查通道和响应。", metric=key)
    i, = indices
    weight = samples[i-1]/(samples[i-1]-samples[i])
    return freq[i-1]*(freq[i]/freq[i-1])**weight, i, weight


def metrics(freq, h, sign, *, section=False):
    z = [v*sign for v in h]
    if (len(freq) != len(z) or not all(1e-12 < abs(v) < 100 for v in z)
            or z[0].real <= 0 or abs(cmath.phase(z[0])) > .25):
        raise GainEvidenceError("polarity", "低频极性、探针或信号幅度异常。")
    gain = abs(z[0])
    fc, _, _ = _cross(freq, [math.log(abs(v)*math.sqrt(2)/gain) for v in z], "cutoff")
    result = dict(gain=sign*gain, cutoff_hz=fc)
    if section:
        pole, i, w = _cross(freq, [v.real for v in z], "quadrature")
        quad = z[i-1]+w*(z[i]-z[i-1])
        if quad.imag >= 0:
            raise GainEvidenceError("phase", "未观察到正确的 −90° 相位交越。")
        result.update(pole_hz=pole, q=abs(quad)/gain)
    return result


def assess(freq, signals, goal, targets):
    if (len(signals) != len(targets)+1 or any(len(s) != len(freq) for s in signals)
            or any(abs(v-1) > 1e-6 for v in signals[0])
            or any(not 1e-12 < abs(v) < 100 for s in signals for v in s)):
        raise GainEvidenceError("signal", "输入源或级间探针数据不符。")
    h = [v/u for u, v in zip(signals[0], signals[-1])]
    total = metrics(freq, h, 1 if goal["gain"] > 0 else -1)
    total["errors_pct"] = {k: abs(total[k]/goal[k]-1)*100 for k in ("gain", "cutoff_hz")}
    total["shape_error_db"] = max(abs(20*math.log10(abs(v/total["gain"]))-shape(targets, f))
                                  for f, v in zip(freq, h) if f <= 2*goal["cutoff_hz"])
    stages = []
    for i, stage in enumerate(targets):
        part = [v/u for u, v in zip(signals[i], signals[i+1])]
        measured = metrics(freq, part, 1 if stage["gain"] > 0 else -1, section=True)
        measured["errors_pct"] = errors(stage, measured)
        stages.append(measured)
    total["stages"] = stages
    if goal["family"] == "chebyshev1":
        edge = _passband_edge(goal)
        band = [20*math.log10(abs(v)) for f, v in zip(freq, h) if f <= edge]
        total.update(passband_edge_hz=edge, sampled_ripple_db=max(band)-min(band))
    total["passed"] = (max(total["errors_pct"].values()) <= goal["tolerance_pct"]
                       and (goal["max_ripple_db"] is None or total["sampled_ripple_db"] <= goal["max_ripple_db"])
                       and total["shape_error_db"] <= goal["max_shape_error_db"]
                       and all(max(s["errors_pct"].values()) <= goal["tolerance_pct"] for s in stages))
    return total


def loading(freq, loaded, isolated, cutoff):
    ratios = [(f, a/b) for f, a, b in zip(freq, loaded, isolated) if f <= cutoff and abs(b) > 1e-10]
    if not ratios or len(ratios) != sum(f <= cutoff for f in freq):
        raise GainEvidenceError("loading", "无法完整比较级间负载。")
    worst, hz = max((abs(20*math.log10(abs(z))), f) for f, z in ratios)
    return dict(max_db=worst, at_hz=hz,
                max_phase_deg=max(abs(math.degrees(cmath.phase(z))) for _, z in ratios))
