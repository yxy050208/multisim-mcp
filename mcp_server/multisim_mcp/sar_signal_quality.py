"""Time-domain noise and sine-fit measurements on unmodified paired ADC codes."""
import math
from statistics import fmean, pstdev

from .sar_bench_signal import measured_frequency, tone_pair


def dc_noise(capture, volts_per_count=None):
    if len(capture.a) < 2:
        raise ValueError("DC noise needs at least two paired frames")
    channels = {}
    for lane, codes in (("A", capture.a), ("B", capture.b)):
        low, high = min(codes), max(codes)
        rms = pstdev(codes)
        channels[lane] = {
            "status": "no_code_transitions" if low == high else "measured",
            "mean_code": fmean(codes), "min_code": low, "max_code": high,
            "ac_rms_counts": rms, "peak_to_peak_counts": high-low,
            "ac_rms_uv": None if volts_per_count is None else rms*volts_per_count*1e6,
            "peak_to_peak_uv": None if volts_per_count is None else (high-low)*volts_per_count*1e6,
        }
    return {"kind": "dc_noise", "channels": channels}


def frequency_step(codes, rate, hz, phasor):
    """Gauss-Newton frequency correction for a fixed-frequency least-squares sine fit."""
    size = len(codes)
    midpoint = (size - 1) / 2
    baseline = fmean(codes)
    omega = math.tau * hz / rate
    err_sum = deriv_sum = cross = power = 0.
    for i, code in enumerate(codes):
        theta = omega*i
        c, s = math.cos(theta), math.sin(theta)
        # Center time to remove the arbitrary phase reference, and project out DC below.
        deriv = math.tau*(i-midpoint)/rate * (-phasor.real*s - phasor.imag*c)
        err = code-baseline - phasor.real*c + phasor.imag*s
        err_sum += err
        deriv_sum += deriv
        power += deriv*deriv
        cross += deriv*err
    power -= deriv_sum*deriv_sum/size
    if power <= 0:
        return 0.
    return (cross - deriv_sum*err_sum/size) / power


def sine_quality(capture, nominal):
    """Fit one frequency for the entire record. Jitter, harmonics and noise stay in the residual."""
    a, b, rate = capture.a, capture.b, capture.rate
    size = len(a)
    duration = size/rate
    if nominal <= 0 or nominal >= rate/2 or duration*nominal < 64:
        raise ValueError("Sine quality needs at least 64 cycles of a positive tone below Nyquist")
    full_span = 65536 if capture.info["format"] == "pcm16_wav" else 4096
    lanes = (a, b)
    # Prefer the more sinusoidal channel when a fault or source drift affects its partner.
    candidates = []
    for driver, codes in enumerate(lanes):
        try:
            candidate = measured_frequency(codes, rate, nominal)
        except ValueError:
            continue
        if 0 < candidate < rate/2:
            fits, _ = tone_pair(a, b, rate, candidate)
            phasor, noise = fits[driver]
            candidates.append((abs(phasor) / max(noise, .5), driver, candidate))
    if not candidates:
        return {"kind": "sine", "frequency_hz": None, "nominal_hz": nominal, "full_span_counts": full_span,
                "channels": {lane: {"status": "no_nominal_tone", "sinad_db": None, "enob_bits": None} for lane in "AB"}}

    _, driver, hz = max(candidates)
    pilot = lanes[driver]
    for _ in range(5):
        fits, _rounding = tone_pair(a, b, rate, hz)
        step = frequency_step(pilot, rate, hz, fits[driver][0])
        if abs(step)*duration < 1e-10:
            break
        # Stay within the main frequency lobe if the source wanders over the record.
        step = max(-.5/duration, min(.5/duration, step))
        hz += step
        if not 0 < hz < rate/2:
            raise ValueError("Fitted sine frequency reaches Nyquist or DC")
    fits, _rounding = tone_pair(a, b, rate, hz)
    phases = sorted(i*hz/rate % 1 for i in range(size))
    phase_bins = len({int(phase*32) for phase in phases})
    max_gap = max(phases[0]+1-phases[-1], max(y-x for x,y in zip(phases, phases[1:])))
    channels = {}
    for lane, codes, (phasor, residual) in zip("AB", lanes, fits):
        amp = abs(phasor)
        row = {"status": "measured", "amplitude_dbfs": None, "residual_rms_counts": residual,
               "sinad_db": None, "enob_bits": None, "block_frequency_range_hz": None}
        channels[lane] = row
        if amp < 8:
            row["status"] = "insufficient_fundamental"
            continue
        row["amplitude_dbfs"] = 20*math.log10(2*amp/full_span)
        if residual < max(1e-9, amp*1e-12):
            row["status"] = "unresolved_residual"
            continue
        row["sinad_db"] = 20*math.log10(amp/(math.sqrt(2)*residual))
        try:
            local = [measured_frequency(codes[k*size//4:(k+1)*size//4], rate, nominal) for k in range(4)]
        except ValueError:
            row["status"] = "unstable_tone"
            continue
        row["block_frequency_range_hz"] = [min(local), max(local)]
        if max(abs(f-hz) for f in local) > 1/duration:
            row["status"] = "unstable_tone"
        elif phase_bins < 32 or max_gap > 1/32 + 1e-9:
            row["status"] = "limited_phase_coverage"
        else:
            row["enob_bits"] = math.log2(full_span/(math.sqrt(12)*residual))
    return {"kind": "sine", "nominal_hz": nominal, "frequency_hz": hz, "full_span_counts": full_span,
            "phase_bins_occupied": phase_bins, "phase_bins_total": 32, "max_phase_gap_cycles": max_gap,
            "channels": channels}
