"""Isolated native transient characterization with same-frame input and rail checks."""
from __future__ import annotations

import csv
from dataclasses import asdict
import json
import math
from pathlib import Path
import shutil
import tempfile
import time

from .circuit_task import _binding, _digest
from .feedback_diagnostics import feedback_network
from .gain_acceptance import GainEvidenceError
from .large_signal import (
    LargeSignalPlan, amplitude_bracket, sine_metrics, step_metrics, validate_trace,
)
from .native_corners import _verify_inventory
from .native_diagnostics import describe, error_diagnostic
from .native_gain_task import _session, _set
from .native_supply import read_supplies, variants


def _check_binding(client, pins, values, plan):
    if plan.source not in client.enum_inputs(0) or not set(plan.probes) <= set(client.enum_outputs(0)):
        raise GainEvidenceError("missing_channel", "未找到指定电压源或四个电压探针。")
    if plan.load:
        stage = feedback_network(pins, values).get("stage")
        if (not stage or plan.load not in values or
                set(pins[plan.load].values()) != {pins[stage]["1OUT"], "0"}):
            raise GainEvidenceError("load_mismatch", "负载必须是已识别运放输出到地的独立电阻。")


def _capture(client, path, plan, peak, rails, timeout, csv_path):
    axis, values = plan.drive(peak)
    _binding(client.circuit_info(), path)
    client.set_input_data_raw(plan.source, axis, values, False)
    data = client.run_transient_outputs(plan.probes, 10000/axis[-1], 10000, axis[-1],
                                        timeout, 50000, rpc_timeout=timeout+5)
    _binding(client.circuit_info(), path)
    trace = validate_trace(data, plan.probes, (axis, values))
    if any(not math.isclose(row[0], rail, rel_tol=1e-5) for row, rail in zip(trace[3:], rails)):
        raise GainEvidenceError("supply_mismatch", "瞬态正负电源与直流读回不一致。")
    with csv_path.open("x", newline="", encoding="utf8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["time_s", "input_v", "output_v", "positive_v", "negative_v"])
        writer.writerows(zip(*trace))
    metrics = step_metrics(trace, plan) if peak is None else sine_metrics(trace, plan, peak)
    return {**metrics, "csv": csv_path.name, "samples": len(trace[0]),
            "rails_v": [row[0] for row in trace[3:]]}


def _run_case(client, path, plan, load, dc, timeout, folder, evidence):
    case = {"load_ohm": load, "dc_v": dc, "sines": []}
    index = len(evidence["cases"])
    evidence["cases"].append(case)
    rows = case["sines"]
    rails = [dc[name] for name in plan.probes[2:]]

    def run(peak):
        csv_path = folder / f"trace-{index:02d}-{len(rows):02d}.csv"
        row = _capture(client, path, plan, peak, rails, timeout, csv_path)
        if load is not None and peak is not None:
            row["peak_load_ma"] = 1000*max(abs(row["vout_min"]), abs(row["vout_max"]))/load
        return row

    for level in plan.amplitudes_vpk:
        rows.append(run(level))
    for _ in range(plan.refine):
        lo, bad = amplitude_bracket(rows)
        if not bad or lo is None:
            break
        midpoint = (lo+bad["input_vpk"])/2
        if not lo < midpoint < bad["input_vpk"]:
            break
        rows.append(run(midpoint))
    lo, bad = amplitude_bracket(rows)
    step = case["step"] = run(None)
    required = plan.required_vpk or plan.amplitudes_vpk[-1]
    passed = lo is not None and lo >= required and step["pass"]
    result = {"pass": passed, "load_ohm": load, "rails_v": rails, "clean_vpk": lo,
              "first_fail_vpk": bad["input_vpk"] if bad else None,
              "sine_faults": bad["failed"] if bad else [], "flat_peaks": bad["flat_peaks"] if bad else [],
              "step_pass": step["pass"]}
    for name, metric in (("slew_v_us", min), ("settling_us", max), ("overshoot_pct", max)):
        values = [step[side][name] for side in ("input_rise", "input_fall")]
        result[name] = None if None in values else round(metric(values), 5)
    case["summary"] = result
    return result


def characterize(*, project_path, output_dir, options, timeout):
    try:
        plan = LargeSignalPlan(**options)
    except TypeError as exc:
        raise ValueError("请核对 large_signal 的必填字段及参数名。") from exc
    if not project_path or not output_dir or not output_dir.strip() or not 0 < timeout <= 60:
        raise ValueError("请提供工程、新的输出目录和 0 到 60 秒的正超时。")
    source = Path(project_path).expanduser().resolve(strict=True)
    if source.suffix.lower() != ".ms14" or not source.is_file() or not source.stat().st_size:
        raise ValueError("需要非空 .ms14 工程。")
    folder = Path(output_dir).expanduser().resolve()
    folder.mkdir(parents=True, exist_ok=False)
    evidence = {"plan": asdict(plan), "cases": []}
    result = {"verdict": "unverified", "success": False, "output_dir": str(folder),
              "required_vpk": plan.required_vpk or plan.amplitudes_vpk[-1]}
    stage, deadline = "copy", time.monotonic()+90
    try:
        with tempfile.TemporaryDirectory(dir=folder, prefix="trial-") as tmp:
            original = evidence["source_sha256"] = _digest(source)
            work = Path(tmp)/"amplifier.ms14"
            shutil.copyfile(source, work)
            if _digest(work) != original:
                raise ValueError("Copy mismatch")
            stage = "supply"
            inventory, summaries = None, []
            for i, (path, targets) in enumerate(variants(work, plan.rail_targets, deadline)):
                stage = "open"
                with _session(path, deadline) as client:
                    stage = "inventory"
                    inventory = _verify_inventory(client, path, folder/f"netlist-{i}.txt", inventory)
                    pins, values = inventory
                    _check_binding(client, pins, values, plan)
                    evidence["original_values"] = values
                    for load in plan.loads_ohm or [None]:
                        if load is not None:
                            _set(client, path, plan.load, load)
                        stage = "supply"
                        probes = {k: v["probe"] for k, v in (plan.supplies or {}).items()}
                        if not probes:
                            probes = {name: name for name in plan.probes[2:]}
                        readback = read_supplies(client, path, probes, targets or None, timeout)
                        dc = {probes[k]: value for k, value in readback.items()}
                        stage = "transient"
                        summaries.append(_run_case(client, path, plan, load, dc, timeout, folder, evidence))
                    if plan.load:
                        stage = "restore"
                        _set(client, path, plan.load, values[plan.load])
                        _verify_inventory(client, path, Path(tmp)/f"restored-{i}.txt", inventory)
            stage = "integrity"
            if _digest(source) != original:
                raise GainEvidenceError("source_changed", "原工程在验证过程中发生变化，结果不可用。")
        passed = all(row["pass"] for row in summaries)
        levels = [row["clean_vpk"] for row in summaries]
        result.update(verdict="pass" if passed else "fail", success=passed, cases=summaries,
                      common_clean_vpk=min(levels) if None not in levels else None,
                      message="要求幅度及阶跃均达标。" if passed else "要求幅度或阶跃超差，请查看对应负载和供电。")
    except Exception as exc:
        info = error_diagnostic(exc)
        result.update(stage=stage, message=describe(info) if info else "未取得完整的大信号验证证据。")
        if isinstance(exc, GainEvidenceError):
            result.update(exc.diagnostic)
        if isinstance(exc, TimeoutError):
            result.update(timed_out=True, message="瞬态验证超时，未重跑。")
    result["transients"] = sum(len(case["sines"])+int("step" in case) for case in evidence["cases"])
    with (folder/"evidence.json").open("x", encoding="utf8") as stream:
        json.dump({**evidence, "summary": result}, stream, ensure_ascii=False, allow_nan=False, indent=2)
    return result
