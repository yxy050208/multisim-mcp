"""Measure the populated bridge and MCP3201 acquisition network in native ngspice."""
from __future__ import annotations

from bisect import bisect_left
import json
import math
from pathlib import Path
import subprocess

from .bridge_hardware import read_board_netlist, sha256
from .native_analog_acceptance import cutoff_frequency
from .preferred_values import format_spice_scalar, parse_spice_scalar


TI_MODEL_SHA256 = "1c438e45e978ffaf5aa13c7e2bb18ad5da70259775522ec41f47633a5db99033"
VREF = 3.3
CLOCK_HZ = 500_000
FRAME_RATE_HZ = 20_000
FRAME_CLOCKS = 16
TRACK_START = 2e-6
WINDOW = 1.5 / CLOCK_HZ
HALF_LSB = VREF / 8192
GAUGES = {"negative": 346.5, "balanced": 350., "positive": 353.5}


def circuit(parts, gauge, model, overrides, gauge_step=0.):
    host, sensor = parts["J1"].nets, parts["J2"].nets
    lines = ["Bridge with TI OPAx192 and MCP3201 analog input",
             f'.include "{model.as_posix()}"', ".temp 25", ".options method=gear reltol=1e-4 vntol=1e-8",
             f"Vexc {host[0]} {host[1]} 5", f"Vref {host[2]} {host[3]} {VREF}",
             f"Vstim sensor_top {sensor[0]} DC 0 AC 1"]
    if gauge_step:
        lines.extend(["Vstrain strain 0 PWL(0 0 1u 0 1.1u 1)",
                      f"Bgauge sensor_top {sensor[1]} I=V(sensor_top,{sensor[1]})/({gauge}*(1+({gauge_step})*V(strain)))"])
    else:
        lines.append(f"Rgauge sensor_top {sensor[1]} {gauge}")
    for ref, part in parts.items():
        if ref.startswith(("R", "C")):
            lines.append(" ".join((ref, *part.nets, overrides.get(ref, part.value))))
    # Map top-view OPA4192 package pins into the vendor's +IN -IN VCC VEE OUT pin order.
    opamp = parts["U1"].nets
    for label, pins in zip("ABCD", [(3, 2, 4, 11, 1), (5, 6, 4, 11, 7),
                                    (10, 9, 4, 11, 8), (12, 13, 4, 11, 14)], strict=True):
        lines.append(" ".join((f"X{label}", *(opamp[i-1] for i in pins), "OPAx192")))
    return lines


def run(directory, lines, commands, exe, *, transient_op=True):
    directory.mkdir()
    deck = directory / "bridge.cir"
    deck.write_text("\n".join([*lines, ".control", "set wr_singlescale", "set wr_vecnames",
                               # The bias divider has a 0.5 ms time constant. Allow 18 time constants
                               # to reach the physical bias point before linearization or acquisition.
                               "set numdgt=15", *(["optran 0 0 0 2u 9m 0"] if transient_op else []), *commands,
                               "quit", ".endc", ".end", ""]), encoding="utf-8")
    result = subprocess.run([exe, "-b", "-D", "ngbehavior=psa", "-o", "ngspice.log", deck.name],
                            cwd=directory, capture_output=True, timeout=120)
    log_path = directory / "ngspice.log"
    log = log_path.read_text(errors="replace") if log_path.exists() else result.stderr.decode(errors="replace")
    if result.returncode or "simulation(s) aborted" in log.lower() or "error:" in log.lower():
        errors = [line for line in log.splitlines() if "error" in line.lower() or "abort" in line.lower()]
        detail = "\n".join(errors[-4:]) or log.strip()[-1000:]
        raise RuntimeError(f"ngspice failed during {directory.name} (exit {result.returncode}): {detail}")


def table(path, ncols):
    lines = path.read_text(encoding="ascii").splitlines()
    data = [tuple(map(float, row.split())) for row in lines[1:]]
    if not data or any(len(row) != ncols or not all(map(math.isfinite, row)) for row in data):
        raise ValueError(f"Incomplete or nonfinite native data in {path}")
    return data


def operating_point(out, parts, model, exe, name, gauge, design_gain):
    directory = out / ("dc-" + name)
    adc = parts["U2"].nets
    lines = circuit(parts, gauge, model, {})
    run(directory, [*lines, f"Cpin {adc[1]} {adc[2]} 7p"],
        ["op", "wrdata dc.tsv v(ain) v(bias) v(adc_p) v(adc_n) v(buf_p) v(buf_n) v(fb_p) v(fb_n) v(noninv) v(inv) v(mid)"], exe)
    [(_, output, bias, p, n, buf_p, buf_n, fb_p, fb_n, noninv, inv, mid)] = table(directory / "dc.tsv", 12)
    common_mode = [(plus+minus)/2 for plus,minus in ((p,fb_p), (n,fb_n), (noninv,inv), (mid,bias))]
    # Differential Thevenin equivalent of the two loaded divider arms and 1 k sense leads.
    ideal_diff = (2.5 - 5*350/(gauge+350)) * 100_000 / (102_175 + 350*gauge/(350+gauge))
    if (abs(output - (VREF/2 + design_gain*ideal_diff)) > .012 or abs(bias - VREF/2) > .001
            or abs((p - n) - ideal_diff) > 20e-6 or not .1 <= output <= VREF-.1
            or not all(.1 <= v <= 4.9 for v in (buf_p, buf_n, *common_mode))):
        raise ValueError(f"{name}: DC output, common mode or polarity outside design bounds")
    return {"input_diff_v": p-n, "adc_input_v": output, "bias_v": bias,
            "buffer_p_v": buf_p, "buffer_n_v": buf_n, "opamp_common_mode_v": dict(zip("ABCD", common_mode))}


def bandwidth(out, parts, model, exe, target_hz, target_gain, tolerance, attenuation_db, slow=False):
    directory = out / ("ac-10x-cap" if slow else "ac")
    adc = parts["U2"].nets
    lines = circuit(parts, GAUGES["balanced"], model, {"C1": format_spice_scalar(10 * parse_spice_scalar(parts["C1"].value))} if slow else {})
    # A closed sampling switch bounds the continuous capacitive load.
    run(directory, [*lines, f"Cpin {adc[1]} {adc[2]} 7p", f"Rtrack {adc[1]} hold 1k",
                    f"Chold hold {adc[2]} 20p"],
        ["ac dec 80 1 10Meg", "let pathgain = mag(v(ain))",
         "let ampgain = mag(v(afe_out)/(v(adc_p)-v(adc_n)))",
         "wrdata ac.tsv pathgain ampgain"], exe)
    rows = table(directory / "ac.tsv", 3)
    freq, gain, amp = map(list, zip(*rows))
    if len(rows) < 500 or not math.isclose(freq[0], 1) or not math.isclose(freq[-1], 1e7):
        raise ValueError("Incomplete frequency sweep")
    path_bw = cutoff_frequency(freq, [x/gain[0] for x in gain])
    amp_bw = cutoff_frequency(freq, [x/amp[0] for x in amp])
    expected_hz = target_hz / 10 if slow else target_hz
    if abs(path_bw/expected_hz - 1) > tolerance or abs(amp[0]/target_gain - 1) > .025:
        raise ValueError("Bridge bandwidth or differential gain outside limits")
    if not 5_000_000/target_gain < amp_bw < 20_000_000/target_gain:
        raise ValueError("Amplifier closed-loop bandwidth outside limits")
    nyquist = FRAME_RATE_HZ / 2
    response_at_nyquist = interpolate(freq, gain, nyquist)
    if not slow and -20*math.log10(response_at_nyquist / gain[0]) < attenuation_db:
        raise ValueError("Measured stopband attenuation below target at Nyquist")
    return {"sensor_to_adc_hz": path_bw, "amplifier_hz": amp_bw, "differential_gain": amp[0],
            "nyquist_gain_db": 20 * math.log10(response_at_nyquist / gain[0])}


def interpolate(times, values, t):
    i = bisect_left(times, t)
    if i == len(times) or i == 0:
        raise ValueError("Native waveform does not cover the measurement instant")
    k = (t - times[i-1]) / (times[i]-times[i-1])
    return values[i-1] + k*(values[i] - values[i-1])


def sampling_network(adc, start, preload, rs, chold, cpin):
    end = start + WINDOW
    return [f"Cpin {adc[1]} {adc[2]} {cpin}p", f"Chold hold {adc[2]} {chold}p",
            f"Vpre previous 0 {preload}", "Spre previous hold pre 0 precharge",
            ".model precharge SW(Ron=1 Roff=1e13 Vt=0.5)",
            f"Vrelease pre 0 PWL(0 1 {start-50e-9} 1 {start-49e-9} 0)",
            f"Strack {adc[1]} hold track 0 sample", f".model sample SW(Ron={rs} Roff=1e13 Vt=0.5)",
            f"Vtrack track 0 PWL(0 0 {start-.5e-9} 0 {start+.5e-9} 1 {end-.5e-9} 1 {end+.5e-9} 0)"]


def acquisition(out, parts, model, exe, name, gauge, target, preload, stress=False, fault=False):
    directory = out / ("track-" + name)
    lines = circuit(parts, gauge, model, {"R16": "47k"} if fault else {})
    # Fig. 4-1 typical values. The higher R and C are a separate sensitivity case.
    rs, chold, cpin = (2000, 30, 10) if stress else (1000, 20, 7)
    end = TRACK_START + WINDOW
    lines.extend(sampling_network(parts["U2"].nets, TRACK_START, preload, rs, chold, cpin))
    run(directory, lines, [f"tran 2n {end+0.5e-6} 0 2n", "wrdata tran.tsv v(hold) v(ain) v(track)"], exe)
    times, hold, ain, gate = map(list, zip(*table(directory / "tran.tsv", 4)))
    if any(not 0 < b-a < 2.01e-9 for a,b in zip(times, times[1:])):
        raise ValueError("Transient samples are out of order or too widely spaced")
    if (abs(interpolate(times, hold, TRACK_START-5e-9) - preload) > 1e-5
            or abs(interpolate(times, ain, TRACK_START-5e-9) - target) > 1e-5
            or interpolate(times, gate, TRACK_START+1e-9) < .99 or interpolate(times, gate, end+2e-9) > .01):
        raise ValueError(f"{name}: wrong initial ADC capacitor voltage or sampling gate")
    aperture_v = interpolate(times, hold, end)
    sample_error = abs(aperture_v - target)
    # First waveform point after the *last* excursion out of tolerance (includes ringing).
    outside = [i for i,t in enumerate(times) if TRACK_START <= t < end and abs(hold[i]-target) > HALF_LSB]
    settled = None
    if sample_error <= HALF_LSB:
        settled = max(0., min(end, times[outside[-1]+1]) - TRACK_START) if outside else 0.
    if fault == (settled is not None):
        raise ValueError(f"{name}: unexpected acquisition outcome, aperture error {sample_error:g} V")
    return {"preload_v": preload, "target_v": target, "aperture_v": aperture_v,
            "aperture_error_v": sample_error, "settled_by_s": settled,
            "switch_ohm": rs, "hold_pf": chold, "pin_pf": cpin}


def moving_input(out, parts, model, exe, step, minimum_slew):
    """Sample while the real bridge filter is slewing after a 1% gauge change."""
    adc = parts["U2"].nets
    start = 8e-6
    end = start + WINDOW
    prefix = "slew-up" if step > 0 else "slew-down"
    lines = circuit(parts, 350, model, {}, gauge_step=step)
    baseline, loaded = out/(prefix+"-unloaded"), out/prefix
    transient = f"tran 2n {end+0.1e-6} 0 2n"
    run(baseline, [*lines, f"Cpin {adc[1]} {adc[2]} 7p"],
        [transient, "wrdata tran.tsv v(ain)"], exe)
    t, v = map(list, zip(*table(baseline/"tran.tsv", 2)))
    target = interpolate(t, v, end)
    slope = (target - interpolate(t, v, end-.1e-6)) / .1e-6
    preload = 0. if step > 0 else VREF
    run(loaded, [*lines, *sampling_network(adc, start, preload, 1000, 20, 7)],
        [transient, "wrdata tran.tsv v(hold)"], exe)
    t, v = map(list, zip(*table(loaded/"tran.tsv", 2)))
    error = abs(interpolate(t, v, end) - target)
    if (math.copysign(1, step) != math.copysign(1, slope) or abs(slope) < minimum_slew or error > HALF_LSB
            or abs(interpolate(t, v, start-5e-9) - preload) > 1e-5):
        raise ValueError(f"{prefix}: wrong gauge response, preload or aperture accuracy")
    return {"gauge_step_fraction": step, "unloaded_input_v": target, "slew_v_per_s": slope,
            "preload_v": preload, "aperture_error_v": error}


def simulate(xml, output, model, exe, *, expected=None, target_hz=700., target_gain=101.,
             tolerance=.07143, attenuation_db=0.):
    # Use the conservative 2.7 V clock rating and the DS21290F serial timing table.
    # With mode 0 the first rising edge is half a period after CS assertion.
    half_clock = .5 / CLOCK_HZ
    cs_high = 1 / FRAME_RATE_HZ - FRAME_CLOCKS / CLOCK_HZ
    if not 10_000 <= CLOCK_HZ <= 800_000 or half_clock < 312e-9 or cs_high < 625e-9:
        raise ValueError("SPI frame is outside the MCP3201 timing limits")
    parts = read_board_netlist(xml, expected)
    model = Path(model).resolve()
    if sha256(model) != TI_MODEL_SHA256:
        raise ValueError("Use TI's unmodified OPAx192 Rev F model from SBOM862")
    output.mkdir(parents=True)
    version = subprocess.run([exe, "-v"], capture_output=True, text=True, errors="replace",
                             check=True, timeout=15).stdout
    design_gain = 1 + 2*float(parse_spice_scalar(parts["R7"].value) / parse_spice_scalar(parts["R9"].value))
    dc = {n: operating_point(output, parts, model, exe, n, g, design_gain) for n,g in GAUGES.items()}
    limits = (target_hz, target_gain, tolerance, attenuation_db)
    ac = bandwidth(output, parts, model, exe, *limits)
    slow = bandwidth(output, parts, model, exe, *limits, slow=True)
    samples = {}
    for name, gauge in GAUGES.items():
        for level, preload in (("low", 0.), ("high", VREF)):
            key = name + "-" + level
            samples[key] = acquisition(output, parts, model, exe, key, gauge, dc[name]["adc_input_v"], preload)
    for name, preload in (("positive", 0.), ("negative", VREF)):
        key = name + "-stress"
        samples[key] = acquisition(output, parts, model, exe, key, GAUGES[name], dc[name]["adc_input_v"],
                                   preload, stress=True)
    fault = acquisition(output, parts, model, exe, "47k-fault", GAUGES["positive"], dc["positive"]["adc_input_v"],
                        0., fault=True)
    report = {"solver": next(line.strip("* ") for line in version.splitlines() if "ngspice-" in line.lower()),
              "netlist_sha256": sha256(xml), "ti_model_sha256": sha256(model), "temperature_c": 25,
              "clock_hz": CLOCK_HZ, "frame_rate_hz": FRAME_RATE_HZ, "clocks_per_frame": FRAME_CLOCKS,
              "chip_select_high_s": cs_high, "cs_to_first_clock_s": half_clock,
              "acquisition_s": WINDOW, "half_lsb_v": HALF_LSB, "dc": dc, "ac": ac, "ac_10x_cap": slow,
              "acquisitions": samples, "isolation_47k_fault": fault,
              "moving_input": [moving_input(output, parts, model, exe, step, 3000 * target_gain/101 * target_hz/700) for step in (.01, -.01)]}
    report["waveform_sha256"] = {f.relative_to(output).as_posix(): sha256(f) for f in sorted(output.glob("*/*.tsv"))}
    (output / "measurements.json").write_text(json.dumps(report, indent=2, allow_nan=False)+"\n", encoding="utf-8")
    return report
