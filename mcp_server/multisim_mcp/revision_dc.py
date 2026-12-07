"""DC simulation of an explicitly selected resistive board subcircuit and external fixture."""
import math
import re

from .linear_reference import solve_linear, validated_components
from .preferred_values import parse_spice_scalar


class UnmodeledFixture(ValueError):
    """The specified physical subcircuit cannot be recovered from this revision."""


def finite(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def resistance(value):
    # In a BOM 1M is one megohm. In a SPICE deck M normally means milli.
    text = re.sub(r"(?:ohms?|[ΩΩ])$", "", str(value).strip(), flags=re.I).strip()
    match = re.fullmatch(r"(\d*)([RrKkMm])(\d*)", text)
    if match and (match[1] or match[3]):
        scale = {"r": 1, "R": 1, "k": 1e3, "K": 1e3, "M": 1e6, "m": 1e-3}[match[2]]
        result = float((match[1] or "0") + "." + (match[3] or "0")) * scale
    elif re.fullmatch(r"(?:\d+(?:\.\d*)?|\.\d+)M", text):
        result = float(text[:-1]) * 1e6
    else:
        result = float(parse_spice_scalar(text))
    if not math.isfinite(result) or result <= 0:
        raise ValueError(f"Expected a positive finite resistance, got {value!r}")
    return result


def dc_operating_point(board, fixture):
    keys = {"resistors", "ground", "rails_v", "loads_ohm", "probe_net", "tolerance_v"}
    if not isinstance(fixture, dict) or not keys <= set(fixture) <= (keys | {"pullups"}):
        raise ValueError(f"dc_fixture requires {', '.join(sorted(keys))}")
    refs, ground, rails, loads, probe = (fixture[k] for k in ("resistors", "ground", "rails_v", "loads_ohm", "probe_net"))
    pullups = fixture.get("pullups", {})
    if not isinstance(pullups, dict):
        raise ValueError("pullups must map board nets to an external voltage and series resistance")
    if (not isinstance(refs, list) or not refs or not all(isinstance(r, str) and r for r in refs)
            or len(set(refs)) != len(refs) or not isinstance(ground, str) or not isinstance(probe, str)
            or not isinstance(rails, dict) or not (rails or pullups) or not isinstance(loads, dict)
            or not all(isinstance(name, str) for name in (*rails, *loads, *pullups))):
        raise ValueError("Supply distinct two-pin resistor references, ground, rails, loads and probe net")
    board_nets = set(board.pins.values()) - {None}
    named = {ground, probe, *rails, *loads, *pullups}
    if ground in rails or ground in loads or ground in pullups or any(not n for n in named):
        raise ValueError("A fixture rail or load conflicts with ground or has no name")
    if not named <= board_nets:
        raise UnmodeledFixture(f"Missing fixture nets: {sorted(named-board_nets)}")
    nodes = {ground: "0"}
    def node(name):
        return nodes.setdefault(name, f"n{len(nodes)}")
    lines, components = [], []
    for ref in refs:
        if not re.fullmatch(r"R[0-9]+(?:[A-Za-z0-9_.-]*)", ref, re.I):
            raise ValueError(f"Expected a resistor designator: {ref}")
        if ref not in board.components:
            raise UnmodeledFixture(f"Missing resistor {ref}")
        pins = {pin: net for (r, pin), net in board.pins.items() if r == ref}
        if pins.keys() != {"1", "2"} or not all(pins.values()) or pins["1"] == pins["2"]:
            raise UnmodeledFixture(f"{ref} requires two distinct connected pads numbered 1 and 2")
        try:
            ohms = resistance(board.components[ref]["value"])
        except ValueError as exc:
            raise UnmodeledFixture(f"{ref}: {exc}") from exc
        components.append({"ref": ref, "ohm": ohms, "nets": [pins["1"], pins["2"]]})
        lines.append(f"Rboard{len(components)} {node(pins['1'])} {node(pins['2'])} {ohms:.17g}")
    for i, (name, v) in enumerate(rails.items(), 1):
        lines.append(f"Vrail{i} {node(name)} 0 DC {finite(v, name):.17g}")
    for i, (name, branch) in enumerate(pullups.items(), 1):
        if not isinstance(branch, dict) or set(branch) != {"voltage_v", "resistance_ohm"}:
            raise ValueError("An external pull-up requires voltage_v and resistance_ohm")
        voltage = finite(branch["voltage_v"], name)
        ohms = finite(branch["resistance_ohm"], name)
        if ohms <= 0:
            raise ValueError("External pull-up resistance must be positive")
        lines.extend([f"Vpull{i} ext{i} 0 DC {voltage:.17g}", f"Rpull{i} ext{i} {node(name)} {ohms:.17g}"])
    for i, (name, ohms) in enumerate(loads.items(), 1):
        if finite(ohms, name) <= 0:
            raise ValueError("Fixture loads must be positive")
        lines.append(f"Rload{i} {node(name)} 0 {ohms:.17g}")
    if finite(fixture["tolerance_v"], "tolerance_v") < 0:
        raise ValueError("Tolerance must be nonnegative")
    if probe not in nodes:
        raise UnmodeledFixture("Probe is outside the modeled network")
    deck = "* Loaded resistive DC fixture\n" + "\n".join(lines) + "\n.op\n.end\n"
    parts = validated_components(deck)
    try:
        volts = solve_linear(parts)[nodes[probe]].real
    except ValueError as exc:
        raise UnmodeledFixture(str(exc)) from exc
    return {"voltage_v": volts, "probe_node": nodes[probe], "node_map": nodes, "components": components}, deck
