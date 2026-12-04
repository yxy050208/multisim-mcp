"""Recover the two AD7866 words from a continuous four-probe digital capture."""
from array import array
import csv
from fractions import Fraction
import hashlib

from .sar_logic_formats import FS, LogicEventError, csv_events, probe_names, seconds_text, vcd_events


LOGIC_FORMATS = ("ad7866_vcd", "ad7866_digital_csv")


class LogicCaptureError(ValueError):
    def __init__(self, file, reason, frame, stamp, message):
        when = seconds_text(stamp)
        self.details = {"file": file, "reason": reason, "frame": frame, "time_s": when}
        super().__init__(f"{file}: {reason} at frame {frame}, time {when} s. {message}")


def status_error(a, b):
    """Check the Table III high nibbles for this board's RANGE=0, A0=0 wiring."""
    status = a, b
    if status == (0, 1):
        return None
    return "swapped_lanes" if status == (1, 0) else "wrong_status"


def _frames(events, file, rate):
    # Inclusive +/-0.1% of the declared period, compared in integral capture ticks.
    frequency = Fraction(str(rate))
    nominal = FS * frequency.denominator
    scale = 1000 * frequency.numerator
    min_period = -(-999 * nominal // scale)
    max_period = 1001 * nominal // scale
    previous = ("x", "x", "x", "x")
    seen_idle = False
    gap = last_start = start = None
    index = 0
    for stamp, state in events:
        cs, clk, a, b = state
        old_clk = previous[1]
        falling = old_clk == "1" and clk == "0"
        if cs not in ("0", "1"):
            if start is not None:
                raise LogicCaptureError(file, "unknown_cs", index, stamp, "CS became unknown inside an open frame")
            if seen_idle and gap is None:
                gap = stamp  # A terminal no-data marker is valid after the last frame.
        elif gap is not None:
            raise LogicCaptureError(file, "capture_gap", index, gap, "CS disappeared and subsequently resumed")
        elif start is None:
            if cs == "1":
                seen_idle = True
            else:
                if not seen_idle:
                    raise LogicCaptureError(file, "partial_start", index, stamp, "Capture must include idle CS before conversion")
                if old_clk != "1" or clk != "1":
                    raise LogicCaptureError(file, "clock_at_select", index, stamp, "SCLK must be stably high when CS falls")
                if last_start is not None and not min_period <= stamp - last_start <= max_period:
                    delta = seconds_text(stamp - last_start)
                    raise LogicCaptureError(file, "frame_interval", index, stamp,
                                            f"CS-to-CS interval {delta} s outside +/-0.1% at {rate:g} pairs/s")
                last_start = start = stamp
                edges = left = right = 0
        elif cs == "1":
            if falling or clk not in ("0", "1"):
                raise LogicCaptureError(file, "ambiguous_edge", index, stamp, "CS release coincides with a possible sampling edge")
            if edges != 16:
                raise LogicCaptureError(file, "clock_count", index, stamp, f"CS released after {edges} falling edges, expected 16")
            yield index, start, left & 0xfff, right & 0xfff
            index += 1
            start = None
        elif clk not in ("0", "1"):
            raise LogicCaptureError(file, "unknown_clock", index, stamp, "SCLK became unknown inside an open frame")
        elif falling:
            edges += 1
            if edges > 16:
                raise LogicCaptureError(file, "clock_count", index, stamp, "Observed a 17th falling edge before CS release")
            if a not in ("0", "1") or b not in ("0", "1"):
                raise LogicCaptureError(file, "unknown_data", index, stamp, "DOUTA and DOUTB must both be driven at the sample edge")
            if (a, b) != previous[2:]:
                raise LogicCaptureError(file, "ambiguous_edge", index, stamp, "DOUT changed in the same timestamp as falling SCLK")
            # Figure 22: read the bit already present before the falling edge launches the next bit.
            left = (left << 1) | (a == "1")
            right = (right << 1) | (b == "1")
            if edges == 4:
                error = status_error(left, right)
                if error:
                    raise LogicCaptureError(file, error, index, stamp,
                                            f"Expected DOUTA/B status 0/1, observed {left:x}/{right:x}")
        previous = state
    if start is not None:
        raise LogicCaptureError(file, "partial_end", index, stamp, f"Capture ended with CS low after {edges} falling edges")


def read_logic_capture(path, spec, rate, start, count, *, times=None):
    digest = hashlib.sha256()
    names = probe_names(spec)
    reader = vcd_events if spec["format"] == "ad7866_vcd" else csv_events
    a, b = array("h"), array("h")
    first = last = selected_first = selected_last = None
    shortest = longest = None
    total = 0
    with path.open("rb") as stream:
        def lines():
            for i, raw in enumerate(stream):
                digest.update(raw)
                text = raw.decode("utf-8")
                yield text if i else text.removeprefix("\ufeff")

        try:
            probes, events = reader(lines(), names)
            for i, stamp, left, right in _frames(events, spec["file"], rate):
                if first is None:
                    first = stamp
                else:
                    delta = stamp - last
                    shortest = delta if shortest is None else min(shortest, delta)
                    longest = delta if longest is None else max(longest, delta)
                last = stamp
                total += 1
                if i >= start and (count is None or i < start + count):
                    if selected_first is None:
                        selected_first = stamp
                    if times is not None:
                        times.append(stamp / FS)
                    selected_last = stamp
                    a.append(left)
                    b.append(right)
        except LogicEventError as exc:
            raise LogicCaptureError(spec["file"], exc.reason, total, exc.stamp, str(exc)) from exc
        except csv.Error as exc:
            raise ValueError(f"Invalid digital CSV in {spec['file']}: {exc}") from exc
    if selected_first is None or (count is not None and len(a) != count):
        raise ValueError(f"Empty or incomplete frame window in {spec['file']}")
    trace = {"signals": probes, "total_frames": total, "falling_edges_per_frame": 16,
             "first_frame_time_s": seconds_text(selected_first), "last_frame_time_s": seconds_text(selected_last),
             "min_frame_interval_s": shortest / FS if shortest is not None else None,
             "max_frame_interval_s": longest / FS if longest is not None else None,
             "observed_frame_rate_hz": (total - 1) * FS / (last - first) if total > 1 else None}
    return a, b, digest.hexdigest(), trace
