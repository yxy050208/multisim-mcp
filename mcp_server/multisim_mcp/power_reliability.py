"""Power-on and loaded-rail screens for a locked TLV73333P + MCP3202 design."""
from __future__ import annotations

import json
import math

from . import rail_sar as rail
from . import rail_sar_solver as solver
from . import sar_calibration as cal
from .opamp_substitution import _numbers
from .ti_dual import Unverified, remaining

# TLV733P DBV, SBVS235C sections 6.4/6.5. CSD13380F3 minimum Cu, section 5.2.
LDO_THETA = 228.4
FET_THETA = 255.
DROPOUT_V = .270
BOUNDS = dict(source_ohm=(.01, 1), ramp_us=(20, 1000), ambient_c=(-20, 100),
              max_inrush_ma=(1, 1500), max_ready_us=(10, 1900),
              max_startup_overshoot_mv=(.1, 300), min_headroom_mv=(0, 1500),
              max_junction_c=(25, 125))


def validate(project):
    base = dict(project)
    cfg = base.pop("power", None)
    base.pop("thermal", None)
    if base.get("kind") != "rail-sar-v3" or base.get("regulator") != "TLV73333PDBVR":
        raise ValueError("电源复核仅支持 TLV73333PDBVR。")
    cal.validate(dict(base, kind="rail-sar-v2"))
    if "correction" not in base["calibration"]:
        raise ValueError("请先锁定 v2 的校准系数。")
    if not isinstance(cfg, dict) or cfg.keys() != BOUNDS.keys() | {"supply_v", "ramp_options_us", "cout_options_uf"}:
        raise ValueError("请核对 power 字段。")
    _numbers({k: cfg[k] for k in BOUNDS}, BOUNDS)
    if not isinstance(cfg["supply_v"], list) or len(cfg["supply_v"]) != 2:
        raise ValueError("需要低、高两档电源电压。")
    for v in cfg["supply_v"]:
        _numbers({"v": v}, {"v": (3.6, 5.5)})
    if cfg["supply_v"][0] >= cfg["supply_v"][1]:
        raise ValueError("电源电压须递增。")
    for key, initial, bounds in (("ramp_options_us", cfg["ramp_us"], BOUNDS["ramp_us"]),
                                 ("cout_options_uf", base["cout_uf"], rail.BOUNDS["cout_uf"])):
        if not isinstance(cfg[key], list) or len(cfg[key]) > 2:
            raise ValueError(key)
        for n in cfg[key]:
            _numbers({key: n}, {key: bounds})
        if len(set([initial, *cfg[key]])) != len(cfg[key])+1:
            raise ValueError("候选参数重复。")
    if (1+len(cfg["ramp_options_us"]))*(1+len(cfg["cout_options_uf"])) > 6:
        raise ValueError("最多六种上电组合。")
    if "thermal" in project:
        from . import thermal_design

        thermal_design.validate(project)


def describe(report):
    report.update(columns=["time_us", *solver.POWER_COLUMNS[1:]],
                  startup_columns=["time_us", *solver.START_COLUMNS[1:]],
                  startup_step_us=[.25, .125], startup_idle_ohm=300, cin_uf=1,
                  dropout_budget_v=DROPOUT_V, theta_ja_c_per_w=dict(ldo=LDO_THETA, fet=FET_THETA),
                  thermal_basis="27 C waveforms, LDO sustained on + 0.1 mA allowance, FET one pulse per frame",
                  thermal_transient_verified=False)


def integrate(rows, value):
    # Time axis is in microseconds. A.us = uC, W.us = uJ.
    it = iter(rows)
    previous = next(it)
    y = value(previous)
    total = 0.
    for row in it:
        z = value(row)
        total += (z+y)*(row[0]-previous[0])*.5
        previous, y = row, z
    return total


def startup_metrics(config, rows):
    cfg = config["power"]
    last = rows[-1]
    charge = integrate(rows, lambda x: x[3]-x[2]/300)
    expected = config["cout_uf"]*(last[2]-rows[0][2])
    # The source resistor is an independent check on the sign, scale and
    # identity of the inrush trace (SPICE defines I(Vs) into the supply).
    for t, vin, _, _, current in rows:
        drive = config["source_v"] * min(1., max(0., (t-1)/cfg["ramp_us"]))
        if abs(vin-drive-cfg["source_ohm"]*current) > .0001:
            raise Unverified("wrong_startup_source")
    if (abs(rows[0][2]) > .01 or abs(last[1]-config["source_v"]) > .05
            or not math.isclose(charge, expected, rel_tol=.02, abs_tol=.01)
            or max(-r[4] for r in rows) <= 0):
        raise Unverified("startup_source_or_charge_balance")
    band = config["limits"]["max_static_mv"]/1000
    last_bad = max((i for i, row in enumerate(rows) if abs(row[2]-3.3) > band), default=-1)
    ready = rows[last_bad+1][0]-1 if last_bad < len(rows)-1 else None
    if ready is not None and ready > 1900:
        ready = None
    return dict(source_v=config["source_v"], inrush_ma=1000*max(-r[4] for r in rows),
                output_peak_ma=1000*max(r[3] for r in rows), ready_us=ready, charge_uc=charge,
                startup_overshoot_mv=1000*max(0., max(r[2] for r in rows)-3.3))


def stress(config, wave):
    # Use one complete pulse. Do not add the v1 edge windows again.
    on = wave.at(9)
    if any(abs(r[8]-config["source_v"]-config["power"]["source_ohm"]*r[10]) > .0001
           for r in wave.rows):
        raise Unverified("wrong_running_source")
    if not 0 < on[9] < .5 or abs(on[9]-on[5]-on[1]/330) > .01:
        raise Unverified("unexpected_loaded_current")
    rate = cal.frame_rate(config)
    period = 1000/rate

    def pulse_energy(v, i):
        # Align the integration to a frame. After the captured off state
        # only its residual terminal power persists until the next frame.
        last = wave.rows[-1]
        window = wave.window(0, period) if period < last[0] else wave.rows
        idle = max(0., period-last[0])*last[v]*last[i]
        return 1000*(integrate(window, lambda r: r[v]*r[i])+idle)

    drain = pulse_energy(4, 5)
    gate = pulse_energy(6, 7)
    plateau = 1000*integrate(wave.window(2.25, 10.02), lambda r: r[4]*r[5])
    if not drain >= plateau > 0 or gate < 0:
        raise Unverified("nonphysical_pulse_energy")
    ambient = config["power"]["ambient_c"]
    fet_mw = (drain+gate)*rate/1000
    # Input at the LDO pin, measured output current, explicit ground-current budget.
    ldo_mw = 1000*(on[8]-on[1])*on[9] + .1*on[8]
    return dict(headroom_mv=1000*(min(r[8] for r in wave.rows)-3.3-DROPOUT_V),
                loaded_ma=1000*on[9], peak_ldo_ma=1000*max(r[9] for r in wave.rows),
                drain_nj=drain, plateau_nj=plateau, gate_nj=gate, fet_mw=fet_mw,
                ldo_sustained_mw=ldo_mw, fet_tj_c=ambient+fet_mw*FET_THETA/1000,
                ldo_tj_c=ambient+ldo_mw*LDO_THETA/1000)


def _start(config, exe, deadline, roots, stream, fine=False):
    cfg = config["power"]
    model = solver.library(config["regulator"], roots[0])
    starts = []
    for v in cfg["supply_v"]:
        c = dict(config, source_v=v)
        rows = solver.startup(exe, deadline, c, model, fine=fine)
        starts.append(startup_metrics(c, rows))
        json.dump(dict(phase="startup", source_v=v, ramp_us=cfg["ramp_us"], cout_uf=c["cout_uf"],
                       fine=fine, rows=rows), stream, allow_nan=False, separators=(",", ":"))
        stream.write("\n")
        remaining(deadline)
    row = dict(ramp_us=cfg["ramp_us"], cout_uf=config["cout_uf"], starts=starts, failed=[])
    for k in ("inrush_ma", "ready_us", "startup_overshoot_mv"):
        values = [item[k] for item in starts]
        row[k] = None if None in values else max(values)
        if row[k] is None or row[k] > cfg["max_"+k]:
            row["failed"].append(k)
    return row


def _loaded(row, config, exe, deadline, roots, stream, fine=False):
    def run(c):
        point, = rail.evaluate(c, exe, deadline, roots, stream, fine=fine)
        return point

    cfg = config["power"]
    row["corners"] = []
    powers = []
    for v in cfg["supply_v"]:
        corner = cal.qualify(dict(config, source_v=v), run)
        corner["source_v"] = v
        row["corners"].append(corner)
        powers.extend(s["power"] for p in corner["points"] for s in p["runs"].values())
        for reason in corner["failed"]:
            if reason not in row["failed"]:
                row["failed"].append(reason)
    for key in powers[0]:
        row[key] = (min if key == "headroom_mv" else max)(x[key] for x in powers)
    if row["headroom_mv"] < cfg["min_headroom_mv"]:
        row["failed"].append("headroom_mv")
    if row["peak_ldo_ma"] > 300:
        row["failed"].append("running_current")
    for k in ("ldo_tj_c", "fet_tj_c"):
        if row[k] > cfg["max_junction_c"]:
            row["failed"].append(k)
    if not row["failed"]:
        row["after_lsb"] = max(c["after_lsb"] for c in row["corners"])


def consistent(best, replay):
    if replay["failed"]:
        return False
    for a, b in zip(best["starts"], replay["starts"], strict=True):
        for key in a:
            if not math.isclose(a[key], b[key], rel_tol=.03, abs_tol=.3):
                return False
    for a, b in zip(best["corners"], replay["corners"], strict=True):
        if a["source_v"] != b["source_v"] or not cal.consistent(a, b):
            return False
        for x, y in zip(a["points"], b["points"], strict=True):
            for pre in cal.PRELOADS:
                first, second = x["runs"][pre]["power"], y["runs"][pre]["power"]
                if any(not math.isclose(first[k], second[k], rel_tol=.05, abs_tol=.001) for k in first):
                    return False
    return True


def brief(row):
    values = ("ramp_us", "cout_uf", "inrush_ma", "ready_us", "startup_overshoot_mv",
              "headroom_mv", "ldo_tj_c", "fet_tj_c", "fet_mw", "after_lsb")
    return dict(failed=row["failed"], **{k: round(row[k], 6) if row[k] is not None else None
                                        for k in values if k in row})


def search(project, exe, deadline, roots, report, stream):
    cfg = project["power"]
    pending = []
    for cap in [project["cout_uf"], *cfg["cout_options_uf"]]:
        for ramp in [cfg["ramp_us"], *cfg["ramp_options_us"]]:
            fixed = dict(cfg, ramp_us=ramp, ramp_options_us=[], cout_options_uf=[])
            candidate = dict(project, power=fixed, cout_uf=cap)
            row = _start(candidate, exe, deadline, roots, stream)
            report["trials"].append(row)
            if not row["failed"]:
                pending.append((row, candidate))
    # Shortest worst-case start first. Slower starts cannot outrank a passing choice.
    pending.sort(key=lambda pair: (pair[0]["ready_us"], pair[0]["inrush_ma"]))
    rejected_caps = set()
    for best, candidate in pending:
        if best["cout_uf"] in rejected_caps:
            best["load_status"] = "same_cap_failed"
            best["failed"].append("same_cap_failed")
            continue
        _loaded(best, candidate, exe, deadline, roots, stream)
        if best["failed"]:
            rejected_caps.add(best["cout_uf"])
            continue
        for other, _ in pending:
            if "corners" not in other and "load_status" not in other:
                other["load_status"] = "not_evaluated_slower_start"
        payload = json.dumps(candidate, indent=2, allow_nan=False)
        copy = json.loads(payload)
        validate(copy)
        replay = _start(copy, exe, deadline, roots, stream, fine=True)
        report["replay"] = replay
        if not replay["failed"]:
            _loaded(replay, copy, exe, deadline, roots, stream, fine=True)
        if not consistent(best, replay):
            raise Unverified("replay_disagreement")
        return payload
    raise Unverified("no_feasible_candidate")
