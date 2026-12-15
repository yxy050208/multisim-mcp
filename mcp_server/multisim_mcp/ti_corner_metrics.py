"""Worst-case metrics at the delivered load, with matched 25 °C references."""
from __future__ import annotations

import math

from . import ti_dual as ti
from .ti_corner_solver import simulate


LIMITS = {
    "drift_mv": "max_drift_mv",
    "peaking_db": "max_peaking_db",
    "noise_uv": "max_noise_uv",
    "overshoot_pct": "max_overshoot_pct",
    "settling_us": "max_settling_us",
}


def step_metrics(trace, low, high):
    """Both edges. Time starts at the leading edge, not at the output crossing."""
    span = high-low
    if span <= 0 or abs(trace[0][1]-low) > .01*span:
        raise ti.Unverified("invalid_step_reference")
    edges = {}
    for edge, start, end, target, sign in (("rise", 2., 20.05, high, 1),
                                           ("fall", 20.05, 40.01, low, -1)):
        samples = [(t*1e6-start, v) for t, v in trace if start <= t*1e6 < end]
        if not samples:
            raise ti.Unverified("missing_edge")
        overshoot = 100*max(0., max(sign*(v-target) for _, v in samples))/span
        last = max((i for i, (_, v) in enumerate(samples) if abs(v-target) > .01*span), default=-1)
        # Require at least one full microsecond of in-band samples at the end.
        settled = last+1 < len(samples) and samples[-1][0]-samples[last+1][0] >= 1
        edges[edge] = dict(overshoot_pct=overshoot, settling_us=samples[last+1][0] if settled else None)
    return edges


def _metrics(trace, reference, targets, cfg, assess):
    row = assess(trace["dc"], trace["ac"], targets)
    edges = step_metrics(trace["tran"], trace["dc"][0][1], trace["dc"][-1][1])
    settled = [edge["settling_us"] for edge in edges.values()]
    if None in settled:
        row["failed"].append("not_settled")
    drift = 1000*max(abs(x[1]-y[1]) for x, y in zip(trace["dc"], reference["dc"]))
    guard = abs(trace["temp_c"]-25)*cfg["offset_allowance_uv_c"]*trace["noise_gain"]/1000
    row.update(edges=edges, overshoot_pct=max(edge["overshoot_pct"] for edge in edges.values()),
               settling_us=None if None in settled else max(settled),
               peaking_db=20*math.log10(max(y for _, y in trace["ac"])/row["gain"]),
               noise_uv=trace["noise_uv"], model_shift_mv=drift, offset_guard_mv=guard,
               drift_mv=drift+guard)
    row["guarded_dc_error_mv"] = row["max_dc_error_mv"]+guard
    if row["guarded_dc_error_mv"] > targets["max_dc_error_mv"] and "dc_transfer" not in row["failed"]:
        row["failed"].append("dc_offset_budget")
    for key, limit in LIMITS.items():
        if row[key] is not None and row[key] > cfg[limit]:
            row["failed"].append(key)
    return row


def evaluate(project, exe, deadline, model, row, assess):
    cfg, c = project["qualification"], project["circuit"]
    row.update(isolation_ohm=cfg["isolation_ohm"], corners=[], failed=[], unresolved=[])
    for pf in cfg["load_pf"]:
        for temp in sorted(cfg["temperatures_c"], key=lambda t: abs(t-25)):
            trace = simulate(exe, deadline, row["mpn"], model, c, temp, pf, cfg)
            ratio = (1+(temp-25)*cfg["rf_ppm_c"]*1e-6)/(1+(temp-25)*cfg["rg_ppm_c"]*1e-6)
            trace.update(temp_c=temp, load_pf=pf, noise_gain=1+c["rf_ohm"]/c["rg_ohm"]*ratio)
            if temp == 25:
                reference = trace
            metrics = trace["metrics"] = _metrics(trace, reference, project["targets"], cfg, assess)
            row["corners"].append(trace)
            row["failed"].extend(metrics["failed"])
            row["unresolved"].extend(metrics["unresolved"])
    values = [t["metrics"] for t in row["corners"]]
    for key in (*LIMITS, "gain_error_pct", "max_dc_error_mv", "guarded_dc_error_mv"):
        samples = [m[key] for m in values]
        row[key] = max(samples) if None not in samples else None
    row.update(failed=sorted(set(row["failed"])), unresolved=sorted(set(row["unresolved"])),
               bandwidth_floor_hz=min(v["bandwidth_floor_hz"] for v in values),
               operating_points=len(values),
               recovered=sum(t["recovered_operating_points"] for t in row["corners"]))


def compare(selected, replay):
    a, b = selected["corners"], replay["corners"]
    if len(a) != len(b):
        raise ti.Unverified("replay_drift")
    for first, second in zip(a, b):
        if (first["load_pf"], first["temp_c"]) != (second["load_pf"], second["temp_c"]):
            raise ti.Unverified("replay_drift")
        if not math.isclose(first["noise_uv"], second["noise_uv"], rel_tol=1e-4):
            raise ti.Unverified("replay_drift")
        for key in ("dc", "ac", "noise", "tran"):
            if len(first[key]) != len(second[key]) or any(
                not math.isclose(x, u, abs_tol=1e-14, rel_tol=1e-10)
                or not math.isclose(y, v, abs_tol=1e-15 if key == "noise" else 1e-6, rel_tol=1e-4)
                for (x, y), (u, v) in zip(first[key], second[key])
            ):
                raise ti.Unverified("replay_drift")
