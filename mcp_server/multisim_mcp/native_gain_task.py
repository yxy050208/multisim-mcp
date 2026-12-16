"""Measure a private design, change one passive and requalify the saved copy."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
import json
import math
import re
from pathlib import Path
import shutil
import tempfile
import time

from .circuit_task import _Budget, _binding, _digest
from .com_worker_client import MultisimWorkerProcess, WorkerMultisimClient
from .feedback_diagnostics import (
    best_response, feedback_network, summarize_search, sweep_summary, verify_response,
)
from .sweep_acceptance import SweepGoal
from .gain_acceptance import (
    MAX_PARTS, PART, GainEvidenceError, GainGoal, best_trial, diagnose_trials, trial_values,
)
from .native_diagnostics import describe, error_diagnostic
from .native_netlist_validation import parse_native_netlist

_FEEDBACK_PART = re.compile(r"(?:R(?:F|FB|G|I|IN)|C(?:F|FB))[0-9]*", re.I | re.ASCII)

_HINT = {
    "copy": "请检查源工程及副本。",
    "open": "请检查独立 worker、工程绑定和原生宿主状态。",
    "baseline": "请检查输入和输出电压探针、AC 激励及频点。",
    "inventory": "无法确认原生引脚或可调元件，请核对位号和网络。",
    "trial": "候选试验未完成，未确认改进。",
    "save": "无法确认改版副本已保存。",
    "reopen": "重开后元件、引脚或增益证据不一致，未交付改版。",
    "integrity": "源文件或副本在测量期间发生变化，结论不可用。",
}


@contextmanager
def _session(path: Path, deadline: float):
    remaining = min(90.0, deadline - time.monotonic())
    if remaining <= 0:
        raise TimeoutError("Task deadline")
    worker = MultisimWorkerProcess(startup_timeout=min(15, remaining))
    try:
        client = WorkerMultisimClient(_Budget(worker, remaining))
        client.connect()
        _binding(client.open_circuit(str(path)), path)
        yield client
    finally:
        worker.close()


def _read(client, name: str) -> float:
    item = client.get_rlc_value(name)
    value = item["value"]
    if item["component"] != name or type(value) not in (float, int) or not math.isfinite(value) or value <= 0:
        raise ValueError("Invalid passive value")
    return value


def _set(client, path: Path, name: str, value: float) -> None:
    _binding(client.circuit_info(), path)
    client.set_rlc_value(name, value)
    if not math.isclose(_read(client, name), value, rel_tol=1e-8):
        raise ValueError("Native readback mismatch")


def _inventory(client, path: Path, export: Path, *, feedback=False) -> tuple[dict, dict]:
    _binding(client.circuit_info(), path)
    client.report_netlist(str(export), False, 0)
    pins = parse_native_netlist(export.read_text(encoding="utf8", errors="replace"))
    names = sorted(name for name in client.enum_components(0)
                   if PART.fullmatch(name) or (feedback and _FEEDBACK_PART.fullmatch(name)))
    if not pins or len(names) != len(set(names)) or any(len(pins.get(n, {})) != 2 for n in names):
        raise ValueError("Incomplete native pin table")
    return pins, {name: _read(client, name) for name in names}


def _measure(client, path: Path, goal: GainGoal | SweepGoal, timeout: float, *, edge_probe=None) -> dict:
    _binding(client.circuit_info(), path)
    available = client.enum_outputs(0)
    missing = [name for name in goal.channels if name not in available]
    if missing:
        choices = [name for name in available if name.upper().startswith("V(") and len(name) <= 80]
        raise GainEvidenceError("missing_probe", "未找到指定电压探针，请按输入、输出顺序核对 choices。",
                                missing=missing, choices=choices[:8])
    if isinstance(goal, SweepGoal):
        data = client.run_ac_sweep(goal.channels, 0, goal.density, goal.start, goal.stop,
                                   timeout, goal.max_points, rpc_timeout=timeout + 5)
    else:
        data = client.run_ac_single_frequency(goal.channels, goal.frequency, timeout, 1,
                                              rpc_timeout=timeout + 5)
    result = goal.evaluate(data) if edge_probe is None else goal.evaluate(data, edge_probe=edge_probe)
    _binding(client.circuit_info(), path)
    return result


def _recheck(client, path, folder, goal, timeout, pins, values, best):
    current, actual = _inventory(client, path, folder / "reopened-netlist.txt",
                                 feedback=isinstance(goal, SweepGoal))
    expected = {**values, best["component"]: best["to"]}
    if (current != pins or actual.keys() != expected.keys()
            or any(not math.isclose(actual[k], v, rel_tol=1e-8) for k, v in expected.items())):
        raise ValueError("Reopened circuit differs")
    final = _measure(client, path, goal, timeout)
    if isinstance(goal, SweepGoal):
        verify_response(final, best)
        return final
    if (final["pass"] != best["pass"]
            or abs(math.remainder(final["phase_deg"] - best["phase_deg"], 360)) > 1e-4
            or any(not math.isclose(final[k], best[k], rel_tol=1e-6, abs_tol=1e-12)
                   for k in ("gain", "vin", "vout"))):
        raise ValueError("Reopened measurement differs")
    return final


def _summary(row: dict) -> dict:
    if "checks" in row:
        return sweep_summary(row)
    return {k: row[k] for k in ("gain", "error_pct", "pass")}


def accept_gain(*, project_path: str, output_dir: str, goal: GainGoal | SweepGoal, timeout: float,
                adjust_component: str | None = None, candidate_values: list[float] | None = None) -> dict:
    if not project_path or not output_dir or not output_dir.strip() or not 0 < timeout <= 60:
        raise ValueError("请指定源工程、新的 output_dir 和 0 到 60 秒的正超时。")
    sweep = isinstance(goal, SweepGoal)
    if adjust_component is not None and not (PART.fullmatch(adjust_component) or
                                              sweep and _FEEDBACK_PART.fullmatch(adjust_component)):
        raise ValueError("adjust_component 仅支持 R、L、C 位号，例如 R1。")
    if candidate_values is not None:
        if not adjust_component:
            raise ValueError("指定候选值时必须同时指定 adjust_component。")
        trial_values(1, candidate_values)
    source = Path(project_path).expanduser().resolve(strict=True)
    if source.suffix.lower() != ".ms14" or not source.is_file() or not source.stat().st_size:
        raise ValueError("需要非空的 .ms14 工程。")
    folder = Path(output_dir).expanduser().resolve()
    folder.mkdir(parents=True, exist_ok=False)
    result = {"verdict": "unverified", "success": False, "output_dir": str(folder)}
    if not sweep:
        result.update(frequency_hz=goal.frequency, target_gain=goal.target_gain,
                      tolerance_pct=goal.tolerance_pct)
    trials = []
    evidence = {"goal": asdict(goal), "trials": trials}
    stage = "copy"
    deadline = time.monotonic() + 90
    try:
        with tempfile.TemporaryDirectory(dir=folder, prefix="trial-") as tmp:
            work = Path(tmp) / "candidate.ms14"
            original = _digest(source)
            evidence["source_sha256"] = original
            shutil.copyfile(source, work)
            if _digest(work) != original:
                raise RuntimeError("Copy mismatch")
            stage = "open"
            best = None
            with _session(work, deadline) as client:
                stage = "baseline"
                base = _measure(client, work, goal, timeout)
                evidence["baseline"] = base
                result["baseline"] = _summary(base)
                if sweep or not base["pass"]:
                    stage = "inventory"
                    pins, values = _inventory(client, work, folder / "baseline-netlist.txt", feedback=sweep)
                    evidence["original_values"] = values
                network = feedback_network(pins, values) if sweep else {}
                if network:
                    result["original_feedback"] = network
                if not base["pass"]:
                    names = [k for k in values if adjust_component is None or
                             k.casefold() == adjust_component.casefold()]
                    if adjust_component and len(names) != 1:
                        raise GainEvidenceError("unknown_part", "未找到唯一的可调位号。", choices=list(values)[:8])
                    if network and not adjust_component:
                        names = sorted(network["roles"].values())
                    if len(names) > MAX_PARTS:
                        result["message"] = "可调元件超过 4 个，请指定 adjust_component。"
                        names = []
                    stage = "trial"
                    for name in names:
                        old = values[name]
                        for value in trial_values(old, candidate_values):
                            _set(client, work, name, value)
                            entry = {"component": name, "from": old, "to": value}
                            try:
                                measured = _measure(client, work, goal, timeout)
                            except GainEvidenceError as exc:
                                reason = exc.diagnostic["reason"]
                                if not sweep or reason not in ("ambiguous_band", "grid_limit"):
                                    raise
                                measured = {"unverified": reason}
                            trials.append({**entry, **measured})
                        _set(client, work, name, old)
                    if sweep:
                        best = best_response(trials, base)
                    else:
                        evidence["sensitivity"] = diagnose_trials(trials, base)
                        best = best_trial(trials, base)
                    if best:
                        stage = "save"
                        _set(client, work, best["component"], best["to"])
                        _binding(client.circuit_info(), work)
                        client.save_circuit()
                        _binding(client.circuit_info(), work)
            if best:
                stage = "reopen"
                saved = _digest(work)
                if saved == original:
                    raise ValueError("No persisted change")
                with _session(work, deadline) as fresh:
                    final = _recheck(fresh, work, folder, goal, timeout, pins, values, best)
                evidence["reopened"] = final
                if _digest(work) != saved or (not sweep and final["error_pct"] >= base["error_pct"]):
                    raise RuntimeError("Unconfirmed improvement")
            stage = "integrity"
            if _digest(source) != original:
                raise RuntimeError("Source changed")
            if best:
                target = folder / "candidate.ms14"
                with work.open("rb") as src, target.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
                if _digest(target) != saved:
                    raise RuntimeError("Delivery mismatch")
                evidence["candidate_sha256"] = saved
                result.update(change={key: best[key] for key in ("component", "from", "to")},
                              candidate=target.name, reopened=_summary(final))
            passed = final["pass"] if best else base["pass"]
            result.update(success=passed, verdict="pass" if passed else "fail")
            if sweep and not base["pass"]:
                summarize_search(result, trials, evidence, best)
            elif not base["pass"]:
                result["deviation"] = "low" if base["gain"] < goal.target_gain else "high"
                if trials:
                    result["responsive_parts"] = [
                        name for name, item in evidence["sensitivity"].items()
                        if any(not math.isclose(gain, base["gain"], rel_tol=1e-6, abs_tol=1e-12)
                               for gain in item["gain_range"])
                    ]
                    result["passing_parts_in_trials"] = [
                        name for name, item in evidence["sensitivity"].items() if item["passing_values"]
                    ]
                if best:
                    result["gain_delta"] = final["gain"] - base["gain"]
                    result["message"] = "单件改值经重开复验达标。" if passed else "复验有改善，仍未达标。"
                elif trials:
                    gains = [t["gain"] for t in trials] + [base["gain"]]
                    result["tested_range"] = [min(gains), max(gains)]
                    result["message"] = "已测候选均未改善偏差，未生成改版。"
                else:
                    result.setdefault("message", "没有可试改的不同参数，未生成改版。")
    except Exception as exc:
        info = error_diagnostic(exc)
        result.update(success=False, verdict="unverified", stage=stage,
                      message=describe(info) if info else _HINT[stage])
        if isinstance(exc, GainEvidenceError):
            result.update(exc.diagnostic)
        if isinstance(exc, TimeoutError):
            result.update(timed_out=True, message="验收超时，未自动重跑。")
    result["trials"] = len(trials)
    with (folder / "evidence.json").open("x", encoding="utf8") as stream:
        json.dump({**evidence, "summary": result}, stream, ensure_ascii=False, allow_nan=False, indent=2)
    return result
