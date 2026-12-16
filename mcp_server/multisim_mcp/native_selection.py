"""Native spot checks of screened op-amp choices, then one full qualification."""
from __future__ import annotations

import csv
import json
from pathlib import Path
import tempfile
import time

from .cascade_filter import assess, circuit
from .cascade_robust import noise, parts, spectral
from .cascade_selection import parse, ranking, sample_values, screen, summary
from .gain_acceptance import GainEvidenceError
from .multisim_catalog import COMPONENT_DEFINITIONS, component_template_files
from .multisim_templates import template_search_paths
from .native_cascade import _ac, _assign, _fixture, _qualify
from .native_supply import read_supplies


def _available(model):
    files = (*component_template_files(COMPONENT_DEFINITIONS[model]), model.lower()+"_model.xml")
    return all(any((root/name).is_file() for root in template_search_paths()) for name in files)


def _draws(candidates):
    # Choose one shared stress draw and one typical draw by worst risk across
    # candidates. Every candidate sees the same board deviations and temperature.
    groups = zip(*(c["monte_carlo"]["records"] for c in candidates))
    peaks = sorted((max(row["risk"] for row in group), i, max(group, key=lambda r: r["risk"])["temp_c"])
                   for i, group in enumerate(groups))
    return [(None, 25.), peaks[len(peaks)//2][1:], peaks[-1][1:]]


def _compare(build, tmp, folder, candidate, draws, deadline, timeout):
    model, goal, plan = candidate["model"], candidate["goal"], candidate["plan"]
    cfg = goal["robustness"]
    fc = goal["cutoff_hz"]
    src, current, nodes = circuit(plan)
    # Only the comparison fixture has series current shunts. Qualification
    # rebuilds the unmodified topology from the candidate's original plan.
    src = src.replace("VCC vcc 0 DC 15", "VCC vp 0 DC 15\nR91 vp vcc 1")
    src = src.replace("VSS vss 0 DC -15", "VSS vn 0 DC -15\nR92 vn vss 1")
    (folder/(model+".cir")).write_text(src, encoding="utf8")
    path = tmp/(model+".ms14")
    measurements = candidate["native"] = []
    with _fixture(build, path, src, dict(current, R91=1., R92=1.), nodes+["vcc", "vss"],
                  deadline, folder) as (client, names), (folder/(model+".csv")).open(
                      "x", encoding="utf8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["case", "channel", "hz", "real", "imag"])
        dc = read_supplies(client, path, dict(zip(("vcc", "vss"), names[-2:])), None, timeout)
        drops = [15-dc["vcc"], dc["vss"]+15]
        if not all(0 < v < .5 for v in drops):
            raise GainEvidenceError("shunt", "静态电源压降不足以确认模型取电。")
        candidate["dc"] = dict(rails_v=dc, shunts_ohm=1., source_mw=15000*sum(drops))
        for index, temp in draws:
            if index is None:
                local = [stage["values"] for stage in plan["selected"]]
            else:
                dev = candidate["monte_carlo"]["records"][index]["deviations"]
                local = sample_values(plan, cfg, dev, temp)
            target = parts(local, min(goal["loads_ohm"]))
            _assign(client, path, {k: v for k, v in target.items() if current[k] != v})
            current = target
            label = "nominal" if index is None else str(index)
            freq, ac = _ac(client, path, names[:-2], .01*fc, 10*fc, timeout, writer, label)
            measured = assess(freq, ac, goal, plan["targets"])
            ratios = [[v/u for u, v in zip(x, y)] for x, y in zip(ac, ac[1:])]
            spectra = [[spectral(t["topology"], v, hz, temp, cfg) for hz in freq]
                       for t, v in zip(plan["targets"], local)]
            budget = noise(freq, ratios, spectra)
            passed = measured["passed"] and budget["total_uv"] <= cfg["max_noise_uv"]
            measurements.append(dict(index=index, temp_c=temp, values=target, ac=measured,
                                     noise_estimate=budget, passed=passed))
    candidate["worst_noise_uv"] = max(x["noise_estimate"]["total_uv"] for x in measurements)
    if not all(x["passed"] for x in measurements):
        candidate["failed"].append("native_spot_check")


def select(options, output_dir, timeout, build):
    cfg, inputs = parse(options)
    try:
        candidates = [screen(part, goal, cfg) for part, goal in inputs]
    except GainEvidenceError as exc:
        return dict(verdict="unverified", success=False, **exc.diagnostic)
    if output_dir is None:
        return dict(verdict="preview", native_verified=False, samples=cfg["samples"], seed=cfg["seed"],
                    candidates=list(map(summary, candidates)))
    if not output_dir.strip():
        raise ValueError("请指定新输出目录。")
    folder = Path(output_dir).expanduser().resolve()
    folder.mkdir(parents=True, exist_ok=False)
    eligible = [c for c in candidates if not c["failed"]]
    for c in eligible:
        if not _available(c["model"]):
            c["failed"].append("missing_template")
    ready = [c for c in eligible if not c["failed"]]
    result = dict(success=False, verdict="unverified", output_dir=str(folder))
    stage = "comparison"
    try:
        if ready:
            deadline = time.monotonic()+90
            draws = _draws(ready)
            with tempfile.TemporaryDirectory(dir=folder, prefix="screen-") as scratch:
                for c in ready:
                    _compare(build, Path(scratch), folder, c, draws, deadline, timeout)
                    if cfg["max_idle_mw"] is not None and c["dc"]["source_mw"] > cfg["max_idle_mw"]:
                        c["failed"].append("native_idle_power")
        passing = [c for c in ready if not c["failed"]]
        if passing:
            winner = min(passing, key=lambda c: ranking(c, cfg["prefer"]))
            stage = "qualification"
            result.update(summary(winner), model_idle_mw=winner["dc"]["source_mw"])
            qualified = _qualify(winner["goal"], winner["plan"], str(folder/"qualified"), timeout, build)
            result.update({k: qualified[k] for k in ("success", "verdict", "failed", "nominal_hz",
                           "min_phase_deg", "min_gain_db", "message", "reason", "timed_out") if k in qualified})
            if qualified["success"]:
                result["project"] = "qualified/cascade.ms14"
            else:
                result["stage"] = stage
        else:
            missing = any("missing_template" in c["failed"] for c in candidates)
            result.update(verdict="unverified" if missing else "fail", stage=stage,
                          message="缺少本机授权模板，未交付工程。" if missing else "没有候选通过预算、统计或原生抽查。")
    except Exception as exc:
        result.update(stage=stage, message="候选对照未完成，未交付工程。")
        if isinstance(exc, GainEvidenceError):
            result.update(exc.diagnostic)
        if isinstance(exc, TimeoutError):
            result.update(timed_out=True, message="选型超时，未重放。")
    result["excluded"] = {c["model"]: c["failed"] for c in candidates if c["failed"]}
    with (folder/"evidence.json").open("x", encoding="utf8") as stream:
        json.dump(dict(summary=result, selection=cfg, candidates=candidates), stream,
                  ensure_ascii=False, allow_nan=False)
    return result
