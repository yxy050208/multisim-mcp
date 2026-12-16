"""Interpolate segmented transfer curves using an external temperature reading."""
from . import sar_temperature as base

Unverified = base.drive.Unverified
KNOTS = (-40, 27, 85)
COUNT = 128


def calibration(exe, deadline, amp, temp, ppm):
    anchors = []
    for u in base.ANCHORS:
        values = [u+(2*i+1-COUNT)/(2*COUNT)*3.3/(4*4096) for i in range(COUNT)]
        samples = [x for j in range(0, COUNT, 16)
                   for x in base.sweep(exe, deadline, amp, temp, values[j:j+16], ratio_ppm=ppm)]
        codes = [x["raw"] for x in samples]
        if codes != sorted(codes) or codes[-1]-codes[0] > 1 or len(codes) != COUNT:
            raise Unverified("c5_reference_sequence")
        anchors.append(dict(input_v=u, mean_code=sum(codes)/COUNT, samples=samples))
    return anchors


def curve(knots, temp):
    if not -40 <= temp <= 85 or sorted(knots) != list(KNOTS):
        raise ValueError("Temperature outside calibrated range or missing calibration")
    lo, hi = KNOTS[:2] if temp <= 27 else KNOTS[1:]
    refs = []
    for key in (lo, hi):
        if tuple(x["input_v"] for x in knots[key]) != base.ANCHORS:
            raise Unverified("c5_reference_order")
    for a, b in zip(knots[lo], knots[hi]):
        code = a["mean_code"]+(b["mean_code"]-a["mean_code"])*(temp-lo)/(hi-lo)
        refs.append(dict(input_v=a["input_v"], mean_code=code))
    return refs, [base.cal.fit(pair) for pair in zip(refs, refs[1:])]


def run(exe, deadline, amp, temp, ppm):
    row = dict(temperature_c=temp, ratio_ppm=ppm, validation=[])
    if temp in KNOTS:
        row["anchors"] = calibration(exe, deadline, amp, temp, ppm)
    for step in (.05, .025):
        for high in (False, True):
            for points in (base.HOLDOUT, base.BLIND):
                samples = base.sweep(exe, deadline, amp, temp, points, high, step, ppm)
                row["validation"].extend(dict(x, high=high, step_us=step) for x in samples)
    return row


def pair_samples(exe, deadline, amp, temp, ppm):
    """Two physical conversions of a steady input with known bipolar stimulus."""
    delta = .25*3.3/(4*4096)
    for step in (.05, .025):
        for high in (False, True):
            for points in (base.HOLDOUT, base.BLIND):
                values = [v+offset for v in points for offset in (-delta, delta)]
                samples = base.sweep(exe, deadline, amp, temp, values, high, step, ppm)
                for j, v in enumerate(points):
                    yield dict(input_v=v, samples=samples[2*j:2*j+2], high=high, step_us=step)

def evaluate(cases):
    if [(x["temperature_c"], x["ratio_ppm"]) for x in cases] != base.CONDITIONS:
        raise Unverified("c5_incomplete_temperature_sweep")
    expected = [(v, high, step) for step in (.05, .025) for high in (False, True)
                for v in base.HOLDOUT+base.BLIND]
    single, paired, held_out = [], [], []
    disagreements = []
    for row in cases:
        ppm, temp = row["ratio_ppm"], row["temperature_c"]
        knots = {x["temperature_c"]: x["anchors"] for x in cases
                 if "anchors" in x and (x["ratio_ppm"] == ppm or x["temperature_c"] == 27)}
        for refs in knots.values():
            for anchor in refs:
                codes = [x["raw"] for x in anchor["samples"]]
                if (len(codes) != COUNT or sorted(codes) != codes or codes[-1]-codes[0] > 1
                        or sum(codes)/COUNT != anchor["mean_code"]):
                    raise Unverified("c5_reference_sequence")
                for i, sample in enumerate(anchor["samples"]):
                    stimulus = anchor["input_v"]+(2*i+1-COUNT)/(2*COUNT)*3.3/(4*4096)
                    if sample["input_v"] != stimulus or sample["raw"] != base.cal.raw_code(sample):
                        raise Unverified("c5_reference_replay")
        refs, coeff = curve(knots, temp)
        row["q20"] = coeff
        for mode in ("validation", "pairs"):
            if [(x["input_v"], x["high"], x["step_us"]) for x in row[mode]] != expected:
                raise Unverified("c5_validation_grid")
            seen = {}
            for y in row[mode]:
                v = y["input_v"]
                samples = [y] if mode == "validation" else y["samples"]
                delta = .25*3.3/(4*4096)
                inputs = [v] if mode == "validation" else [v-delta, v+delta]
                if [x["input_v"] for x in samples] != inputs:
                    raise Unverified("c5_stimulus")
                values = []
                for x in samples:
                    code = base.cal.raw_code(x)
                    if x["raw"] != code or seen.setdefault((x["input_v"], y["high"]), code) != code:
                        raise Unverified("c5_inconsistent_code")
                    if y["high"] and seen[(x["input_v"], False)] != code and y["step_us"] == .025:
                        disagreements.append(dict(mode=mode, temperature_c=temp, ppm=ppm, voltage=v))
                    values.append(base.corrected(code, refs, coeff)[1])
                error = abs(sum(values)/len(values)-base.cal.ideal(v))
                y["residual_lsb"] = error
                if mode == "validation":
                    single.append(error)
                else:
                    paired.append(error)
                    if temp not in KNOTS:
                        held_out.append(error)
    return dict(single_lsb=max(single), paired_lsb=max(paired), interpolated_lsb=max(held_out),
                single_passed=max(single) <= .5, paired_passed=max(paired) <= .5,
                preload_disagreements=disagreements, requires_external_dither=True, calibration_codes=7*COUNT*len(base.ANCHORS),
                validation_codes=len(single)+2*len(paired))
