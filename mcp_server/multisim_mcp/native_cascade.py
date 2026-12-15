"""Private Multisim cascade acceptance, with separate injection fixtures per stage."""
from __future__ import annotations

from contextlib import contextmanager
import csv
import json
import math
from pathlib import Path
import shutil
import tempfile
import time

from .cascade_filter import assess, circuit, design, loading, request
from .circuit_task import _Budget, _binding, _digest
from .com_worker_client import MultisimWorkerProcess, WorkerMultisimClient
from .gain_acceptance import GainEvidenceError
from .loop_stability import channels, margins
from .native_diagnostics import describe, error_diagnostic
from .native_gain_task import _inventory, _read, _session, _set


def verify(source, pins, expected, values):
    error = GainEvidenceError("pin_map", "级间网络、运放引脚、电源或元件参数与设计不符。")
    if expected.keys() != values.keys() or any(
            not math.isclose(v, values[k], rel_tol=1e-8) for k, v in expected.items()):
        raise error
    seen = set()
    for line in source.splitlines()[1:-1]:
        ref, a, b, *tail = line.split()
        if ref.startswith("XU"):
            ref = ref[1:]+("A" if tail[-1] == "LM324AJ" else "")
            prefix = "1" if tail[-1] == "LM324AJ" else ""
            match = pins.get(ref) == {prefix+"IN+": a, prefix+"IN-": b, "VS+": tail[0],
                                       "VS-": tail[1], prefix+"OUT": tail[2]}
        elif ref.startswith("V"):
            match = pins.get(ref) == ({2: a, 1: b} if ref == "V2" else {1: a, 2: b})
        else:
            match = len(pins.get(ref, {})) == 2 and set(pins[ref].values()) == {a, b}
        if not match:
            raise error
        seen.add(ref)
    if any(set(pins[ref].values()) != {"0"} for ref in pins.keys()-seen):
        raise error


@contextmanager
def _fixture(build, path, source, parts, nets, deadline, folder):
    remaining = min(90., deadline-time.monotonic())
    if remaining <= 0:
        raise TimeoutError()
    worker = MultisimWorkerProcess(startup_timeout=min(15., remaining))
    try:
        budget = _Budget(worker, remaining)
        client = WorkerMultisimClient(budget)
        client.connect()
        built = build(netlist=source, output_ms14=str(path), probe_nets=nets,
                      include_experimental_probes=True, open_after_build=True, image_path=None,
                      overwrite=False, verify=True, require_layout_pass=True, experiment_worker=budget)
        if not built.get("success") or built["layout_validation"]["status"] != "pass":
            raise GainEvidenceError("layout", "级联原理图未通过布局或生成检查。")
        diff = built["topology_diff"]
        check = diff["pin_connections"]
        if (diff["status"] != "pass" or not built["verification"]["native_netlist_complete"]
                or check["mismatches"] or check["status"] not in ("pass", "unverified")
                or set(check["unverified_components"])-{"U1", "U2", "U3"}):
            raise GainEvidenceError("topology", "级联网络未通过拓扑检查。")
        _binding(built["open"], path)
        pins, values = _inventory(client, path, folder/(path.stem+".txt"))
        verify(source, pins, parts, values)
        probes = built["build"]["probes"]
        names = [p["voltage_output"] for p in probes]
        if [p["net"] for p in probes] != nets or len(set(names)) != len(nets):
            raise GainEvidenceError("probe", "级间探针绑定不完整。")
        yield client, names
    finally:
        worker.close()


def _assign(client, path, parts):
    for k, value in parts.items():
        if not math.isclose(_read(client, k), value, rel_tol=1e-10):
            _set(client, path, k, value)
    if any(not math.isclose(_read(client, k), v, rel_tol=1e-8) for k, v in parts.items()):
        raise GainEvidenceError("readback", "改变负载或元件后读回不一致。")


def _ac(client, path, names, lo, hi, timeout, writer, label):
    _binding(client.circuit_info(), path)
    data = client.run_ac_sweep(names, 0, 100, lo, hi, timeout, 1000, rpc_timeout=timeout+5)
    _binding(client.circuit_info(), path)
    freq, signals = channels(data, names, "ac_sweep")
    if (not math.isclose(freq[0], lo, rel_tol=1e-6) or not math.isclose(freq[-1], hi, rel_tol=1e-6)
            or any(b/a > 1.024 for a, b in zip(freq, freq[1:]))):
        raise GainEvidenceError("grid", "原生扫频不完整。")
    for j, signal in enumerate(signals):
        writer.writerows((label, j, f, v.real, v.imag) for f, v in zip(freq, signal))
    return freq, signals


def _loops(build, tmp, folder, plan, goal, deadline, timeout, writer, evidence):
    results = evidence["loops"] = []
    conditions = [dict(load_ohm=load) for load in goal["loads_ohm"]]
    if "robustness" in goal:
        from .cascade_robust import cases, parts as flatten, shifted
        conditions.extend(case for case in cases(goal) if case["sign"])
        evidence["corner_loops"] = []
    for i in range(len(plan["targets"])):
        src, parts, nodes = circuit(plan, injection=i)
        label = f"loop{i+1}"
        path = tmp/(label+".ms14")
        (folder/(label+".cir")).write_text(src, encoding="utf8")
        with _fixture(build, path, src, parts, ["in", nodes[i+1], "driver"], deadline, folder) as (client, names):
            current = parts
            for case in conditions:
                load = case["load_ohm"]
                target = {**parts, "R9": load}
                if "name" in case:
                    target = flatten(shifted(plan, "selected", case, goal["robustness"]), load)
                _assign(client, path, {k: v for k, v in target.items() if current[k] != v})
                current = target
                suffix = case.get("name", f"{load:g}")
                stop = 1e8 if plan.get("model") == "LF356BN" else 1e7
                f, (x, sense, drive) = _ac(client, path, names, 10., stop, timeout, writer, f"{label}-{suffix}")
                if (max(map(abs, x)) > 1e-7 or min(map(abs, sense)) < 1e-9
                        or max(abs(a-b-1) for a, b in zip(sense, drive)) > 1e-5):
                    raise GainEvidenceError("injection", "环路注入幅相或静默输入不符。", section=i+1)
                metrics, _, _ = margins(f, [-b/a for a, b in zip(sense, drive)])
                dest = evidence["corner_loops"] if "name" in case else results
                dest.append(dict(stage=i+1, **case, **metrics))


def _replay(path, folder, goal, plan, deadline, timeout, writer, evidence):
    source, parts, nodes = circuit(plan)
    _, reference, _ = circuit(plan, key="reference")
    names = evidence["probes"]
    fc = goal["cutoff_hz"]
    rows = evidence["loads"] = []
    with _session(path, deadline) as client:
        pins, values = _inventory(client, path, folder/"reopened.txt")
        verify(source, pins, parts, values)
        for load in goal["loads_ohm"]:
            def run(label, target):
                requested = {**target, "R9": load}
                _assign(client, path, {k: v for k, v in requested.items() if values[k] != v})
                values.update(requested)
                return _ac(client, path, names, fc*.01, fc*10, timeout, writer, f"{label}-{load:g}")

            freq, signals = run("optimized", parts)
            if load == 100000.:
                _same(evidence["initial"], signals)
            optimized = assess(freq, signals, goal, plan["targets"])
            comparisons = []
            for i in range(1, len(nodes)-1):
                # Only the input resistor of the next section connects to this tap.
                key = f"R{i}1"
                axis, unloaded = run(f"open{i}", {**parts, key: 1e12})
                if axis != freq:
                    raise GainEvidenceError("axis", "级间负载对照频率轴不一致。")
                comparisons.append(dict(node=nodes[i], **loading(freq, signals[i], unloaded[i], fc)))
            axis, original = run("reference", reference)
            if axis != freq:
                raise GainEvidenceError("axis", "优化前后频率轴不一致。")
            baseline = assess(axis, original, goal, plan["targets"])
            rows.append(dict(load_ohm=load, reference=baseline, optimized=optimized, loading=comparisons))


def _same(first, replay):
    if (len(first) != len(replay) or any(len(a) != len(b) or
            any(abs(x-y) > 1e-9+1e-6*abs(x) for x, y in zip(a, b)) for a, b in zip(first, replay))):
        raise GainEvidenceError("replay", "保存重开后级间频响不一致。")


def verdict(goal, rows, loops):
    count = goal["order"]//2
    expected = {(i+1, load) for load in goal["loads_ohm"] for i in range(count)}
    if ([r["load_ohm"] for r in rows] != goal["loads_ohm"] or len(loops) != len(expected)
            or {(r["stage"], r["load_ohm"]) for r in loops} != expected
            or any(len(r["loading"]) != count-1 for r in rows)):
        raise GainEvidenceError("incomplete", "负载或逐级环路证据缺失。")
    phase = min(r["phase_margin_deg"] for r in loops)
    gain = min(r["gain_margin_db"] for r in loops)
    change = max(item["max_db"] for r in rows for item in r["loading"])
    failed = []
    if not all(r["optimized"]["passed"] for r in rows):
        failed.append("整机或分级频响")
    if phase < goal["min_phase_deg"] or gain < goal["min_gain_db"]:
        failed.append("环路裕度")
    if change > goal["max_loading_db"]:
        failed.append("级间负载")
    extra = {}
    if goal["family"] == "chebyshev1":
        peak = max(r["optimized"]["sampled_ripple_db"] for r in rows)
        extra["worst_sampled_ripple_db"] = peak
        if goal["max_ripple_db"] is not None and peak > goal["max_ripple_db"]:
            failed.append("通带纹波")
    edges = [row["optimized"]["cutoff_hz"] for row in rows]
    return dict(success=not failed, verdict="fail" if failed else "pass", failed=failed,
                reference_hz=rows[0]["reference"]["cutoff_hz"], nominal_hz=edges[0],
                gain=rows[0]["optimized"]["gain"], cutoff_range_hz=[min(edges), max(edges)],
                worst_loading_db=change, min_phase_deg=phase, min_gain_db=gain,
                load_count=len(rows), loop_count=len(loops), **extra)


def design_cascade(options, output_dir, timeout, build):
    if not 0 < timeout <= 60:
        raise ValueError("每次分析超时须为 0 到 60 秒之间的正数。")
    if isinstance(options, dict) and "selection" in options:
        from .native_selection import select
        return select(options, output_dir, timeout, build)
    goal = request(options)
    try:
        plan = design(goal)
    except GainEvidenceError as exc:
        return dict(verdict="unverified", success=False, **exc.diagnostic)
    if output_dir is None:
        return dict(verdict="preview", native_verified=False, goal=goal, targets=plan["targets"],
                    values=[s["values"] for s in plan["selected"]])
    return _qualify(goal, plan, output_dir, timeout, build)


def _qualify(goal, plan, output_dir, timeout, build):
    if not output_dir.strip():
        raise ValueError("请指定新输出目录。")
    folder = Path(output_dir).expanduser().resolve()
    folder.mkdir(parents=True, exist_ok=False)
    result = dict(verdict="unverified", success=False, output_dir=str(folder),
                  family=goal["family"], order=goal["order"])
    evidence = dict(goal=goal, plan=plan)
    src, parts, nodes = circuit(plan)
    (folder/"cascade.cir").write_text(src, encoding="utf8")
    (folder/"reference.cir").write_text(circuit(plan, key="reference")[0], encoding="utf8")
    stage = "build"
    robust = "robustness" in goal
    deadline = time.monotonic()+(210 if robust else 90)
    try:
        with tempfile.TemporaryDirectory(dir=folder, prefix="task-") as scratch:
            tmp = Path(scratch)
            path, replay = tmp/"cascade.ms14", tmp/"replay.ms14"
            with (folder/"sweeps.csv").open("x", encoding="utf8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(["case", "channel", "hz", "real", "imag"])
                probes = nodes+["vcc", "vss"] if robust else nodes
                with _fixture(build, path, src, parts, probes, deadline, folder) as (client, names):
                    if robust:
                        evidence["rails"] = names[-2:]
                        names = names[:-2]
                    evidence.update(probes=names, nodes=nodes)
                    _, initial = _ac(client, path, names, goal["cutoff_hz"]*.01,
                                     goal["cutoff_hz"]*10, timeout, writer, "generated")
                stage = "load"
                digest = _digest(path)
                shutil.copyfile(path, replay)
                if _digest(replay) != digest:
                    raise ValueError("Copy failed")
                evidence["initial"] = initial
                _replay(replay, folder, goal, plan, deadline, timeout, writer, evidence)
                if robust:
                    from .native_robust import evaluate, summarize
                    stage = "robustness"
                    evaluate(path, tmp, folder, goal, plan, deadline, timeout, writer, evidence)
                stage = "loop"
                _loops(build, tmp, folder, plan, goal, deadline, timeout, writer, evidence)
            stage = "integrity"
            status = verdict(goal, evidence["loads"], evidence["loops"])
            if robust:
                summarize(goal, evidence, status)
            if _digest(path) != digest:
                raise ValueError("Project changed")
            if status["success"]:
                path.rename(folder/"cascade.ms14")
                evidence["project_sha256"] = digest
                result["project"] = "cascade.ms14"
            result.update(status)
    except Exception as exc:
        info = error_diagnostic(exc)
        result.update(stage=stage, message=describe(info) if info else "级联原生复核未完成，未交付工程。")
        if isinstance(exc, GainEvidenceError):
            result.update(exc.diagnostic)
        if isinstance(exc, TimeoutError):
            result.update(timed_out=True, message="级联验收超时，未自动重试。")
    evidence.pop("initial", None)
    with (folder/"evidence.json").open("x", encoding="utf8") as stream:
        json.dump(dict(**evidence, summary=result), stream, ensure_ascii=False, allow_nan=False)
    return result
