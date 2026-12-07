"""Unweighted statistics for a voltage-reference trace acquired on an independent instrument."""
import csv
import hashlib
import io
import math
from statistics import fmean, median, pstdev

from .sar_bench_capture import field_text, finite, original_source


def reference_trace(root, spec, board_id, project_nominal=None):
    summary, _, _ = read_reference(root, spec, board_id, project_nominal)
    summary.pop("columns")
    return summary


def read_reference(root, spec, board_id, project_nominal=None):
    if not isinstance(spec, dict):
        raise ValueError("Each reference trace must be an object")
    name = field_text(spec, "file")
    point = field_text(spec, "point")
    instrument = field_text(spec, "instrument")
    bandwidth = field_text(spec, "bandwidth")
    coupling = spec.get("coupling")
    if coupling not in ("ac", "dc"):
        raise ValueError("Specify ac or dc coupling for the reference instrument")
    if field_text(spec, "board_id") != board_id:
        raise ValueError("Reference trace board_id differs from the manifest")
    nominal = finite(spec.get("nominal_v"), "nominal_v")
    if nominal <= 0 or (project_nominal is not None and not math.isclose(nominal, project_nominal)):
        raise ValueError("Reference nominal voltage must match the declared measurement target")
    raw = (root/name).read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if "sha256" in spec and spec["sha256"] != digest:
        raise ValueError(f"Reference trace SHA-256 mismatch for {name}")
    rows = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    times, volts = [], []
    try:
        header = next(rows, None)
        if header not in (["time_s", "voltage_v"], ["time_s", "positive_v", "negative_v"]):
            raise ValueError("Expected reference header time_s,voltage_v or time_s,positive_v,negative_v")
        for row in rows:
            if len(row) != len(header):
                raise ValueError("Reference readings must match their column header")
            t, v, *negative = map(float, row)
            if negative:
                v -= negative[0]
            if not math.isfinite(t) or not math.isfinite(v) or (times and t <= times[-1]):
                raise ValueError("Reference readings need finite values and strictly increasing timestamps")
            times.append(t)
            volts.append(v)
    except csv.Error as exc:
        raise ValueError("Invalid reference trace CSV") from exc
    if len(times) < 2:
        raise ValueError("Reference trace needs at least two timestamped readings")
    intervals = [b-a for a,b in zip(times, times[1:])]
    try:
        rms = pstdev(volts)
        mean = fmean(volts)
    except OverflowError as exc:
        raise ValueError("Reference readings exceed the numeric range") from exc
    span = max(volts)-min(volts)
    result = {
        "file": name, "sha256": digest, "point": point, "board_id": board_id, "instrument": instrument,
        "bandwidth": bandwidth, "coupling": coupling, "columns": header, "nominal_v": nominal, "readings": len(times),
        "start_s": times[0], "end_s": times[-1], "duration_s": times[-1]-times[0],
        "interval_s": {"min": min(intervals), "median": median(intervals), "max": max(intervals)},
        "ac_rms_v": rms, "peak_to_peak_v": span, "ac_rms_ppm": rms/nominal*1e6,
        "peak_to_peak_ppm": span/nominal*1e6, "dc_mean_v": None, "dc_median_v": None,
        "dc_error_ppm": None, "end_minus_start_ppm": None,
    }
    if coupling == "dc":
        result.update(dc_mean_v=mean, dc_median_v=median(volts), dc_error_ppm=(mean-nominal)/nominal*1e6,
                      end_minus_start_ppm=(volts[-1]-volts[0])/nominal*1e6)
    if not all(math.isfinite(value) for value in result.values() if isinstance(value, float)):
        raise ValueError("Reference statistics exceed the numeric range")
    if "original" in spec:
        result["original"] = original_source(root, spec["original"])
    return result, times, volts
