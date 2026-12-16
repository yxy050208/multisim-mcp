"""C8 quiet conversion windows and independent verification points."""
from . import sar_reference_replay as sar

adc = sar.adc
Unverified = adc.Unverified
NEW = (.083, .157, .237, .296, .438, .539, .623, .734)
APERTURES = (585., 595., 605., 622., 626., 630.02, 634.)
EXCLUDE = (621., 635.)


def run(exe, deadline, amp, temp, ppm):
    case = adc.run(exe, deadline, amp, temp, ppm)
    case["independent"] = [
        dict(x, high=high, step_us=step)
        for step in (.05, .025) for high in (False, True)
        for x in adc.base.sweep(exe, deadline, amp, temp, NEW, high, step, ppm)]
    return case

# Reserve 0.1 nominal ADC count for reference movement over the entire transaction.
SPAN_V = .1*3.3/4096


def window(aperture):
    return aperture-1.5*sar.PERIOD, aperture+12*sar.PERIOD


def allowed(aperture):
    start, end = window(aperture)
    return end < EXCLUDE[0] or start > EXCLUDE[1]


def sequence(rows):
    if not rows or any(b[0] <= a[0] for a, b in zip(rows, rows[1:])):
        raise Unverified("quiet_time_axis")
    tr = sar.Trace(rows)
    result = []
    for aperture in APERTURES:
        start, end = window(aperture)
        rail = [x[1] for x in tr.window(start, end)]
        if not all(2.7 <= v <= 5.5 for v in rail):
            raise Unverified("invalid_reference_supply")
        refs = [tr.at(aperture+(i+.5)*sar.PERIOD)[1] for i in range(12)]
        result.append(dict(aperture_us=aperture, start_us=start, end_us=end,
                           span_v=max(rail)-min(rail), references_v=refs))
    return result


def select(windows):
    if tuple(x["aperture_us"] for x in windows) != APERTURES:
        raise Unverified("incomplete_quiet_windows")
    candidates = []
    for x in windows:
        aperture, refs, span = x["aperture_us"], x["references_v"], x["span_v"]
        if ((x["start_us"], x["end_us"]) != window(aperture) or len(refs) != 12
                or not all(2.7 <= v <= 5.5 for v in refs) or not max(refs)-min(refs) <= span <= 2.8):
            raise Unverified("invalid_quiet_window")
        if allowed(aperture) and span <= SPAN_V:
            candidates.append(x)
    if not candidates:
        raise Unverified("no_quiet_window")
    return min(candidates, key=lambda x: (x["span_v"], x["aperture_us"]))


def independent(cases):
    expected = [(v, high, step) for step in (.05, .025) for high in (False, True) for v in NEW]
    worst, failed = 0., set()
    for row in cases:
        samples = row.get("independent", [])
        if [(x["input_v"], x["high"], x["step_us"]) for x in samples] != expected:
            raise Unverified("independent_grid")
        table = adc.table(cases, row["ratio_ppm"])
        seen = {}
        for x in samples:
            v, code = x["input_v"], adc.base.cal.raw_code(x)
            if code != x["raw"] or seen.setdefault(v, code) != code:
                failed.add("independent_code_disagreement")
            _, corrected = adc.convert(table, row["temperature_c"], code)
            worst = max(worst, abs(corrected-adc.base.cal.ideal(v)))
    if worst >= .5:
        failed.add("independent_static")
    return worst, failed


def evaluate(cases, references, temperature=65):
    chosen = select(references)
    baseline = adc.evaluate(cases)
    static, failed = independent(cases)
    failed.update(baseline["failed"])
    results = []
    for row in cases:
        if row["temperature_c"] != temperature:
            continue
        ppm = row["ratio_ppm"]
        table = adc.table(cases, ppm)
        for group in ("validation", "independent"):
            for shape in sar.SHAPES:
                score = sar.replay(row[group], chosen["references_v"], table, temperature, shape)
                results.append(dict(score, ppm=ppm, shape=shape, group=group, count=len(row[group])))
    if not results:
        raise Unverified("missing_matching_temperature")
    metrics = dict(selected_us=chosen["aperture_us"], span_uv=chosen["span_v"]*1e6,
                   static_lsb=baseline["worst_lsb"], independent_static_lsb=static,
                   calibration_codes=baseline["calibration_codes"], validation_codes=baseline["validation_codes"],
                   independent_codes=len(cases)*4*len(NEW), temperature_c=temperature)
    for group in ("independent", "validation"):
        for shape, label in ((False, "ideal"), (True, "stress")):
            subset = [v for v in results if v["group"] == group and (shape or v["shape"] == 0)]
            for key, method in (("error_lsb", "fixed"), ("reconstructed_lsb", "reconstructed")):
                name = f"{group}_{method}_{label}_lsb"
                metrics[name] = max(x[key] for x in subset)
                if metrics[name] >= .5:
                    failed.add(name)
    return dict(metrics, failed=sorted(failed)), results
