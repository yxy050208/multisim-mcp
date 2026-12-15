"""Single-stage active low-pass synthesis. Frequencies are in Hz and passband gain is signed."""
from __future__ import annotations

from bisect import bisect_left
import itertools
import math

from .gain_acceptance import GainEvidenceError, _finite
from .preferred_values import generate_preferred_values, parse_spice_scalar


def request(options):
    goal = dict(topology="sallen_key", cutoff_hz=None, gain=1., q=1/math.sqrt(2),
                tolerance_pct=5., resistor_pct=0., capacitor_pct=0.)
    if not isinstance(options, dict) or options.keys()-goal.keys():
        raise ValueError("请核对 active_filter 字段。")
    goal.update(options)
    kind = goal["topology"]
    if kind == "mfb" and "gain" not in options:
        goal["gain"] = -1.
    if (kind not in ("sallen_key", "mfb")
            or not all(_finite(v) for k, v in goal.items() if k != "topology")
            or not 100 <= goal["cutoff_hz"] <= 10000 or not .5 <= goal["q"] <= 1.5
            or not 0 < goal["tolerance_pct"] <= 20
            or not all(0 <= goal[k] <= 10 for k in ("resistor_pct", "capacitor_pct"))):
        raise ValueError("需要 100–10000 Hz 截止频率、Q 0.5–1.5、正验收误差 ≤20% 和元件容差 0–10%。")
    if not (1 <= goal["gain"] <= 3 if kind == "sallen_key" else -3 <= goal["gain"] <= -.5):
        raise ValueError("Sallen-Key 增益为 1 至 3，MFB 为反相，增益为 −3 至 −0.5。")
    return goal


def _ratio(q):
    # Solve |H|² = |H(0)|² / 2 for the positive frequency ratio fc/f0.
    a = 2-1/q**2
    return math.sqrt((a+math.hypot(a, 2))/2)


def response(kind, values):
    r1, r2, c1, c2 = (values[k] for k in ("R1", "R2", "C1", "C2"))
    if kind == "sallen_key":
        gain = 1+values["R3"]/values["R4"] if "R4" in values else 1.
        t = math.sqrt(r1*r2*c1*c2)
        damping = c2*(r1+r2)+c1*r1*(1-gain)
    else:
        gain = -r2/r1
        t = math.sqrt(r2*values["R3"]*c1*c2)
        damping = c1*(r2+values["R3"]*(1-gain))
    if damping <= 0:
        raise ValueError("Nonpositive damping")
    q = t/damping
    pole = 1/(2*math.pi*t)
    return dict(gain=gain, pole_hz=pole, q=q, cutoff_hz=pole*_ratio(q))


def errors(goal, result):
    return {k: 100*abs(result[k]/goal[k]-1) for k in ("gain", "cutoff_hz", "q")}


def _preferred(series, start, stop):
    return [float(parse_spice_scalar(v)) for v in generate_preferred_values(series, start, stop)]


def _near(values, wanted):
    i = bisect_left(values, wanted)
    return values[max(0, i-1):i+2]


def _seeds(goal, *, max_cap="220n"):
    resistors = _preferred("E24", "1k", "100k")
    capacitors = _preferred("E12", "100p", max_cap)
    t = _ratio(goal["q"])/(2*math.pi*goal["cutoff_hz"])
    target = goal["gain"]
    if goal["topology"] == "sallen_key":
        feedback = {}
        if target != 1:
            rf, rg = min(itertools.product(resistors, repeat=2),
                         key=lambda pair: (round(abs(1+pair[0]/pair[1]-target), 10),
                                           abs(math.log(pair[1]/10000))))
            feedback = dict(R3=rf, R4=rg)
        k = 1+feedback.get("R3", 0.)/feedback.get("R4", 1.)
        for r1, r2 in itertools.product(resistors, repeat=2):
            b = math.sqrt(r1*r2)/goal["q"]
            ratio = (b+math.sqrt(b*b+4*(r1+r2)*r1*(k-1)))/(2*(r1+r2))
            c = t/math.sqrt(r1*r2)
            yield dict(R1=r1, R2=r2, **feedback), _near(capacitors, c/ratio), _near(capacitors, c*ratio)
    else:
        for r1 in resistors:
            for r2 in _near(resistors, -r1*target):
                if abs(r2/r1/target+1)*100 > goal["tolerance_pct"]:
                    continue
                for r3 in resistors:
                    c1 = t/(goal["q"]*(r2+r3*(1+r2/r1)))
                    c2 = t*t/(r2*r3*c1)
                    yield dict(R1=r1, R2=r2, R3=r3), _near(capacitors, c1), _near(capacitors, c2)


def endpoints(goal, values):
    """Enumerate simultaneous tolerance endpoints, keeping the fixed termination out."""
    varied = [k for k in sorted(values) if goal["resistor_pct" if k[0] == "R" else "capacitor_pct"]]
    if not varied:
        return
    for signs in itertools.product((-1, 1), repeat=len(varied)):
        v = values.copy()
        for k, direction in zip(varied, signs):
            tol = goal["resistor_pct" if k[0] == "R" else "capacitor_pct"]
            v[k] *= 1+direction*tol/100
        yield v


def synthesize(goal):
    kind = goal["topology"]
    ranked = []
    for resistors, caps1, caps2 in _seeds(goal):
        for c1, c2 in itertools.product(caps1, caps2):
            values = dict(**resistors, C1=c1, C2=c2)
            try:
                nominal = response(kind, values)
            except ValueError:
                continue
            error = max(errors(goal, nominal).values())
            if error <= goal["tolerance_pct"]:
                scale = sum(abs(math.log(r/10000)) for r in resistors.values())
                ranked.append((error, scale, values, nominal))
    best = None
    for error, scale, values, nominal in sorted(ranked, key=lambda x: x[:2])[:96]:
        worst = error
        count = 0
        for variant in endpoints(goal, values):
            count += 1
            try:
                worst = max(worst, *errors(goal, response(kind, variant)).values())
            except ValueError:
                worst = math.inf
                break
        score = (round(worst, 9), round(error, 9), scale)
        if math.isfinite(worst) and (best is None or score < best[0]):
            best = score, dict(values=values, ideal=nominal, nominal_error_pct=error,
                               worst_ideal_pct=worst, endpoint_count=count)
    if best is None:
        raise GainEvidenceError("no_design", "有限 E24/E12 搜索中未找到满足标称要求且端点阻尼为正的方案。")
    return dict(**best[1], nominal_matches=len(ranked), screened=min(96, len(ranked)))


def netlist(goal, v):
    lines = ["* LM324AJ active low pass", "VCC vcc 0 DC 15", "VSS vss 0 DC -15",
             f"V1 in 0 DC 0 AC 1 SIN(0 0.01 {goal['cutoff_hz']:.10g})", f"R1 in mid {v['R1']:.12g}"]
    if goal["topology"] == "sallen_key":
        lines += [f"R2 mid pos {v['R2']:.12g}", f"C1 mid out {v['C1']:.12g}", f"C2 pos 0 {v['C2']:.12g}"]
        if "R4" in v:
            lines += [f"R3 out fb {v['R3']:.12g}", f"R4 fb 0 {v['R4']:.12g}"]
        lines.append("XU1 pos " + ("fb" if "R4" in v else "out") + " vcc vss out LM324AJ")
    else:
        lines += [f"R2 mid out {v['R2']:.12g}", f"R3 mid fb {v['R3']:.12g}",
                  f"C1 fb out {v['C1']:.12g}", f"C2 mid 0 {v['C2']:.12g}",
                  "XU1 0 fb vcc vss out LM324AJ"]
    return "\n".join(lines+["R9 out 0 100k", ".end", ""])


def measure(freq, vin, vout, goal):
    """Infer effective f0 and Q at quadrature, independently of the half-power crossing."""
    error = GainEvidenceError("response", "频响缺失、多重交越或低频增益极性不符，无法确认二阶指标。")
    if (len(freq) != len(vin) or len(vin) != len(vout) or len(freq) < 200
            or not all(_finite(f) and f > 0 for f in freq)
            or any(not a < b <= 1.03*a for a, b in zip(freq, freq[1:]))
            or not math.isclose(freq[0], goal["cutoff_hz"]*.01, rel_tol=1e-6)
            or not math.isclose(freq[-1], goal["cutoff_hz"]*10, rel_tol=1e-6)
            or any(abs(v-1) > 1e-5 for v in vin)):
        raise error
    sign = 1 if goal["gain"] > 0 else -1
    h = [sign*b/a for a, b in zip(vin, vout)]
    if (not all(1e-8 < abs(v) < 100 for v in h) or h[0].real <= 0
            or abs(h[0].imag) > .05*abs(h[0])):
        raise error

    def crossing(series):
        crossings = [i for i in range(1, len(freq)) if series[i-1] > 0 >= series[i]]
        if len(crossings) != 1 or series[-1] >= 0:
            raise error
        i, = crossings
        weight = series[i-1]/(series[i-1]-series[i])
        return freq[i-1]*(freq[i]/freq[i-1])**weight, h[i-1]+weight*(h[i]-h[i-1])

    gain = abs(h[0])
    fc, _ = crossing([math.log(abs(v)*math.sqrt(2)/gain) for v in h])
    pole, hp = crossing([v.real for v in h])
    if hp.imag >= 0:
        raise error
    result = dict(gain=sign*gain, cutoff_hz=fc, pole_hz=pole, q=abs(hp)/gain)
    deviations = errors(goal, result)
    return dict(**result, errors_pct=deviations, passed=max(deviations.values()) <= goal["tolerance_pct"])
