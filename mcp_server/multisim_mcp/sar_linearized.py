"""C9 per-device SAR transition calibration, independent of the analogue trim."""
import math

from . import sar_quiet as prior

adc = prior.adc
sar = prior.sar
Unverified = adc.Unverified
NEW = (.072, .145, .268, .328, .412, .517, .657, .741)
sequence = prior.sequence


def run(exe, deadline, amp, temp, ppm):
    case = prior.run(exe, deadline, amp, temp, ppm)
    case["blind"] = [
        dict(x, high=high, step_us=step)
        for step in (.05, .025) for high in (False, True)
        for x in adc.base.sweep(exe, deadline, amp, temp, NEW, high, step, ppm)]
    return case


class TransitionTable(tuple):
    """4095 ordered code edges expressed in nominal counts at calibration VREF."""

    def __new__(cls, values):
        values = tuple(values)
        if (len(values) != 4095 or not all(
                type(v) in (int, float) and math.isfinite(v) and i-1.75 <= v <= i+.75
                for i, v in enumerate(values, 1)) or values[0] <= 0 or values[-1] >= 4096
                or any(a >= b for a, b in zip(values, values[1:]))):
            raise Unverified("invalid_sar_transition_table")
        return super().__new__(cls, values)


def calibrate(read):
    """Bracket 4095 thresholds in counts. read receives a fraction of actual VREF."""
    edges = []
    for code in range(1, 4096):
        low, high = max(.001, code-1.75), min(4095.999, code+.75)
        a, b = read(low/4096), read(high/4096)
        if not (type(a) is type(b) is int and 0 <= a < code <= b <= 4095):
            raise Unverified("missing_sar_transition")
        for _ in range(16):
            mid = (low+high)/2
            value = read(mid/4096)
            if type(value) is not int or not a <= value <= b:
                raise Unverified("nonmonotone_sar_sweep")
            if value < code:
                low, a = mid, value
            else:
                high, b = mid, value
        if a != code-1 or b != code or (edges and low <= edges[-1]):
            raise Unverified("missing_sar_code")
        edges.append((low+high)/2)
    return TransitionTable(edges)


def reconstruct(raw, references, edges):
    """Intersect decision bounds using measured transitions. No knowledge of input or INL sign."""
    if (type(raw) is not int or not 0 < raw < 4095 or len(edges) != 4095
            or len(references) != 12 or not all(2.7 <= x <= 5.5 for x in references)):
        raise Unverified("bad_sar_measurement")
    if not isinstance(edges, TransitionTable):
        edges = TransitionTable(edges)
    low, high, prefix = 0., min(references), 0
    for bit, rail in zip(range(11, -1, -1), references):
        trial = prefix | (1 << bit)
        edge = edges[trial-1]
        threshold = edge*rail/4096
        if raw & (1 << bit):
            low, prefix = max(low, threshold), trial
        else:
            high = min(high, threshold)
    if not high > low:
        raise Unverified("empty_sar_interval")
    return (low+high)*2048/3.3


def model_edges():
    # The virtual calibration source has its own transfer sweep. No board input
    # or timing validation level is used to extract the code transitions.
    return {s: calibrate(lambda fraction: sar.convert(3.3*fraction, [3.3]*12, s))
            for s in sar.SHAPES}


def evaluate(cases, references, temperature=65):
    return evaluate_frame(cases, prior.select(references), temperature)


def evaluate_frame(cases, chosen, temperature):
    refs = chosen["references_v"]
    baseline = adc.evaluate(cases)
    _, failed = prior.independent(cases)
    failed.update(baseline["failed"])
    expected = [(v, high, step) for step in (.05, .025) for high in (False, True) for v in NEW]
    for row in cases:
        blind = row.get("blind", [])
        if [(x["input_v"], x["high"], x["step_us"]) for x in blind] != expected:
            raise Unverified("c9_blind_grid")
        if any(adc.base.cal.raw_code(x) != x["raw"] for x in blind):
            raise Unverified("c9_blind_code")
    levels = model_edges()
    widest = max(b-a for edges in levels.values() for a, b in zip(edges, edges[1:]))
    results = []
    for row in cases:
        if row["temperature_c"] != temperature:
            continue
        ppm = row["ratio_ppm"]
        table = adc.table(cases, ppm)
        _, coeffs = adc.curve(dict(zip(adc.prior.KNOTS, table)), temperature)
        for shape, edges in levels.items():
            for group in ("validation", "independent", "blind"):
                before, after, worst = 0., 0., None
                for sample in row[group]:
                    raw = sar.convert(sample["held_v"], refs, shape)
                    segment, corrected = adc.convert(table, temperature, raw)
                    gain = coeffs[segment]["gain_q20"]/adc.base.cal.Q
                    actual = adc.base.cal.ideal(sample["input_v"])
                    old = corrected+gain*(sar.center(raw, refs)-raw)
                    new = corrected+gain*(reconstruct(raw, refs, edges)-raw)
                    before = max(before, abs(old-actual))
                    if worst is None or abs(new-actual) > after:
                        after = abs(new-actual)
                        worst = dict(input_v=sample["input_v"], raw=raw, high=sample["high"],
                                     step_us=sample["step_us"])
                results.append(dict(shape=shape, group=group, ppm=ppm, before=before,
                                    after=after, worst=worst, count=len(row[group])))
    if not results:
        raise Unverified("missing_matching_temperature")
    peak = max(x["after"] for x in results)
    if peak >= .5:
        failed.add("calibrated_inl")
    return dict(widest_bin_lsb=widest, before_lsb=max(x["before"] for x in results), calibrated_lsb=peak,
                blind_lsb=max(x["after"] for x in results if x["group"] == "blind"),
                selected_us=chosen["aperture_us"], span_uv=chosen["span_v"]*1e6,
                matching_codes=sum(x["count"] for x in results if x["shape"] == 0),
                failed=sorted(failed)), dict(scores=results, transitions=levels, temperature_c=temperature)
