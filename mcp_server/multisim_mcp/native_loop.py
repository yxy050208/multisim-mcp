"""Bounded native loop measurements. Optimize isolation or a single passive feedback branch."""
from __future__ import annotations

import csv
import json
import math
from pathlib import Path
import shutil
import tempfile
import time

from .circuit_task import _binding, _digest
from .feedback_compensation import describe_branch, feedback_trace, identify, shortlist, validate_request
from .gain_acceptance import GainEvidenceError, _finite, trial_values
from .loop_stability import assess, channels, check_loop, pulse, step_response, summary
from .native_corners import _verify_inventory
from .native_diagnostics import describe, error_diagnostic
from .native_gain_task import _read, _session, _set
from .native_supply import read_supplies


def _plan(options, names, start, stop, density, limit, part, candidates):
    spec = dict(source="V1", injection="V2", load_cap="C1", loads_f=[], gain=3., gain_error_pct=3.,
                min_phase_deg=45., min_gain_db=12., max_overshoot_pct=15., max_rebound_pct=3.,
                max_settling_us=10., step_peak_v=.01, compensation=None, max_transition_us=None)
    if not isinstance(options, dict) or options.keys()-spec.keys():
        raise ValueError("请核对 loop_stability 字段。")
    spec.update(options)
    validate_request(spec["compensation"], part)
    edge = spec["max_transition_us"]
    if edge is not None and (not _finite(edge) or not 0 < edge <= 35):
        raise ValueError("max_transition_us 须为 0 到 35 µs 之间的正数。")
    if (len(names) != 5 or len(set(names)) != 5 or not all(n.strip() for n in names)
            or not all(isinstance(spec[k], str) and spec[k].startswith(prefix)
                       for k, prefix in (("source", "V"), ("injection", "V"), ("load_cap", "C")))
            or spec["source"] == spec["injection"]):
        raise ValueError("需要两个独立电压源、负载电容和五个不同的探针。")
    if (not all(_finite(v) and v > 0 for k, v in spec.items()
                if k not in {"source", "injection", "load_cap", "loads_f", "compensation", "max_transition_us"})
            or spec["min_phase_deg"] >= 180 or spec["step_peak_v"] > .05
            or spec["gain_error_pct"] >= 100 or spec["max_settling_us"] > 35):
        raise ValueError("门限须为正，阶跃峰值最多 50 mV，建立时间最多 35 µs。")
    loads = spec["loads_f"]
    if (not isinstance(loads, list) or len(loads) > 5 or
            any(not _finite(v) or v <= 0 for v in loads) or len(set(loads)) != len(loads)):
        raise ValueError("请给出至多五个不同的正负载电容值，单位 F。")
    if (part is not None and not part.startswith("R")) or (part is None and candidates is not None):
        raise ValueError("仅支持调整已存在的输出隔离电阻。")
    automatic = candidates is None
    if part:
        candidates = [100, 150, 220, 270] if candidates is None else candidates
        if not 1 <= len(candidates) <= 8 or any(not _finite(v) or v <= 0 for v in candidates):
            raise ValueError("请给出 1 至 8 个正隔离电阻值，单位 Ω。")
    if (not all(map(_finite, (start, stop))) or not 0 < start < stop or
            not 60 <= density <= 500 or not 3 <= limit <= 10000
            or (math.log10(stop)-math.log10(start))*density+1 > limit):
        raise ValueError("请检查扫频上下限和原始点数预算，每十倍频程 60 至 500 点。")
    return dict(**spec, names=names, start=start, stop=stop, density=density, limit=limit,
                part=part, candidates=candidates, automatic=automatic)


def _network(pins, values, spec):
    error = GainEvidenceError("topology", "需单同相运放、反馈上端串联注入、反馈前取样及独立输出隔离电阻和 RC 负载。")
    amps = [q for q in pins.values() if {"1IN+", "1IN-", "1OUT", "VS+", "VS-"} <= q.keys()]
    if len(amps) != 1:
        raise error
    amp = amps[0]
    vin, fb, drive = amp["1IN+"], amp["1IN-"], amp["1OUT"]
    injection = pins.get(spec["injection"], {})
    sense = injection.get(2)
    cap = spec["load_cap"]
    nets = set(pins.get(cap, {}).values())
    if (cap not in values or len(nets) != 2 or "0" not in nets
            or pins.get(spec["source"]) != {1: vin, 2: "0"} or injection.get(1) != drive or not sense):
        raise error
    out, = nets-{"0"}
    nodes = {vin, fb, sense, drive, out}
    if len(nodes) != 5 or nodes.intersection({"0", amp["VS+"], amp["VS-"]}):
        raise error

    def resistor(a, b):
        hits = [k for k in values if k.startswith("R") and set(pins[k].values()) == {a, b}]
        if len(hits) != 1:
            raise error
        return hits[0]

    rf, rg = resistor(sense, fb), resistor(fb, "0")
    rs, rl = resistor(drive, out), resistor(out, "0")
    allowed = {rf, rg, rs, rl, cap, spec["source"], spec["injection"]}
    branch = identify(pins, values, allowed, amp, nodes, sense, fb)
    if spec["compensation"] is not None and not branch:
        raise GainEvidenceError("missing_branch", "未找到可调反馈电容或串联 RC，未增删元件。")
    if isinstance(spec["compensation"], list):
        parts = {branch["cap"]}
        if "resistor" in branch:
            parts.add(branch["resistor"])
        if any(set(patch) != parts for patch in spec["compensation"]):
            raise GainEvidenceError("wrong_branch", "请给出完整反馈补偿组合，禁止修改其他元件。",
                                    components=sorted(parts))
    if spec["part"] not in (None, rs):
        raise GainEvidenceError("wrong_resistor", "仅可调整反馈取样点后的隔离电阻。", isolation=rs)
    return dict(isolation=rs, load=rl, rf=rf, rg=rg, branch=branch, beta=values[rg]/(values[rf]+values[rg]))


def _table(path, header, *columns):
    with path.open("x", newline="", encoding="utf8") as stream:
        writer = csv.writer(stream)
        writer.writerow(header.split())
        writer.writerows(zip(*columns))


def _measure(client, path, folder, label, spec, network, values, timeout, traces):
    names = spec["names"]
    rs = values[network["isolation"]]
    cap = values[spec["load_cap"]]
    rl = values[network["load"]]
    dc = read_supplies(client, path, dict(zip(("sense", "drive", "in", "out", "fb"), names)), None, timeout)
    if abs(dc["sense"]-dc["drive"]) > 1e-6 or abs(dc["in"]) > 1e-6 or abs(dc["fb"]) > .05:
        raise GainEvidenceError("bias", "注入源直流未短接、输入偏置不为零或反馈工作点异常。")
    ac = client.run_ac_sweep(names, 0, spec["density"], spec["start"], spec["stop"],
                             timeout, spec["limit"], rpc_timeout=timeout+5)
    _binding(client.circuit_info(), path)
    f, signals = channels(ac, names, "ac_sweep")
    ratio = 10**(1/spec["density"])
    if (len(f) < 3 or not math.isclose(f[0], spec["start"], rel_tol=1e-6)
            or not spec["stop"]/ratio <= f[-1] <= spec["stop"]*1.00001
            or any(b > a*ratio*1.00001 for a, b in zip(f, f[1:]))):
        raise GainEvidenceError("grid", "实测扫频范围或密度与请求不符。")
    metrics, db, phase = check_loop(f, signals, rs, rl, cap, network["beta"])
    if network["branch"]:
        trace = feedback_trace(f, signals, network, values)
        if traces is not None:
            traces.append(trace)
        metrics["feedback"] = describe_branch(network, values)
    _table(folder/(label+"-loop.csv"), "hz db phase_deg", f, db, phase)
    peak = spec["step_peak_v"]
    times, volts = pulse(peak)
    client.set_input_data_raw(spec["source"], times, volts, False)
    tr = client.run_transient_outputs(names, 1e8, 20000, times[-1], timeout, 50000, rpc_timeout=timeout+5)
    _binding(client.circuit_info(), path)
    axis, traces = channels(tr, names, "tran")
    _table(folder/(label+"-step.csv"), "s input_v drive_v output_v", axis, traces[2], traces[1], traces[3])
    row = dict(label=label, isolation_ohm=rs, load_f=cap, dc=dc, **metrics, **step_response(axis, traces, peak))
    assess(row, spec)
    return row


def _evaluate(path, folder, spec, deadline, timeout, evidence, expected=None):
    replay = expected is not None
    with _session(path, deadline) as client:
        pins, values = _verify_inventory(client, path, folder/("reopened.txt" if replay else "baseline.txt"), expected)
        network = _network(pins, values, spec)
        if spec["source"] not in client.enum_inputs(0):
            raise GainEvidenceError("source", "找不到可驱动的输入源。")
        rs, cap = network["isolation"], spec["load_cap"]
        loads = sorted(set([values[cap], *spec["loads_f"]]))
        candidates = trial_values(values[rs], spec["candidates"]) if spec["part"] and not replay else []
        if len(loads)*(1+len(candidates)+bool(candidates)) > 24:
            raise GainEvidenceError("budget", "含标称负载、候选和重开复测最多 24 组，请减少组合。")
        traces = [] if not replay and spec["compensation"] is not None else None
        settings = {rs, cap}
        if network["branch"]:
            settings.update(describe_branch(network, values)["values"])

        def run(name, target, rows, collect=None):
            for j, load in enumerate(loads):
                requested = {**target, cap: load}
                for k in sorted(settings):
                    if not math.isclose(_read(client, k), requested[k], rel_tol=1e-10):
                        _set(client, path, k, requested[k])
                if any(not math.isclose(_read(client, k), requested[k], rel_tol=1e-8) for k in settings):
                    raise GainEvidenceError("readback", "补偿支路、隔离电阻或负载电容读回不符。")
                rows.append(_measure(client, path, folder, f"{name}-{j}", spec, network,
                                     requested, timeout, collect))

        label = "reopened" if replay else "baseline"
        base = evidence[label] = []
        if not replay:
            evidence.update(network=network, values=values, trials={})
        run(label, values, base, traces)
        if not replay and not summary(base)["pass"]:
            if traces is not None:
                patches = shortlist(spec, network, values, base, traces, evidence)
                evidence["patches"] = patches
            else:
                patches = {v: {rs: v} for v in candidates}
            for i, (key, patch) in enumerate(patches.items(), 1):
                rows = evidence["trials"][key] = []
                run(f"trial{i}", {**values, **patch}, rows)
                if spec["automatic"] and summary(rows)["pass"]:
                    break
    return pins, values


def _compare(before, after):
    keys = ("load_f", "isolation_ohm", "unity_hz", "inversion_hz", "phase_margin_deg",
            "gain_margin_db", "gain", "overshoot_pct", "rebound_pct", "settling_us")
    if before and "transition_us" in before[0]:
        keys += ("transition_us",)
    if (len(before) != len(after) or not summary(after)["pass"] or
            any(not math.isclose(a[k], b[k], rel_tol=1e-5) for a, b in zip(before, after) for k in keys)):
        raise GainEvidenceError("replay", "重开后交越、裕度或阶跃结果不一致，未交付副本。")


def accept_loop(*, project_path, output_dir, options, names, start, stop, density, limit,
                timeout, part, candidates):
    spec = _plan(options, names, start, stop, density, limit, part, candidates)
    if not project_path or not output_dir or not output_dir.strip() or not 0 < timeout <= 60:
        raise ValueError("需要 .ms14 工程、新输出目录和 60 秒内的正超时。")
    source = Path(project_path).expanduser().resolve(strict=True)
    if source.suffix.lower() != ".ms14" or not source.is_file() or not source.stat().st_size:
        raise ValueError("需要非空 .ms14 工程。")
    folder = Path(output_dir).expanduser().resolve()
    folder.mkdir(parents=True, exist_ok=False)
    result = dict(verdict="unverified", success=False, output_dir=str(folder), method="series_voltage_estimate")
    evidence = {"spec": spec}
    deadline = time.monotonic()+90
    stage = "copy"
    try:
        with tempfile.TemporaryDirectory(dir=folder, prefix="trial-") as tmp:
            work = Path(tmp)/"test.ms14"
            original = evidence["source_sha256"] = _digest(source)
            shutil.copyfile(source, work)
            if _digest(work) != original:
                raise ValueError("Copy mismatch")
            stage = "measure"
            inventory = _evaluate(work, folder, spec, deadline, timeout, evidence)
            pins, values = inventory
            base = evidence["baseline"]
            result["baseline"] = summary(base)
            passed = result["baseline"]["pass"]
            if len(base) > 1 and base[-1]["phase_margin_deg"] < base[0]["phase_margin_deg"]-1:
                result["diagnosis"] = "负载电容增大时相位裕度下降，核对输出隔离及增益损失。"
            trials = evidence["trials"]
            chosen = min((v for v, rows in trials.items() if summary(rows)["pass"]), default=None)
            patch = {}
            if "feedback" in base[0]:
                result["feedback"] = base[0]["feedback"]
            if spec["compensation"] is not None:
                result["screened"] = evidence.get("screen", {}).get("considered", 0)
                if chosen is not None:
                    patch = evidence["patches"][chosen]
                    result["diagnosis"] = "反馈补偿调整后通过全部负载，请核对闭环频响。"
                elif not passed:
                    result["diagnosis"] = "基线超差，有限候选中未找到经原生复测达标的补偿。"
            elif chosen is not None:
                patch = {part: chosen}
            elif trials and any(
                    all(set(row["issues"]) <= {"闭环增益偏差超限"} for row in rows)
                    for rows in trials.values()):
                result["diagnosis"] = "隔离后裕度与瞬态达标，但串联电阻造成闭环增益超差。"
            if chosen is not None:
                stage = "save"
                saved = Path(tmp)/"candidate.ms14"
                shutil.copyfile(source, saved)
                if _digest(saved) != original:
                    raise ValueError("Source changed")
                with _session(saved, deadline) as client:
                    _verify_inventory(client, saved, folder/"baseline-netlist.txt", inventory)
                    for name, value in patch.items():
                        if not math.isclose(values[name], value, rel_tol=1e-8):
                            _set(client, saved, name, value)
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
                _evaluate(replay, folder, spec, deadline, timeout, evidence, (pins, {**values, **patch}))
                rows = evidence["reopened"]
                _compare(trials[chosen], rows)
                passed = True
            stage = "integrity"
            if _digest(source) != original:
                raise GainEvidenceError("source_changed", "原工程已改变，本次验收无效。")
            if chosen is not None:
                if _digest(saved) != digest:
                    raise ValueError("Candidate changed")
                saved.rename(folder/"candidate.ms14")
                evidence["candidate_sha256"] = digest
                result.update(candidate="candidate.ms14", reopened=summary(rows))
                if part:
                    result["change"] = {"component": part, "from": values[part], "to": chosen}
                else:
                    result["reopened_feedback"] = rows[0]["feedback"]
            result.update(success=passed, verdict="pass" if passed else "fail",
                          message="所测负载全部达标。" if passed else "存在超差项，未交付改版。")
    except Exception as exc:
        info = error_diagnostic(exc)
        result.update(stage=stage, message=describe(info) if info else "无法完整验证注入、阶跃或工程副本。")
        if isinstance(exc, GainEvidenceError):
            result.update(exc.diagnostic)
        if isinstance(exc, TimeoutError):
            result.update(timed_out=True, message="环路验收超时，未重跑。")
    result["cases"] = sum(len(rows) for rows in [evidence.get("baseline", []), evidence.get("reopened", []),
                                                 *evidence.get("trials", {}).values()])
    with (folder/"evidence.json").open("x", encoding="utf8") as stream:
        json.dump({**evidence, "summary": result}, stream, ensure_ascii=False, allow_nan=False)
    return result
