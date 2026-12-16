"""Fixed-duty synchronous buck fixture. The regulator controller is not modeled."""
from __future__ import annotations

import json
import math

from . import power_reliability as power
from . import rail_sar_solver as solver
from . import ti_dual as ti
from .rail_sar_metrics import Trace, assess, measure

COLUMNS = [*solver.POWER_COLUMNS, "v(bus)", "i(vind)", "v(vbuck)", "v(gate)"]


def ldo(part):
    return solver.REGULATORS[part].replace(" rail ", " out ")


def stage(c):
    """Initialize at the ideal average duty, then switch both power paths."""
    spec = c["stage"]
    hz = spec["mhz"]*1e6
    period = 1e9/hz
    duty = spec["target_v"]/c["source_v"]
    # Edge midpoints define duty. Phase is a fraction of a switching period.
    high_first = spec["phase"] == .5
    on = 1-duty if high_first else duty
    delay = (1-on)*period/2-1
    return f"""Vs src 0 {c['source_v']}
Rsrc src bus {c['power']['source_ohm']}
Cinput bus 0 4.7u
Vpwm pwm 0 PULSE({int(high_first)} {int(not high_first)} {delay}n 2n 2n {period*on-2}n {period}n)
Bgate gate 0 V=time<1p?{duty}:V(pwm)
Bdraw bus 0 I=V(gate)*I(Vind)
Bsw sw 0 V=V(bus)*V(gate)
Rfet sw sense 0.24
Vind sense coil 0
Lfilter coil dcr {spec['inductor_uh']}u
Rcoil dcr vbuck 0.06
Resr vbuck bulk 0.01
Cbulk bulk 0 {spec['bulk_uf']}u
Rdivider vbuck 0 {spec['upper_ohm']+10000}
Rdamp vbuck damp {spec['damping_ohm']}
Rpath damp path {spec['path_mohm']}m
Lpath path vin {spec['path_nh']}n
Cin vin 0 1u
Xld {ldo(c['regulator'])}
Vsen out rail 0"""


def simulate(c, models, exe, deadline, pre, fine):
    base = solver.fixture(c, pre)
    net = base.replace(solver.supply(c), stage(c), 1) + "\n".join(models)
    return solver._transient(exe, deadline, net, COLUMNS, .0025 if fine else .005, 30)


def metrics(c, wave):
    period = 1/c["stage"]["mhz"]
    rows = list(wave.window(30-9*period, 30))

    edges = []
    for a, b in zip(rows, rows[1:]):
        if a[14] < .5 <= b[14]:
            edges.append(a[0]+(b[0]-a[0])*(.5-a[14])/(b[14]-a[14]))
    if len(edges) != 9 or any(not math.isclose(b-a, period, rel_tol=.005)
                              for a, b in zip(edges, edges[1:])):
        raise ti.Unverified("buck_trace_frequency")

    def pp(index):
        series = [x[index] for x in rows]
        return 1000*(max(series)-min(series))

    if (min(x[14] for x in rows) > .01 or max(x[14] for x in rows) < .99
            or any(abs(x[11]-c["source_v"]-c["power"]["source_ohm"]*x[10]) > .0001 for x in wave.rows)
            or not 0 < wave.at(9)[9] < .5):
        raise ti.Unverified("buck_trace_mismatch")
    return dict(intermediate_pp_mv=pp(8), buck_pp_mv=pp(13), rail_pp_mv=pp(1),
                min_vin=min(x[8] for x in wave.rows), peak_il_ma=1000*max(abs(x[12]) for x in wave.rows),
                path_peak_mv=1000*max(abs(x[13]-x[8]) for x in wave.rows))


def evaluate(c, models, exe, deadline, stream, fine):
    def run(pre):
        rows = simulate(c, models, exe, deadline, pre, fine)
        json.dump(dict(phase="switching", stage=c["stage"], regulator=c["regulator"],
                       source_v=c["source_v"], input_v=c["input_v"], preload=pre,
                       load_ohm=c["load_ohm"], cout_uf=c["cout_uf"],
                       fine=fine, rows=rows), stream, allow_nan=False, separators=(",", ":"))
        stream.write("\n")
        ti.remaining(deadline)
        return Trace(rows)
    ref = run(None)
    runs = {}
    for pre in ("low", "high"):
        wave = run(pre)
        sample = measure(c, ref, wave, pre)
        sample["switching"] = metrics(c, wave)
        runs[pre] = sample
    return assess(c, runs)

def startup(project, row, model, exe, deadline, stream):
    # TPS62290: t95 = 500 us, t5..95 = 250 us. Approximate a linear
    # intermediate rail. Include the host ramp separately from the LDO test.
    p, stage = project["power"], row["stage"]
    ramp = 250/.9
    delay = 500-.95*ramp
    resistance = stage["damping_ohm"] + stage["path_mohm"]/1000
    c = dict(project, source_v=stage["target_v"], regulator=row["regulator"],
             power=dict(p, ramp_us=ramp, source_ohm=resistance))
    source = solver.supply(c, startup=True).replace("vin vin out 0 TLV73333P_TRANS", ldo(c["regulator"]))
    net = f"""{source}
Cout rail 0 {c['cout_uf']}u
Ridle rail 0 300
.temp 27
.options reltol=1e-3
{model}"""
    rows = solver._transient(exe, deadline, net, solver.START_COLUMNS, .125, 2000)
    m = power.startup_metrics(c, rows)
    json.dump(dict(phase="startup_envelope", stage=stage, regulator=row["regulator"], rows=rows),
              stream, allow_nan=False, separators=(",", ":"))
    stream.write("\n")
    # EN is tied to VIN. Also report a typical 1.95 V UVLO crossing estimate
    # without interpreting that typical threshold as a guaranteed limit.
    uvlo = [] if m["ready_us"] is None else [
        round(p["ramp_us"]*1.95/v+delay+m["ready_us"], 3) for v in reversed(p["supply_v"])]
    ready = None if m["ready_us"] is None else p["ramp_us"]+delay+m["ready_us"]
    charge_a = stage["bulk_uf"]*c["source_v"]/ramp
    host_a = 4.7*p["supply_v"][1]/p["ramp_us"]
    eta = project["architecture"]["min_efficiency_pct"]/100
    peak = max(host_a, (charge_a+m["inrush_ma"]/1000)*c["source_v"]/(eta*p["supply_v"][0]))
    failed = []
    if ready is None or ready > p["max_ready_us"]:
        failed.append("ready_us")
    if 1000*peak > p["max_inrush_ma"]:
        failed.append("inrush_ma")
    if m["startup_overshoot_mv"] > p["max_startup_overshoot_mv"]:
        failed.append("startup_overshoot_mv")
    return dict(summary=dict(estimated_ready_us=round(ready, 3) if ready is not None else None,
                             estimated_inrush_ma=round(1000*peak, 3), failed=failed,
                             uvlo_ready_us=uvlo, controller_verified=False), ldo=m, delay_us=delay, ramp_us=ramp)
