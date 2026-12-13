"""Finite passive tolerance, linear drift and synchronized DC rail scenarios."""
from __future__ import annotations

from dataclasses import dataclass
from itertools import product
import math
import re

from .gain_acceptance import _finite, trial_values
from .feedback_diagnostics import verify_response


@dataclass(frozen=True)
class CornerPlan:
    offsets: list[dict]
    probes: dict[str, str]
    rails: list[dict]
    part: str | None
    candidates: list[float]

    @property
    def count(self):
        return len(self.offsets) * (1 + len(self.rails))


def _map(spec, key, limit):
    data = spec.get(key, {})
    if not isinstance(data, dict) or len(data) > limit:
        raise ValueError(f"{key} 需要位号映射，最多 {limit} 项。")
    return data


def _valid_part(ref):
    return isinstance(ref, str) and bool(re.fullmatch(r"[RLC][A-Za-z0-9_]{1,31}", ref, re.I | re.ASCII))


def plan_corners(spec, channels, part=None, candidates=None):
    if not isinstance(spec, dict) or set(spec) - {
            "tolerances_pct", "passive_tempco_ppm_c", "passive_temperatures_c", "supplies"}:
        raise ValueError("工况字段无效。仅支持无源元件温漂，不支持全局温度仿真。")
    tol = _map(spec, "tolerances_pct", 3)
    tc = _map(spec, "passive_tempco_ppm_c", 4)
    temps = spec.get("passive_temperatures_c", [])
    if (not isinstance(temps, list) or len(temps) > 2 or bool(tc) != bool(temps)
            or any(not _finite(t) or not -100 <= t <= 200 for t in temps)
            or len(set([25, *temps])) != 1 + len(temps)):
        raise ValueError("温漂需要温度系数和 1–2 个不同于 25°C 的元件温度。")
    if (not all(_valid_part(k) for k in tol.keys() | tc.keys())
            or any(not _finite(v) or not 0 < v < 100 for v in tol.values())
            or any(not _finite(v) or v == 0 for v in tc.values())):
        raise ValueError("请核对无源位号、百分比容差和 ppm/°C 系数。")
    if (candidates is None) != (part is None) or (part is not None and not _valid_part(part)):
        raise ValueError("工况优化时请同时指定 adjust_component 和 candidate_values。")
    if candidates is not None:
        if not isinstance(candidates, list) or len(candidates) > 4:
            raise ValueError("工况优化最多 4 个候选。")
        trial_values(1, candidates)
    supplies = _map(spec, "supplies", 2)
    if not (supplies or tol or tc):
        raise ValueError("至少指定一种工况。")
    probes, columns = {}, {}
    for name, item in supplies.items():
        if (not isinstance(name, str) or not re.fullmatch(r"V[A-Za-z0-9_]{1,31}", name, re.I | re.ASCII)
                or not isinstance(item, dict) or set(item) != {"probe", "values_v"}):
            raise ValueError("直流电源需要位号、probe 和 values_v。")
        probe, values = item["probe"], item["values_v"]
        if (not isinstance(probe, str) or not re.fullmatch(r"V\([^()\r\n]{1,80}\)", probe)
                or probe.casefold() in {n.casefold() for n in [*channels, *probes.values()]}
                or not isinstance(values, list) or not 1 <= len(values) <= 2
                or any(not _finite(v) or v == 0 for v in values)):
            raise ValueError("每路电源需要独立电压探针和 1–2 个非零电压。")
        probes[name], columns[name] = probe, values
    if len({len(v) for v in columns.values()}) > 1:
        raise ValueError("多路电压按下标组合，各列长度应一致。")
    rails = [dict(zip(columns, row)) for row in zip(*columns.values())]
    if len(rails) == 2 and rails[0] == rails[1]:
        raise ValueError("电源工况重复。")
    offsets = []
    refs = sorted(tol.keys() | tc.keys())
    signs = [dict.fromkeys(tol, 0)]
    if tol:
        signs.extend(dict(zip(tol, row)) for row in product((-1, 1), repeat=len(tol)))
    for temp, direction in product([25, *temps], signs):
        pct = {k: direction[k]*v for k, v in tol.items()}
        factors = {k: (1+pct.get(k, 0)/100)*(1+(temp-25)*tc.get(k, 0)*1e-6) for k in refs}
        if any(not math.isfinite(v) or v <= 0 for v in factors.values()):
            raise ValueError("温漂模型超出有效范围。")
        offsets.append({"passive_c": temp, "offset_pct": pct, "factors": factors})
    plan = CornerPlan(offsets, probes, rails, part, sorted(set(candidates or [])))
    if plan.count * (len(plan.candidates) + (2 if part else 1)) > 48:
        raise ValueError("含重开验证最多 48 次扫频，请减少工况或候选。")
    return plan


def summary(rows):
    worst = max(rows, key=lambda row: row["worst_ratio"])
    checks = worst["checks"]
    metric = max(checks, key=lambda key: checks[key]["error"]/checks[key]["limit"])
    return {"pass": all(row["pass"] for row in rows), "nominal_pass": rows[0]["pass"],
            "failed_cases": sum(not row["pass"] for row in rows),
            "worst_case": worst["case"], "metric": metric, **{
                k: checks[metric][k] for k in ("value", "target", "error", "limit")},
            "offset_pct": worst["offset_pct"], "passive_c": worst["passive_c"],
            "supply_v": worst["supply_v"]}


def select_candidate(base, trials, original):
    if all(row["pass"] for row in base):
        return None
    def score(rows):
        return max(row["worst_ratio"] for row in rows)
    eligible = []
    for value, rows in trials.items():
        if len(rows) != len(base) or any(
                a["case"] != b["case"] or any(v["pass"] and not b["checks"][key]["pass"]
                                            for key, v in a["checks"].items())
                for a, b in zip(base, rows)):
            continue
        passed = all(row["pass"] for row in rows)
        if passed or score(rows) < score(base)*(1-1e-9):
            eligible.append((not passed, score(rows), abs(value/original-1), value))
    return min(eligible)[-1] if eligible else None


def verify_cases(expected, reopened):
    if not expected or len(expected) != len(reopened):
        raise ValueError("Incomplete corner replay")
    for a, b in zip(expected, reopened):
        if any(a[k] != b[k] for k in ("case", "offset_pct", "passive_c", "supply_v")):
            raise ValueError("Different corner conditions")
        first, second = a.get("edge_samples", []), b.get("edge_samples", [])
        if len(first) != len(second) or any(
                x["hz"] != y["hz"] or not math.isclose(x["gain"], y["gain"], rel_tol=1e-6)
                or abs(math.remainder(x["phase_deg"]-y["phase_deg"], 360)) > 1e-4
                for x, y in zip(first, second)):
            raise ValueError("Different edge samples")
        verify_response(b, a)
