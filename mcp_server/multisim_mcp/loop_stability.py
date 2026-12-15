"""Series voltage injection and two-edge measurements for a single local feedback loop."""
from __future__ import annotations

import cmath
import math

from .gain_acceptance import GainEvidenceError, _finite


def _crossings(freq, y, threshold, other):
    # Interpolate in log frequency. A tangent or an endpoint is not a proven crossing.
    result = []
    for i, v in enumerate(y):
        if v == threshold:
            if i == 0 or i == len(y)-1 or (y[i-1]-v)*(y[i+1]-v) >= 0:
                raise GainEvidenceError("touch", "交越点在边界或相切，请扩大范围并加密扫描。")
            result.append((freq[i], other[i]))
        elif i and (y[i-1]-threshold)*(v-threshold) < 0:
            w = (threshold-y[i-1])/(v-y[i-1])
            result.append((freq[i-1]*(freq[i]/freq[i-1])**w, other[i-1]+w*(other[i]-other[i-1])))
    return result


def margins(freq, loop):
    """T = -driver/sense. Never infer infinite GM from a truncated sweep."""
    if (len(freq) != len(loop) or len(freq) < 3 or not all(_finite(f) and f > 0 for f in freq)
            or any(a >= b for a, b in zip(freq, freq[1:]))
            or not all(1e-12 < abs(v) < 1e12 for v in loop)):
        raise GainEvidenceError("bad_loop", "环路数据缺失或接近数值噪声。")
    db = [20*math.log10(abs(v)) for v in loop]
    phase = []
    for v in loop:
        prev = phase[-1] if phase else 0.
        delta = math.remainder(math.degrees(cmath.phase(v))-prev, 360.)
        if abs(delta) >= 100:
            raise GainEvidenceError("phase_jump", "低频极性或相位连续性可疑，请降低起频并加密扫描。")
        phase.append(prev+delta)
    unity = _crossings(freq, db, 0., phase)
    inversion = _crossings(freq, phase, -180., db)
    if (len(unity) != 1 or len(inversion) != 1 or db[0] <= 0 or db[-1] >= 0
            or max(phase) >= 180 or min(phase) <= -540):
        raise GainEvidenceError("crossings", "未覆盖唯一的 0 dB 和 −180° 交越，请扩大扫频或复核多环路。",
                                unity_count=len(unity), inversion_count=len(inversion))
    (fu, angle), (fp, attenuation) = unity[0], inversion[0]
    return {"unity_hz": fu, "phase_margin_deg": 180+angle, "inversion_hz": fp,
            "gain_margin_db": -attenuation}, db, phase


def channels(data, names, kind):
    if data.get("timed_out"):
        raise TimeoutError()
    error = GainEvidenceError("missing_trace", "缺少同步原始探针数据，不能用抽样或错位曲线验收。")
    if (data.get("ready") is not True or data.get("analysis") != kind
            or data.get("requested_outputs") != names or set(data.get("ready_outputs", [])) != set(names)):
        raise error
    axis, traces = None, []
    for name in names:
        block = data["results"].get(name, {})
        rows = block.get("rows", [])
        if (block.get("output") != name or block.get("timed_out") or block.get("ready") is False
                or len(rows) != (3 if kind == "ac_sweep" else 2) or not rows[0]
                or block.get("n_points") != len(rows[0]) or block.get("sampled_points") != len(rows[0])
                or any(len(row) != len(rows[0]) or not all(map(_finite, row)) for row in rows)
                or (axis is not None and axis != rows[0])):
            raise error
        axis = rows[0]
        traces.append(list(map(complex, *rows[1:])) if len(rows) == 3 else rows[1])
    if any(a >= b for a, b in zip(axis, axis[1:])):
        raise error
    return axis, traces


def check_loop(freq, traces, rs, rl, cap, beta):
    sense, drive, vin, out, fb = traces
    loop = []
    for f, a, b, x, y in zip(freq, sense, drive, vin, out):
        if abs(a-b-1) > 1e-5 or abs(x) > 1e-7 or abs(a) < 1e-9 or abs(b) < 1e-10:
            raise GainEvidenceError("injection", "请核对探针顺序、1 V 串联激励和交流置零的信号源。")
        expected = y*(1+rs*(1/rl+2j*math.pi*f*cap))
        if abs(expected-b) > 1e-4*abs(b):
            raise GainEvidenceError("load", "输出探针与隔离电阻及并联 RC 负载的复数分压不符。")
        loop.append(-b/a)
    if abs(fb[0]/sense[0]/beta-1) > .05:
        raise GainEvidenceError("feedback", "低频反馈分压与反馈电阻不符。")
    return margins(freq, loop)


# A small bipolar pulse with a finite edge. This measures neither slew rate nor rail limits.
PERIOD = 40e-6
POINTS = 2000
DT = PERIOD/POINTS


def pulse(peak):
    indices = range(3*POINTS+1)
    return [i*DT for i in indices], [peak if POINTS <= i < 2*POINTS else -peak for i in indices]


def _edge_time(axis, out, start, end, initial, step):
    """First interpolated 10% to 90% transition in either direction."""
    t10 = None
    for i, t in enumerate(axis):
        if not i or t < start-DT or t > end:
            continue
        lo, hi = (out[i-1]-initial)/step, (out[i]-initial)/step
        if t10 is None and lo < .1 <= hi:
            t10 = axis[i-1]+(t-axis[i-1])*(.1-lo)/(hi-lo)
        if lo < .9 <= hi and t10 is not None:
            t90 = axis[i-1]+(t-axis[i-1])*(.9-lo)/(hi-lo)
            return (t90-t10)*1e6
    raise GainEvidenceError("transition", "未捕获完整的 10% 至 90% 跳变。")


def step_response(axis, traces, peak):
    sense, drive, vin, out, _ = traces
    if (len(axis) < 3 or abs(axis[0]) > 1e-12 or abs(axis[-1]-3*PERIOD) > 1e-12 or
            axis[1]-axis[0] > DT*1.25 or  # native startup step
            max(b-a for a, b in zip(axis[1:], axis[2:])) > DT*1.01):
        raise GainEvidenceError("resolution", "阶跃时间窗或采样密度不足。")
    for t, a, b, x in zip(axis, sense, drive, vin):
        high = max(0., min(1., (t-PERIOD)/DT+1, (2*PERIOD-t)/DT))
        if abs(a-b) > 1e-6 or abs(x-peak*(2*high-1)) > peak*.001:
            raise GainEvidenceError("pulse", "阶跃输入未跟随指令，或注入源未在瞬态下短接。")
    tails = [[y for t, y in zip(axis, out) if (i-.1)*PERIOD <= t < i*PERIOD-DT] for i in (1, 2, 3)]
    levels = [sum(v)/len(v) for v in tails]
    span = levels[1]-(levels[0]+levels[2])/2
    if (span <= 1e-7 or abs(levels[2]-levels[0]) > span*.005 or
            any(max(v)-min(v) > span*.005 for v in tails)):
        raise GainEvidenceError("unsettled", "40 µs 内未确认稳定平台，无法可靠量化过冲。")
    metrics = {"gain": span/(2*peak)}
    for i, name in enumerate(("rise", "fall"), 1):
        start = i*PERIOD-DT/2
        step = levels[i]-levels[i-1]
        samples = [(1e6*(t-start), (y-levels[i])/step) for t, y in zip(axis, out)
                   if start <= t < (i+1)*PERIOD-DT]
        top = max(range(len(samples)), key=lambda j: samples[j][1])
        last = max((j for j, (_, v) in enumerate(samples) if abs(v) > .02), default=-1)
        over = max(0., samples[top][1])
        rebound = max(0., -min(v for _, v in samples[top:])) if over else 0.
        transition = _edge_time(axis, out, start, (i+1)*PERIOD-DT, levels[i-1], step)
        metrics[name] = {"transition_us": transition, "overshoot_pct": 100*over, "rebound_pct": 100*rebound,
                         "settling_us": samples[last+1][0]}
    for k in metrics["rise"]:
        metrics[k] = max(metrics[edge][k] for edge in ("rise", "fall"))
    return metrics


def assess(row, spec):
    row["gain_error_pct"] = abs(row["gain"]/spec["gain"]-1)*100
    checks = (
        ("phase_margin_deg", "min_phase_deg", "相位裕度不足"),
        ("gain_margin_db", "min_gain_db", "增益裕度不足"),
        ("overshoot_pct", "max_overshoot_pct", "过冲超限"),
        ("rebound_pct", "max_rebound_pct", "振铃回摆超限"),
        ("settling_us", "max_settling_us", "建立过慢"),
        ("gain_error_pct", "gain_error_pct", "闭环增益偏差超限"),
    )
    if spec.get("max_transition_us") is not None:
        checks += (("transition_us", "max_transition_us", "边沿过慢"),)
    row["issues"] = [msg for key, limit, msg in checks
                     if (row[key] < spec[limit] if limit.startswith("min") else row[key] > spec[limit])]


def summary(rows):
    worst = {}
    if "transition_us" in rows[0]:
        worst["transition_us"] = round(max(row["transition_us"] for row in rows), 4)
    for k in ("phase_margin_deg", "gain_margin_db", "overshoot_pct", "rebound_pct",
              "settling_us", "gain_error_pct"):
        pick = min if "margin" in k else max
        worst[k] = round(pick(row[k] for row in rows), 4)
    return {"pass": all(not row["issues"] for row in rows), **worst,
            "failed_loads_f": [row["load_f"] for row in rows if row["issues"]],
            "issues": sorted({s for row in rows for s in row["issues"]})}
