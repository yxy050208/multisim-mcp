"""Choose only authorized external supplies for a fixed, calibrated DBV design."""
from __future__ import annotations

import json

from . import power_reliability as power
from . import rail_sar as rail
from . import sar_calibration as cal
from .opamp_substitution import _numbers
from .ti_dual import Unverified

BOUNDS = dict(max_ambient_c=(-20, 100), min_margin_c=(0, 50), theta_scale=(1, 3),
              extra_load_ma=(0, 100), load_tolerance_pct=(0, 10), cout_tolerance_pct=(0, 30))


def validate(project):
    cfg, base = project["thermal"], project["power"]
    if not isinstance(cfg, dict) or cfg.keys() != BOUNDS.keys() | {"supply_options_v"}:
        raise ValueError("请核对 thermal 字段。")
    _numbers({k: cfg[k] for k in BOUNDS}, BOUNDS)
    if cfg["max_ambient_c"] < base["ambient_c"] or base["ramp_options_us"] or base["cout_options_uf"]:
        raise ValueError("最高环境温度不得低于标称值，先锁定上电斜率和输出电容。")
    options = cfg["supply_options_v"]
    if not isinstance(options, list) or len(options) > 3:
        raise ValueError("最多三组外部供电候选。")
    seen = [base["supply_v"]]
    for pair in options:
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError("每组需提供供电上下限。")
        for v in pair:
            _numbers({"v": v}, {"v": (3.6, 5.5)})
        if pair[0] >= pair[1] or pair in seen:
            raise ValueError("供电上下限应递增，候选不得重复。")
        seen.append(pair)


def screen(project, pair):
    cfg, base = project["thermal"], project["power"]
    # SBVS235C DBV. Stack accuracy, line and load allowances conservatively.
    span = 3.3*.014 + .002 + .025
    high = 3.3+span
    tol = 1-cfg["load_tolerance_pct"]/100
    current = high*(1/330+1/project["load_ohm"])/tol + cfg["extra_load_ma"]/1000
    loss = (pair[1]-(3.3-span))*current + pair[1]*.0001
    theta = power.LDO_THETA*cfg["theta_scale"]
    tj = cfg["max_ambient_c"] + theta*loss
    margin = base["max_junction_c"]-tj
    headroom = 1000*(pair[0]-(current+.0001)*base["source_ohm"]-high-power.DROPOUT_V)
    allowed = base["max_junction_c"]-cfg["min_margin_c"]
    failed = []
    if margin < cfg["min_margin_c"]:
        failed.append("thermal_margin")
    if headroom < base["min_headroom_mv"]:
        failed.append("headroom_mv")
    if current > .300:
        failed.append("continuous_current")
    return dict(supply_v=pair, failed=failed, headroom_mv=headroom, margin_c=margin,
                tj_c=tj, current_ma=current*1000, dissipation_mw=loss*1000,
                load_w=high**2/(tol*project["load_ohm"]), theta_c_w=theta,
                max_theta_c_w=(allowed-cfg["max_ambient_c"])/loss,
                max_ambient_c=allowed-theta*loss)


def _boundary(point):
    return min(abs((4096*s["held_v"]/s["rail_sample_v"]) % 1 - .5)
               for s in point["runs"].values())


def _stress(project, replay, exe, deadline, roots, stream, record):
    # Recheck the stimulus nearest a code transition at each rail endpoint.
    cfg, base, adc = project["thermal"], project["power"], project["calibration"]
    record["stress"] = []
    tol = cfg["cout_tolerance_pct"]/100
    for scale in sorted({1-tol, 1+tol}):
        trial = dict(project, cout_uf=project["cout_uf"]*scale,
                     load_ohm=project["load_ohm"]*(1-cfg["load_tolerance_pct"]/100))
        row = power._start(trial, exe, deadline, roots, stream, fine=True)
        record["stress"].append(row)
        row.update(load_ohm=trial["load_ohm"], points=[])
        if row["failed"]:
            return False
        for corner in replay["corners"]:
            closest = min(corner["points"], key=_boundary)
            v = closest["input_v"]
            test = dict(trial, source_v=corner["source_v"], input_v=v)
            point, = rail.evaluate(test, exe, deadline, roots, stream, fine=True)
            row["points"].append(point)
            point.update(input_v=v, source_v=test["source_v"], boundary_lsb=_boundary(point))
            for sample in point["runs"].values():
                code = cal.raw_code(sample)
                error = abs(cal.correct(code, adc["correction"])-cal.ideal(v))
                sample.update(raw_code=code, residual_lsb=error)
                stress = sample["power"]
                if error > adc["max_error_lsb"]:
                    point["failed"].append("absolute_error")
                if stress["headroom_mv"] < base["min_headroom_mv"] or stress["peak_ldo_ma"] > 300:
                    point["failed"].append("supply_stress")
            row["failed"] = sorted(set(row["failed"]+point["failed"]))
        if row["failed"]:
            return False
    return True


def search(project, exe, deadline, roots, report, stream):
    base, cfg = project["power"], project["thermal"]
    rows = [screen(project, v) for v in [base["supply_v"], *cfg["supply_options_v"]]]
    report.update(thermal_scope="DBV sustained bound, not hot SPICE or PCB thermal analysis")
    report["trials"].extend(rows)
    for row in sorted(rows, key=lambda x: -x["margin_c"]):
        if row["failed"]:
            continue
        fixed = dict(project, power=dict(base, supply_v=row["supply_v"]),
                     thermal=dict(cfg, supply_options_v=[]))
        checks = row["electrical"] = dict(trials=[])
        try:
            payload = power.search(fixed, exe, deadline, roots, checks, stream)
        except Unverified as error:
            if str(error) != "no_feasible_candidate":
                raise
            row["failed"].append("electrical")
            continue
        replay = checks["replay"]
        if not _stress(json.loads(payload), replay, exe, deadline, roots, stream, row):
            row["failed"].append("tolerance_stress")
            continue
        checks.pop("replay")
        row["selected"] = True
        points = [p for corner in replay["corners"] for p in corner["points"]]
        points.extend(p for stress in row["stress"] for p in stress["points"])
        replay["min_code_boundary_lsb"] = min(map(_boundary, points))
        replay["max_stress_inrush_ma"] = max(x["inrush_ma"] for x in row["stress"])
        for other in rows:
            if "electrical" not in other and not other["failed"]:
                other["load_status"] = "not_tested_lower_rank"
        report["replay"] = dict(replay, **{k: row[k] for k in ("supply_v", "margin_c", "tj_c")})
        return payload
    raise Unverified("no_feasible_candidate")


def brief(row):
    detail = {k: round(row[k], 6) for k in ("min_code_boundary_lsb", "max_stress_inrush_ma") if k in row}
    return dict(power.brief(row), **detail, supply_v=row["supply_v"], margin_c=round(row["margin_c"], 3),
                bound_tj_c=round(row["tj_c"], 3))
