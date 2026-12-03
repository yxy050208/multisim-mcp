"""Three-op-amp bridge conditioning and deterministic DC tolerance corners."""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from itertools import product
import math

from .eda_core import CircuitComponent, CircuitDesign, CircuitModule


OPEN_LOOP_GAIN = 100_000.0
FEEDBACK_OHM = 10_000.0
AMP_WINDOW_V = (0.1, 4.9)
ADC_WINDOW_V = (0.1, 3.2)
NETS = ("afe_ref", "afe_buf_p", "afe_buf_n", "afe_out")


@dataclass(frozen=True)
class Errors:
    input_offset_uv: float = 0.0
    gain_resistor_percent: float = 0.0
    subtractor_ratio_percent: float = 0.0
    reference_mv: float = 0.0


def _bounded(name: str, value: float, low: float, high: float) -> None:
    if (type(value) not in (int, float) or not math.isfinite(value)
            or not low <= value <= high):
        raise ValueError(f"{name} must be a finite number in [{low:g}, {high:g}]")


def _point(p: float, n: float, gain: float, reference: float, err: Errors) -> dict:
    # The input pair has unity common-mode feedback and 1/G differential feedback.
    a = OPEN_LOOP_GAIN
    g = 1 + (gain - 1) / (1 + err.gain_resistor_percent / 100)
    gd = g / (1 + g / a)
    k = 1 + err.subtractor_ratio_percent / 100
    shifted_p = p + err.input_offset_uv * 1e-6
    cm = (shifted_p + n) / (2 * (1 + 1 / a))
    half_diff = gd * (shifted_p - n) / 2
    buf_p, buf_n = cm + half_diff, cm - half_diff
    ref = reference + err.reference_mv * 1e-3
    plus = (k * buf_p + ref) / (1 + k)
    out = (2 * plus - buf_n) / (1 + 2 / a)
    nodes = dict(zip(NETS, (ref, buf_p, buf_n, out)))
    return {"nodes_v": nodes, "differential_gain_v_per_v": gd * (k / (1 + k) + 0.5) / (1 + 2 / a),
            "errors": asdict(err)}


def _extend(bridge: CircuitDesign, p: str, n: str, gain: float, reference: float, err: Errors) -> CircuitDesign:
    if bridge.source_netlist is not None:
        raise ValueError("Supply structured components so that the added amplifier is part of the executable design")
    connected = {node.casefold(): node for c in bridge.components for node in c.nodes}
    if p.casefold() == n.casefold() or not {p.casefold(), n.casefold()} <= connected.keys():
        raise ValueError("Choose two distinct connected top-level input nodes")
    if set(NETS) & {x.casefold() for x in bridge.nets}:
        raise ValueError(f"The bridge already uses a reserved amplifier net from {NETS}")
    part = CircuitComponent
    ports = ("p", "n", "ref", "bp", "bn", "out", "low")
    rg = 2 * FEEDBACK_OHM / (gain - 1) * (1 + err.gain_resistor_percent / 100)
    r4 = FEEDBACK_OHM * (1 + err.subtractor_ratio_percent / 100)
    stage = CircuitModule("bridge_preamp", ports, (
        part("VOS", "V", ("shifted_p", "p"), f"{err.input_offset_uv * 1e-6:.15g}"),
        part("E1", "E", ("bp", "low", "shifted_p", "fb_p"), f"{OPEN_LOOP_GAIN:g}"),
        part("E2", "E", ("bn", "low", "n", "fb_n"), f"{OPEN_LOOP_GAIN:g}"),
        part("RF1", "R", ("bp", "fb_p"), f"{FEEDBACK_OHM:g}"),
        part("RF2", "R", ("bn", "fb_n"), f"{FEEDBACK_OHM:g}"),
        part("RG", "R", ("fb_p", "fb_n"), f"{rg:.15g}"),
        part("R1", "R", ("bn", "inv"), "10k"),
        part("R2", "R", ("out", "inv"), "10k"),
        part("R3", "R", ("bp", "noninv"), "10k"),
        part("R4", "R", ("noninv", "ref"), f"{r4:.15g}"),
        part("E3", "E", ("out", "low", "noninv", "inv"), f"{OPEN_LOOP_GAIN:g}"),
        part("RADC", "R", ("out", "low"), "100k"),
    ))
    addition = (
        part("VAFE", "V", ("afe_ref", "0"), f"{reference + err.reference_mv * 1e-3:.15g}"),
        part("XAFE", "X", (connected[p.casefold()], connected[n.casefold()], *NETS, "0"), model=stage.name),
    )
    return replace(bridge, revision=bridge.revision + 1, schema_version=2,
                   nets=tuple(dict.fromkeys((*bridge.nets, *NETS, "0"))),
                   components=(*bridge.components, *addition), modules=(*bridge.modules, stage))


def plan(bridge: CircuitDesign, positive_node: str, negative_node: str, positive_v: float,
         negative_v: float, gain: float, reference_v: float, limits: Errors, corner: str) -> dict:
    """Evaluate a specified DC input point and return a circuit realizing the selected corner."""
    _bounded("positive_v", positive_v, -100, 100)
    _bounded("negative_v", negative_v, -100, 100)
    _bounded("gain", gain, 2, 1001)
    _bounded("reference_v", reference_v, 0, 3.3)
    _bounded("input_offset_uv", limits.input_offset_uv, 0, 100_000)
    _bounded("gain_resistor_percent", limits.gain_resistor_percent, 0, 25)
    _bounded("subtractor_ratio_percent", limits.subtractor_ratio_percent, 0, 25)
    _bounded("reference_mv", limits.reference_mv, 0, 1000)
    if corner not in {"nominal", "minimum", "maximum"}:
        raise ValueError("corner must be nominal, minimum or maximum")

    def evaluate(err: Errors) -> dict:
        return _point(positive_v, negative_v, gain, reference_v, err)

    nominal = evaluate(Errors())
    nominal_out = nominal["nodes_v"]["afe_out"]
    bounds = asdict(limits)
    # For fixed other variables each transfer is affine or linear-fractional
    # with a positive denominator. Its extrema occur at the signed endpoints.
    endpoints = [(0.0,) if value == 0 else (-value, value) for value in bounds.values()]
    corners = [evaluate(Errors(*values)) for values in product(*endpoints)]
    minimum = min(corners, key=lambda point: point["nodes_v"]["afe_out"])
    maximum = max(corners, key=lambda point: point["nodes_v"]["afe_out"])
    selected = {"nominal": nominal, "minimum": minimum, "maximum": maximum}[corner]
    contributions = {}
    for name, limit in bounds.items():
        deviations = [evaluate(Errors(**{name: sign * limit}))["nodes_v"]["afe_out"] - nominal_out
                      for sign in (-1, 1)]
        contributions[name] = max(map(abs, deviations))
    margins = {}
    for node, window in (("afe_buf_p", AMP_WINDOW_V), ("afe_buf_n", AMP_WINDOW_V),
                         ("afe_out", ADC_WINDOW_V)):
        values = [point["nodes_v"][node] for point in corners]
        margins[node] = min(min(values) - window[0], window[1] - max(values))
    ideal = reference_v + gain * (positive_v - negative_v)
    lo, hi = minimum["nodes_v"]["afe_out"], maximum["nodes_v"]["afe_out"]
    return {
        "model": "linear three-op-amp DC model", "open_loop_gain_v_per_v": OPEN_LOOP_GAIN,
        "target_gain_v_per_v": gain, "reference_v": reference_v,
        "inputs_v": {positive_node: positive_v, negative_node: negative_v},
        "nominal": nominal, "selected_corner": corner, "selected": selected,
        "error_budget": {"ideal_output_v": ideal, "nominal_error_v": nominal_out - ideal,
                         "one_at_a_time_output_error_v": contributions, "output_range_v": [lo, hi],
                         "worst_absolute_error_v": max(abs(lo - ideal), abs(hi - ideal)),
                         "limits": bounds, "minimum": minimum, "maximum": maximum},
        "swing": {"buffer_window_v": list(AMP_WINDOW_V), "adc_window_v": list(ADC_WINDOW_V),
                  "worst_margin_v": margins, "out_of_range_nodes": [n for n, v in margins.items() if v < 0]},
        "design": _extend(bridge, positive_node, negative_node, gain, reference_v,
                          Errors(**selected["errors"])).to_dict(),
    }
