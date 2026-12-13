"""Bounded corner verification of saved projects. All perturbations are private."""
from __future__ import annotations

from dataclasses import asdict
import json
import math
from pathlib import Path
import shutil
import tempfile
import time

from .circuit_task import _binding, _digest
from .gain_acceptance import GainEvidenceError, GainGoal, trial_values
from .native_diagnostics import describe, error_diagnostic
from .native_gain_task import _inventory, _measure, _read, _session, _set
from .native_supply import read_supplies, variants
from .sweep_corners import plan_corners, select_candidate, summary, verify_cases


def _verify_inventory(client, path, export, expected):
    pins, values = _inventory(client, path, export, feedback=True)
    if expected is not None:
        old_pins, old_values = expected
        if (pins != old_pins or values.keys() != old_values.keys() or
                any(not math.isclose(value, old_values[k], rel_tol=1e-8) for k, value in values.items())):
            raise GainEvidenceError("inventory_changed", "副本的引脚或标称参数发生意外变化。")
    return pins, values


def _cases(client, path, goal, timeout, plan, rails, nominal, rows):
    names = sorted(set(plan.offsets[0]["factors"]) | ({plan.part} if plan.part else set()))
    def probe(hz):
        return _measure(client, path, GainGoal(hz, 1, 1, *goal.channels), timeout)

    for offset in plan.offsets:
        settings = {k: nominal[k]*offset["factors"].get(k, 1) for k in names}
        for name, value in settings.items():
            if not math.isfinite(value) or value <= 0:
                raise ValueError("Invalid corner value")
            if not math.isclose(_read(client, name), value, rel_tol=1e-12):
                _set(client, path, name, value)
        actual = {k: _read(client, k) for k in settings}
        if any(not math.isclose(actual[k], v, rel_tol=1e-8) for k, v in settings.items()):
            raise GainEvidenceError("passive_mismatch", "元件工况读回不一致。")
        dc = read_supplies(client, path, plan.probes, rails, timeout)
        measured = _measure(client, path, goal, timeout, edge_probe=probe)
        rows.append({"case": len(rows), **offset, "supply_v": rails, "dc_readback_v": dc,
                     "actual_values": actual, **measured})


def _evaluate(project, goal, timeout, plan, deadline, evidence, *, expected=None):
    replay = expected is not None
    base = evidence["reopened" if replay else "baseline"] = []
    trials = {}
    for i, (path, rails) in enumerate(variants(project, plan.rails, deadline)):
        with _session(path, deadline) as client:
            pins, values = _verify_inventory(client, path, path.with_suffix(".txt"), expected)
            if not replay and not i:
                expected = (pins, values)
                refs = set(plan.offsets[0]["factors"]) | ({plan.part} if plan.part else set())
                if not refs <= values.keys():
                    raise GainEvidenceError("unknown_part", "未找到指定的可调元件。", missing=sorted(refs-values.keys()))
                evidence["original_values"] = values
                if plan.part:
                    trials = {v: [] for v in trial_values(values[plan.part], plan.candidates)}
                    evidence["trials"] = trials
            _cases(client, path, goal, timeout, plan, rails, values, base)
            for value, rows in trials.items():
                _cases(client, path, goal, timeout, plan, rails, {**values, plan.part: value}, rows)
    if len(base) != plan.count or any(len(rows) != plan.count for rows in trials.values()):
        raise ValueError("Incomplete scenario matrix")
    return base, trials, expected


def accept_corners(*, project_path, output_dir, goal, timeout, corners, adjust_component, candidate_values):
    plan = plan_corners(corners, goal.channels, adjust_component, candidate_values)
    if not project_path or not output_dir or not output_dir.strip() or not 0 < timeout <= 60:
        raise ValueError("请提供 .ms14、新的输出目录和 0 到 60 秒的正超时。")
    source = Path(project_path).expanduser().resolve(strict=True)
    if source.suffix.lower() != ".ms14" or not source.is_file() or not source.stat().st_size:
        raise ValueError("需要非空 .ms14 工程。")
    folder = Path(output_dir).expanduser().resolve()
    folder.mkdir(parents=True, exist_ok=False)
    result = {"verdict": "unverified", "success": False, "output_dir": str(folder),
              "cases_per_design": plan.count, "global_temperature_verified": False}
    evidence = {"goal": asdict(goal), "corners": corners, "adjust_component": plan.part}
    deadline = time.monotonic()+90
    stage = "copy"
    try:
        with tempfile.TemporaryDirectory(dir=folder, prefix="trial-") as tmp:
            work = Path(tmp)/"test.ms14"
            original = evidence["source_sha256"] = _digest(source)
            shutil.copyfile(source, work)
            if _digest(work) != original:
                raise ValueError("Copy mismatch")
            stage = "corners"
            base, trials, inventory = _evaluate(work, goal, timeout, plan, deadline, evidence)
            result["baseline"] = summary(base)
            pins, values = inventory
            chosen = select_candidate(base, trials, values.get(plan.part))
            passed = result["baseline"]["pass"]
            if chosen is not None:
                stage = "save"
                # Never persist the final tolerance endpoint, rail change or drift setting.
                saved = Path(tmp)/"candidate.ms14"
                shutil.copyfile(source, saved)
                if _digest(saved) != original:
                    raise ValueError("Source changed")
                with _session(saved, deadline) as client:
                    _verify_inventory(client, saved, folder/"baseline-netlist.txt", inventory)
                    _set(client, saved, plan.part, chosen)
                    _binding(client.circuit_info(), saved)
                    client.save_circuit()
                    _binding(client.circuit_info(), saved)
                digest = _digest(saved)
                if digest == original:
                    raise ValueError("Save failed")
                stage = "reopen"
                replay = Path(tmp)/"reopened.ms14"
                shutil.copyfile(saved, replay)
                if _digest(replay) != digest:
                    raise ValueError("Replay copy failed")
                rows, _, _ = _evaluate(replay, goal, timeout, plan, deadline, evidence,
                                       expected=(pins, {**values, plan.part: chosen}))
                verify_cases(trials[chosen], rows)
                shutil.copyfile(replay.with_suffix(".txt"), folder/"reopened-netlist.txt")
                passed = summary(rows)["pass"]
            stage = "integrity"
            if _digest(source) != original:
                raise GainEvidenceError("source_changed", "原工程已改变，本次验收无效。")
            if chosen is not None:
                target = folder/"candidate.ms14"
                with saved.open("rb") as src, target.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
                if _digest(target) != digest:
                    raise ValueError("Delivery failed")
                evidence["candidate_sha256"] = digest
                result.update(candidate=target.name, reopened=summary(rows),
                              change={"component": plan.part, "from": values[plan.part], "to": chosen})
            result.update(success=passed, verdict="pass" if passed else "fail",
                          message="所列工况全部达标。" if passed else "存在超差工况，请查看最差项。")
    except Exception as exc:
        info = error_diagnostic(exc)
        result.update(stage=stage, message=describe(info) if info else "工况或副本未能完整核验，不能判定。")
        if isinstance(exc, GainEvidenceError):
            result.update(exc.diagnostic)
        if isinstance(exc, TimeoutError):
            result.update(timed_out=True, message="工况验收超时，未重跑。")
    groups = [evidence.get("baseline", []), evidence.get("reopened", []),
              *evidence.get("trials", {}).values()]
    result["sweeps"] = sum(map(len, groups))
    result["edge_probes"] = sum(len(row.get("edge_samples", ())) for rows in groups for row in rows)
    with (folder/"evidence.json").open("x", encoding="utf8") as f:
        json.dump({**evidence, "summary": result}, f, ensure_ascii=False, allow_nan=False)
    return result
