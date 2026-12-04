"""Buffered SAR front-end AC sweeps, two-port loading and select-on-test RC verification."""
import cmath
from itertools import product
import math

from .bridge_acquisition import interpolate, run, table
from .native_analog_acceptance import cutoff_frequency
from . import sar_filter_matching as matching
from .sar_reference import clamp_lines, split_base


EXTERNAL_PF = 2


def circuit(parts, model, inputs, coupling_pf=EXTERNAL_PF, overrides=None, *, tracking=False):
    host, amp, adc = (parts[ref].nets for ref in ("J1", "U1", "U2"))
    lines = ["Simultaneous SAR board", f'.include "{model.as_posix()}"', ".temp 25",
             ".options method=gear reltol=1e-6 vntol=1e-10 chgtol=1e-18",
             f"V5 {host[0]} {host[1]} 5", f"Vio {host[2]} {host[3]} 3.3"]
    overrides = overrides or {}
    if "JP1" in parts:
        # The held-voltage input model has no reference-port feedthrough. Its reference
        # boundary is fixed here; the loaded reference network has its own native fixture.
        lines.extend(clamp_lines(parts))
        lines.append(f"Vref {adc[1]} {adc[2]} 2.5")
        overrides = split_base(overrides)
        parts = {ref: part for ref, part in parts.items() if ref not in
                 {"R11", "R12", "R13", "C15"}}
    else:
        lines.append(f"Vref {' '.join(parts['J4'].nets)} 2.5")
    for ref, part in parts.items():
        if ref.startswith(("R", "C")):
            lines.append(" ".join((ref, *part.nets, overrides.get(ref, part.value))))
    for i, (label, pins) in enumerate((("a", (3, 2, 8, 4, 1)), ("b", (5, 6, 8, 4, 7)))):
        lines.append(f"Vin{label} {' '.join(parts[f'J{i+2}'].nets)} {inputs[i]}")
        lines.append(" ".join(("X" + label, *(amp[n-1] for n in pins), "OPAx192")))
    # AD7866 Figure 4. The selected VA1 and VB1 have independent input and hold capacitances.
    for label, node, ground in (("a", adc[6], adc[7]), ("b", adc[4], adc[2])):
        lines.extend([f"Cpin{label} {node} {ground} 10p", f"Chold{label} h{label} {ground} 20p",
                      (f"Rtrack{label} {node} h{label} 100" if tracking else f"S{label} {node} h{label} en{label} {ground} sample")])
    return [*lines, f"Ccouple {adc[6]} {adc[4]} {coupling_pf}p", ".model sample SW(Ron=100 Roff=1e13 Vt=1.65)"]


def ac_sweep(out, parts, model, exe, driven, coupling_pf=EXTERNAL_PF, *, overrides=None, prefix="ac"):
    dest = out / f"{prefix}-{driven}-{coupling_pf}pf"
    inputs = [f"DC 1.25 AC {int(k == driven)}" for k in range(2)]
    lines = circuit(parts, model, inputs, coupling_pf, overrides, tracking="JP1" in parts)
    own, other = ("ha", "hb") if driven == 0 else ("hb", "ha")
    run(dest, [*lines, "Vena ena 0 3.3", "Venb enb 0 3.3"], ["ac dec 40 10 1meg",
        f"let direct = mag(v({own}))", f"let victim = mag(v({other}))", "wrdata sweep.tsv direct victim"], exe, transient_op="JP1" not in parts)
    f, gain, coupled = map(list, zip(*table(dest/"sweep.tsv", 3)))
    if len(f) != 201 or not math.isclose(f[0], 10) or not math.isclose(f[-1], 1e6) or min(gain+coupled) <= 0:
        raise ValueError("Incomplete bidirectional AC sweep")
    bandwidth = cutoff_frequency(f, [v/gain[0] for v in gain])
    if abs(gain[0]-1) > .005 or abs(bandwidth/1591.55-1) > .03:
        raise ValueError("Channel passband differs from the populated input filter")
    db = [20*math.log10(v/d) for v,d in zip(coupled,gain)]
    return {"driven": "AB"[driven], "bandwidth_hz": bandwidth, "worst_db_10hz_to_10khz": max(
            level for hz,level in zip(f,db) if hz <= 10000.01),
            "coupling_db": {str(hz): interpolate(f, db, hz) for hz in (1000, 10000)}}


def phase_sweep(out, parts, model, exe, label, overrides):
    lines = circuit(parts, model, ["DC 1.25 AC 1"]*2, overrides=overrides, tracking="JP1" in parts)
    dest = out / label
    run(dest, [*lines, "Vena ena 0 3.3", "Venb enb 0 3.3"], ["ac dec 10 1k 10k",
        "let ratio = v(hb)/v(ha)", "wrdata phase.tsv real(ratio) imag(ratio)"], exe, transient_op="JP1" not in parts)
    rows = table(dest/"phase.tsv", 3)
    if len(rows) != 11 or not math.isclose(rows[0][0], 1000) or not math.isclose(rows[-1][0], 10000):
        raise ValueError("Incomplete input-filter phase sweep")
    return {str(round(hz)): -math.atan2(imag, real)/(2*math.pi*hz)*1e9 for hz,real,imag in (rows[0],rows[-1])}


def probe_frontend(out, parts, model, exe):
    """Measure the 2x2 input admittance and held-output gain of the circuit following R/C."""
    bare = {ref: part for ref, part in parts.items() if ref not in ("R1","R2","C1","C2","R6","R7")}
    amp = parts["U1"].nets
    ports = (amp[2], amp[4])
    response = {1000: [], 10000: []}
    for drive in range(2):
        dest = out / f"filter-port-{drive}"
        lines = circuit(bare, model, ["DC 1.25"]*2, tracking="JP1" in parts)
        for i, pin in enumerate(ports):
            lines.append(f"Vport{i} {pin} 0 DC 1.25 AC {int(i==drive)}")
        run(dest, [*lines, "Vena ena 0 3.3", "Venb enb 0 3.3"], ["ac dec 1 1k 10k",
            "let ya = -i(vport0)", "let yb = -i(vport1)",
            "wrdata port.tsv real(ya) imag(ya) real(yb) imag(yb) real(v(ha)) imag(v(ha)) real(v(hb)) imag(v(hb))"], exe, transient_op="JP1" not in parts)
        rows = table(dest/"port.tsv", 9)
        if len(rows) != 2 or any(not math.isclose(row[0], hz) for row,hz in zip(rows,response)):
            raise ValueError("Missing a frequency in the native front-end port measurement")
        for row,hz in zip(rows,response):
            response[hz].append(tuple(complex(row[i], row[i+1]) for i in (1,3,5,7)))
    return response


def loaded_outputs(hz, ports, ra, ta_ns, rb, tb_ns):
    """Common-source nodal solution. The two numerators have the same denominator."""
    (yaa,yba,haa,hba), (yab,ybb,hab,hbb) = ports
    jw = 2j*math.pi*hz*1e-9
    va = 1 + jw*tb_ns + rb*ybb - ra*yab
    vb = 1 + jw*ta_ns + ra*yaa - rb*yba
    return haa*va + hab*vb, hba*va + hbb*vb


def loaded_bound(hz, ports, r_limits, tau_limits):
    """Enclose both output phases on a rectangle that contains every allowed pair.

    Each numerator is affine in the two R and two RC values. In an open complex
    half-plane its extrema in angle occur at vertices of the convex image.
    """
    reference = loaded_outputs(hz, ports, sum(r_limits)/2, sum(tau_limits)/2, sum(r_limits)/2, sum(tau_limits)/2)[0]
    angles = []
    for coordinates in product(r_limits, tau_limits, r_limits, tau_limits):
        a,b = (z/reference for z in loaded_outputs(hz, ports, *coordinates))
        if min(a.real, b.real) <= 0:
            raise ValueError("Front-end phase envelope crosses its unwrapping boundary")
        angles.append((cmath.phase(a), cmath.phase(b)))
    left, right = zip(*angles)
    return max(abs(max(right)-min(left)), abs(max(left)-min(right)))*1e9/(2*math.pi*hz)


def qualify_filter(out, parts, model, exe, record):
    meter = record["continuous_rc_bound"]
    terr = meter["time_constant_error_ns"]
    tau = (matching.TARGET_NS-terr, matching.TARGET_NS+terr)
    cap_lo, cap_hi = matching.interval(matching.CAP_NF, matching.C_TOL)
    r_limits = (tau[0]/cap_hi, tau[1]/cap_lo)
    ports = probe_frontend(out, parts, model, exe)
    if "JP1" in parts:
        from .sar_clamp_phase import protected_phase_bound
        bounds = {str(hz): protected_phase_bound(hz, matrix, r_limits, tau, cap_hi) for hz,matrix in ports.items()}
    else:
        bounds = {str(hz): loaded_bound(hz, matrix, r_limits, tau) for hz,matrix in ports.items()}
    if bounds["1000"] > matching.PHASE_LIMIT_NS:
        raise ValueError("Continuous loaded filter envelope exceeds the 1 kHz phase budget")

    slow, fast = matching.population_cases(True), matching.population_cases(False)
    witnesses = {}
    for hz,matrix in ports.items():
        def phase_delay(a, b):
            va,vb = loaded_outputs(hz, matrix, a["base_ohm"]+a["trim_ohm"], a["tau_ns"],
                                              b["base_ohm"]+b["trim_ohm"], b["tau_ns"])
            return -cmath.phase(vb/va)*1e9/(2*math.pi*hz)
        a,b = max(product(slow,fast), key=lambda pair: abs(phase_delay(*pair)))
        verified = {}
        for swapped in (False, True):
            override = matching.population_overrides(not swapped, b, a)
            name = ("b-slow" if swapped else "a-slow") + f"-{hz}"
            direct = phase_sweep(out, parts, model, exe, name, override)
            predicted = phase_delay(b, a) if swapped else phase_delay(a, b)
            if (abs(direct[str(hz)] - predicted) > .1
                    or any(abs(x) > bounds[k]+.01 for k,x in direct.items())):
                raise ValueError("Native paired sweep disagrees with the front-end phase envelope")
            verified[name] = direct
        witnesses[str(hz)] = {"slow": a, "fast": b, "native_phase_b_minus_a_ns": verified}
    checks = {}
    for key,source in (("populated",record),("fixed_243",matching.assembly())):
        ch_a,ch_b = (source["channels"][i] for i in "AB")
        if key == "fixed_243" and record["population"] == "nominal_unselected":
            checks[key] = checks["populated"]
            continue
        corners = {}
        for index,name in ((1,"a-slow"),(0,"b-slow")):
            overrides = matching.lane_overrides(0,index,ch_a) | matching.lane_overrides(1,1-index,ch_b)
            corners["1" if index else "-1"] = phase_sweep(out,parts,model,exe,f"{key}-{name}",overrides)
        checks[key] = corners
    population = checks["populated"]
    if max(abs(row["1000"]) for row in checks["fixed_243"].values()) <= matching.PHASE_LIMIT_NS:
        raise ValueError("The fixed-resistor population failed to reveal the unmatched filter fault")
    if record["population"] == "selected_from_readings" and any(
            abs(v) > bounds[hz]+.01 for row in population.values() for hz,v in row.items()):
        raise ValueError("Selected unit exceeds the continuous filter envelope")
    worst = witnesses["1000"]
    override = matching.population_overrides(True, worst["fast"], worst["slow"])
    paths = [ac_sweep(out, parts, model, exe, i, overrides=override, prefix="selected-corner-ac") for i in (0,1)]
    nominal = phase_sweep(out, parts, model, exe, "phase-nominal", {})
    return {"population": record["population"], "loaded_phase_bound_ns": bounds, "passive_rc_bound": meter,
            "candidate_count_per_polarity": [len(fast),len(slow)], "critical_populations": witnesses,
            "phase_limit_ns_at_1khz": matching.PHASE_LIMIT_NS,
            "populated_phase_b_minus_a_ns": {"0": nominal, **population}, "fixed_243_phase_b_minus_a_ns": checks["fixed_243"],
            "critical_population_ac": paths, "port_measures": ["filter-port-0/port.tsv","filter-port-1/port.tsv"]}
