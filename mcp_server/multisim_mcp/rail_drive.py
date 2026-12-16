"""Fixed C4 electrical study. C3 artwork plus explicit, unplaced load-side components."""
from __future__ import annotations

import gzip
import json
import math
import os
import time

from . import rail_plane as plane
from .rail_sar_metrics import Trace

m = plane.m
cal = m.closed.cal
Unverified = m.ti.Unverified
FIXED = dict(kind="rail-sar-v9", revision="C4", max_pulse_mv=10, max_energy_nj=2,
             max_adc_lsb=.5, max_ready_us=500, max_inrush_ma=300)
SUPPLIES = ((4.75, 65), (5., 27), (5.25, 65))


def replace(net, key, text):
    if net.count(key) != 1:
        raise Unverified("drive_fixture_changed")
    return net.replace(key, text)


def driven(p, board, libs, corner, gate, step=35, esl=.2):
    if gate not in (120, 160) or esl not in (.2, .25, .3):
        raise ValueError("Unknown C4 load fixture")
    net = plane.circuit(p, board, libs[2], libs[3], "", corner, step)
    scale = m.factors(*corner[1:])["capacitance_scale"]
    a = board["pins"]["R7.1"]["pad"]
    b = board["pins"]["Q1.2"]["pad"]
    net = replace(net, "Rg cmd gate 1500", f"Rg cmd gate {gate}")
    return replace(net, "Vgate cmd", f"Cbank {a} {b} {.47*scale}u Rser=7m Lser={esl}n\n"
                   "Cdamp rail 0 10n Rser=2 Lser=.5n\nVgate cmd")


def architecture_net(p, board, libs, volts, temp, buck):
    # Identical ramp, host, light load and sustained load. Isolate the supply
    # architecture from the pulse fixture. Reuse the checked precharge front end.
    net = plane.circuit(p, board, libs[2], libs[3], "", (volts, temp, 0))
    if buck:
        source = m.circuit(p, "", libs[2], m.rank()[0], (volts, temp, 0), clamp_c=None)
        stage = source[source.index("Xb 0"):source.index("C1 vin 0")]
        net = replace(net, "Rtop bus adj 56.2k", "Rtop bus adj 68.1k")
        net = net[:net.index("Lfeed ")] + stage + ".lib LTC3601.sub\n" + net[net.index("C1 vin 0"):]
    # Reuse the LT reader's column contract. adc = final output, gate = input
    # current to the final LDO (V/A), ds = LDO output current (V/A).
    net = replace(net, "Xld rail nca 0 vin ncb vin", "Vsense vin vi 0\nXld vo nca 0 vi ncb vi")
    return net[:net.index("Lgrid0")] + """Vsen vo rail 0
Hgate gate 0 Vsense 1
Hds ds 0 Vsen 1
Eadc adc 0 rail 0 1
Esink sink 0 rail 0 1
Cload rail 0 3.87u Rser=.012 Lser=.6n
Ridle rail 0 300
Iload rail 0 PULSE(0 .1 622u 100n 100n 1m 2m)
""" + net[net.index(".save "):].replace("650u 0", "780u 0")


def calibration(p, rows, amps, ng, deadline):
    # Only low-preload calibration stimuli at the first supply endpoint
    # contribute to the coefficients. Validation never feeds back into fit.
    source = m.closed.rail_source([[x[0], 0, 0, x[1]] for x in rows], .5)
    references = []
    for center in p["calibration"]["reference_v"]:
        samples = []
        for i in range(16):
            value = center+(2*i-15)/32*3.3/(4*4096)
            c = dict(p, input_v=value, source_v=4.75)
            wave = m.closed.sample_trace(c, source, amps, ng, deadline, True, "low")
            _, end = m.solver.acquisition(c)
            _, rail, _, held, *_ = wave.at(end)
            code = cal.raw_code(dict(rail_sample_v=rail, held_v=held))
            samples.append(dict(input_v=value, held_v=held, rail_sample_v=rail, raw=code))
        codes = [x["raw"] for x in samples]
        if codes != sorted(codes) or codes[-1]-codes[0] > 1:
            raise Unverified("drive_reference_nonmonotone")
        references.append(dict(input_v=center, mean_code=sum(codes)/16, samples=samples))
    return dict(references=references, correction=cal.fit(references))


def config(p, gate):
    return dict(p, kind="rail-sar-v9", isolation_ohm=105, gate_ohm=gate, cout_uf=2.2,
                calibration=dict(p["calibration"]))


def average(trace, start, end, value):
    wave = list(trace.window(start, end))
    return sum((value(x)+value(y))*(y[0]-x[0]) for x, y in zip(wave, wave[1:]))/(2*(end-start))


def operating_point(rows, volts, temp, buck):
    if (not rows or any(len(x) != len(plane.COLUMNS) or not all(map(math.isfinite, x)) for x in rows)
            or rows[0][0] != 0 or abs(rows[-1][0]-780) > 1e-6
            or any(not 0 < b[0]-a[0] <= .0351 for a, b in zip(rows, rows[1:]))):
        raise Unverified("drive_supply_axis")
    if (abs(rows[0][6]) > .01 or any(abs(x[8]-.2*x[10]-volts*min(1, max(0, (x[0]-1)/100))) > .0001
                                      or abs(x[3]-x[11]) > .0001 for x in rows)):
        raise Unverified("drive_supply_probe")
    rows[-1][0] = 780.
    tr = Trace(rows)
    last = max(i for i, x in enumerate(rows) if x[0] < 620 and abs(x[6]-3.3) > .010)
    ready = rows[last+1][0]-1 if rows[last+1][0] < 620 else None

    def pin(x):
        return -volts*x[10]

    first = average(tr, 740, 760, pin)
    second = average(tr, 760, 780, pin)
    watts = (first+second)/2
    useful = average(tr, 740, 780, lambda x: x[6]*(x[6]/300+.1))
    ldo = average(tr, 740, 780, lambda x: x[9]*x[5]-x[6]*x[11])
    current = average(tr, 740, 780, lambda x: x[11])
    if not (0 < useful < watts and 0 < ldo < watts-useful and .108 < current < .114):
        raise Unverified("drive_supply_balance")
    # Conservative envelope: attribute all non-LDO losses (including input
    # resistance and precharge) to the hottest upstream package separately.
    upstream = watts-useful-ldo
    theta = 67.8 if buck else 31
    junction = temp+1.2*max(170*ldo, theta*upstream)
    peak = -1000*min(x[10] for x in rows)
    drift = abs(first-second)/watts*100
    failed = []
    if drift > 3:
        failed.append("power_not_settled")
    if ready is None or ready > 500:
        failed.append("ready_us")
    if peak > 300:
        failed.append("inrush_ma")
    if junction > 100:
        failed.append("thermal_margin")
    if max(abs(x[6]-3.3) for x in tr.window(740, 780)) > .01:
        failed.append("regulation")
    return dict(architecture="buck_ldo" if buck else "linear", volts=volts, temperature_c=temp,
                ready_us=ready, inrush_ma=peak, efficiency_pct=100*useful/watts,
                input_mw=watts*1000, output_mw=useful*1000, power_drift_pct=drift,
                ldo_loss_mw=ldo*1000, upstream_loss_mw=upstream*1000, junction_bound_c=junction,
                margin_c=110-junction, failed=failed)


def select(points):
    required = [(name, v, t) for name in ("linear", "buck_ldo") for v, t in SUPPLIES]
    if [(x["architecture"], x["volts"], x["temperature_c"]) for x in points] != required:
        raise Unverified("drive_supply_matrix")
    ranking = []
    for name in ("linear", "buck_ldo"):
        rows = [x for x in points if x["architecture"] == name]
        ready = [x["ready_us"] for x in rows]
        ranking.append(dict(architecture=name, failed=sorted({k for x in rows for k in x["failed"]}),
                            min_efficiency_pct=round(min(x["efficiency_pct"] for x in rows), 4),
                            min_margin_c=round(min(x["margin_c"] for x in rows), 4),
                            max_ready_us=None if None in ready else round(max(ready), 4)))
    passed = [x for x in ranking if not x["failed"]]
    best = max(passed, key=lambda x: (x["min_efficiency_pct"], x["min_margin_c"], -x["max_ready_us"]),
               default=None)
    return dict(candidate=best["architecture"] if best else None, ranking=ranking)


REFINED = ((4.75, 65, -1), (5.25, 65, 1), (5.25, 0, 1), (5.25, 0, -1))
HOLDOUT = (.55, .333, .334443)


def store_wave(target, name, rows):
    with gzip.open(target/name, "xt", compresslevel=1, encoding="ascii") as stream:
        json.dump(rows, stream, separators=(",", ":"), allow_nan=False)
    return name


def pulse(p, boards, libs, key, gate, target, deadline, *, fine=False, esl=.2):
    pitch, step = (6, 17.5) if fine else (8, 35)
    net = driven(p, boards[str(pitch)], libs, key, gate, step, esl)
    rows = plane.solve(libs, net, deadline)
    point = plane.measure(rows, key, step)
    if point["pulse_error_mv"] > 10:
        point["failed"].append("pulse_error_mv")
    if point["extended_energy_nj"] > 2:
        point["failed"].append("extended_energy_nj")
    name = f"pulse-{gate}-{pitch}-{esl}-{key[0]}-{key[1]}-{key[2]}.json.gz"
    point.update(gate_ohm=gate, pitch_mm=pitch, bank_nh=esl, trace=store_wave(target, name, rows))
    return point, rows


def choose_gate(trials):
    if [c["gate_ohm"] for c in trials] != [120, 160]:
        raise Unverified("drive_gate_matrix")
    valid = [c for c in trials if not c["failed"] and not c["cold_guard"]["failed"]]
    if not valid:
        raise Unverified("drive_no_gate_candidate")
    return min(valid, key=lambda c: (c["extended_energy_nj"], c["pulse_error_mv"]))["gate_ohm"]


def adc_summary(report):
    fit = report["calibration"]
    if len(fit["references"]) != 2 or cal.fit(fit["references"]) != fit["correction"]:
        raise Unverified("drive_missing_calibration")
    centers = tuple(x["input_v"] for x in fit["references"])
    if centers != (.12, .64) or any(len(x["samples"]) != 16 for x in fit["references"]):
        raise Unverified("drive_reference_matrix")
    assessed = []
    for case in report["cases"]:
        if case["temperature_c"] != 27:
            continue
        expected = [(fine, v) for fine in (False, True) for v in centers+HOLDOUT]
        if [(pt["fine"], pt["input_v"]) for pt in case["sampling"]] != expected:
            raise Unverified("drive_holdout_matrix")
        for pt in case["sampling"]:
            if set(pt["runs"]) != {"low", "high"}:
                raise Unverified("drive_preload_matrix")
            for run in pt["runs"].values():
                if pt["input_v"] in HOLDOUT:
                    error = abs(cal.correct(cal.raw_code(run), fit["correction"])-cal.ideal(pt["input_v"]))
                    if error != run["residual_lsb"]:
                        raise Unverified("drive_adc_mismatch")
                    assessed.append(error)
    if len(assessed) != 24:
        raise Unverified("drive_missing_adc")
    return max(assessed)


def summarize(report, result):
    cases, fine = report["cases"], report["refined"]
    def key(x):
        return x["volts"], x["temperature_c"], x["skew"]

    if (list(map(key, cases)) != m.CORNERS or tuple(map(key, fine)) != REFINED
            or any(x["pitch_mm"] != 8 or x["step_ns"] != 35 for x in cases)
            or any(x["pitch_mm"] != 6 or x["step_ns"] != 17.5 for x in fine)
            or any(x["bank_nh"] != .2 or x["gate_ohm"] != result["gate_ohm"] for x in cases+fine)):
        raise Unverified("drive_corner_matrix")
    delta = {k: max(abs(x[k]-cases[m.CORNERS.index(key(x))][k]) for x in fine)
             for k in ("pulse_error_mv", "edge_energy_nj", "extended_energy_nj")}
    extra = report["sensitivity"]
    if (tuple(map(key, extra)) != ((5.25, 65, 1), (5.25, 0, -1))
            or any(x["bank_nh"] != .3 or x["gate_ohm"] != result["gate_ohm"]
                   or x["pitch_mm"] != 6 or x["step_ns"] != 17.5 for x in extra)):
        raise Unverified("drive_sensitivity_matrix")
    checked = cases+fine+extra
    failed = sorted({reason for x in checked for reason in x["failed"]})
    if delta["pulse_error_mv"] > .5 or max(delta["edge_energy_nj"], delta["extended_energy_nj"]) > .1:
        failed.append("drive_refinement")
    holdout = adc_summary(report)
    if holdout > .5 and "absolute_error" not in failed:
        failed.append("absolute_error")
    comparison = select(report["power"])
    if comparison["candidate"] != "linear":
        failed.append("drive_architecture_not_validated")
    report.update(selection=comparison, refinement_delta=delta)
    worst = {k: max(x[k] for x in checked) for k in
             ("pulse_error_mv", "flat_error_mv", "edge_energy_nj", "extended_energy_nj", "inrush_ma")}
    times = [x["ready_us"] for x in checked]
    result.update(verdict="rejected" if failed else "partial", failed=failed,
                  load_screen_passed=worst["pulse_error_mv"] <= 10 and delta["pulse_error_mv"] <= .5,
                  electrical_passed=not failed, cases=len(cases), refined=len(fine),
                  holdout_lsb=round(holdout, 6), candidate=comparison["candidate"],
                  ready_us=None if None in times else round(max(times), 5),
                  **{k: round(v, 6) for k, v in worst.items()})


def verify(project, output_dir, *, timeout=600, engine_version=None, models=None):
    if not isinstance(project, dict) or project != FIXED:
        raise ValueError("请使用固定 C4 联合验收配置。")
    target = m._new_target(output_dir, timeout, maximum=600)
    deadline = time.monotonic()+timeout
    result = dict(success=False, purchase_approved=False, electrical_passed=False, verdict="unverified",
                  output_dir=str(target), warning="仅仿真。C3 铜面叠加未布板去耦，等效 0.2 nH 需实测。ADC 仅 27 °C。")
    report = dict(source=project, geometry_sha256=plane.GEOMETRY, trials=[], cases=[], refined=[],
                  sensitivity=[], power=[], pulse_columns=["time_us", *plane.COLUMNS[1:]],
                  power_columns=["time_us", "out_v", "bus_v", "out_a", "entry_v", "ldo_in_a", "rail_v",
                                 "sink_v", "term_v", "vin_v", "source_a", "sense_a"],
                  models=dict(ADP121=plane.ADP121, LT3065=m.c1.LT3065, LTC3601=m.closed.DIGEST,
                              BC817=m.c1.BC817, CSD13380F3=m.solver.MODELS["CSD13380F3"][2],
                              TLV9062=m.ti.MODELS["TLV9062IDR"][2]))
    try:
        boards, libs, p = plane.geometry(), plane.libraries(models=models), plane.source_project()
        ng, result["ngspice"] = m.ti.solver(deadline, engine_version)
        amps = libs[3]+"\n"+m.ti.load_model("TLV9062IDR", models or os.getenv("MULTISIM_MCP_TI_MODELS"))
        first = (5.25, 65, 1)
        for gate in (120, 160):
            trial, _ = pulse(p, boards, libs, first, gate, target, deadline)
            guard, _ = pulse(p, boards, libs, (5.25, 0, -1), gate, target, deadline, fine=True, esl=.3)
            trial["cold_guard"] = guard
            report["trials"].append(trial)
        result["ltspice"] = "26.1.1"
        gate = result["gate_ohm"] = choose_gate(report["trials"])
        cfg = config(p, gate)
        for corner in m.CORNERS:
            if corner == first:
                case = next(x for x in report["trials"] if x["gate_ohm"] == gate)
            else:
                case, rows = pulse(p, boards, libs, corner, gate, target, deadline)
            report["cases"].append(case)
            if corner[1] == 27:
                if corner[0] == 4.75:
                    report["calibration"] = calibration(cfg, rows, amps, ng, deadline)
                    cfg["calibration"]["correction"] = report["calibration"]["correction"]
                replay = [[x[0], 0., 0., x[1]] for x in rows]
                m.closed.replay(cfg, replay, case, amps, ng, deadline)
        for key in REFINED:
            point, _ = pulse(p, boards, libs, key, gate, target, deadline, fine=True)
            report["refined"].append(point)
        point, _ = pulse(p, boards, libs, first, gate, target, deadline, fine=True, esl=.3)
        guard = next(x["cold_guard"] for x in report["trials"] if x["gate_ohm"] == gate)
        report["sensitivity"].extend([point, guard])
        for buck in (False, True):
            for volts, temp in SUPPLIES:
                net = architecture_net(p, boards["8"], libs, volts, temp, buck)
                wave = plane.solve(libs, net, deadline, buck=buck)
                point = operating_point(wave, volts, temp, buck)
                point["trace"] = store_wave(target, f"power-{int(buck)}-{volts}-{temp}.json.gz", wave)
                report["power"].append(point)
                del wave
        m.ti.remaining(deadline)
        summarize(report, result)
    except Unverified as exc:
        result["reason"] = str(exc)
    (target/"evidence.json").write_text(json.dumps(dict(report, result=result), indent=2,
                                                   allow_nan=False), encoding="utf8")
    return result
