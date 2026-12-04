"""Join differential reference measurements to the original conversion times."""
from bisect import bisect_left, bisect_right
from hashlib import sha256
import math
from statistics import fmean

from .sar_bench_capture import field_text, finite
from .sar_reference_trace import read_reference


class ReferenceTimelines:
    def __init__(self, root, specs, board_id, mode, evidence, nominal, include_frames):
        self.board_id = board_id
        self.mode = mode
        self.include_frames = include_frames
        self.project_nominal = nominal
        self.records = {}
        self.windows = {}
        if not isinstance(specs, list) or not specs:
            raise ValueError("Synchronized import requires a DC reference trace on each timeline")
        seen = set()
        for spec in specs:
            clock = self.identity(spec)
            if clock in self.records:
                raise ValueError(f"Multiple reference traces on timeline {clock}")
            pins = spec.get("pins")
            if not (isinstance(pins, list) and len(pins) == 2 and
                    all(isinstance(p, str) and p.strip() for p in pins) and pins[0] != pins[1]):
                raise ValueError("Identify the positive and negative probe pins in order")
            if (evidence != "public_capture" and pins != ["C11.1", "C11.2"]) or spec.get("coupling") != "dc":
                raise ValueError("Measure DC-coupled C11.1 relative to C11.2")
            clock_reference = field_text(spec, "clock_reference")
            gap = finite(spec.get("max_gap_s"), "max_gap_s")
            uncertainty = finite(spec.get("alignment_uncertainty_s"), "alignment_uncertainty_s")
            if gap <= 0 or uncertainty < 0 or (evidence == "project_board" and uncertainty == 0):
                raise ValueError("Declare the reference gap limit and clock alignment uncertainty")
            summary, times, volts = read_reference(root, spec, board_id, nominal)
            if summary["sha256"] in seen:
                raise ValueError("Reference trace reused across different clock epochs")
            seen.add(summary["sha256"])
            summary.update(reference_source=mode, timeline_id=clock, pins=pins, clock_reference=clock_reference,
                           max_gap_s=gap, alignment_uncertainty_s=uncertainty)
            self.records[clock] = summary, times, volts

    def identity(self, spec):
        if (not isinstance(spec, dict) or field_text(spec, "board_id") != self.board_id
                or field_text(spec, "reference_source") != self.mode):
            raise ValueError("Board ID or reference source differs from the capture manifest")
        return field_text(spec, "timeline_id")

    def bind(self, cap, spec):
        clock = self.identity(spec)
        if clock not in self.records:
            raise ValueError(f"No reference trace on the ADC timeline {clock}")
        ref, times, volts = self.records[clock]
        first, last = cap.times[0], cap.times[-1]
        windows = self.windows.setdefault(clock, [])
        if any(first <= stop and start <= last for start, stop in windows):
            raise ValueError("Overlapping stimulus windows on the same hardware timeline")
        windows.append((first, last))
        error = ref["alignment_uncertainty_s"]
        lo, hi = first-error, last+error
        if lo < times[0] or hi > times[-1]:
            raise ValueError("Reference coverage must bracket all frame times and their clock uncertainty")
        left, right = bisect_right(times, lo)-1, bisect_left(times, hi)
        max_gap = max((times[i+1]-times[i] for i in range(left, right)), default=0.)
        if max_gap > ref["max_gap_s"] * (1+1e-9):
            raise ValueError("Reference drop-out exceeds max_gap_s within the ADC window")

        digest = sha256()
        exact = 0
        values = []
        rows = []
        for i, (t, a, b) in enumerate(zip(cap.times, cap.a, cap.b, strict=True)):
            j = bisect_left(times, t, left, right+1)
            if times[j] == t:
                voltage = volts[j]
                exact += 1
            else:
                weight = (t-times[j-1])/(times[j]-times[j-1])
                voltage = (1-weight)*volts[j-1] + weight*volts[j]
            if not math.isfinite(voltage):
                raise ValueError("Nonfinite interpolated reference voltage")
            frame = cap.info["first_frame"]+i
            digest.update(f"{frame},{t.hex()},{a},{b},{voltage.hex()}\n".encode("ascii"))
            values.append(voltage)
            if self.include_frames:
                rows.append([frame, t, a, b, voltage])
        result = {"board_id": self.board_id, "reference_source": self.mode, "timeline_id": clock,
                  "reference_sha256": ref["sha256"], "pins": ref["pins"], "start_s": first, "end_s": last,
                  "alignment_uncertainty_s": error, "largest_reference_gap_s": max_gap,
                  "exact_frames": exact, "interpolated_frames": len(values)-exact, "aligned_sha256": digest.hexdigest(),
                  "reference_at_frames_v": {"mean": fmean(values), "min": min(values), "max": max(values)}}
        if self.project_nominal is not None:
            # AD7866 Rev A, Specifications: DCAPA/DCAPB at 2.5 V +/-1% for specified performance.
            result["within_reference_spec"] = (.99*self.project_nominal <= min(values)
                                               and max(values) <= 1.01*self.project_nominal)
        if self.include_frames:
            result.update(columns=["frame", "time_s", "code_a", "code_b", "reference_v"], rows=rows)
        return result

    def summaries(self):
        if self.windows.keys() != self.records.keys():
            raise ValueError("Every reference timeline must have a corresponding ADC capture")
        return [summary for summary, _, _ in self.records.values()]
