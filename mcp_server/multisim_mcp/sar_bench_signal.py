"""Paired fundamental fits and resolution-aware comparisons in raw ADC counts."""
import cmath
from dataclasses import dataclass
import math
from statistics import fmean


@dataclass
class ToneBlock:
    hz: float
    a: complex
    b: complex
    rounding_counts: float


def measured_frequency(samples, rate, nominal, times=None):
    """Regress the times of successive positive crossings against cycle number."""
    center = fmean(samples)
    hysteresis = (max(samples)-min(samples)) * .12
    edges = []
    armed = False
    previous = samples[0] - center
    for index, sample in enumerate(samples[1:], 1):
        current = sample - center
        if previous < -hysteresis:
            armed = True
        if armed and previous <= 0 < current:
            fraction = -previous/(current-previous)
            edge = (index-1+fraction if times is None else
                    (times[index-1]-times[0]) + fraction*(times[index]-times[index-1]))
            edges.append(edge)
            armed = False
        previous = current
    if len(edges) < 5:
        raise ValueError("Insufficient crossings on the driven channel")
    mid = (len(edges)-1)/2
    period = sum((i-mid)*v for i,v in enumerate(edges)) / sum((i-mid)**2 for i in range(len(edges)))
    hz = (rate if times is None else 1.)/period
    if abs(hz/nominal-1) > .05:
        raise ValueError(f"Measured {hz:.3f} Hz outside the nominal {nominal:g} Hz search band")
    return hz


def tone_pair(a, b, rate, hz, times=None):
    """Least squares at a shared frequency with an independent DC offset on each lane."""
    angles = ([math.tau*hz/rate*i for i in range(len(a))] if times is None else
              [math.tau*hz*(t-times[0]) for t in times])
    cos = [math.cos(x) for x in angles]
    sin = [math.sin(x) for x in angles]
    mc, ms = fmean(cos), fmean(sin)
    cos = [x-mc for x in cos]
    sin = [x-ms for x in sin]
    cc, ss = sum(x*x for x in cos), sum(x*x for x in sin)
    cs = sum(x*y for x,y in zip(cos, sin))
    det = cc*ss - cs*cs
    if det < 1e-6*len(a)**2:
        raise ValueError("Degenerate phase sampling at this sample rate")

    def fit(samples):
        offset = fmean(samples)
        ac = [v-offset for v in samples]
        c = sum(v*x for v,x in zip(ac,cos))
        s = sum(v*y for v,y in zip(ac,sin))
        real, imag = (ss*c-cs*s)/det, (cs*c-cc*s)/det
        rms = math.sqrt(fmean((v-real*x+imag*y)**2 for v,x,y in zip(ac,cos,sin)))
        return complex(real,imag), rms

    # Triangle bound on the fitted phasor for any half-count rounding error on each input sample.
    rounding = .5 * sum(math.hypot(ss*x-cs*y, cs*x-cc*y) for x,y in zip(cos,sin)) / det
    return (fit(a), fit(b)), rounding


def fit_capture(capture, nominal, role):
    rate = capture.rate
    if rate <= 2*nominal:
        raise ValueError("Tone must be strictly below Nyquist for phase and crosstalk measurements")
    # Use all frames, including a noncoherent tail. Keep blocks short enough to follow modest source drift.
    frames = len(capture.a)
    if frames*nominal/rate < 64:
        raise ValueError("Record at least 64 tone cycles for eight independent frame blocks")
    blocks = max(8, round(frames*nominal/(16*rate)))
    driven = 1 if role == "drive_b" else 0
    fits = []
    for i in range(blocks):
        lo, hi = i*frames//blocks, (i+1)*frames//blocks
        lanes = capture.a[lo:hi], capture.b[lo:hi]
        times = capture.times[lo:hi] if capture.times is not None else None
        hz = nominal if role == "quiet" else measured_frequency(lanes[driven], rate, nominal, times)
        if hz*2 >= rate:
            raise ValueError("Measured tone reaches Nyquist")
        results, rounding = tone_pair(*lanes, rate, hz, times)
        active = (0, 1) if role.startswith("common") else (() if role == "quiet" else (driven,))
        for k in active:
            amplitude, residual = abs(results[k][0]), results[k][1]
            if amplitude < max(8, 2*rounding) or residual > .12*amplitude:
                raise ValueError(f"{role}: insufficient clean fundamental on channel {'AB'[k]} in block {i+1}")
        if role.startswith("drive") and abs(results[1-driven][0]) > 1.2*abs(results[driven][0]):
            raise ValueError(f"{role}: the declared quiet lane dominates the drive")
        fits.append(ToneBlock(hz, results[0][0], results[1][0], rounding))
    return fits


def phase_run(blocks):
    angles = [-cmath.phase(row.b/row.a) for row in blocks]  # B later than A is positive.
    center = cmath.phase(sum(cmath.exp(1j*x) for x in angles))
    delays = [(center+math.remainder(x-center, 2*math.pi))*1e9/(2*math.pi*row.hz)
              for x,row in zip(angles, blocks)]
    mean = fmean(delays)
    rounding = max(sum(math.asin(min(1., row.rounding_counts/abs(v))) for v in (row.a,row.b))
                   * 1e9/(2*math.pi*row.hz) for row in blocks)
    return {"b_minus_a_ns": mean, "worst_rounding_ns": rounding, "max_block_deviation_ns": max(abs(v-mean) for v in delays),
            "frequency_range_hz": [min(row.hz for row in blocks), max(row.hz for row in blocks)],
            "blocks": len(blocks)}


def coupling(driven, blocks, quiet, model_db):
    """Use the complex victim/drive ratio within each shared frame block, then combine."""
    drive = [row.b if driven == "B" else row.a for row in blocks]
    victim = [row.a if driven == "B" else row.b for row in blocks]
    ratios = [v/d for v,d in zip(victim, drive)]
    ratio = sum(ratios)/len(ratios)
    mag = abs(ratio)
    result = {"drive": driven, "simulated_db": model_db, "blocks": len(blocks),
              "frequency_range_hz": [min(r.hz for r in blocks), max(r.hz for r in blocks)],
              "measured_db": None, "measured_minus_simulated_db": None}
    if not quiet:
        return {**result, "status": "missing_quiet_control"}
    background = max(abs(row.a if driven == "B" else row.b) for row in quiet)
    scatter = max(abs(z-ratio) for z in ratios)
    rounding = max(row.rounding_counts for row in blocks)
    idle_rounding = max(row.rounding_counts for row in quiet)
    floor = scatter + (rounding*(1+mag) + background + idle_rounding)/(min(abs(x) for x in drive)-rounding)
    result.update(resolution_db=20*math.log10(floor), upper_bound_db=20*math.log10(mag+floor),
                  idle_tone_peak_counts=background)
    if mag <= floor:
        return {**result, "status": "upper_bound"}
    db = 20*math.log10(mag)
    return {**result, "status": "resolved", "measured_db": db, "lower_bound_db": 20*math.log10(mag-floor),
            "measured_minus_simulated_db": db-model_db}
