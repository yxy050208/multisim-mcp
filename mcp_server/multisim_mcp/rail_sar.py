"""Bounded LDO substitution and acquisition scheduling on a coupled supply."""
from __future__ import annotations

import gzip
import json
import math
import os
import time

from . import rail_sar_solver as solver
from . import ti_dual as ti
from .opamp_substitution import _new_target, _numbers
from .rail_sar_metrics import Trace, assess, measure

BOUNDS = dict(delay_us=(0, 18), clock_khz=(250, 800), input_v=(.1, .65),
              load_ohm=(22, 100), cout_uf=(1, 10), isolation_ohm=(10, 500), load_pf=(10, 2000))
LIMITS = dict(max_droop_mv=(.001, 500), max_overshoot_mv=(.001, 300), max_recovery_us=(.01, 18),
              max_edge_energy_nj=(.001, 100), max_pin_kick_mv=(.01, 2000),
              max_acquisition_lsb=(.001, 100), max_code_shift_lsb=(.001, 100), max_static_mv=(.001, 300))


def validate(project):
    if (project.keys() != BOUNDS.keys() | {"kind", "regulator", "alternatives", "delay_options_us", "limits"}
            or project["kind"] != "rail-sar-v1"):
        raise ValueError("请按 rail-sar-v1 示例提供完整工程。")
    _numbers({k: project[k] for k in BOUNDS}, BOUNDS)
    _numbers(project["limits"], LIMITS)
    for key, extra, cap in (("regulator", "alternatives", 1), ("delay_us", "delay_options_us", 2)):
        if not isinstance(project[extra], list) or len(project[extra]) > cap:
            raise ValueError(extra)
        values = [project[key], *project[extra]]
        for value in values:
            if key == "regulator":
                if not isinstance(value, str) or value not in solver.REGULATORS:
                    raise ValueError("未知稳压器。")
            else:
                _numbers({key: value}, {key: BOUNDS[key]})
        if len(set(values)) != len(values):
            raise ValueError("候选项重复。")


def _brief(row):
    return dict(regulator=row["regulator"], delay_us=row["delay_us"], failed=row["failed"],
                **{k: float(f"{v:.6g}") if v is not None else None for k, v in row["worst"].items()})


def _consistent(first, replay):
    for pre in ("low", "high"):
        for name in first["worst"]:
            tol = .05 if name.endswith("_lsb") else .01 if name.endswith("_nj") else .02
            if not math.isclose(first["runs"][pre][name], replay["runs"][pre][name],
                                rel_tol=.05, abs_tol=tol):
                return False
    return True


def trace_runner(config, exe, deadline, roots, stream, *, fine=False):
    part = config["regulator"]
    models = [solver.library("CSD13380F3", roots[0]), solver.library(part, roots[0]),
              ti.load_model("TLV9062IDR", roots[1])]

    def run(candidate, preload):
        rows = solver.simulate(exe, deadline, candidate, models, preload, fine=fine)
        record = dict(regulator=part, delay_us=candidate["delay_us"] if preload else None,
                      preload=preload, fine=fine, rows=rows)
        if config["kind"] == "rail-sar-v3":
            record.update(phase="load", source_v=config["source_v"], cout_uf=config["cout_uf"],
                          load_ohm=config["load_ohm"])
        if config["kind"] in ("rail-sar-v2", "rail-sar-v3"):
            record.update({k: candidate[k] for k in ("input_v", "isolation_ohm", "load_pf", "clock_khz")})
        json.dump(record, stream, allow_nan=False, separators=(",", ":"))
        stream.write("\n")
        ti.remaining(deadline)
        return Trace(rows)

    return run


def evaluate(config, exe, deadline, roots, stream, *, fine=False):
    run = trace_runner(config, exe, deadline, roots, stream, fine=fine)
    control = run(config, None)
    for delay in [config["delay_us"], *config["delay_options_us"]]:
        trial = dict(config, delay_us=delay)
        runs = {}
        for pre in ("low", "high"):
            wave = run(trial, pre)
            sample = measure(trial, control, wave, pre)
            if trial["kind"] == "rail-sar-v3":
                from .power_reliability import stress

                sample["power"] = stress(trial, wave)
            runs[pre] = sample
        yield assess(trial, runs)


def _search(project, exe, deadline, roots, report, stream):
    trials = report["trials"]
    for part in [project["regulator"], *project["alternatives"]]:
        trials.extend(evaluate(dict(project, regulator=part), exe, deadline, roots, stream))
    eligible = [row for row in trials if not row["failed"]]
    if not eligible:
        raise ti.Unverified("no_feasible_candidate")
    best = min(eligible, key=lambda row: (row["delay_us"], row["regulator"] != project["regulator"]))
    candidate = dict(project, regulator=best["regulator"], delay_us=best["delay_us"],
                     alternatives=[], delay_options_us=[])
    payload = json.dumps(candidate, indent=2, allow_nan=False)
    copy = json.loads(payload)
    validate(copy)
    replay, = evaluate(copy, exe, deadline, roots, stream, fine=True)
    report["replay"] = replay
    if replay["failed"] or not _consistent(best, replay):
        raise ti.Unverified("replay_disagreement")
    return payload


def verify(project, output_dir, *, timeout=120, engine_version=None, models=None):
    calibrated = project.get("kind") == "rail-sar-v2"
    powered = project.get("kind") == "rail-sar-v3"
    if powered:
        from . import power_reliability as reliability

        reliability.validate(project)
        if "thermal" in project:
            from . import thermal_design

            search, brief = thermal_design.search, thermal_design.brief
        else:
            search, brief = reliability.search, reliability.brief
    elif calibrated:
        from . import sar_calibration as calibration

        calibration.validate(project)
        search, brief = calibration.search, calibration.brief
    else:
        validate(project)
        search, brief = _search, _brief
    target = _new_target(output_dir, timeout, maximum=600 if powered else 300)
    deadline = time.monotonic()+timeout
    opamps = models or os.getenv("MULTISIM_MCP_TI_MODELS")
    power = models or os.getenv("MULTISIM_MCP_POWER_MODELS") or opamps
    result = dict(success=False, verdict="unverified", output_dir=str(target), purchase_approved=False,
                  scope="27C_TI_transient_MCP3202_input_equivalent")
    parts = [project["regulator"], *project["alternatives"], "CSD13380F3"]
    if "TLV73333PDBVR" in parts:
        result["warning"] = "SBVM471 references TLV713 in header; verify before hardware use"
    source = {p: dict(zip_id=solver.MODELS[p][0], sha256=solver.MODELS[p][2],
                      terminals=solver.MODELS[p][3]) for p in parts}
    _, doc, digest = ti.MODELS["TLV9062IDR"]
    source["TLV9062IDR"] = dict(zip_id=doc, sha256=digest, terminals="TLV9062 IN+ IN- VCC VEE OUT")
    report = dict(source=project, models=source,
                  dbv_pads={"1": "IN", "2": "GND", "3": "EN", "4": "NC", "5": "OUT"},
                  adc=dict(part="MCP3202", equivalent="DS21034F Fig 4-1", resolution_bits=12,
                           pin_pf=7, switch_ohm=1000, hold_pf=20, track_clocks=1.5, vref="rail"),
                  code_basis="aperture vs pre-step, not absolute or conversion accuracy", trials=[], columns=["time_us", *solver.COLUMNS[1:]],
                  trace_file="traces.jsonl.gz", search_step_ns=5, replay_step_ns=2.5)
    if calibrated or powered:
        report.update(code_basis="12-bit nearest-code model, Q20 correction vs 4*Vin/3.3",
                      clocks_per_frame=18, delay_per_frame=True, rounding="half_up")
        result["scope"] = "27C_MCP3202_ideal_quantizer_Q20_tested_points_only"
    if powered:
        reliability.describe(report)
        result["scope"] = "27C_TLV73333P_startup_load_Q20_thermal_estimate"
        if "thermal" in project:
            result["scope"] = "DBV_sustained_estimate_27C_SPICE_endpoints_only"
    payload = None
    try:
        exe, version = ti.solver(deadline, engine_version)
        result["ngspice"] = version
        with gzip.open(target/report["trace_file"], "xt", compresslevel=1, encoding="ascii") as stream:
            candidate = search(project, exe, deadline, (power, opamps), report, stream)
        ti.remaining(deadline)
        payload = candidate
        result.update(success=True, verdict="verified", selected=brief(report["replay"]),
                      project=str(target/"verified-project.json"))
    except ti.Unverified as exc:
        result["reason"] = str(exc)
        if str(exc) == "no_feasible_candidate":
            result["verdict"] = "rejected"
    if report["trials"]:
        result.update(baseline=brief(report["trials"][0]), evaluated=len(report["trials"]))
    with (target/"evidence.json").open("x", encoding="utf8") as stream:
        json.dump(dict(report, result=result), stream, indent=2, allow_nan=False)
    if payload is not None:
        with (target/"verified-project.json").open("x", encoding="utf8") as stream:
            stream.write(payload)
    return result
