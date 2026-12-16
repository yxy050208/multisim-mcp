"""Single-conversion SAR replay with a time-varying VDD/VREF and bounded INL examples."""
import math

from . import sar_edges as adc
from .rail_sar_metrics import Trace

Unverified = adc.Unverified
PERIOD = 1.25
APERTURES = (605., 622., 626., 630.02, 634.)
SHAPES = (0, -1, 1)


def convert(held, references, shape):
    """Ideal binary search with monotone, shifted transition levels."""
    if (len(references) != 12 or not all(2.7 <= v <= 5.5 for v in references)
            or shape not in SHAPES or not 0 < held < min(references)):
        raise Unverified("invalid_sar_reference")
    code = 0
    for bit, rail in zip(range(11, -1, -1), references):
        trial = code | (1 << bit)
        offset = shape*math.sin(2*math.pi*(trial-1)/4094)
        if 4096*held >= (trial-.5+offset)*rail:
            code = trial
    return code


def center(raw, refs):
    """Intersect the twelve inequalities for the observed word, assuming zero INL."""
    if (type(raw) is not int or not 0 < raw < 4095 or len(refs) != 12
            or not all(2.7 <= v <= 5.5 for v in refs)):
        raise Unverified("invalid_sar_code")
    low, high, prefix = 0., min(refs), 0
    for bit, rail in zip(range(11, -1, -1), refs):
        trial = prefix | (1 << bit)
        threshold = (trial-.5)*rail/4096
        if raw & (1 << bit):
            low, prefix = max(low, threshold), trial
        else:
            high = min(high, threshold)
    if high <= low:
        raise Unverified("empty_sar_interval")
    return (low+high)*2048/3.3


def sequence(rows):
    tr = Trace(rows)
    # End-of-acquisition times. Mid-cycle decisions are an explicit assumption.
    return [[tr.at(start+(i+.5)*PERIOD)[1] for i in range(12)] for start in APERTURES]


def replay(samples, refs, table, temp, shape):
    worst = None
    _, coefficients = adc.curve(dict(zip(adc.prior.KNOTS, table)), temp)
    rebuilt = 0.
    for x in samples:
        code = convert(x["held_v"], refs, shape)
        segment, corrected = adc.convert(table, temp, code)
        gain = coefficients[segment]["gain_q20"]/adc.base.cal.Q
        estimate = corrected + (center(code, refs)-code)*gain
        rebuilt = max(rebuilt, abs(estimate-adc.base.cal.ideal(x["input_v"])))
        err = abs(corrected-adc.base.cal.ideal(x["input_v"]))
        if worst is None or err > worst["error_lsb"]:
            worst = dict(input_v=x["input_v"], raw=code, error_lsb=err, high=x["high"], step_us=x["step_us"])
    return dict(worst, reconstructed_lsb=rebuilt)


def evaluate(cases, references):
    baseline = adc.evaluate(cases)
    if len(references) != len(APERTURES):
        raise Unverified("missing_apertures")
    # Choose timing using only the original HOLDOUT subset. Keep BLIND and FRESH unseen.
    rows = [row for row in cases if row["temperature_c"] == 65]
    results = []
    for start, refs in zip(APERTURES, references):
        train, test = [], []
        for row in rows:
            ppm = row["ratio_ppm"]
            table = adc.table(cases, ppm)
            for dest, inputs in ((train, adc.base.HOLDOUT), (test, adc.base.BLIND+adc.FRESH)):
                samples = [x for x in row["validation"] if x["input_v"] in inputs]
                for amplitude in SHAPES:
                    worst = replay(samples, refs, table, 65, amplitude)
                    dest.append(dict(worst, ppm=ppm, shape=amplitude, count=len(samples)))
        results.append(dict(aperture_us=start, references_v=refs, train=train, test=test,
                            score=max(x["error_lsb"] for x in train)))
    selected = min(results, key=lambda x: (x["score"], x["aperture_us"]))
    peak = max(x["error_lsb"] for x in selected["test"])
    nominal = max(x["error_lsb"] for x in selected["test"] if x["shape"] == 0)
    worst = max(x["error_lsb"] for r in results for x in r["test"])
    timed = min(results, key=lambda x: max(v["reconstructed_lsb"] for v in x["train"]))
    restored = max(v["reconstructed_lsb"] for v in timed["test"])
    restored_ideal = max(v["reconstructed_lsb"] for v in timed["test"] if v["shape"] == 0)
    failed = list(baseline["failed"])
    if restored >= .5:
        failed.append("reconstructed_with_inl")
    if nominal >= .5:
        failed.append("dynamic_reference")
    if peak >= .5:
        failed.append("with_inl")
    if worst >= .5:
        failed.append("unrestricted_timing")
    metrics = dict(reconstructed_us=timed["aperture_us"], reconstructed_stress_lsb=restored,
                   reconstructed_ideal_lsb=restored_ideal, static_lsb=baseline["worst_lsb"], selected_us=selected["aperture_us"],
                   selected_ideal_lsb=nominal, selected_stress_lsb=peak,
                   unrestricted_lsb=worst, failed=failed)
    return metrics, results
