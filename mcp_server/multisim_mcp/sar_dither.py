"""C10 controlled subtractive dither. Static inputs, four distinct SAR frames."""
import math

from . import sar_linearized as previous

adc, sar = previous.adc, previous.sar
Unverified = adc.Unverified
run = previous.run
APERTURES = (533., 557., 581., 605.)
DITHER = (-.375, .125, .375, -.125)
SCALES = (.95, 1., 1.05)


def sequence(rows):
    if not rows or any(not b[0] > a[0] for a, b in zip(rows, rows[1:])):
        raise Unverified("c10_reference_axis")
    trace = sar.Trace(rows)
    frames = []
    for t in APERTURES:
        start, end = previous.prior.window(t)
        volts = [x[1] for x in trace.window(start, end)]
        if not all(2.7 <= v <= 5.5 for v in volts):
            raise Unverified("invalid_reference_supply")
        refs = [trace.at(t+(i+.5)*sar.PERIOD)[1] for i in range(12)]
        frames.append(dict(aperture_us=t, start_us=start, end_us=end, span_v=max(volts)-min(volts),
                           references_v=refs))
    return frames


def validate(frames):
    if tuple(x["aperture_us"] for x in frames) != APERTURES:
        raise Unverified("c10_frame_schedule")
    for x in frames:
        t, span, refs = x["aperture_us"], x["span_v"], x["references_v"]
        if ((x["start_us"], x["end_us"]) != previous.prior.window(t) or not previous.prior.allowed(t)
                or len(refs) != 12 or not all(2.7 <= v <= 5.5 for v in refs)
                or not max(refs)-min(refs) <= span <= previous.prior.SPAN_V):
            raise Unverified("c10_unstable_reference")


def correct(raws, frames, edges, table, temp):
    """Use only observed codes, programmed nominal dither, VREF and temperature."""
    validate(frames)
    if len(raws) != len(DITHER):
        raise Unverified("c10_incomplete_burst")
    _, coeffs = adc.curve(dict(zip(adc.prior.KNOTS, table)), temp)
    values = []
    for code, frame, offset in zip(raws, frames, DITHER):
        counts = previous.reconstruct(code, frame["references_v"], edges)-offset
        segment, trimmed = adc.convert(table, temp, code)
        gain = coeffs[segment]["gain_q20"]/adc.base.cal.Q
        values.append(trimmed+gain*(counts-code))
    if max(values)-min(values) > 1.1:
        raise Unverified("c10_inconsistent_burst")
    return math.fsum(values)/len(values)


def evaluate(cases, references, temperature=65):
    validate(references)
    # Retain C9's sweep validation, blind-set checks and single-sample control.
    control, evidence = previous.evaluate_frame(cases, references[-1], temperature)
    failed = set(control["failed"])-{"calibrated_inl"}
    results = []
    for row in cases:
        if row["temperature_c"] != temperature:
            continue
        table = adc.table(cases, row["ratio_ppm"])
        for shape, edges in evidence["transitions"].items():
            for scale in SCALES:
                worst = None
                for name in ("validation", "independent", "blind"):
                    for point in row[name]:
                        codes = [sar.convert(point["held_v"]+offset*scale*3.3/4096, frame["references_v"], shape)
                                 for frame, offset in zip(references, DITHER)]
                        corrected = correct(codes, references, edges, table, temperature)
                        error = abs(corrected-adc.base.cal.ideal(point["input_v"]))
                        if worst is None or error > worst["error_lsb"]:
                            worst = dict(error_lsb=error, input_v=point["input_v"], codes=codes,
                                         high=point["high"], step_us=point["step_us"], group=name)
                results.append(dict(worst, shape=shape, scale=scale, ppm=row["ratio_ppm"]))
    peak = max(x["error_lsb"] for x in results)
    if peak >= .45:
        failed.add("dither_error")
    return dict(single_lsb=control["calibrated_lsb"], dither_lsb=peak, failed=sorted(failed),
                max_span_uv=max(x["span_v"] for x in references)*1e6, matching_codes=control["matching_codes"],
                frames=len(DITHER)), dict(control=control, transitions=evidence["transitions"], scores=results,
                                          temperature_c=temperature, dither_lsb=DITHER)
