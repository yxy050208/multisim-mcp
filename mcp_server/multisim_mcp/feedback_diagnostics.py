"""Conservative topology identification and ranking of native transfer sweeps."""
from __future__ import annotations

import math


def feedback_network(pins, values):
    """Recognize a single simple feedback branch by native pin names, never by R numbers."""
    stages = [(name, row) for name, row in pins.items() if {"1IN-", "1IN+", "1OUT"} <= row.keys()]
    if len(stages) != 1:
        return {}
    name, row = stages[0]
    neg, pos, out = (row[k] for k in ("1IN-", "1IN+", "1OUT"))
    if len({neg, pos, out}) != 3 or "0" in (neg, out):
        return {}
    branches = {}
    for ref, nets in pins.items():
        if ref == name or neg not in nets.values():
            continue
        others = set(nets.values()) - {neg}
        if ref not in values or len(nets) != 2 or len(others) != 1:
            return {}
        other = others.pop()
        if other == out:
            role = {"R": "feedback", "C": "feedback_cap"}.get(ref[0].upper())
        elif ref.upper().startswith("R") and (other == "0") != (pos == "0") and other != pos:
            role = "input" if pos == "0" else "ground"
        else:
            return {}
        if not role or role in branches:
            return {}
        branches[role] = ref
    second = "input" if pos == "0" else "ground"
    if not {"feedback", second} <= branches.keys():
        return {}
    rf, rg = values[branches["feedback"]], values[branches[second]]
    result = {"stage": name, "type": "inverting" if pos == "0" else "non_inverting",
              "roles": branches, "ideal_dc_gain": -rf/rg if pos == "0" else 1+rf/rg}
    if "feedback_cap" in branches:
        result["feedback_pole_hz"] = 1 / (2*math.pi*rf*values[branches["feedback_cap"]])
        if pos == "0":
            result["type"] = "inverting_lowpass"
    return result


def best_response(trials, base):
    """A previously passing constraint cannot be traded for a better worst error."""
    def eligible(row):
        if "checks" not in row or any(v["pass"] and not row["checks"][k]["pass"]
                                      for k, v in base["checks"].items()):
            return False
        return row["pass"] or row["worst_ratio"] < base["worst_ratio"] * (1-1e-9)

    return min((row for row in trials if eligible(row)), default=None,
               key=lambda row: (not row["pass"], row["worst_ratio"],
                                abs(row["to"]/row["from"]-1), row["component"]))


def sweep_summary(row):
    edges = row["edges_hz"]
    checks = row["checks"]
    return {"pass": row["pass"], "worst_ratio": round(row["worst_ratio"], 6),
            "failed": [k for k, v in checks.items() if not v["pass"]],
            "measured": {k: v["value"] for k, v in checks.items()},
            **{key+"_hz": edges[key] for key in ("lower", "upper", "cutoff", "bandwidth")
               if key in edges and key+"_hz" not in checks
               and not (key in ("lower", "upper") and "cutoff" in edges)}}


def verify_response(final, best):
    if final["pass"] != best["pass"] or final["curve"]["hz"] != best["curve"]["hz"]:
        raise ValueError("Reopened sweep differs")
    for key in ("vin", "gain", "phase_deg"):
        for a, b in zip(final["curve"][key], best["curve"][key]):
            if key == "phase_deg":
                if abs(math.remainder(a-b, 360)) > 1e-4:
                    raise ValueError("Reopened phase differs")
            elif not math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-14):
                raise ValueError("Reopened magnitude differs")
    if any(v["pass"] != best["checks"][k]["pass"] for k, v in final["checks"].items()):
        raise ValueError("Reopened verdict differs")


def diagnose_feedback(network, base, best):
    checks = base["checks"]
    key = max(checks, key=lambda k: checks[k]["error"]/checks[k]["limit"])
    item = checks[key]
    delta = item["value"] - item["target"]
    if key.startswith("phase@"):
        delta = math.remainder(delta, 360)
    cause = key + (" 偏高" if delta > 0 else " 偏低")
    if best and network:
        roles = {"feedback": "反馈电阻", "ground": "分压下臂电阻",
                 "input": "输入电阻", "feedback_cap": "反馈电容"}
        for role, ref in network["roles"].items():
            if best["component"] == ref:
                verb = "增大" if best["to"] > best["from"] else "减小"
                return f"{cause}，试验支持{verb}{roles[role]} {ref}。"
    return cause + "。"


def summarize_search(result, trials, evidence, best):
    result["diagnosis"] = diagnose_feedback(result.get("original_feedback"), evidence["baseline"], best)
    result["unverified_trials"] = sum("checks" not in row for row in trials)
    result["passing_parts_in_trials"] = sorted({r["component"] for r in trials if r.get("pass")})
    evidence["sensitivity"] = {}
    for part in sorted({row["component"] for row in trials}):
        rows = [row for row in trials if row["component"] == part and "checks" in row]
        if rows:
            closest = min(rows, key=lambda row: row["worst_ratio"])
            evidence["sensitivity"][part] = {"closest_value": closest["to"], **sweep_summary(closest)}
    if best:
        result["message"] = "全部指标重开复验达标。" if result["success"] else "最差指标改善，仍有超差项。"
    elif trials:
        lost = sorted({key for row in trials for key, check in row.get("checks", {}).items()
                       if not check["pass"] and evidence["baseline"]["checks"][key]["pass"]})
        if lost:
            result["regressed_in_trials"] = lost
        result["message"] = "无已验证且不破坏合格项的改进方案。"
    else:
        result.setdefault("message", "没有可试改的不同参数，未生成改版。")
