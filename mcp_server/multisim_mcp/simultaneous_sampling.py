"""Measure the AD7866 paired aperture, analog phase matching and interchannel feedthrough."""
from dataclasses import replace
import math
from pathlib import Path
import subprocess

from .board_revisions import save_json
from .bridge_acquisition import TI_MODEL_SHA256, interpolate, run, table
from .bridge_hardware import read_board_netlist, sha256
from .dual_acquisition import ADC_CLOCK_HZ, APERTURE_BUDGET_PS, PAIR_RATE_HZ, SIMULTANEOUS_PINS, expected_parts
from .sar_filter_matching import C_TOL, PHASE_LIMIT_NS, R_TOL, assembly, population_overrides
from .sar_reference import PIN_FUNCTIONS, split_base
from .sar_filter_response import EXTERNAL_PF, ac_sweep, circuit, qualify_filter


CS_FALL = 800e-9
PERIOD = 1 / ADC_CLOCK_HZ
COUPLING_LIMIT_DB = 20 * math.log10(.5 / 4096)


def pwl(name, node, initial, changes):
    points = [f"0 {initial}"]
    for t, value in changes:
        points.extend((f"{t-.5e-9:.15g} {initial}", f"{t+.5e-9:.15g} {value}"))
        initial = value
    return [f"V{name} {node} 0 PWL(", *["+ " + " ".join(points[i:i+6]) for i in range(0, len(points), 6)], "+ )"]


def crossings(time, values, rising):
    edges = []
    for i in range(1, len(time)):
        a, b = values[i-1:i+1]
        crossed = a < 1.65 <= b if rising else a > 1.65 >= b
        if crossed:
            edges.append(time[i-1] + (1.65-a) * (time[i]-time[i-1]) / (b-a))
    return edges


def frame_controls(adc, triggers, skew_ps):
    selects, clock, retrack = [], [], []
    for i, trigger in enumerate(triggers):
        # 40 ns also covers the maximum time until the leading output bit is driven.
        first_clock = trigger + 40e-9
        edges = [(first_clock + k*PERIOD + offset, level) for k in range(16)
                 for offset, level in ((0, 0), (PERIOD/2, 3.3))]
        selects.extend(((trigger, 0), (trigger+840e-9, 3.3)))
        clock.extend(edges)
        if i:
            retrack.append((trigger-100e-9, 0))
        # Figure 22: after falling SCLK number 13, the next rise restores tracking.
        retrack.append(edges[25])
    lines = [*pwl("cs", adc[18], 3.3, selects), *pwl("clk", adc[17], 3.3, clock),
             *pwl("retrack", "retrack", 0, retrack)]
    # Isolate the timing fixture from CS loading. Both RC delay cells respond to the same physical CS edge.
    lines.append(f"Eclock launch 0 {adc[18]} 0 1")
    for label, delay_ps in (("a", 5000), ("b", 5000+skew_ps)):
        lines.extend([f"Rdelay{label} launch edge{label} 1k",
                      f"Cdelay{label} edge{label} 0 {delay_ps / (1000*math.log(2)):.14g}p",
                      f"Ben{label} en{label} 0 V=max(V(edge{label}),V(retrack))"])
    return lines


def sample_pair(out, parts, model, exe, name, skew_ps, rising_input):
    dest = out / name
    initial, final = (.4, 2.1) if rising_input else (2.1, .4)
    stimulus = f"DC {initial} PWL(0 {initial} 40n {initial} 50n {final})"
    lines = circuit(parts, model, (stimulus, stimulus))
    adc = parts["U2"].nets
    lines.extend(frame_controls(adc, [CS_FALL], skew_ps))
    run(dest, lines, [f"save v({adc[18]}) v({adc[17]}) v(ena) v(enb) v(ha) v(hb)", "tran 100p 1.70u 0 100p",
                      f"wrdata trace.tsv v({adc[18]}) v({adc[17]}) v(ena) v(enb) v(ha) v(hb)"], exe)
    t, cs, clk, ena, enb, ha, hb = map(list, zip(*table(dest/"trace.tsv", 7)))
    if t[-1] < 1.69e-6 or any(b <= a or b-a > 101e-12 for a,b in zip(t,t[1:])):
        raise ValueError("Incomplete or nonmonotonic paired acquisition trace")
    [trigger], [release] = crossings(t, cs, False), crossings(t, cs, True)
    falls = [edge for edge in crossings(t, clk, False) if trigger < edge < release]
    rises = [edge for edge in crossings(t, clk, True) if trigger < edge < release]
    if len(falls) != 16 or len(rises) != 16 or not falls[12] < rises[12] < falls[13]:
        raise ValueError("Expected sixteen serial clocks in the paired conversion")
    held, slopes, pre, gate_times = [], [], [], []
    for gate, trace in ((ena, ha), (enb, hb)):
        [opened], [closed] = crossings(t, gate, False), crossings(t, gate, True)
        before = interpolate(t, trace, trigger-5e-9)
        slope = (before-interpolate(t, trace, trigger-25e-9))/20e-9
        value = interpolate(t, trace, trigger+40e-9)
        if (not 0 <= opened-trigger <= 10e-9 or abs(closed-rises[12]) > .2e-9
                or slope*(1 if rising_input else -1) < 5000
                or abs(value-interpolate(t, trace, trigger+500e-9)) > 1e-7
                or abs(interpolate(t, trace, closed+90e-9)-value) < .001):
            raise ValueError(f"{name}: missing track, hold or restart in the native waveform")
        held.append(value)
        slopes.append(slope)
        pre.append(before)
        gate_times.append(opened)
    # Held voltage and local slew estimate the skew independently of the timing-control traces.
    estimated = (held[1]-held[0] - (pre[1]-pre[0]))/(sum(slopes)/2) * 1e12
    measured_gate = (gate_times[1]-gate_times[0])*1e12
    if abs(measured_gate-skew_ps) > 3 or abs(estimated-measured_gate) > 30:
        raise ValueError(f"{name}: held voltages imply {estimated:.2f} ps, gate edges give {measured_gate:.2f} ps")
    return {"imposed_b_minus_a_ps": skew_ps, "gate_b_minus_a_ps": measured_gate,
            "held_b_minus_a_ps": estimated, "input_rising": rising_input, "hold_v": held, "slew_v_s": slopes,
            "clocks": len(falls), "hold_to_retrack_ns": (rises[12]-trigger)*1e9}


def sampled_step(out, parts, model, exe, driven, coupling_pf):
    # The first held pair is the baseline. Drive one connector just before the second pair.
    dest = out / (f"step-{driven}-{coupling_pf}pf" if driven is not None else "step-baseline")
    adc = parts["U2"].nets
    triggers = [CS_FALL, CS_FALL + 1 / PAIR_RATE_HZ]
    sources = ["DC 1.25"]*2
    if driven is not None:
        final = (2.25, .25)[driven]
        sources[driven] = f"DC 1.25 PWL(0 1.25 48u 1.25 48.01u {final})"
    lines = circuit(parts, model, sources, coupling_pf)
    vectors = f"v({adc[18]}) v({adc[17]}) v(ha) v(hb)"
    run(dest, [*lines, *frame_controls(adc, triggers, 0)], ["save "+vectors, "tran 5n 52u 0 5n",
                                                           "wrdata trace.tsv "+vectors], exe)
    time, cs, clk, ha, hb = map(list, zip(*table(dest/"trace.tsv", 5)))
    starts, ends = crossings(time, cs, False), crossings(time, cs, True)
    falls = crossings(time, clk, False)
    if (len(starts) != 2 or len(ends) != 2 or abs(starts[1]-starts[0]-1/PAIR_RATE_HZ) > .1e-9
            or any(sum(start < edge < end for edge in falls) != 16 for start,end in zip(starts,ends))):
        raise ValueError("Missing paired frames at the specified sample rate")
    pairs = [[interpolate(time, wave, start+100e-9) for wave in (ha,hb)] for start in starts]
    return {"pair_interval_us": (starts[1]-starts[0])*1e6, "samples_v": pairs,
            "delta_v": [b-a for a,b in zip(*pairs)]}


def sampled_crosstalk(out, parts, model, exe, *, include_fault=True):
    baseline = sampled_step(out, parts, model, exe, None, EXTERNAL_PF)
    results = []
    for pf in ((EXTERNAL_PF, 2000) if include_fault else (EXTERNAL_PF,)):
        for driven in (0, 1):
            row = sampled_step(out, parts, model, exe, driven, pf)
            quiet = 1-driven
            delta = row["delta_v"][quiet] - baseline["delta_v"][quiet]
            lsb = delta/(2.5/4096)
            if (row["delta_v"][driven] * (1 if driven == 0 else -1) < .015 or delta * (1 if driven == 0 else -1) <= 0
                    or (abs(lsb) > .5) != (pf == 2000)):
                raise ValueError("Held quiet-channel step or its injected coupling fault failed")
            results.append({**row, "driven": "AB"[driven], "coupling_pf": pf,
                            "quiet_delta_uv": delta*1e6, "quiet_delta_lsb": lsb})
    return {"baseline": baseline, "steps": results, "initial_v": 1.25, "step_final_v": {"A": 2.25, "B": .25},
            "step_start_us": 48., "step_rise_or_fall_ns": 10., "read_after_cs_ns": 100.}


def simulate(xml, output, model, exe, *, expected=None, assembly_record=None):
    expected = expected if expected is not None else expected_parts("simultaneous-sar")
    pins = {**SIMULTANEOUS_PINS, **PIN_FUNCTIONS} if "JP1" in expected else SIMULTANEOUS_PINS
    parts = read_board_netlist(xml, expected, pins)
    assembly_record = assembly() if assembly_record is None else assembly_record
    if assembly_record["population"] == "selected_from_readings":
        for label, r, c in (("A", "R1", "C1"), ("B", "R2", "C2")):
            channel = assembly_record["channels"][label]
            readings = {r: str(channel["read_base_ohm"])}
            for ref, value in (split_base(readings) if "JP1" in parts else readings).items():
                parts[ref] = replace(parts[ref], value=value)
            parts[c] = replace(parts[c], value=f'{channel["read_cap_nf"]}n')
    model = Path(model).resolve()
    if sha256(model) != TI_MODEL_SHA256:
        raise ValueError("Use TI's unmodified OPAx192 Rev F model from SBOM862")
    output.mkdir(parents=True)
    apertures = [sample_pair(output, parts, model, exe, name, skew, up) for name, skew, up in (
        ("matched", 0, True), ("b-late", 200, True), ("a-late", -200, True), ("falling-input", 200, False))]
    delay_fault = sample_pair(output, parts, model, exe, "fault-delay", 3000, True)
    skew = max(abs(row["held_b_minus_a_ps"]) for row in apertures)
    if skew > APERTURE_BUDGET_PS or abs(delay_fault["held_b_minus_a_ps"]) <= APERTURE_BUDGET_PS:
        raise ValueError("Paired aperture budget or delay fault detection failed")
    paths = [ac_sweep(output, parts, model, exe, ch) for ch in (0,1)]
    faults = [ac_sweep(output, parts, model, exe, ch, 2000) for ch in (0,1)]
    if (any(m["worst_db_10hz_to_10khz"] > COUPLING_LIMIT_DB for m in paths)
            or any(m["worst_db_10hz_to_10khz"] <= COUPLING_LIMIT_DB for m in faults)):
        raise ValueError("Interchannel leakage or coupling fault detection failed")
    filters = qualify_filter(output, parts, model, exe, assembly_record)
    phase = filters["populated_phase_b_minus_a_ns"]
    sampled = sampled_crosstalk(output, parts, model, exe)
    critical = filters["critical_populations"]["1000"]
    overrides = population_overrides(True, critical["fast"], critical["slow"])
    if "JP1" in parts:
        overrides = split_base(overrides)
    corner_parts = {ref: replace(dev, value=overrides.get(ref, dev.value)) for ref,dev in parts.items()}
    corner_output = output/"filter-corner"
    corner_output.mkdir()
    filters["critical_population_step"] = sampled_crosstalk(corner_output, corner_parts, model, exe, include_fault=False)
    if any(row["worst_db_10hz_to_10khz"] > COUPLING_LIMIT_DB for row in filters["critical_population_ac"]):
        raise ValueError("Critical filter population exceeds the interchannel coupling budget")
    populated_delay_ns = max(abs(row["1000"]) for row in phase.values())
    summary = {"worst_model_aperture_skew_ps": skew, "aperture_budget_ps": APERTURE_BUDGET_PS,
               "max_quiet_step_lsb": max(abs(row["quiet_delta_lsb"]) for row in sampled["steps"]
                                         if row["coupling_pf"] == EXTERNAL_PF),
               "worst_coupling_db": max(m["worst_db_10hz_to_10khz"] for m in paths),
               "filter_population": assembly_record["population"],
               "selected_filter_phase_bound_at_1khz_ns": filters["loaded_phase_bound_ns"]["1000"],
               "filter_phase_mismatch_at_1khz_ns": populated_delay_ns,
               "filter_phase_limit_at_1khz_ns": PHASE_LIMIT_NS,
               "populated_filter_meets_1khz_limit": populated_delay_ns <= PHASE_LIMIT_NS}
    version = subprocess.run([exe, "-v"], timeout=10, capture_output=True, text=True, errors="replace", check=True)
    result = {"engine": next(s.strip("* ") for s in version.stdout.splitlines() if "ngspice-" in s.lower()),
              "evidence": "native ngspice with TI amplifier macromodel and parameterized dual sample-and-hold",
              "aperture_matching_datasheet_ps": 200, "filter_tolerance_fraction": {"R1_R2": R_TOL, "R6_R7": R_TOL, "C1_C2": C_TOL},
              "external_reference_v": 2.5, "pairs_per_second": PAIR_RATE_HZ, "clock_hz": ADC_CLOCK_HZ,
              "netlist_sha256": sha256(xml), "model_sha256": sha256(model), "input_filter": filters, "temperature_c": 25,
              "assumed_interchannel_pf": EXTERNAL_PF, "model_input_pf": 10, "model_hold_pf": 20,
              "model_switch_ohm": 100, "coupling_limit_db": COUPLING_LIMIT_DB,
              "sampled_crosstalk": sampled, "apertures": apertures, "fault_3ns": delay_fault, "crosstalk": paths, "fault_2nf": faults,
              "filter_phase_b_minus_a_ns": phase, "summary": summary, "waveform_sha256": {
                  f.relative_to(output).as_posix(): sha256(f) for f in sorted(output.rglob("*.tsv"))}}
    save_json(output/"measurements.json", result)
    return result
