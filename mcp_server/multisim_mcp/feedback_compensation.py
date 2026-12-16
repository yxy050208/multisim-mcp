"""Identify one feedback branch and screen preferred values against measured loop data."""
from __future__ import annotations

import math

from .gain_acceptance import GainEvidenceError, _finite
from .loop_stability import margins
from .preferred_values import generate_preferred_values, parse_spice_scalar


def validate_request(request, part):
    if request is None:
        return
    if part is not None:
        raise ValueError("反馈补偿和输出隔离电阻优化须分开运行。")
    if request == "auto":
        return
    if (not isinstance(request, list) or not 1 <= len(request) <= 4 or
            any(not isinstance(row, dict) or not 1 <= len(row) <= 2 or
                any(not _finite(v) or v <= 0 for v in row.values()) for row in request)):
        raise ValueError("compensation 需要 auto 或 1 至 4 组正值，单位 Ω 和 F。")


def identify(pins, values, allowed, amp, nodes, sense, fb):
    """Reject extra branches and tapped RC midpoints, regardless of part naming."""
    error = GainEvidenceError("topology", "仅支持反馈上臂并联单电容，或上臂、下臂之一并联独立串联 RC。")
    extra = {k: set(q.values()) for k, q in pins.items() if k not in allowed and q is not amp}
    hits = {k for k, nets in extra.items() if nets & nodes}
    if not hits:
        return None
    # The capacitor can also be on the ground side of the series resistor.
    if len(hits) == 1:
        name, = hits
        if name in values and name.startswith("C") and extra[name] == {sense, fb}:
            return dict(kind="parallel_c", cap=name)
        mid = extra[name]-nodes-{"0", amp["VS+"], amp["VS-"]}
        if len(mid) != 1:
            raise error
        hits.update(k for k, nets in extra.items() if mid & nets)
    caps = [k for k in hits if k in values and k.startswith("C")]
    resistors = [k for k in hits if k in values and k.startswith("R")]
    if len(hits) != 2 or len(caps) != 1 or len(resistors) != 1:
        raise error
    c, r = caps[0], resistors[0]
    mid = extra[c] & extra[r]
    ends = extra[c] ^ extra[r]
    if (len(mid) != 1 or mid & (nodes | {"0", amp["VS+"], amp["VS-"]})
            or any(mid & nets for k, nets in extra.items() if k not in hits)
            or ends not in ({sense, fb}, {fb, "0"})):
        raise error
    return dict(kind="lead_rc" if sense in ends else "lag_rc", cap=c, resistor=r)


def _admittance(net, values, hz):
    arm = net["branch"]
    upper, lower = 1/values[net["rf"]], 1/values[net["rg"]]
    adm = 1/(values.get(arm.get("resistor"), 0.) + 1/(2j*math.pi*hz*values[arm["cap"]]))
    if arm["kind"] == "lag_rc":
        lower += adm
    else:
        upper += adm
    return upper, lower


def describe_branch(net, values):
    arm = net["branch"]
    rf, rg = values[net["rf"]], values[net["rg"]]
    rc, cap = values.get(arm.get("resistor"), 0.), values[arm["cap"]]
    lag = arm["kind"] == "lag_rc"
    # Ideal feedback factor, ignoring amplifier input loading.
    zero_r = rc if lag else rc+rf
    pole_r = rc+rf*rg/(rf+rg)
    return dict(kind=arm["kind"], values={name: values[name] for name in _parts(arm)},
                zero_hz=1/(2*math.pi*zero_r*cap), pole_hz=1/(2*math.pi*pole_r*cap))


def feedback_trace(freq, signals, net, values):
    """Bound loading error before using measured beta to eliminate the amplifier gain."""
    sense, drive, _, _, fb = signals
    samples = []
    for hz, a, b, v in zip(freq, sense, drive, fb):
        upper, lower = _admittance(net, values, hz)
        beta = v/a
        if abs(beta*(upper+lower)/upper-1) > .05:
            raise GainEvidenceError("feedback_ac", "反馈探针与补偿网络的复数分压偏差超过 5%，请核对接线与模型。")
        samples.append((hz, -b/v, upper/beta-upper-lower))
    return samples


def _parts(arm):
    return [arm["cap"]] + ([arm["resistor"]] if "resistor" in arm else [])


def _preferred(series, low, high):
    return [float(parse_spice_scalar(x)) for x in generate_preferred_values(series, str(low), str(high))]


def _options(net, values, baseline):
    arm = net["branch"]
    rf = values[net["rf"]]
    pivot = min(row["unity_hz"] for row in baseline)
    scale = 1/(2*math.pi*rf*pivot)
    caps = _preferred("E12", scale/40, scale*20)
    resistors = _preferred("E12", rf/20, rf*5) if "resistor" in arm else [None]
    for c in caps:
        for r in resistors:
            yield {arm["cap"]: c, **({arm["resistor"]: r} if r else {})}


def _forecast(trace, net, proposed):
    freq, loop = [], []
    for hz, gain, loading in trace:
        upper, lower = _admittance(net, proposed, hz)
        freq.append(hz)
        loop.append(gain*upper/(upper+lower+loading))
    return margins(freq, loop)[0]


def shortlist(spec, net, values, baseline, traces, evidence):
    """A first-order ranking only. Predictions cannot contribute to the pass verdict."""
    arm = net["branch"]
    parts = set(_parts(arm))
    request = spec["compensation"]
    automatic = request == "auto"
    options = _options(net, values, baseline) if automatic else request
    ranking = []
    count = 0
    slow = 0
    # Limit screening cost. Final native verification uses every original sample.
    reduced = []
    for trace in traces:
        step = max(1, math.ceil(len(trace)/360))
        reduced.append(trace[:-1:step]+[trace[-1]])
    for patch in options:
        if set(patch) != parts:
            raise GainEvidenceError("wrong_branch", "仅可修改已识别的反馈补偿支路，需给出完整组合。",
                                    components=sorted(parts))
        if all(math.isclose(values[k], v, rel_tol=1e-8) for k, v in patch.items()):
            continue
        count += 1
        if not automatic:
            if not any(entry["values"] == patch for entry in ranking):
                ranking.append(dict(values=patch))
            continue
        # The inverse feedback factor has a pole at beta's zero. Its ideal step
        # tail can still be large even when the estimated loop margins look good.
        proposed = {**values, **patch}
        branch = describe_branch(net, proposed)
        tail = abs(branch["zero_hz"]/branch["pole_hz"]-1)
        tail *= math.exp(-2*math.pi*branch["zero_hz"]*spec["max_settling_us"]*1e-6)
        if tail > .02:
            slow += 1
            continue
        try:
            predicted = [_forecast(trace, net, proposed) for trace in reduced]
        except (ArithmeticError, GainEvidenceError):
            continue
        pm = min(row["phase_margin_deg"] for row in predicted)
        gm = min(row["gain_margin_db"] for row in predicted)
        if pm >= spec["min_phase_deg"] and gm >= spec["min_gain_db"]:
            ranking.append(dict(values=patch, estimated_phase_deg=pm, estimated_gain_db=gm))
    if automatic:
        ranking.sort(key=lambda row: (-row["estimated_phase_deg"], -row["estimated_gain_db"]))
    capacity = 24//len(baseline)-2
    if not automatic and len(ranking) > capacity:
        raise GainEvidenceError("budget", "含标称与重开复测最多 24 组，请减少候选。")
    selected = ranking[:min(capacity, 2)] if automatic else ranking
    if automatic and len(selected) == 2 and arm["kind"] == "lag_rc":
        # A lag branch can raise noise gain through the first peak, despite good
        # margins. Try an alternative whose ideal transient decays five time
        # constants within half the shortest measured unity-gain period.
        limit = .1/max(row["unity_hz"] for row in baseline)
        selected[1] = next((row for row in ranking[1:]
                            if row["values"][arm["cap"]]*row["values"][arm["resistor"]] <= limit),
                           selected[1])
    elif automatic and len(selected) == 2 and spec["max_transition_us"] is not None:
        # Keep a faster alternative rather than two nearly identical RC corners.
        cap = arm["cap"]
        limit = selected[0]["values"][cap]*.8
        selected[1] = next((row for row in ranking if row["values"][cap] <= limit), selected[1])
    evidence["screen"] = dict(automatic=automatic, considered=count, estimated_slow=slow, shortlisted=selected)
    return {f"trial{i}": entry["values"] for i, entry in enumerate(selected, 1)}
