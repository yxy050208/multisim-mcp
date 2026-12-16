"""C6 transition-level calibration. No added runtime stimulus or holdout fitting."""
from . import sar_compensation as prior

base = prior.base
Unverified = prior.Unverified
LSB_IN = 3.3/(4*4096)
ROUNDS = 13
FRESH = (.097, .189, .263, .347, .417, .526, .602, .701)


def references(read):
    # Find a transition near each reference using only known applied DC
    # voltages and integer codes. Bracket all five in parallel per sweep.
    centers = base.ANCHORS
    left = [v-.75*LSB_IN for v in centers]
    right = [v+.75*LSB_IN for v in centers]

    def sample(levels):
        rows = read(levels)
        if ([x["input_v"] for x in rows] != levels or
                any(type(x["raw"]) is not int or not 0 < x["raw"] < 4095 for x in rows)):
            raise Unverified("c6_bad_reference")
        return [x["raw"] for x in rows]

    low, high = sample(left), sample(right)
    if any(b-a not in (1, 2) for a, b in zip(low, high)):
        raise Unverified("c6_missing_transition")
    for _ in range(ROUNDS):
        mid = [(a+b)/2 for a, b in zip(left, right)]
        for i, value in enumerate(sample(mid)):
            if not low[i] <= value <= high[i]:
                raise Unverified("c6_non_monotone_transition")
            if value == low[i]:
                left[i] = mid[i]
            else:
                right[i], high[i] = mid[i], value
    refs = []
    for a, b, n, m in zip(left, right, low, high):
        if m != n+1 or not 0 < b-a < .0002*LSB_IN:
            raise Unverified("c6_transition_width")
        refs.append(dict(input_v=(a+b)/2, mean_code=n+.5, low_v=a, high_v=b))
    return refs


def run(exe, deadline, amp, temp, ppm):
    row = dict(temperature_c=temp, ratio_ppm=ppm, validation=[])
    if temp in prior.KNOTS:
        row["sweeps"] = []

        def read(levels):
            samples = base.sweep(exe, deadline, amp, temp, levels, ratio_ppm=ppm)
            row["sweeps"].append(samples)
            return samples
        row["anchors"] = references(read)
    for step in (.05, .025):
        for high in (False, True):
            for points in (base.HOLDOUT, base.BLIND, FRESH):
                samples = base.sweep(exe, deadline, amp, temp, points, high, step, ppm)
                row["validation"].extend(dict(x, high=high, step_us=step) for x in samples)
    return row


def curve(knots, temp):
    """Interpolate both coordinates of each transition between thermal knots."""
    if sorted(knots) != list(prior.KNOTS) or not -40 <= temp <= 85:
        raise ValueError("Missing C6 reference temperature or outside calibration")
    lo, hi = prior.KNOTS[:2] if temp <= 27 else prior.KNOTS[1:]
    if any(len(rows) != len(base.ANCHORS) for rows in knots.values()):
        raise Unverified("c6_transition_count")
    refs = [{k: a[k]+(b[k]-a[k])*(temp-lo)/(hi-lo) for k in ("input_v", "mean_code")}
            for a, b in zip(knots[lo], knots[hi])]
    return refs, [base.cal.fit(pair) for pair in zip(refs, refs[1:])]


def table(cases, ppm):
    """Export only transition coordinates for a given drift scenario."""
    rows = [r for r in cases if r["temperature_c"] in prior.KNOTS
            and (r["ratio_ppm"] == ppm or r["temperature_c"] == 27)]
    rows.sort(key=lambda row: row["temperature_c"])
    if tuple(r["temperature_c"] for r in rows) != prior.KNOTS:
        raise Unverified("c6_missing_calibration")
    return [[{k: x[k] for k in ("input_v", "mean_code")} for x in row["anchors"]] for row in rows]


def convert(transitions, temperature_c, raw):
    """Return segment and corrected fractional code, without knowing the input."""
    if type(raw) is not int or not 0 <= raw < 4096 or len(transitions) != len(prior.KNOTS):
        raise ValueError("Expected a single 12-bit code and three reference sets")
    for group in transitions:
        if len(group) != len(base.ANCHORS) or any(
                not abs(x["input_v"]-center) <= .75*LSB_IN or not 0 < x["mean_code"] < 4095
                for x, center in zip(group, base.ANCHORS)):
            raise Unverified("c6_invalid_table")
        if any(x["mean_code"] >= y["mean_code"] for x, y in zip(group, group[1:])):
            raise Unverified("c6_non_monotone_table")
    return base.corrected(raw, *curve(dict(zip(prior.KNOTS, transitions)), temperature_c))


def evaluate(cases):
    if [(x["temperature_c"], x["ratio_ppm"]) for x in cases] != base.CONDITIONS:
        raise Unverified("c6_temperature_matrix")
    calibration, errors, fresh, interpolated = 0, [], [], []
    limits = []
    for row in cases:
        if row["temperature_c"] not in prior.KNOTS:
            if "anchors" in row or "sweeps" in row:
                raise Unverified("c6_validation_leak")
            continue
        sweeps = row["sweeps"]
        if len(sweeps) != ROUNDS+2 or any(x["raw"] != base.cal.raw_code(x) for s in sweeps for x in s):
            raise Unverified("c6_reference_codes")
        samples = iter(sweeps)
        if references(lambda _: next(samples)) != row["anchors"]:
            raise Unverified("c6_reference_replay")
        calibration += sum(map(len, sweeps))

    expected = [(v, high, step) for step in (.05, .025) for high in (False, True)
                for v in base.HOLDOUT+base.BLIND+FRESH]
    for row in cases:
        temp, ppm = row["temperature_c"], row["ratio_ppm"]
        transitions = table(cases, ppm)
        _, row["q20"] = curve(dict(zip(prior.KNOTS, transitions)), temp)
        if [(x["input_v"], x["high"], x["step_us"]) for x in row["validation"]] != expected:
            raise Unverified("c6_validation_grid")
        seen = {}
        for sample in row["validation"]:
            v = sample["input_v"]
            code = base.cal.raw_code(sample)
            if code != sample["raw"] or seen.setdefault(v, code) != code:
                limits.append("raw_code_disagreement")
            index, value = convert(transitions, temp, code)
            err = abs(value-base.cal.ideal(v))
            sample.update(segment=index, error_lsb=err)
            errors.append(err)
            if v in FRESH:
                fresh.append(err)
            if temp not in prior.KNOTS:
                interpolated.append(err)
    if max(errors) > .5:
        limits.append("single_conversion_error")
    return dict(worst_lsb=max(errors), interpolated_lsb=max(interpolated), fresh_lsb=max(fresh),
                calibration_codes=calibration, validation_codes=len(errors), runtime_conversions=1,
                requires_external_dither=False, failed=sorted(set(limits)))
