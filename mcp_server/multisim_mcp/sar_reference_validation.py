"""Run identical physical-board fixtures in native ngspice and LTspice."""
import math
from pathlib import Path
import subprocess

from .board_revisions import save_json
from .bridge_acquisition import TI_MODEL_SHA256
from .bridge_hardware import read_board_netlist, sha256
from .dual_acquisition import SIMULTANEOUS_PINS
from .ltspice_backend import executable as lt_executable, run_native
from .ngspice_backend import resolve_ngspice_executable
from .preferred_values import parse_spice_scalar
from .sar_filter_response import circuit
from .sar_reference import PIN_FUNCTIONS, SHUNTS, clamp_lines, reference_lines
from .spice_raw import parse_raw


HALF_LSB = 2.5 / 8192


def _decks(parts, model, assembly):
    overrides = {}
    if assembly["population"] == "selected_from_readings":
        for i, label in enumerate("AB", 1):
            reading = assembly["channels"][label]
            overrides[f"R{i}"] = str(reading["read_base_ohm"])
            overrides[f"C{i}"] = f'{reading["read_cap_nf"]}n'
    ref = parts["U2"].nets[1]
    def fixture(inputs):
        return [*circuit(parts, model, inputs, overrides=overrides, tracking=True), ".options plotwinsize=0 numdgt=15"]
    rail, ground = parts["U3"].nets[0], parts["U3"].nets[2]
    reference = ["AD7866 loaded reference port", f'.include "{model.as_posix()}"', ".temp 25",
                 ".options plotwinsize=0 reltol=1e-5 vntol=1e-9 numdgt=15",
                 f"V5 {rail} {ground} 5", *reference_lines(parts)]
    for key in ("C11","C12","C13","C14","C15","R10","R11","R12","R13"):
        part = parts[key]
        reference.append(" ".join((key, *part.nets, part.value)))
    yield "load", [*reference, f"Iadc {ref} 0 PWL(0 50u 10u 50u 10.1u 1.05m 110u 1.05m 110.1u 50u 220u 50u)",
                   ".tran 50n 220u 0 50n", f".save V({ref})"]
    yield "ref-ac", [*reference, ".options gmin=1e-11", f"Iadc {ref} 0 DC 50u AC 10u", ".ac dec 10 1k 10k", f".save V({ref})"]
    step = "DC 1.25 PWL(0 1.25 10u 1.25 10.1u 2.25)"
    yield "input", [*fixture((step, step)), f"Iadc {ref} 0 50u", ".tran 0.4u 1.2m 0 0.4u", ".save V(ha) V(hb)"]
    for driver in range(2):
        inputs = [f"DC 1.25 AC {int(i == driver)}" for i in range(2)]
        yield ("a-to-b", "b-to-a")[driver], [*fixture(inputs), f"Iadc {ref} 0 50u",
                                               ".ac dec 10 1k 10k", ".save V(ha) V(hb)"]
    yield "selector", [*reference, f"Iadc {ref} 0 50u", ".dc Vj4 2.48 2.52 .02", f".save V({ref})"]
    first, second = parts["J2"].nets[0], parts["J3"].nets[0]
    # Open downstream inputs maximize the rail excursion at each entry clamp.
    # The tail resistance separately bounds current into an op-amp protection diode.
    both = ["Powered two-input clamp fixture", ".temp 25", ".options numdgt=15",
            f"V5 {rail} {ground} 5", f"Vina {first} 0 0", f"Eboth {second} 0 {first} 0 1",
            *clamp_lines(parts)]
    for key in ("R8", "R9", "R10"):
        part = parts[key]
        both.append(" ".join((key, *part.nets, part.value)))
    taps = [parts[key].nets[2] for key in ("D1", "D2")]
    yield "clamps", [*both, ".dc Vina -5 10 1",
                     ".save " + " ".join(f"V({n})" for n in [first, *taps])]


def _vectors(data, *names):
    columns = [c.casefold() for c in data["columns"]]
    indices = [columns.index(f"v({name})".casefold()) for name in names]
    vectors = [[row[i] for row in data["rows"]] for i in (0, *indices)]
    if not all(math.isfinite(x) for series in vectors for x in series):
        raise ValueError("Nonfinite native data")
    return vectors


def settling_us(time, wave, start, end, target):
    """Last return to the tolerance band; require the observed tail to stay inside."""
    if any(b <= a for a,b in zip(time, time[1:])):
        raise ValueError("Nonmonotonic transient time")
    window = [(t, y) for t, y in zip(time, wave, strict=True) if start <= t <= end]
    if len(window) < 3 or window[-1][0] < end - max(1e-7, .001*(end-start)):
        raise ValueError("Incomplete settling observation")
    outside = [i for i, (_, y) in enumerate(window) if abs(y-target) > HALF_LSB]
    if not outside:
        return 0.
    i = outside[-1]
    if i >= len(window)-2 or window[-1][0]-window[i][0] < .05*(end-start):
        raise ValueError("Response did not settle and stay inside half an LSB")
    t, y = window[i]
    t1, y1 = window[i+1]
    edge = target + math.copysign(HALF_LSB, y-target)
    return (t + (t1-t)*(edge-y)/(y1-y) - start)*1e6


def measure_case(case, data, parts):
    ref = parts["U2"].nets[1]
    if case == "load":
        t,y = _vectors(data, ref)
        pre = y[0]
        sink = [v for time,v in zip(t,y) if 10e-6 <= time < 110e-6]
        release = [v for time,v in zip(t,y) if time >= 110e-6]
        row = {"baseline_v": pre, "droop_mv": (pre-min(sink))*1000, "overshoot_mv": (max(release)-pre)*1000,
               "load_settle_us": settling_us(t,y,10e-6,109.99e-6,pre),
               "release_settle_us": settling_us(t,y,110e-6,220e-6,pre)}
        if (abs(pre-2.5) > HALF_LSB or not all(0 < row[k] < 10 for k in ("droop_mv","overshoot_mv"))
                or max(row["load_settle_us"], row["release_settle_us"]) > 50):
            raise ValueError(f"Reference step exceeds its voltage or timing budget: {row}")
        return row
    if case == "input":
        t,a,b = _vectors(data, "ha", "hb")
        row = {k: settling_us(t,y,10e-6,1.2e-3,2.25) for k,y in (("a_us",a),("b_us",b))}
        if min(row.values()) < 500 or max(row.values()) > 1000 or max(abs(v[0]-1.25) for v in (a,b)) > HALF_LSB:
            raise ValueError(f"Incorrect filtered input step: {row}")
        return row
    if case in ("a-to-b", "b-to-a"):
        f, direct, quiet = _vectors(data, *(("ha", "hb") if case == "a-to-b" else ("hb", "ha")))
        if len(f) != 11 or not math.isclose(f[0], 1000) or not math.isclose(f[-1], 10000):
            raise ValueError("Incomplete crosstalk frequency sweep")
        db = [20*math.log10(v/d) for v,d in zip(quiet,direct)]
        if max(db) > 20*math.log10(0.5/4096) or not (.8 < direct[0] < .9 and .14 < direct[-1] < .18):
            raise ValueError("Crosstalk or direct signal gain exceeds the qualified envelope")
        return {"1khz_db": db[0], "10khz_db": db[-1]}
    if case == "ref-ac":
        f, vref = _vectors(data, ref)
        if len(f) != 11 or not math.isclose(f[0], 1000) or not math.isclose(f[-1], 10000):
            raise ValueError("Incomplete reference impedance sweep")
        return {"1khz_ohm": vref[0]/10e-6, "10khz_ohm": vref[-1]/10e-6}
    if case == "selector":
        sweep, y = _vectors(data, ref)
        if len(y) != 3:
            raise ValueError("Expected three external reference levels")
        slope = (y[-1]-y[0])/(sweep[-1]-sweep[0])
        target = float(parts["JP1"].value == SHUNTS["j4"])
        if abs(slope-target) > .001:
            raise ValueError("The buffer follows the wrong reference source")
        return {"j4_transfer_v_per_v": slope}
    _, vin, a, b = _vectors(data, parts["J2"].nets[0], parts["D1"].nets[2], parts["D2"].nets[2])
    if len(vin) != 16 or abs(vin[0]+5) > 1e-5 or abs(vin[-1]-10) > 1e-5:
        raise ValueError("Incomplete powered overvoltage sweep")
    rs = [parse_spice_scalar(parts[k].value) for k in ("R8", "R9")]
    bleed = 5 / parse_spice_scalar(parts["R10"].value)
    upper_current = sum((vin[-1]-y[-1])/float(r) for y,r in zip((a,b),rs))
    if not all(-.65 < y[0] < -.1 and 5.1 < y[-1] < 5.65 for y in (a,b)) or upper_current >= bleed:
        raise ValueError("Powered input clamps or 5 V rail bleed failed their design envelope")
    return {"low_clamp_v": min(a[0],b[0]), "high_clamp_v": max(a[-1],b[-1]),
            "both_positive_input_ma": upper_current*1000, "bleed_ma": float(bleed)*1000}


def shared_coupling(sweeps, reference_node):
    """Linearize the quiet code Vin/Vref with a programmable reference-current sensitivity."""
    def phasors(case, node):
        trace = sweeps[case]
        i = [s.casefold() for s in trace["columns"]].index(f"v({node})")
        return [complex(re[i], im[i]) for re,im in zip(trace["real_rows"], trace["imaginary_rows"], strict=True)]
    ripple = phasors("ref-ac", reference_node)
    result = {}
    for name, direct, victim in (("a-to-b","ha","hb"), ("b-to-a","hb","ha")):
        drive, quiet = phasors(name, direct), phasors(name, victim)
        frequencies = {}
        for i, hz in enumerate(10**(3+k/10) for k in range(11)):
            # ref-ac sinks 10 uA per volt at the held aggressor, in phase with it.
            # Both ADC reference pins are on one copper net. Quiet input is at midscale.
            path = quiet[i]/drive[i]
            via_ref = -.5*ripple[i]
            envelope = abs(path) + abs(via_ref)
            if not 0 < envelope <= .5/4096:
                raise ValueError("Shared-reference coupling exceeds half an LSB in the sensitivity fixture")
            if i in (0,10):
                frequencies[str(round(hz))] = {"combined_db": 20*math.log10(abs(path+via_ref)),
                                               "any_phase_bound_db": 20*math.log10(envelope)}
        result[name] = frequencies
    return result


def compare_native(xml, expected, model, output, assembly):
    model = Path(model).resolve()
    if sha256(model) != TI_MODEL_SHA256:
        raise ValueError("Use TI's OPAx192 Rev F model from SBOM862")
    parts = read_board_netlist(xml, expected, {**SIMULTANEOUS_PINS, **PIN_FUNCTIONS})
    ng, lt = str(resolve_ngspice_executable()), lt_executable()
    if not lt:
        raise ValueError("Reference comparison requires a local LTspice batch executable")
    output.mkdir(parents=True)
    banner = subprocess.run([ng,"-v"], capture_output=True, text=True, errors="replace", timeout=10, check=True)
    version = next(s.strip("* ") for s in banner.stdout.splitlines() if "ngspice-" in s.lower())
    report = {"netlist_sha256": sha256(xml), "opamp_model_sha256": sha256(model), "shunt": parts["JP1"].value,
              "conditions": {"temperature_c":25, "load_ma":[.05,1.05], "load_transition_ns":100, "half_lsb_uv":HALF_LSB*1e6,
                             "interchannel_pf":2, "source_port_ohm":{"onboard":.05,"j4":1.}, "j4_source_v":2.5,
                             "signal_dependent_ref_load_ua_per_v":10, "quiet_input_v":1.25,
                             "fault_input_v":[-5,10], "input_step_v":[1.25,2.25]},
              "versions": {"ngspice":version}, "cases": {}}
    series_min = min(float(parse_spice_scalar(parts[r].value)) for r in ("R8","R9")) * .999
    bleed = float(parse_spice_scalar(parts["R10"].value))
    rail_min, rail_max = 4.75, 5.25
    injection_ma = 2 * (10-rail_min)/series_min * 1000
    sink_ma = rail_min/(bleed*1.01) * 1000
    power_mw = rail_max**2/(bleed*.99) * 1000
    if injection_ma >= sink_ma or power_mw > 125:
        raise ValueError("Insufficient powered input protection across rail and resistor tolerances")
    report["powered_fault_bounds"] = {"rail_v":[rail_min,rail_max], "max_both_rail_injection_ma":injection_ma,
                                      "min_bleed_ma":sink_ma, "max_bleed_mw":power_mw}
    report["model_scope"] = {
        "reference": "Nominal Thevenin sources and OPAx192 Rev F driving the two populated DCAP capacitors",
        "signal": "Native source-to-hold network with ideal supply rails, 2 pF interchannel coupling and switches tracking",
        "clamps": "Open downstream high-impedance inputs, nominal BAS70 junction model and powered 5 V rail",
        "combined": "Complex superposition of input coupling and shared-reference sensitivity at quiet midscale"}
    tolerances = {"1khz_ohm":.01, "10khz_ohm":.01, "baseline_v":1e-5, "droop_mv":.05, "overshoot_mv":.05, "load_settle_us":.3, "release_settle_us":.3,
                  "a_us":1., "b_us":1., "1khz_db":.2, "10khz_db":.2, "j4_transfer_v_per_v":1e-4,
                  "low_clamp_v":.003, "high_clamp_v":.003, "both_positive_input_ma":.01, "bleed_ma":.001}
    sweeps = {"ngspice": {}, "ltspice": {}}
    for name, lines in _decks(parts, model, assembly):
        work = output/name
        work.mkdir()
        deck = work/"case.cir"
        deck.write_text("\n".join([*lines,".end",""]), encoding="utf-8", newline="\n")
        native = subprocess.run([ng,"-b","-D","ngbehavior=psa","-D","filetype=ascii","-r","ngspice.raw",
                                 "-o","ngspice.log",deck.name],cwd=work, capture_output=True,timeout=120)
        if native.returncode:
            raise ValueError(f"ngspice {name}: " + (work/"ngspice.log").read_text(errors="replace")[-1000:])
        ng_trace = parse_raw(str(work/"ngspice.raw"))
        first = measure_case(name, ng_trace, parts)
        report["versions"]["ltspice"], lt_trace = run_native(lt, deck, 120)
        second = measure_case(name, lt_trace, parts)
        if name in ("a-to-b", "b-to-a", "ref-ac"):
            sweeps["ngspice"][name], sweeps["ltspice"][name] = ng_trace, lt_trace
        for key in first:
            if abs(first[key]-second[key]) > tolerances[key]:
                raise ValueError(f"{name} {key}: solver disagreement {first[key]} vs {second[key]}")
        report["cases"][name] = {"ngspice":first, "ltspice":second, "deck_sha256":sha256(deck),
                                 "raw_sha256":{"ngspice":sha256(work/"ngspice.raw"), "ltspice":sha256(work/"case.raw")}}
    shared = {engine: shared_coupling(traces, parts["U2"].nets[1]) for engine, traces in sweeps.items()}
    for lane, levels in shared["ngspice"].items():
        for freq, metrics in levels.items():
            if any(abs(value-shared["ltspice"][lane][freq][k]) > .2 for k,value in metrics.items()):
                raise ValueError("Solver disagreement in the combined reference and signal coupling")
    report["shared_reference_crosstalk"] = shared
    report["agreement_tolerance"] = {**tolerances, "shared_coupling_db":.2}
    save_json(output/"comparison.json", report)
    return report
