"""Bipolar response, interstage compression and band-limited input disturbance."""
from __future__ import annotations

import math
from types import SimpleNamespace

from .gain_acceptance import GainEvidenceError
from .large_signal import _edge, interpolate, validate_trace
from .loop_stability import channels


def stimulus(fc, peak):
    # Three holds followed by three periods of a reproducible 16-tone signal.
    # Its input is 10 mV RMS. Only the last period is used for measurement.
    period = [math.sqrt(2/16)*.01*sum(math.sin(2*math.pi*k*i/625+math.pi*k*(k-1)/16)
                                      for k in range(1, 17)) for i in range(625)]
    # Start and end at zero so repeated PWL runs have an explicit common
    # initial condition even on hosts that retain the prior final sample.
    x = [0.]+[-peak]*874+[peak]*875+[-peak]*875+period*3+[0.]
    return [i/(125*fc) for i in range(len(x))], x


def trace(data, names, drive):
    # Check every channel for identical, undecimated sampling before reusing
    # the single-stage input and supply validation on the four relevant probes.
    axis, signals = channels(data, names, "tran")
    subset = [names[i] for i in (0, -3, -2, -1)]
    validate_trace(dict(data, requested_outputs=subset, ready_outputs=subset), subset, drive)
    if any(abs(y[0]-v) > .001 for y, v in zip(signals[-2:], [15., -15.])):
        raise GainEvidenceError("rail", "双电源读回与设计的 ±15 V 不符。")
    return axis, signals


def disturbance(t, y, fc, freq, h):
    samples = [interpolate(t, y, (3875+i)/(125*fc)) for i in range(625)]
    dc = math.fsum(samples)/len(samples)
    rms = math.sqrt(math.fsum((v-dc)**2 for v in samples)/len(samples))
    gains = [abs(z) for z in h]
    predicted = .01*math.sqrt(sum(interpolate(freq, gains, k*fc/5)**2 for k in range(1, 17))/16)
    if predicted <= 1e-10:
        raise GainEvidenceError("disturbance", "交流响应过低，无法核对带限扰动。")
    return dict(input_rms_mv=10., output_rms_mv=1000*rms, predicted_mv=1000*predicted,
                discrepancy_pct=100*abs(rms/predicted-1))


def measure(t, signals, goal, freq, ac):
    cfg = goal["robustness"]
    fc, peak = goal["cutoff_hz"], cfg["input_vpk"]
    hold, dt = 7/fc, .008/fc
    plan = SimpleNamespace(min_slew_v_us=0., settling_band_pct=1.,
                           max_settling_us=cfg["max_settling_us"], max_overshoot_pct=cfg["max_overshoot_pct"])
    rows = []
    for i, values in enumerate(signals[1:-2], 1):
        extreme = [v for time, v in zip(t, values) if hold-dt <= time < 3*hold-dt]
        headroom = min(15-max(extreme), min(extreme)+15)
        low, high = [math.fsum(interpolate(t, values, (j-.1+k*.0009)*hold) for k in range(100))/100
                     for j in (3, 2)]
        target = peak*ac[i][0].real
        if abs(target) < 1e-8:
            raise GainEvidenceError("gain", "低频幅度不足以核对阶跃。")
        compression = 100*(1-(high-low)/(2*target))
        rows.append(dict(stage=i, min_v=min(extreme), max_v=max(extreme), headroom_v=headroom,
                         compression_pct=compression, plateau_v=[low, high],
                         saturation_suspected=headroom < 1.5 and compression > 2.))
    last = rows[-1]
    low, high = last["plateau_v"]
    if abs(high-low) < 1e-8:
        raise GainEvidenceError("step", "输出缺少可分辨的阶跃。")
    edges = [_edge(t, signals[-3], j*hold-dt, (j+1)*hold-dt, a, b, plan)
             for j, a, b in ((1, low, high), (2, high, low))]
    failed = []
    if any(x["saturation_suspected"] for x in rows):
        failed.append("疑似饱和")
    if any(x["headroom_v"] < cfg["min_headroom_v"] for x in rows):
        failed.append("摆幅余量")
    if any(abs(x["compression_pct"]) > 2 for x in rows):
        failed.append("阶跃幅度")
    if any(e["failed"] for e in edges):
        failed.append("阶跃响应")
    disturbed = disturbance(t, signals[-3], fc, freq, ac[-1])
    if disturbed["discrepancy_pct"] > 5:
        failed.append("带限扰动")
    return dict(stages=rows, rise=edges[0], fall=edges[1], disturbance=disturbed, failed=failed)
