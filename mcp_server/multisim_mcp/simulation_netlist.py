"""Compile the supported SPICE source dialect for the selected simulation engine."""

from __future__ import annotations

import re
from collections.abc import Sequence
from functools import cache
from typing import Any

from .component_adapters import expand_component_adapters
from .multisim_catalog import (
    COMPONENT_DEFINITIONS,
    DIGITAL_CODE_MODELS,
    DIGITAL_MODEL_KINDS,
    NATIVE_MODEL_ALIASES,
)
from .spice_parser import logical_netlist_lines, parse_spice_value


_CARRIER_RENDER_ALIASES: dict[str, str] = {
    alias: kind
    for kind in ("TIMER8", "DFF8", "CD4017")
    for alias in NATIVE_MODEL_ALIASES.get(kind, ())
}


def parse_virtual_instrument_parameters(parameters: list[str]) -> dict[str, str]:
    values: dict[str, str] = {}
    allowed = {"WAVE", "FREQ", "AMPLITUDE", "OFFSET", "DUTY", "RISE"}
    for parameter in parameters:
        if "=" not in parameter:
            raise ValueError(
                f"Virtual instrument parameter must use NAME=VALUE: {parameter!r}"
            )
        key, value = parameter.split("=", 1)
        key = key.upper()
        if key not in allowed or not value:
            raise ValueError(f"Unsupported virtual instrument parameter: {parameter!r}")
        values[key] = value
    return values


def _instrument_number(values: dict[str, str], key: str, default: str) -> float:
    number, _ = parse_spice_value(values.get(key, default))
    return number


def generator_settings(values: dict[str, str]) -> dict[str, Any]:
    wave = values.get("WAVE", "SINE").upper()
    if wave not in {"SINE", "SQUARE", "TRIANGLE"}:
        raise ValueError("WAVE must be SINE, SQUARE, or TRIANGLE")
    frequency = _instrument_number(values, "FREQ", "100")
    amplitude = _instrument_number(values, "AMPLITUDE", "1")
    offset = _instrument_number(values, "OFFSET", "0")
    duty = _instrument_number(values, "DUTY", "50")
    rise = _instrument_number(values, "RISE", "10n")
    if frequency <= 0:
        raise ValueError("FREQ must be greater than zero")
    if amplitude < 0:
        raise ValueError("AMPLITUDE must not be negative")
    if not 0 < duty < 100:
        raise ValueError("DUTY must be between 0 and 100")
    if rise <= 0:
        raise ValueError("RISE must be greater than zero")
    return {
        "wave": wave,
        "frequency": frequency,
        "amplitude": amplitude,
        "offset": offset,
        "duty": duty,
        "rise": rise,
    }


def _split_expression_arguments(value: str) -> list[str]:
    """Split a function-style expression at top-level commas."""
    arguments: list[str] = []
    start = 0
    depth = 0
    for index, character in enumerate(value):
        if character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
            if depth < 0:
                raise ValueError("unbalanced expression parentheses")
        elif character == "," and depth == 0:
            arguments.append(value[start:index].strip())
            start = index + 1
    if depth != 0:
        raise ValueError("unbalanced expression parentheses")
    arguments.append(value[start:].strip())
    return arguments


def _rewrite_ngspice_conditionals(text: str) -> str:
    """Rewrite legacy ``if(condition,yes,no)`` expressions to ngspice ternaries."""

    def rewrite(value: str) -> str:
        rendered: list[str] = []
        index = 0
        while index < len(value):
            candidate = value[index : index + 3].casefold()
            previous = value[index - 1] if index else ""
            if candidate == "if(" and not (
                previous.isalnum() or previous in "_."
            ):
                open_index = index + 2
                depth = 1
                close_index = open_index + 1
                while close_index < len(value) and depth:
                    if value[close_index] == "(":
                        depth += 1
                    elif value[close_index] == ")":
                        depth -= 1
                    close_index += 1
                if depth:
                    raise ValueError("unbalanced conditional expression")
                arguments = _split_expression_arguments(
                    value[open_index + 1 : close_index - 1]
                )
                if len(arguments) != 3 or any(not argument for argument in arguments):
                    raise ValueError(
                        "ngspice conditional expressions require three arguments"
                    )
                condition, when_true, when_false = (
                    rewrite(argument) for argument in arguments
                )
                rendered.append(
                    f"({condition} ? {when_true} : {when_false})"
                )
                index = close_index
                continue
            rendered.append(value[index])
            index += 1
        return "".join(rendered)

    lines: list[str] = []
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith(("*", ";", "#")):
            lines.append(line)
        else:
            lines.append(rewrite(line))
    return "\n".join(lines)


def _conditional_expression(
    condition: str,
    when_true: str,
    when_false: str,
    *,
    ngspice_compatible: bool,
) -> str:
    if ngspice_compatible:
        return f"({condition} ? {when_true} : {when_false})"
    return f"if({condition},{when_true},{when_false})"


_GROUND_ALIAS = re.compile(
    r"(?<![A-Za-z0-9_])(?:gnd|ground)(?![A-Za-z0-9_])", re.IGNORECASE
)


def _canonicalize_ground_aliases(lines: Sequence[str]) -> list[str]:
    """Map common ground aliases to SPICE node ``0`` for execution decks.

    Multisim's command engine is stricter than the schematic importer: it
    accepts a ground element in the generated diagram, but the sourced SPICE
    deck must expose node ``0``. Keep subcircuit declarations and model
    definitions untouched so an intentional local port/model named ``gnd`` is
    not rewritten. The source netlist remains unchanged; this only affects the
    backend execution copy and its audit evidence.
    """
    rendered: list[str] = []
    subcircuit_depth = 0
    for line in lines:
        stripped = line.lstrip()
        lowered = stripped.casefold()
        if lowered.startswith(".subckt"):
            subcircuit_depth += 1
            rendered.append(line)
            continue
        if lowered.startswith(".ends"):
            subcircuit_depth = max(0, subcircuit_depth - 1)
            rendered.append(line)
            continue
        if (
            not stripped
            or stripped.startswith(("*", ";", "#"))
            or lowered.startswith((".model", ".func"))
            or subcircuit_depth
        ):
            rendered.append(line)
            continue
        rendered.append(_GROUND_ALIAS.sub("0", line))
    return rendered


def prepare_simulation_netlist(
    text: str, *, ngspice_compatible: bool = False
) -> str:
    """Prepare an execution copy for the Multisim command engine or ngspice.

    Multisim's historical expression dialect uses ``if(condition,yes,no)``;
    ngspice's behavioral-source parser uses the equivalent C-style ternary
    expression. Keep the Multisim spelling as the default and opt into the
    ngspice form only from the ngspice backend.
    """
    text = expand_component_adapters(text)
    if ngspice_compatible:
        text = _rewrite_ngspice_conditionals(text)
    logical_lines = _canonicalize_ground_aliases(logical_netlist_lines(text))
    existing_models: set[str] = set()
    for line in logical_lines:
        parts = line.split()
        if len(parts) >= 2 and parts[0].lower() == ".model":
            existing_models.add(parts[1].upper())

    rendered: list[str] = []
    required_models: dict[str, str] = {}
    # Native-carrier model bodies (.subckt/.MODEL) referenced by rendered
    # carrier instances, emitted once per model name at .end.
    carrier_embeds: dict[str, str] = {}
    read_carrier_template = None
    for line in logical_lines:
        parts = line.split()
        if (len(parts) == 6 and parts[0].upper().startswith("S")
                and parts[5].upper() == "SWB" and "SWB" not in existing_models):
            from .extension_models import SWITCH_MODEL
            required_models["SWB"] = SWITCH_MODEL
        if (
            len(parts) >= 5
            and not line.startswith(("*", ";"))
            and parts[0][0].upper() == "X"
            and re.fullmatch(r"XFG[A-Za-z0-9_.-]*", parts[0], re.IGNORECASE)
            and parts[4].upper() in {"FGEN", "FUNCTION_GENERATOR", "XFG"}
        ):
            values = parse_virtual_instrument_parameters(parts[5:])
            positive, common, negative = parts[1:4]
            settings = generator_settings(values)
            frequency = settings["frequency"]
            amplitude = settings["amplitude"]
            offset = settings["offset"]
            wave = settings["wave"]
            phase = f"2*pi*{frequency:g}*time"
            if wave == "SINE":
                expression = f"{offset:g}+{amplitude:g}*sin({phase})"
            elif wave == "SQUARE":
                period = 1.0 / frequency
                pulse_width = period * settings["duty"] / 100.0
                rise = settings["rise"]
                low = offset - amplitude
                high = offset + amplitude
                stem = re.sub(r"[^A-Za-z0-9_]", "_", parts[0])
                rendered.extend(
                    (
                        f"V__{stem}_P {positive} {common} "
                        f"PULSE({low:g} {high:g} 0 {rise:g} {rise:g} {pulse_width:g} {period:g})",
                        f"V__{stem}_N {negative} {common} "
                        f"PULSE({-low:g} {-high:g} 0 {rise:g} {rise:g} {pulse_width:g} {period:g})",
                    )
                )
                continue
            elif wave == "TRIANGLE":
                expression = (
                    f"{offset:g}+{amplitude:g}*(2/pi)*asin(sin({phase}))"
                )
            else:
                raise ValueError(
                    f"{parts[0]} WAVE must be SINE, SQUARE, or TRIANGLE"
                )
            stem = re.sub(r"[^A-Za-z0-9_]", "_", parts[0])
            rendered.extend(
                (
                    f"B__{stem}_P {positive} {common} V={{{expression}}}",
                    f"B__{stem}_N {negative} {common} V={{-({expression})}}",
                )
            )
            continue
        if (
            len(parts) >= 3
            and not line.startswith(("*", ";"))
            and parts[0][0].upper() == "X"
            and parts[-1].upper() in _CARRIER_RENDER_ALIASES
        ):
            # Only a native carrier needs the user's Multisim XML pack.
            from .multisim_templates import load_template, render_carrier_instance

            if read_carrier_template is None:
                read_carrier_template = cache(load_template)
            kind = _CARRIER_RENDER_ALIASES[parts[-1].upper()]
            try:
                instance, embed = render_carrier_instance(
                    kind, parts[0], parts[1:-1], load=read_carrier_template
                )
            except (FileNotFoundError, ValueError):
                # Leave the line for the engine so the failure names the part,
                # instead of silently emitting a different circuit.
                rendered.append(line)
                continue
            if embed is not None:
                carrier_embeds.setdefault(embed[0], embed[1])
            rendered.append(instance)
            continue
        if (
            len(parts) == 8
            and not line.startswith(("*", ";"))
            and parts[0][0].upper() == "X"
            and re.fullmatch(r"XSC[A-Za-z0-9_.-]*", parts[0], re.IGNORECASE)
            and parts[-1].upper() in {"OSC", "OSCILLOSCOPE", "XSC"}
        ):
            # Virtual instruments load the observed nodes in the editable
            # Multisim design but are not electrical SPICE devices.
            continue
        if len(parts) >= 4 and not line.startswith(("*", ";")) and parts[0][0].upper() == "A":
            alias = parts[-1].upper()
            kind = DIGITAL_MODEL_KINDS.get(alias)
            expected_ports = (
                len(COMPONENT_DEFINITIONS[kind].port_templates) if kind else 0
            )
            nodes = parts[1:-1]
            if kind and len(nodes) == expected_ports:
                if kind in {
                    "DNOT4", "DAND5", "DOR5", "DNAND5", "DNOR5", "DXOR5", "DXNOR5"
                }:
                    if kind == "DNOT4":
                        input_a, output, high, low = nodes
                        condition = f"V({input_a})>((V({high})+V({low}))/2)"
                        expression = _conditional_expression(
                            condition,
                            f"V({low})",
                            f"V({high})",
                            ngspice_compatible=ngspice_compatible,
                        )
                    else:
                        input_a, input_b, output, high, low = nodes
                        threshold = f"((V({high})+V({low}))/2)"
                        a_high = f"V({input_a})>{threshold}"
                        b_high = f"V({input_b})>{threshold}"
                        high_value = f"V({high})"
                        low_value = f"V({low})"
                        if kind == "DAND5":
                            expression = _conditional_expression(
                                a_high,
                                _conditional_expression(
                                    b_high,
                                    high_value,
                                    low_value,
                                    ngspice_compatible=ngspice_compatible,
                                ),
                                low_value,
                                ngspice_compatible=ngspice_compatible,
                            )
                        elif kind == "DNAND5":
                            expression = _conditional_expression(
                                a_high,
                                _conditional_expression(
                                    b_high,
                                    low_value,
                                    high_value,
                                    ngspice_compatible=ngspice_compatible,
                                ),
                                high_value,
                                ngspice_compatible=ngspice_compatible,
                            )
                        elif kind == "DOR5":
                            expression = _conditional_expression(
                                a_high,
                                high_value,
                                _conditional_expression(
                                    b_high,
                                    high_value,
                                    low_value,
                                    ngspice_compatible=ngspice_compatible,
                                ),
                                ngspice_compatible=ngspice_compatible,
                            )
                        elif kind == "DNOR5":
                            expression = _conditional_expression(
                                a_high,
                                low_value,
                                _conditional_expression(
                                    b_high,
                                    low_value,
                                    high_value,
                                    ngspice_compatible=ngspice_compatible,
                                ),
                                ngspice_compatible=ngspice_compatible,
                            )
                        elif kind == "DXOR5":
                            expression = _conditional_expression(
                                a_high,
                                _conditional_expression(
                                    b_high,
                                    low_value,
                                    high_value,
                                    ngspice_compatible=ngspice_compatible,
                                ),
                                _conditional_expression(
                                    b_high,
                                    high_value,
                                    low_value,
                                    ngspice_compatible=ngspice_compatible,
                                ),
                                ngspice_compatible=ngspice_compatible,
                            )
                        else:
                            expression = _conditional_expression(
                                a_high,
                                _conditional_expression(
                                    b_high,
                                    high_value,
                                    low_value,
                                    ngspice_compatible=ngspice_compatible,
                                ),
                                _conditional_expression(
                                    b_high,
                                    low_value,
                                    high_value,
                                    ngspice_compatible=ngspice_compatible,
                                ),
                                ngspice_compatible=ngspice_compatible,
                            )
                    line = f"B__{parts[0]} {output} {low} V={{{expression}}}"
                elif kind == "DJK7":
                    j, k, clk, set_node, reset, q, qbar = nodes
                    stem = re.sub(r"[^A-Za-z0-9_]", "_", parts[0])
                    digital_inputs = [
                        f"d_{stem}_j", f"d_{stem}_k", f"d_{stem}_clk",
                        f"d_{stem}_set", f"d_{stem}_reset",
                    ]
                    digital_outputs = [f"d_{stem}_q", f"d_{stem}_qbar"]
                    line = "\n".join(
                        (
                            f"A__{stem}_ADC [{j} {k} {clk} {set_node} {reset}] "
                            f"[{' '.join(digital_inputs)}] MCP_ADC",
                            f"{parts[0]} {' '.join(digital_inputs + digital_outputs)} {alias}",
                            f"A__{stem}_DAC [{' '.join(digital_outputs)}] [{q} {qbar}] MCP_DAC",
                        )
                    )
                    if "MCP_ADC" not in existing_models:
                        required_models["MCP_ADC"] = (
                            "adc_bridge (in_low=2.5 in_high=2.5)"
                        )
                    if "MCP_DAC" not in existing_models:
                        required_models["MCP_DAC"] = (
                            "dac_bridge (out_low=0 out_high=5 out_undef=2.5)"
                        )
                if kind == "DJK7" and alias not in existing_models:
                    required_models[alias] = DIGITAL_CODE_MODELS[alias]
        if line.lower().startswith(".end") and not line.lower().startswith(".ends"):
            rendered.extend(
                f".model {name} {definition}"
                for name, definition in sorted(required_models.items())
            )
            required_models.clear()
            for name, body in sorted(carrier_embeds.items()):
                rendered.append(f"* multisim-mcp: carrier model {name}")
                rendered.append(body)
            carrier_embeds.clear()
        rendered.append(line)
    if required_models:
        rendered.extend(
            f".model {name} {definition}"
            for name, definition in sorted(required_models.items())
        )
    for name, body in sorted(carrier_embeds.items()):
        rendered.append(f"* multisim-mcp: carrier model {name}")
        rendered.append(body)
    return "\n".join(rendered).rstrip() + "\n"
