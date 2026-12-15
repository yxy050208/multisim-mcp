"""Fixed 5 V, bounded buck/LDO selection with a frozen SAR transfer function."""
from __future__ import annotations

from itertools import product
import gzip
import json
import math
import os
import time

from . import buck_solver as buck
from . import power_reliability as power
from . import rail_sar_solver as solver
from . import sar_calibration as cal
from . import thermal_design as thermal
from . import ti_dual as ti
from .opamp_substitution import _numbers, _new_target

# JEDEC DBV RthetaJA, dropout budget and stacked output allowances.
LDO = {"TLV73333PDBVR": (228.4, .270, .014*3.3+.027),
       "TLV75533PDBVR": (231.1, .238, .015*3.3+.032)}
CHOICES = dict(upper_ohm=(53600, 57600, 60400), ldos=tuple(LDO), damping_ohm=(.01, .22),
               filter_id=("standard", "fast"))
BOUNDS = dict(max_input_pp_mv=(.01, 100), max_rail_pp_mv=(.001, 10),
              min_efficiency_pct=(50, 95), path_mohm=(.1, 200), path_nh=(.1, 50))


def validate(project):
    base = dict(project, kind="rail-sar-v3")
    cfg = base.pop("architecture", None)
    if project.get("kind") != "rail-sar-v4" or "thermal" not in base:
        raise ValueError("请提供固定 5 V 的 rail-sar-v4 工程。")
    power.validate(base)
    if (base["thermal"]["supply_options_v"] or base["power"]["supply_v"] != [4.75, 5.25]
            or base["thermal"]["max_ambient_c"] > 85):
        raise ValueError("必须保留 5 V ±5% 外部输入，环境温度上限 85 °C。")
    if not isinstance(cfg, dict) or cfg.keys() != BOUNDS.keys() | CHOICES.keys():
        raise ValueError("请核对 architecture 参数。")
    _numbers({k: cfg[k] for k in BOUNDS}, BOUNDS)
    for k, values in CHOICES.items():
        items = cfg[k]
        if (not isinstance(items, list) or not 1 <= len(items) <= len(values)
                or any(item not in values for item in items) or len(items) != len(set(items))):
            raise ValueError(f"请核对候选 {k}。")


def screen(project, upper, part, damping, filter_id):
    a, t, p = project["architecture"], project["thermal"], project["power"]
    nominal = .6*(1+upper/10000)
    lo, hi = nominal*.98, nominal*1.02
    theta, dropout, span = LDO[part]
    current = ((3.3+span)*(1/330+1/project["load_ohm"])/(1-t["load_tolerance_pct"]/100)
               + t["extra_load_ma"]/1000)
    # Do not credit series loss as LDO cooling. Reserve 80 mV for the step.
    headroom = 1000*(lo-.080-current*(damping+a["path_mohm"]/1000)-3.3-span-dropout)
    ldo_loss = current*(hi-3.3+span)+.0001*hi
    buck_loss = hi*(current+.0002)*(100/a["min_efficiency_pct"]-1)
    def tj(watts, resistance):
        return t["max_ambient_c"]+watts*resistance*t["theta_scale"]
    ldo_tj, buck_tj = tj(ldo_loss, theta), tj(buck_loss, 67.8)
    margin = p["max_junction_c"]-max(ldo_tj, buck_tj)
    failed = []
    if margin < t["min_margin_c"]:
        failed.append("thermal_margin")
    if headroom < p["min_headroom_mv"]:
        failed.append("headroom_mv")
    if current > .300 or hi+current*(.48+.06+p["source_ohm"]) > p["supply_v"][0]:
        failed.append("current_or_duty")
    inductance, bulk = (2.2, 10) if filter_id == "standard" else (1.5, 4.7)
    stage = dict(filter_id=filter_id, upper_ohm=upper, damping_ohm=damping, path_mohm=a["path_mohm"],
                 path_nh=a["path_nh"], target_v=nominal, mhz=2.25,
                 inductor_uh=inductance, bulk_uf=bulk, phase=0)
    return dict(regulator=part, stage=stage, failed=failed, headroom_mv=headroom,
                margin_c=margin, ldo_tj_c=ldo_tj, buck_tj_c=buck_tj, buck_loss_mw=1000*buck_loss,
                ldo_loss_mw=1000*ldo_loss, current_ma=1000*current)


def _record(row, point, c):
    row["failed"].extend(point["failed"])
    a = c["architecture"]
    for sample in point["runs"].values():
        x = sample["switching"]
        for k in ("intermediate_pp_mv", "buck_pp_mv", "rail_pp_mv", "peak_il_ma", "path_peak_mv"):
            row[k] = max(row.get(k, 0.), x[k])
        headroom = 1000*(x["min_vin"]-3.3-LDO[c["regulator"]][1])
        if headroom < c["power"]["min_headroom_mv"]:
            row["failed"].append("dynamic_headroom")
        for k, value, limit in (("rail_ripple", x["rail_pp_mv"], a["max_rail_pp_mv"]),
                                ("input_ripple", x["intermediate_pp_mv"], a["max_input_pp_mv"]),
                                ("inductor_peak", x["peak_il_ma"], 1000)):
            if value > limit:
                row["failed"].append(k)
        code = cal.raw_code(sample)
        error = abs(cal.correct(code, c["calibration"]["correction"])-cal.ideal(c["input_v"]))
        row["after_lsb"] = max(row.get("after_lsb", 0.), error)
        if error > c["calibration"]["max_error_lsb"]:
            row["failed"].append("absolute_error")
    row["failed"] = sorted(set(row["failed"]))


def _verify_choice(fixed, row, models, exe, deadline, stream):
    part, stage = row["regulator"], row["stage"]
    row["passes"] = []
    for fine in (False, True):
        corners = []
        row["passes"].append(corners)

        def run(c):
            point = buck.evaluate(c, models, exe, deadline, stream, fine)
            _record(row, point, c)
            return point

        for v in fixed["power"]["supply_v"]:
            c = dict(fixed, source_v=v, stage=stage, regulator=part)
            corner = cal.qualify(c, run)
            corners.append(dict(corner, source_v=v))
            row["failed"] = sorted(set(row["failed"]+corner["failed"]))
            if row["failed"]:
                return
    for first, second in zip(*row["passes"], strict=True):
        if not cal.consistent(first, second):
            raise ti.Unverified("buck_replay_disagreement")
        for x, y in zip(first["points"], second["points"], strict=True):
            for pre in cal.PRELOADS:
                for k in ("rail_pp_mv", "intermediate_pp_mv", "peak_il_ma"):
                    if not math.isclose(x["runs"][pre]["switching"][k], y["runs"][pre]["switching"][k],
                                        rel_tol=.08, abs_tol=.015):
                        raise ti.Unverified("ripple_replay_disagreement")
    row["stress"] = []
    thermal_cfg = fixed["thermal"]
    tol = thermal_cfg["cout_tolerance_pct"]/100
    for corner, scale, mhz in zip(row["passes"][1], (.98, 1.02), (2., 2.5), strict=True):
        closest = min(corner["points"], key=thermal._boundary)
        stage2 = dict(stage, phase=.5, target_v=stage["target_v"]*scale, mhz=mhz)
        for factor in sorted({1-tol, 1+tol}):
            c = dict(fixed, source_v=corner["source_v"], stage=stage2, regulator=part,
                     load_ohm=fixed["load_ohm"]*(1-thermal_cfg["load_tolerance_pct"]/100),
                     cout_uf=fixed["cout_uf"]*factor, input_v=closest["input_v"])
            point = buck.evaluate(c, models, exe, deadline, stream, True)
            _record(row, point, c)
            row["stress"].append(dict(point, input_v=c["input_v"], source_v=c["source_v"],
                                      load_ohm=c["load_ohm"], cout_uf=c["cout_uf"], stage=stage2))
    points = [p for corner in row["passes"][1] for p in corner["points"]]
    row["boundary_lsb"] = min(map(thermal._boundary, points+row["stress"]))
    if not row["failed"]:
        row["startup"] = buck.startup(fixed, row, models[1], exe, deadline, stream)


def search(project, exe, deadline, roots, report, stream):
    cfg = project["architecture"]
    rows = [screen(project, *keys) for keys in product(*(cfg[k] for k in CHOICES))]
    report["trials"] = rows
    viable = [row for row in rows if not row["failed"]]
    if not viable:
        raise ti.Unverified("no_feasible_candidate")
    models = {part: [solver.library("CSD13380F3", roots[0]), solver.library(part, roots[0]),
                     ti.load_model("TLV9062IDR", roots[1])] for part in sorted({x["regulator"] for x in viable})}
    for row in viable:
        c = dict(project, regulator=row["regulator"], source_v=project["power"]["supply_v"][1],
                 stage=row["stage"], input_v=project["calibration"]["check_v"][-1])
        try:
            point = buck.evaluate(c, models[c["regulator"]], exe, deadline, stream, False)
            row["probe"] = point
            _record(row, point, c)
        except ti.Unverified as err:
            if str(err) not in ("rail_solver_error", "rail_outside_fixture_range", "adc_clipped"):
                raise
            row["unresolved"] = str(err)
    ranked = sorted((x for x in viable if not x["failed"] and "unresolved" not in x),
                    key=lambda x: (x["rail_pp_mv"], -x["margin_c"]))
    for row in ranked:
        stage = row["stage"]
        fixed = dict(project, architecture=dict(cfg, upper_ohm=[stage["upper_ohm"]],
                                               ldos=[row["regulator"]], filter_id=[stage["filter_id"]],
                                               damping_ohm=[stage["damping_ohm"]]))
        copy = json.loads(json.dumps(fixed, allow_nan=False))
        validate(copy)
        _verify_choice(copy, row, models[row["regulator"]], exe, deadline, stream)
        if not row["failed"]:
            report["selected_trial"] = rows.index(row)
            return copy, row
    raise ti.Unverified("unresolved_candidate" if any("unresolved" in row for row in rows)
                        else "no_feasible_candidate")


def verify(project, output_dir, *, timeout=120, engine_version=None, models=None):
    validate(project)
    target = _new_target(output_dir, timeout, maximum=600)
    deadline = time.monotonic()+timeout
    opamps = models or os.getenv("MULTISIM_MCP_TI_MODELS")
    roots = models or os.getenv("MULTISIM_MCP_POWER_MODELS") or opamps, opamps
    direct = thermal.screen(project, project["power"]["supply_v"])
    trace_file = "traces.jsonl.gz"
    result = dict(success=False, verdict="unverified", purchase_approved=False, output_dir=str(target),
                  scope="TPS62290_fixed_duty_equivalent_27C_Q20_points_only",
                  direct_failed=direct["failed"], warning="SBVM471 header mentions TLV713; check before hardware")
    parts = [*project["architecture"]["ldos"], "CSD13380F3"]
    report = dict(source=project, direct=direct, trace_file=trace_file, columns=["time_us", *buck.COLUMNS[1:]],
                  startup_columns=["time_us", *solver.START_COLUMNS[1:]],
                  models={p: solver.MODELS[p][2] for p in parts}, controller_verified=False,
                  cold_start_verified=False)
    if project["power"]["max_ready_us"] <= 600:
        report["rejected_buck"] = dict(part="TPS62901", typical_delay_us=600,
                                       reason="startup_delay_only")
    report["models"]["TLV9062IDR"] = ti.MODELS["TLV9062IDR"][2]
    try:
        exe, result["ngspice"] = ti.solver(deadline, engine_version)
        with gzip.open(target/trace_file, "xt", compresslevel=1, encoding="ascii") as stream:
            copy, row = search(project, exe, deadline, roots, report, stream)
        ti.remaining(deadline)
        selected = {k: round(row[k], 6) for k in ("margin_c", "ldo_tj_c", "buck_tj_c", "rail_pp_mv",
                    "intermediate_pp_mv", "buck_pp_mv", "after_lsb", "boundary_lsb", "peak_il_ma")}
        selected.update(ldo=row["regulator"], buck="TPS62290", supply_v=project["power"]["supply_v"],
                        filter_id=row["stage"]["filter_id"], target_v=row["stage"]["target_v"],
                        damping_ohm=row["stage"]["damping_ohm"])
        # No controller or startup guarantee. Never emit a hardware-approved design.
        path = target/"candidate-project.json"
        path.write_text(json.dumps(copy, indent=2, allow_nan=False), encoding="utf8")
        result.update(verdict="partial", steady_state_passed=True, selected=selected, candidate=str(path),
                      startup=row["startup"]["summary"])
    except ti.Unverified as err:
        result["reason"] = str(err)
        if str(err) == "no_feasible_candidate":
            result["verdict"] = "rejected"
    result["evaluated"] = len(report.get("trials", []))
    (target/"evidence.json").write_text(json.dumps(dict(report, result=result), indent=2, allow_nan=False),
                                        encoding="utf8")
    return result
