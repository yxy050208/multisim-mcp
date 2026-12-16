"""Single-frequency voltage-gain acceptance and bounded one-part alternatives."""
from __future__ import annotations

import cmath
from dataclasses import dataclass
import math
import re
from typing import Any

from .preferred_values import generate_preferred_values, parse_spice_scalar

PART = re.compile(r"[RLC][0-9][A-Za-z0-9_]*", re.I | re.ASCII)
MAX_PARTS = 4


class GainEvidenceError(ValueError):
    """Only emit controlled diagnostic text, never a raw simulator message."""

    def __init__(self, reason: str, message: str, **details):
        super().__init__(message)
        self.diagnostic = {"reason": reason, "message": message, **details}


def _finite(value: object) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


@dataclass(frozen=True)
class GainGoal:
    frequency: float
    target_gain: float
    tolerance_pct: float
    input_name: str
    output_name: str

    def __post_init__(self) -> None:
        if not all(_finite(n) for n in (self.frequency, self.target_gain, self.tolerance_pct)):
            raise ValueError("频率、目标增益与允许误差必须为有限数值。")
        if not (self.frequency > 0 and self.target_gain > 0 and 0 <= self.tolerance_pct < 100):
            raise ValueError("频率和电压增益必须大于零，误差百分比需在 [0,100) 内。")
        if any(not isinstance(s, str) or len(s) > 128 or not re.fullmatch(r"V\([^()\r\n]+\)", s, re.I)
               for s in self.channels) or self.input_name.casefold() == self.output_name.casefold():
            raise ValueError("output_names 依次指定两个不同的电压探针 [输入, 输出]。")

    @property
    def channels(self) -> list[str]:
        return [self.input_name, self.output_name]

    def evaluate(self, data: dict) -> dict[str, float | bool]:
        """Both phasors must come from one complete result at the requested frequency."""
        if data.get("timed_out"):
            raise TimeoutError("AC timeout")
        if (data.get("ready") is not True or data.get("analysis") != "ac_single"
                or data.get("requested_outputs") != self.channels
                or set(data.get("ready_outputs", ())) != set(self.channels)):
            raise GainEvidenceError("incomplete_ac", "未取得同一次分析的完整输入与输出。")
        phasors = []
        for channel in self.channels:
            block = data["results"][channel]
            rows = block["rows"]
            if (block.get("output") != channel or block.get("timed_out") or block.get("ready") is False
                    or block.get("n_points") != 1 or block.get("sampled_points") != 1
                    or len(rows) != 3 or any(len(row) != 1 or not _finite(row[0]) for row in rows)
                    or not math.isclose(rows[0][0], self.frequency, rel_tol=1e-9)):
                raise GainEvidenceError("invalid_channel", "通道或频点数据不完整，未计算增益。")
            phasors.append(complex(rows[1][0], rows[2][0]))
        vin, vout = phasors
        if abs(vin) <= 1e-12:
            raise GainEvidenceError("missing_excitation", "输入交流幅值过低，无法计算增益。请核对 AC 激励及输入探针。")
        ratio = vout / vin
        gain = abs(ratio)
        error = abs(gain - self.target_gain) / self.target_gain * 100
        if not all(map(math.isfinite, (gain, error, abs(vin), abs(vout)))):
            raise ValueError("Invalid AC gain")
        return {"gain": gain, "error_pct": error,
                "pass": error <= self.tolerance_pct or math.isclose(error, self.tolerance_pct, rel_tol=1e-12),
                "vin": abs(vin), "vout": abs(vout), "phase_deg": math.degrees(cmath.phase(ratio))}


def trial_values(original: float, candidates: list[float] | None) -> list[float]:
    """Use SI units throughout. No implicit range expansion for a supplied part list."""
    if not _finite(original) or original <= 0:
        raise ValueError("Invalid RLC readback")
    if candidates is not None:
        if not 1 <= len(candidates) <= 16 or any(not _finite(v) or v <= 0 for v in candidates):
            raise ValueError("候选值需为 1 至 16 个正有限数，单位 Ω、H 或 F。")
        values = candidates
    else:
        values = [float(parse_spice_scalar(s)) for s in generate_preferred_values(
            "E24", str(original * .5), str(original * 1.5))]
    return sorted({v for v in values if not math.isclose(v, original, rel_tol=1e-9)})


def best_trial(trials: list[dict[str, Any]], baseline: dict) -> dict | None:
    """Rank verified measurements only. Prefer less disruption among equal errors."""
    improvements = [row for row in trials if row["error_pct"] < baseline["error_pct"]
                    and not math.isclose(row["error_pct"], baseline["error_pct"], rel_tol=1e-9)]
    return min(improvements, default=None,
               key=lambda row: (row["error_pct"], abs(row["to"] / row["from"] - 1), row["component"]))


def diagnose_trials(trials: list[dict], baseline: dict) -> dict:
    """Report measured leverage, without claiming a unique physical root cause."""
    by_part = {}
    for name in sorted({row["component"] for row in trials}):
        rows = [row for row in trials if row["component"] == name]
        low = min(rows, key=lambda row: row["gain"])
        high = max(rows, key=lambda row: row["gain"])
        closest = min(rows, key=lambda row: row["error_pct"])
        by_part[name] = {
            "gain_range": [low["gain"], high["gain"]],
            "closest_value": closest["to"],
            "gain_delta": closest["gain"] - baseline["gain"],
            "passing_values": sum(row["pass"] for row in rows),
        }
    return by_part
