"""Small-signal transfer masks. Never extrapolate or assume a unity passband."""
from __future__ import annotations

from bisect import bisect_left
import cmath
from dataclasses import dataclass
import math

from .gain_acceptance import GainEvidenceError, GainGoal, _finite


def _positive(n):
    return _finite(n) and n > 0


def _check(value, target, limit, *, phase=False):
    error = (abs(math.remainder(value - target, 360)) if phase
             else abs(value / target - 1) * 100)
    if not math.isfinite(error):
        raise ValueError("Invalid response")
    return {"value": value, "target": target, "error": error, "limit": limit,
            "pass": error <= limit or math.isclose(error, limit, rel_tol=1e-12)}


def _interpolate(x, a, b, y, z):
    return y + (z-y) * (x-a) / (b-a)


def _sample(curve, hz):
    axis = curve["hz"]
    i = bisect_left(axis, hz)
    for k in (i, i-1):
        if 0 <= k < len(axis) and math.isclose(hz, axis[k], rel_tol=1e-9):
            return curve["gain"][k], curve["phase_deg"][k]
    if not 0 < i < len(axis):
        raise GainEvidenceError("outside_sweep", "原生扫频未覆盖目标频率，不能外推。")
    x = (math.log(hz), math.log(axis[i-1]), math.log(axis[i]))
    gain = math.exp(_interpolate(*x, *map(math.log, curve["gain"][i-1:i+1])))
    return gain, _interpolate(*x, *curve["phase_deg"][i-1:i+1])


def _edges(curve, ref, kind):
    level = _sample(curve, ref)[0] / math.sqrt(2)
    hz, gains = curve["hz"], curve["gain"]
    bounds, sides = {}, []
    for i, (a, b) in enumerate(zip(gains, gains[1:])):
        if (a >= level) == (b >= level):
            continue
        side = "lower" if a < b else "upper"
        sides.append(side)
        lo, hi = hz[i:i+2]
        f = math.exp(_interpolate(math.log(level), math.log(a), math.log(b),
                                  math.log(lo), math.log(hi)))
        bounds[side] = f
        bounds[side + "_bracket"] = [lo, hi]
    required = {"lowpass": ["upper"], "highpass": ["lower"], "bandpass": ["lower", "upper"]}
    if sides != required[kind] or not bounds.get("lower", 0) < ref < bounds.get("upper", math.inf):
        raise GainEvidenceError("ambiguous_band", "半功率交点缺失或存在多段通带，请核对参考频率、响应类型及扫频范围。")
    if kind == "bandpass":
        bounds["bandwidth"] = bounds["upper"] - bounds["lower"]
        l, h = bounds["lower_bracket"], bounds["upper_bracket"]
        bounds["bandwidth_bracket"] = [h[0]-l[1], h[1]-l[0]]
    else:
        edge = sides[0]
        bounds["cutoff"] = bounds[edge]
        bounds["cutoff_bracket"] = bounds[edge + "_bracket"]
        if kind == "lowpass":
            bounds["bandwidth"] = bounds["cutoff"]
            bounds["bandwidth_bracket"] = bounds["cutoff_bracket"]
    return {"half_power_gain": level, **bounds}


def _probe_edge(curve, edges, kind, reference, limits, probe):
    """Narrow one monotone crossing with direct measurements at the mask limits."""
    side = "upper" if kind == "lowpass" else "lower"
    lo, hi = edges[side + "_bracket"]
    level = edges["half_power_gain"]
    a, b = (_sample(curve, f)[0] for f in (lo, hi))
    samples = []
    for boundary in limits:
        if not lo <= boundary <= hi:
            continue
        row = probe(boundary)
        g = row["gain"]
        if (not _positive(g) or not min(a, b) <= g <= max(a, b)
                or (kind == "lowpass" and boundary <= reference)
                or (kind == "highpass" and boundary >= reference)):
            raise GainEvidenceError("edge_inconsistent", "边界测量与扫频区间不一致。")
        samples.append({"hz": boundary, "gain": g, "phase_deg": row["phase_deg"]})
        if math.isclose(g, level, rel_tol=1e-12):
            lo = hi = boundary
            break
        if (g > level) == (kind == "lowpass"):
            lo, a = boundary, g
        else:
            hi, b = boundary, g
    if not samples:
        raise GainEvidenceError("grid_limit", "无法在当前扫频区间复核边界。")
    f = lo if lo == hi else math.exp(_interpolate(
        math.log(level), math.log(a), math.log(b), math.log(lo), math.log(hi)))
    if lo != hi and not lo < f < hi:
        raise GainEvidenceError("grid_limit", "边界处数值精度不足，无法判定。")
    for key in (side, "cutoff", "bandwidth"):
        if key in edges:
            edges[key], edges[key + "_bracket"] = f, [lo, hi]
    return samples


@dataclass(frozen=True)
class SweepGoal:
    channels: list[str]
    start: float
    stop: float
    density: int
    max_points: int
    mask: dict

    def __post_init__(self):
        if len(self.channels) != 2:
            raise ValueError("按输入、输出顺序提供两个电压探针。")
        GainGoal(self.start, 1, 1, *self.channels)
        if not _positive(self.stop) or not self.start < self.stop or not (
                type(self.density) is int and 40 <= self.density <= 400 and
                type(self.max_points) is int and 3 <= self.max_points <= 4096 and
                2 <= self.density * math.log10(self.stop / self.start) <= self.max_points-1):
            raise ValueError("检查起止频率、每十倍频程 40–400 点及总样本上限 4096。")
        m = self.mask
        if not isinstance(m, dict) or set(m) - {
                "points", "response", "reference_hz", "cutoff_hz", "bandwidth_hz", "tolerance_pct"}:
            raise ValueError("验收字段无效。")
        points = m.get("points", [])
        if not isinstance(points, list) or len(points) > 16:
            raise ValueError("最多指定 16 个验收频点。")
        seen = set()
        for item in points:
            if not isinstance(item, dict) or set(item) - {
                    "hz", "gain", "tolerance_pct", "phase_deg", "phase_tolerance_deg"}:
                raise ValueError("频点字段无效。")
            hz = item.get("hz")
            if not _positive(hz) or not self.start <= hz <= self.stop or hz in seen:
                raise ValueError("验收频率应在扫频范围内且不重复。")
            seen.add(hz)
            if not ("gain" in item or "phase_deg" in item):
                raise ValueError("每个频点请指定增益或相位目标。")
            if "gain" in item or "tolerance_pct" in item:
                if not _positive(item.get("gain")) or not _positive(item.get("tolerance_pct")) or item["tolerance_pct"] >= 100:
                    raise ValueError("增益目标为正，允许相对误差在 0 与 100 之间。")
            if "phase_deg" in item or "phase_tolerance_deg" in item:
                if not _finite(item.get("phase_deg")) or not _positive(item.get("phase_tolerance_deg")) or item["phase_tolerance_deg"] > 180:
                    raise ValueError("请同时提供目标相位与角度容差 (0,180]。")
        if set(m) - {"points"}:
            ref, kind = m.get("reference_hz"), m.get("response")
            if (kind not in ("lowpass", "highpass", "bandpass") or not _positive(ref)
                    or not self.start <= ref <= self.stop):
                raise ValueError("请指定响应类型和通带内参考频率。")
            targets = set(m) & {"cutoff_hz", "bandwidth_hz"}
            if (("cutoff_hz" in m and kind == "bandpass") or ("bandwidth_hz" in m and kind == "highpass")
                    or any(not _positive(m[k]) for k in targets) or len(targets) > 1
                    or ("tolerance_pct" in m) != bool(targets)
                    or targets and (not _positive(m["tolerance_pct"]) or m["tolerance_pct"] >= 100)):
                raise ValueError("检查截止频率或带宽及其允许误差。带通用带宽，高通用截止频率。")
        if not points and "tolerance_pct" not in m:
            raise ValueError("至少指定一项验收目标。")

    def evaluate(self, data, *, edge_probe=None):
        curve = _curve(data, self)
        checks = {}
        for item in self.mask.get("points", []):
            f = item["hz"]
            g, ph = _sample(curve, f)
            if "gain" in item:
                checks[f"gain@{f}"] = _check(g, item["gain"], item["tolerance_pct"])
            if "phase_deg" in item:
                checks[f"phase@{f}"] = _check(math.remainder(ph, 360), item["phase_deg"],
                                              item["phase_tolerance_deg"], phase=True)
        samples = []
        edges = {}
        if "response" in self.mask:
            edges = _edges(curve, self.mask["reference_hz"], self.mask["response"])
            for key in ("cutoff", "bandwidth"):
                if key + "_hz" in self.mask:
                    target = self.mask[key + "_hz"]
                    tol = self.mask["tolerance_pct"]
                    lo, hi = edges[key + "_bracket"]
                    lower, upper = target*(1-tol/100), target*(1+tol/100)
                    if not (lower <= lo <= hi <= upper or hi < lower or lo > upper):
                        if edge_probe is None or self.mask["response"] == "bandpass":
                            raise GainEvidenceError("grid_limit", "交点区间跨越验收边界，请提高 num_points。")
                        samples = _probe_edge(curve, edges, self.mask["response"], self.mask["reference_hz"],
                                              (lower, upper), edge_probe)
                    checks[key + "_hz"] = _check(edges[key], target, tol)
        ratios = [v["error"]/v["limit"] for v in checks.values()]
        if not all(map(math.isfinite, ratios)):
            raise ValueError("Invalid mask")
        return {**({"edge_samples": samples} if samples else {}),
                "curve": curve, "edges_hz": edges, "checks": checks,
                "pass": all(v["pass"] for v in checks.values()), "worst_ratio": max(ratios)}


def _curve(data, goal):
    def invalid():
        raise GainEvidenceError("invalid_sweep", "双通道频轴、点数、相位或复数样本不完整。")
    if data.get("timed_out"):
        raise TimeoutError("AC timeout")
    if (data.get("ready") is not True or data.get("analysis") != "ac_sweep"
            or data.get("requested_outputs") != goal.channels
            or set(data.get("ready_outputs", [])) != set(goal.channels)):
        invalid()
    blocks = []
    for name in goal.channels:
        block = data["results"][name]
        rows = block["rows"]
        n = len(rows[0])
        if (block.get("output") != name or block.get("timed_out") or block.get("ready") is False
                or not 3 <= n <= goal.max_points or n != block.get("n_points")
                or n != block.get("sampled_points") or len(rows) != 3
                or any(len(row) != n or not all(map(_finite, row)) for row in rows)):
            invalid()
        blocks.append(rows)
    a, b = blocks
    hz = a[0]
    step = 10**(1/goal.density)
    expected = math.floor(goal.density * math.log10(goal.stop/goal.start) + 1e-8) + 1
    if (len(hz) != expected or hz != b[0] or not math.isclose(hz[0], goal.start, rel_tol=1e-9)
            or hz[-1] > goal.stop * (1+1e-9) or hz[-1]*step < goal.stop*(1-1e-9)
            or any(x <= 0 or not math.isclose(y/x, step, rel_tol=1e-8) for x, y in zip(hz, hz[1:]))):
        invalid()
    gains, angles, inputs = [], [], []
    for re, im, ro, io in zip(*a[1:], *b[1:]):
        vin = complex(re, im)
        if abs(vin) <= 1e-12:
            raise GainEvidenceError("missing_excitation", "输入交流幅值过低，无法计算频响。")
        h = complex(ro, io) / vin
        if not _positive(abs(h)) or not math.isfinite(abs(vin)):
            invalid()
        angle = math.degrees(cmath.phase(h))
        if angles:
            delta = math.remainder(angle-angles[-1], 360)
            if abs(delta) >= 179:
                invalid()
            angle = angles[-1]+delta
        angles.append(angle)
        gains.append(abs(h))
        inputs.append(abs(vin))
    return {"hz": hz, "gain": gains, "phase_deg": angles, "vin": inputs}
