"""Paired robust-design and nominal-design measurements on private replay copies."""
from __future__ import annotations

import csv
import gzip
import shutil

from .cascade_filter import assess, circuit
from .cascade_robust import cases, noise, parts, shifted, spectral
from .cascade_transient import measure, stimulus, trace
from .circuit_task import _binding, _digest
from .gain_acceptance import GainEvidenceError
from .native_cascade import _ac, _assign, _same, verify
from .native_gain_task import _inventory, _session


def _transient(client, path, names, goal, timeout, folder, label, freq, ac):
    drive = stimulus(goal["cutoff_hz"], goal["robustness"]["input_vpk"])
    duration = drive[0][-1]
    _binding(client.circuit_info(), path)
    client.set_input_data_raw("V1", *drive, False)
    raw = client.run_transient_outputs(names, 10000/duration, 10000, duration,
                                       timeout, 50000, rpc_timeout=timeout+5)
    _binding(client.circuit_info(), path)
    t, signals = trace(raw, names, drive)
    with gzip.open(folder/(label+".csv.gz"), "xt", newline="", encoding="utf8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["time_s", *names])
        writer.writerows(zip(t, *signals))
    return measure(t, signals, goal, freq, ac)


def evaluate(source, tmp, folder, goal, plan, deadline, timeout, writer, evidence):
    cfg = goal["robustness"]
    names = evidence["probes"]+evidence["rails"]
    rows = evidence["robust_cases"] = []
    requests = cases(goal)
    original, expected, _ = circuit(plan)
    (folder/"nominal-design.cir").write_text(circuit(plan, key="baseline")[0], encoding="utf8")
    # Both designs see the same loads, temperature assumptions, passive error signs and stimulus.
    for key in ("baseline", "selected"):
        path = tmp/(key+".ms14")
        shutil.copyfile(source, path)
        if _digest(path) != _digest(source):
            raise GainEvidenceError("copy", "复测副本校验失败。")
        with _session(path, deadline) as client:
            pins, current = _inventory(client, path, folder/(key+"-pins.txt"))
            verify(original, pins, expected, current)
            if "V1" not in client.enum_inputs(0):
                raise GainEvidenceError("source", "未找到可驱动的 V1。")
            records = []
            for row in requests:
                label = key+"-"+row["name"]
                local = shifted(plan, key, row, cfg)
                target = parts(local, row["load_ohm"])
                _assign(client, path, {k: v for k, v in target.items() if current[k] != v})
                current = target
                freq, ac = _ac(client, path, evidence["probes"], goal["cutoff_hz"]*.01,
                               goal["cutoff_hz"]*10, timeout, writer, label)
                if key == "selected" and row["name"] == "nominal0":
                    _same(evidence["initial"], ac)
                response = assess(freq, ac, goal, plan["targets"])
                ratios = [[v/u for u, v in zip(a, b)] for a, b in zip(ac, ac[1:])]
                terms = [[spectral(t["topology"], v, f, row["temp_c"], cfg) for f in freq]
                         for t, v in zip(plan["targets"], local)]
                budget = noise(freq, ratios, terms)
                records.append((row, target, label, freq, ac, response, budget))
            # PWL input overrides persist on some hosts. Finish all AC work before
            # any transient and discard this private circuit when the batch ends.
            for row, target, label, freq, ac, response, budget in records:
                _assign(client, path, {k: v for k, v in target.items() if current[k] != v})
                current = target
                tr = _transient(client, path, names, goal, timeout, folder, label, freq, ac)
                failures = list(tr["failed"])
                if not response["passed"]:
                    failures.append("频响")
                if budget["total_uv"] > cfg["max_noise_uv"]:
                    failures.append("估算噪声")
                rows.append(dict(design=key, **row, values=target, ac=response, transient=tr,
                                 noise_estimate=budget, failed=failures))


def summarize(goal, evidence, status):
    rows = evidence["robust_cases"]
    requests = cases(goal)
    expected = [(key, x["name"]) for key in ("baseline", "selected") for x in requests]
    loops = evidence["corner_loops"]
    if ([(x["design"], x["name"]) for x in rows] != expected
            or [(x["stage"], x["name"]) for x in loops] !=
            [(i+1, x["name"]) for i in range(goal["order"]//2) for x in requests if x["sign"]]):
        raise GainEvidenceError("missing_case", "工况或环路证据缺失。")
    phase = min(status["min_phase_deg"], *(x["phase_margin_deg"] for x in loops))
    gain = min(status["min_gain_db"], *(x["gain_margin_db"] for x in loops))
    failed = set(status["failed"])
    if phase < goal["min_phase_deg"] or gain < goal["min_gain_db"]:
        failed.add("环路裕度")
    metrics = {}
    for key in ("baseline", "selected"):
        selected = [r for r in rows if r["design"] == key]
        edges = [r["transient"][e] for r in selected for e in ("rise", "fall")]
        stages = [s for r in selected for s in r["transient"]["stages"]]
        metrics[key] = dict(
            failed_cases=sum(bool(r["failed"]) for r in selected),
            worst_cutoff_pct=max(r["ac"]["errors_pct"]["cutoff_hz"] for r in selected),
            worst_shape_db=max(r["ac"]["shape_error_db"] for r in selected),
            worst_noise_est_uv=max(r["noise_estimate"]["total_uv"] for r in selected),
            min_headroom_v=min(s["headroom_v"] for s in stages),
            max_overshoot_pct=max(e["overshoot_pct"] for e in edges),
            max_settling_us=(max(e["settling_us"] for e in edges)
                             if all(e["settling_us"] is not None for e in edges) else None),
            disturbance_error_pct=max(r["transient"]["disturbance"]["discrepancy_pct"] for r in selected))
        if key == "selected":
            failed.update(x for row in selected for x in row["failed"])
    evidence["robust_summary"] = metrics
    status.update(success=not failed, verdict="fail" if failed else "pass", failed=sorted(failed),
                  min_phase_deg=phase, min_gain_db=gain, loop_count=status["loop_count"]+len(loops),
                  paired_cases=len(requests), passive_temperature_only=True,
                  baseline_failed=metrics["baseline"]["failed_cases"], **metrics["selected"])
