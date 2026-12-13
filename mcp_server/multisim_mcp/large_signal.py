"""Bounded, same-run sine and bipolar pulse measurements for closed-loop amplifiers."""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass
import math
import re

from .gain_acceptance import GainEvidenceError, _finite
from .sweep_corners import plan_corners


@dataclass(frozen=True)
class LargeSignalPlan:
    source: str
    probes: list[str]
    gain: float
    frequency_hz: float
    amplitudes_vpk: list[float]
    step_peak_v: float
    required_vpk: float | None = None
    gain_error_pct: float = 2
    max_residual_pct: float = 1
    min_headroom_v: float = 0
    settling_band_pct: float = 1
    max_settling_us: float = 25
    min_slew_v_us: float = .3
    max_overshoot_pct: float = 5
    hold_us: float = 50
    refine: int = 0
    load: str | None = None
    loads_ohm: list[float] | None = None
    supplies: dict | None = None

    def __post_init__(self):
        if not isinstance(self.source, str) or not re.fullmatch(r"V[\w]{1,31}", self.source, re.ASCII):
            raise ValueError("请指定独立电压源位号。")
        if (not isinstance(self.probes, list) or len(self.probes) != 4 or
                any(not isinstance(x, str) or not re.fullmatch(r"V\([^()\r\n]{1,80}\)", x)
                    for x in self.probes) or len({x.casefold() for x in self.probes}) != 4):
            raise ValueError("按输入、输出、正电源、负电源顺序提供 4 个不同的电压探针。")
        if (not _finite(self.gain) or not self.gain or not _finite(self.frequency_hz)
                or not 10 <= self.frequency_hz <= 1e6):
            raise ValueError("有符号增益不能为零，频率应为 10 Hz 至 1 MHz。")
        def levels(values, limit):
            return (isinstance(values, list) and 1 <= len(values) <= limit
                    and all(_finite(x) and x > 0 for x in values) and len(set(values)) == len(values))
        if not levels(self.amplitudes_vpk, 10) or self.amplitudes_vpk != sorted(self.amplitudes_vpk):
            raise ValueError("请按升序提供 1–10 个不同的输入峰值。")
        if self.required_vpk is not None and (not _finite(self.required_vpk)
                                               or self.required_vpk not in self.amplitudes_vpk):
            raise ValueError("要求的输入峰值必须包含在幅度测试列表中。")
        if (not _finite(self.step_peak_v) or self.step_peak_v <= 0 or
                not _finite(self.min_headroom_v) or self.min_headroom_v < 0 or
                not _finite(self.min_slew_v_us) or self.min_slew_v_us <= 0 or
                not all(_finite(x) and 0 < x < 100 for x in (
                    self.gain_error_pct, self.max_residual_pct, self.max_overshoot_pct, self.settling_band_pct))
                or self.settling_band_pct >= 50 or not _finite(self.hold_us) or not 20 <= self.hold_us <= 200
                or not _finite(self.max_settling_us) or not 0 < self.max_settling_us <= .8*self.hold_us
                or type(self.refine) is not int or not 0 <= self.refine <= 5):
            raise ValueError("请核对阶跃幅度、时间、容差及细分次数。")
        if self.load is not None or self.loads_ohm is not None:
            if (not isinstance(self.load, str) or not re.fullmatch(r"R[0-9][\w]*", self.load, re.ASCII)
                    or not levels(self.loads_ohm, 4)):
                raise ValueError("负载需指定接地电阻位号和 1–4 个不同正阻值。")
        if self.supplies is not None:
            rail_plan = plan_corners({"supplies": self.supplies}, self.probes[:2])
            if set(rail_plan.probes.values()) != set(self.probes[2:]):
                raise ValueError("双电源工况必须使用相同的正负供电探针。")
        if self.max_runs > 40:
            raise ValueError("最多 40 次瞬态分析，请减少幅度、负载、供电或细分次数。")

    @property
    def max_runs(self):
        return ((1+len(self.amplitudes_vpk)+self.refine) * len(self.loads_ohm or [None])
                * (1+len(self.rail_targets)))

    @property
    def rail_targets(self):
        if self.supplies is None:
            return []
        return plan_corners({"supplies": self.supplies}, self.probes[:2]).rails

    def drive(self, peak):
        if peak is None:
            # Explicit PWL breakpoints limit the simulator integration gaps.
            count = math.ceil(self.hold_us*10)
            return ([i*self.hold_us*1e-6/count for i in range(3*count+1)],
                    [self.step_peak_v if count <= i < 2*count else -self.step_peak_v
                     for i in range(3*count+1)])
        return ([i/(128*self.frequency_hz) for i in range(513)],
                [peak*math.sin(2*math.pi*i/128) for i in range(513)])


def interpolate(t, v, x):
    i = max(1, min(len(t)-1, bisect_left(t, x)))
    return v[i-1] + (v[i]-v[i-1])*(x-t[i-1])/(t[i]-t[i-1])


def validate_trace(data, names, drive):
    def invalid():
        raise GainEvidenceError("invalid_transient", "四通道瞬态数据存在缺失、截断、频率不足或时间轴错位。")
    if data.get("timed_out"):
        raise TimeoutError()
    if (data.get("analysis") != "tran" or data.get("ready") is not True or
            data.get("requested_outputs") != names or set(data.get("ready_outputs", [])) != set(names)):
        invalid()
    axis = None
    channels = []
    for name in names:
        block = data["results"][name]
        rows = block["rows"]
        if (block.get("output") != name or block.get("ready") is False or block.get("timed_out")
                or len(rows) != 2 or not 2 <= len(rows[0]) <= 50000
                or len(rows[0]) != block.get("n_points") or len(rows[0]) != block.get("sampled_points")
                or len(rows[1]) != len(rows[0]) or any(not _finite(x) for row in rows for x in row)
                or axis is not None and rows[0] != axis):
            invalid()
        axis = rows[0]
        channels.append(rows[1])
    expected, requested = drive
    if (abs(axis[0]) > 1e-14 or not math.isclose(axis[-1], expected[-1], rel_tol=1e-8)
            or any(not 0 < b-a <= expected[1]*1.01 for a, b in zip(axis, axis[1:]))):
        invalid()
    limit = max(map(abs, requested))*1e-5
    if (any(abs(interpolate(expected, requested, t)-v) > limit for t, v in zip(axis, channels[0])) or
            any(abs(interpolate(axis, channels[0], t)-v) > limit for t, v in zip(expected, requested))):
        raise GainEvidenceError("wrong_stimulus", "实测输入与请求的激励不一致，未判定。")
    for sign, vs in zip((1, -1), channels[2:]):
        if sign*vs[0] <= 0 or any(not math.isclose(v, vs[0], rel_tol=1e-5) for v in vs):
            raise GainEvidenceError("invalid_rails", "正负电源极性或直流稳定性不符。")
    return axis, *channels


def _fundamental(values):
    n = len(values)
    dc = math.fsum(values)/n
    angles = [4*math.pi*i/n for i in range(n)]
    sin = 2*math.fsum(v*math.sin(a) for v, a in zip(values, angles))/n
    cos = 2*math.fsum(v*math.cos(a) for v, a in zip(values, angles))/n
    residual = math.sqrt(math.fsum((v-dc-sin*math.sin(a)-cos*math.cos(a))**2
                                   for v, a in zip(values, angles))/n)
    return complex(sin, cos), residual


def sine_metrics(trace, plan, peak):
    t, x, y, vp, vn = trace
    times = [(2+i/512)/plan.frequency_hz for i in range(1024)]
    inputs, outputs = [[interpolate(t, channel, u) for u in times] for channel in (x, y)]
    vin, _ = _fundamental(inputs)
    vout, rms = _fundamental(outputs)
    if abs(vin) < peak*.99:
        raise GainEvidenceError("wrong_stimulus", "输入基波与请求的峰值不符。")
    h = vout/vin
    error = 100*abs(abs(h)/abs(plan.gain)-1)
    residual = 100*math.sqrt(2)*rms/abs(vout) if abs(vout) > 1e-12 else None
    lower, upper = min(outputs), max(outputs)
    span = upper-lower
    # A clean sine occupies about 2% of each cycle within 0.1% of span at a peak.
    flat = [side for side, bound in (("negative", lower), ("positive", upper))
            if span > 1e-12 and sum(abs(v-bound) <= span*.001 for v in outputs) >= .04*len(outputs)]
    headroom = min(vp[0]-upper, lower-vn[0])
    fail = [k for k, bad in (("polarity", h.real*plan.gain <= 0),
            ("gain", error > plan.gain_error_pct), ("flat_peak", bool(flat)),
            ("residual", residual is None or residual > plan.max_residual_pct),
            ("headroom", headroom < plan.min_headroom_v)) if bad]
    return {"input_vpk": peak, "gain": abs(h), "gain_error_pct": error,
            "residual_pct": residual, "flat_peaks": flat, "vout_min": lower,
            "vout_max": upper, "headroom_v": headroom, "failed": fail, "pass": not fail}


def _edge(t, y, start, end, initial, final, plan):
    fraction = [(v-initial)/(final-initial) for v in y]
    pairs = [(a, v) for a, v in zip(t, fraction) if start-1e-13 <= a <= end+1e-13]
    def crossing(level):
        for (a, v), (b, w) in zip(pairs, pairs[1:]):
            if v < level <= w:
                return a+(b-a)*(level-v)/(w-v)
        return None
    low, high = crossing(.1), crossing(.9)
    rise = (high-low)*1e6 if low is not None and high is not None and high > low else None
    slew = .8*abs(final-initial)/rise if rise else None
    last = max((i for i, (_, v) in enumerate(pairs)
                if abs(v-1) > plan.settling_band_pct/100), default=-1)
    settled = None
    if 0 <= last < len(pairs)-1 and pairs[last+1][0] <= end-.2*(end-start):
        settled = (pairs[last+1][0]-start)*1e6
    overshoot = max(0., 100*(max(v for _, v in pairs)-1))
    failures = [name for name, bad in (("slew", slew is None or slew < plan.min_slew_v_us),
                ("settling", settled is None or settled > plan.max_settling_us),
                ("overshoot", overshoot > plan.max_overshoot_pct)) if bad]
    return {"time_10_90_us": rise, "slew_v_us": slew, "settling_us": settled,
            "overshoot_pct": overshoot, "failed": failures}


def step_metrics(trace, plan):
    t, _, y, vp, vn = trace
    hold = plan.hold_us*1e-6
    dt = hold/math.ceil(plan.hold_us*10)
    target = plan.gain*plan.step_peak_v
    edges = {}
    for side, i, sign in (("input_rise", 1, 1), ("input_fall", 2, -1)):
        edges[side] = _edge(t, y, i*hold-dt, (i+1)*hold-dt, -sign*target, sign*target, plan)
    headroom = min(vp[0]-max(y), min(y)-vn[0])
    passed = headroom >= plan.min_headroom_v and not any(edge["failed"] for edge in edges.values())
    return {**edges, "headroom_v": headroom, "pass": passed}


def amplitude_bracket(points):
    """Return the measured clean prefix and first failing point, never extrapolate."""
    last = None
    for row in sorted(points, key=lambda item: item["input_vpk"]):
        if not row["pass"]:
            return last, row
        last = row["input_vpk"]
    return last, None
