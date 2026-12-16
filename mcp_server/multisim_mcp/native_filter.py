"""Build and verify an LM324AJ biquad on non-input desktops, never a live design."""
from __future__ import annotations

import csv
import json
import math
from pathlib import Path
import shutil
import tempfile
import time

from .active_filter import endpoints, measure, netlist, request, synthesize
from .circuit_task import _Budget, _binding, _digest
from .com_worker_client import MultisimWorkerProcess, WorkerMultisimClient
from .gain_acceptance import GainEvidenceError
from .loop_stability import channels
from .native_diagnostics import describe, error_diagnostic
from .native_gain_task import _inventory, _read, _session, _set


def _verify(kind, pins, values, parts):
    error = GainEvidenceError("pins", "原生引脚、供电极性或阻容读回不符，未交付工程。")
    expected = {**parts, "R9": 100000.}
    if expected.keys() != values.keys() or any(
            not math.isclose(values[k], v, rel_tol=1e-8) for k, v in expected.items()):
        raise error
    nets = {"R1": ("in", "mid"), "R9": ("out", "0")}
    if kind == "sallen_key":
        pos, neg = "pos", "fb" if "R4" in parts else "out"
        nets.update(R2=("mid", pos), C1=("mid", "out"), C2=(pos, "0"))
        if "R4" in parts:
            nets.update(R3=("out", "fb"), R4=("fb", "0"))
    else:
        pos, neg = "0", "fb"
        nets.update(R2=("mid", "out"), R3=("mid", "fb"), C1=("fb", "out"), C2=("mid", "0"))
    for name, pair in nets.items():
        if len(pins.get(name, {})) != 2 or set(pins[name].values()) != set(pair):
            raise error
    for name, node in (("V1", "in"), ("VCC", "vcc"), ("VSS", "vss")):
        if pins.get(name) != {1: node, 2: "0"}:
            raise error
    if pins.get("U1A") != {"1OUT": "out", "1IN+": pos, "1IN-": neg, "VS+": "vcc", "VS-": "vss"}:
        raise error
    if any(set(pins[k].values()) != {"0"} for k in pins.keys()-nets.keys()-{"V1", "VCC", "VSS", "U1A"}):
        raise error


def _sweep(client, path, goal, names, timeout, sink, label):
    fc = goal["cutoff_hz"]
    _binding(client.circuit_info(), path)
    data = client.run_ac_sweep(names, 0, 100, fc/100, 10*fc, timeout, 500, rpc_timeout=timeout+5)
    _binding(client.circuit_info(), path)
    f, (x, y) = channels(data, names, "ac_sweep")
    result = measure(f, x, y, goal)
    sink.writerows((label, hz, a.real, a.imag, b.real, b.imag) for hz, a, b in zip(f, x, y))
    return result


def _build(build, path, source, goal, parts, deadline, timeout, writer, folder, evidence):
    worker = MultisimWorkerProcess(startup_timeout=15)
    try:
        budget = _Budget(worker, min(90., deadline-time.monotonic()))
        client = WorkerMultisimClient(budget)
        client.connect()
        built = build(netlist=source, output_ms14=str(path), probe_nets=["in", "out"],
                      include_experimental_probes=True, open_after_build=True, image_path=None,
                      overwrite=False, verify=True, require_layout_pass=True, experiment_worker=budget)
        if not built.get("success") or built["layout_validation"]["status"] != "pass":
            raise GainEvidenceError("layout", "原理图布局或生成检查未通过，请核对本机模板。")
        diff = built["topology_diff"]
        pin = diff["pin_connections"]
        # Generic validation may defer the named LM324AJ pins to the explicit U1A map.
        if (diff["status"] != "pass" or not built["verification"]["native_netlist_complete"]
                or pin["status"] not in ("pass", "unverified") or pin["mismatches"]
                or set(pin["unverified_components"])-{"U1"}):
            raise GainEvidenceError("topology", "原生拓扑或引脚校验未通过。")
        _binding(built["open"], path)
        pins, values = _inventory(client, path, folder/"generated.txt")
        _verify(goal["topology"], pins, values, parts)
        probes = built["build"]["probes"]
        names = [item["voltage_output"] for item in probes]
        if [item["net"] for item in probes] != ["in", "out"] or len(set(names)) != 2:
            raise GainEvidenceError("probes", "输入与输出探针未正确绑定。")
        evidence.update(probes=names, layout="pass", topology="pass", generic_pins=pin["status"],
                        native_pin_map="pass")
        evidence["generated"] = _sweep(client, path, goal, names, timeout, writer, "generated")
    finally:
        worker.close()


def _replay(path, goal, parts, deadline, timeout, writer, folder, evidence):
    with _session(path, deadline) as client:
        pins, values = _inventory(client, path, folder/"reopened.txt")
        _verify(goal["topology"], pins, values, parts)
        names = evidence["probes"]
        baseline = evidence["reopened"] = _sweep(client, path, goal, names, timeout, writer, "reopened")
        if any(not math.isclose(evidence["generated"][k], baseline[k], rel_tol=1e-6)
               for k in ("gain", "q", "cutoff_hz", "pole_hz")):
            raise GainEvidenceError("replay", "重开后频响变化，未交付工程。")
        cases = evidence["endpoints"] = []
        for i, variant in enumerate(endpoints(goal, parts)):
            for k, value in variant.items():
                if not math.isclose(values[k], value, rel_tol=1e-10):
                    _set(client, path, k, value)
            values = {k: _read(client, k) for k in variant}
            if any(not math.isclose(values[k], v, rel_tol=1e-8) for k, v in variant.items()):
                raise GainEvidenceError("readback", "容差端点读回不一致。")
            cases.append(dict(index=i, values=values,
                              **_sweep(client, path, goal, names, timeout, writer, i)))


def _verdict(evidence):
    cases, nominal = evidence["endpoints"], evidence["reopened"]
    if len(cases) != evidence["design"]["endpoint_count"]:
        raise GainEvidenceError("incomplete", "未覆盖请求的全部容差端点。")
    if cases and all(row["cutoff_hz"] == nominal["cutoff_hz"] for row in cases):
        raise GainEvidenceError("unchanged", "更改容差后截止频率完全不变，无法排除旧数据。")
    failed = sum(not row["passed"] for row in cases)
    passed = evidence["generated"]["passed"] and nominal["passed"] and not failed
    worst = {k: max(row["errors_pct"][k] for row in [nominal, *cases]) for k in nominal["errors_pct"]}
    return dict(verdict="pass" if passed else "fail", success=passed,
                nominal={k: nominal[k] for k in ("gain", "q", "cutoff_hz", "pole_hz")},
                worst_error_pct=worst, endpoints=len(cases), failed_endpoints=failed,
                message="标称与所测端点均达标。" if passed else "标称或容差端点超差，未交付工程。")


def design_filter(options, output_dir, timeout, build):
    goal = request(options)
    if not 0 < timeout <= 60:
        raise ValueError("每次分析的超时须在 0 至 60 秒之间。")
    try:
        design = synthesize(goal)
    except GainEvidenceError as exc:
        return dict(verdict="unverified", success=False, **exc.diagnostic)
    parts = design["values"]
    source = netlist(goal, parts)
    if output_dir is None:
        return dict(verdict="preview", native_verified=False, goal=goal, **design)
    if not output_dir.strip():
        raise ValueError("请指定新的输出目录。")
    folder = Path(output_dir).expanduser().resolve()
    folder.mkdir(parents=True, exist_ok=False)
    (folder/"filter.cir").write_text(source, encoding="utf8")
    evidence = dict(goal=goal, design=design)
    result = dict(verdict="unverified", success=False, output_dir=str(folder), topology=goal["topology"])
    deadline = time.monotonic()+90
    stage = "build"
    try:
        with tempfile.TemporaryDirectory(dir=folder, prefix="build-") as temp:
            original, copy = Path(temp)/"filter.ms14", Path(temp)/"replay.ms14"
            with (folder/"sweeps.csv").open("x", encoding="utf8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(["case", "hz", "in_re", "in_im", "out_re", "out_im"])
                _build(build, original, source, goal, parts, deadline, timeout, writer, folder, evidence)
                stage = "reopen"
                digest = _digest(original)
                shutil.copyfile(original, copy)
                if _digest(copy) != digest:
                    raise ValueError("Copy mismatch")
                _replay(copy, goal, parts, deadline, timeout, writer, folder, evidence)
            stage = "integrity"
            status = _verdict(evidence)
            if _digest(original) != digest:
                raise ValueError("Changed project")
            if status["success"]:
                original.rename(folder/"filter.ms14")
                evidence["project_sha256"] = digest
                result["project"] = "filter.ms14"
            result.update(status)
    except Exception as exc:
        info = error_diagnostic(exc)
        result.update(stage=stage, message=describe(info) if info else "未能完成原生电路复核，请核对模板和探针。")
        if isinstance(exc, GainEvidenceError):
            result.update(exc.diagnostic)
        if isinstance(exc, TimeoutError):
            result.update(timed_out=True, message="滤波器验收超时，未自动重试。")
    with (folder/"evidence.json").open("x", encoding="utf8") as stream:
        json.dump(dict(**evidence, summary=result), stream, ensure_ascii=False, allow_nan=False)
    return result
