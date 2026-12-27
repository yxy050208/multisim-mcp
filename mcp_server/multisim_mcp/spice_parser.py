"""Parse the supported SPICE dialect and expand editable subcircuit instances."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from .component_adapters import expand_component_adapters
from .multisim_catalog import COMPONENT_DEFINITIONS, DIGITAL_MODEL_KINDS, NATIVE_OPAMP_MODELS


_VALUE_RE = re.compile(
    r"^([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)([A-Za-z]*)$"
)
_SUFFIX_SCALE = {
    "": 1.0,
    "t": 1e12,
    "g": 1e9,
    "meg": 1e6,
    "k": 1e3,
    "m": 1e-3,
    "u": 1e-6,
    "n": 1e-9,
    "p": 1e-12,
    "f": 1e-15,
}


@dataclass
class ComponentSpec:
    kind: str
    refdes: str
    nodes: list[str]
    value: str | None = None
    model: str | None = None
    model_definition: str | None = None
    parameters: list[str] = field(default_factory=list)


@dataclass
class ParsedNetlist:
    components: list[ComponentSpec] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)
    title: str | None = None
    grounded: bool = False
    subcircuits: dict[str, "SubcircuitDefinition"] = field(default_factory=dict)
    expanded_subcircuits: list[dict[str, Any]] = field(default_factory=list)
    subcircuit_expansion_failures: list[dict[str, str]] = field(default_factory=list)
    instance_by_refdes: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class SubcircuitDefinition:
    """An inline SPICE subcircuit available for editable expansion."""

    name: str
    pins: tuple[str, ...]
    parameters: dict[str, str]
    text: str


def _looks_like_spice_record(line: str) -> bool:
    """Return whether a first non-comment line looks like a device record."""
    parts = line.split()
    if len(parts) < 3 or not parts[0]:
        return False
    return parts[0][0].upper() in {
        "A", "B", "C", "D", "E", "F", "G", "H", "I", "J", "K",
        "L", "M", "N", "O", "P", "Q", "R", "S", "T", "U", "V", "W", "X", "Y", "Z",
    }


def logical_netlist_lines(text: str) -> list[str]:
    """Fold SPICE `+` continuation records into their preceding logical line."""
    logical: list[str] = []
    current: str | None = None
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("+") and current is not None:
            current += " " + stripped[1:].lstrip()
            continue
        if current is not None:
            logical.append(current)
        current = stripped
    if current is not None:
        logical.append(current)
    return logical


def _collect_subcircuits(
    logical_lines: list[str],
) -> tuple[dict[str, SubcircuitDefinition], str]:
    """Collect inline definitions and their command-engine dependency library."""
    definitions: dict[str, SubcircuitDefinition] = {}
    library_lines: list[str] = []
    index = 0
    while index < len(logical_lines):
        line = logical_lines[index].strip()
        lower = line.lower()
        if lower.startswith(".subckt"):
            header = line.split()
            if len(header) < 2:
                index += 1
                continue
            name = header[1]
            pins: list[str] = []
            parameter_tokens: list[str] = []
            reading_parameters = False
            for token in header[2:]:
                lowered = token.lower()
                if lowered in {"params:", "param:"} or "=" in token:
                    reading_parameters = True
                    if "=" not in token:
                        continue
                if reading_parameters:
                    parameter_tokens.append(token)
                else:
                    pins.append(token)
            block = [line]
            depth = 1
            index += 1
            while index < len(logical_lines) and depth:
                candidate = logical_lines[index].strip()
                candidate_lower = candidate.lower()
                if candidate_lower.startswith(".subckt"):
                    depth += 1
                elif candidate_lower.startswith(".ends"):
                    depth -= 1
                if candidate and not candidate.startswith(("*", ";", "#")):
                    block.append(candidate.split(";", 1)[0].rstrip())
                index += 1
            text = "\n".join(block)
            definitions[name.lower()] = SubcircuitDefinition(
                name=name,
                pins=tuple(pins),
                parameters=_parse_parameter_assignments(parameter_tokens),
                text=text,
            )
            library_lines.extend(block)
            continue
        if lower.startswith(
            (".model", ".param", ".global", ".options", ".temp", ".func")
        ):
            library_lines.append(line.split(";", 1)[0].rstrip())
        index += 1
    library = "\n".join(line for line in library_lines if line)
    return definitions, library


def _split_subcircuit_instance(
    parts: list[str], definitions: dict[str, SubcircuitDefinition]
) -> tuple[list[str], str, list[str]]:
    """Return nodes, model name, and instance parameters for an X record."""
    model_index: int | None = None
    for index in range(len(parts) - 1, 1, -1):
        if parts[index].lower() in definitions:
            model_index = index
            break
    if model_index is None:
        for index in range(2, len(parts)):
            token = parts[index]
            if token.lower() in {"params:", "param:"} or "=" in token:
                model_index = index - 1
                break
    if model_index is None:
        model_index = len(parts) - 1
    return parts[1:model_index], parts[model_index], parts[model_index + 1 :]


def _parse_parameter_assignments(tokens: list[str]) -> dict[str, str]:
    parameters: dict[str, str] = {}
    for token in tokens:
        if token.lower() in {"params:", "param:"} or "=" not in token:
            continue
        name, value = token.split("=", 1)
        if name:
            parameters[name.lower()] = value
    return parameters


def _substitute_parameters(text: str, parameters: dict[str, str]) -> str:
    rendered = text
    for _ in range(4):
        previous = rendered
        for name, value in parameters.items():
            rendered = re.sub(
                rf"\{{\s*{re.escape(name)}\s*\}}",
                value,
                rendered,
                flags=re.IGNORECASE,
            )
        def substitute_in_expression(match: re.Match[str]) -> str:
            expression = match.group(1)
            for name, value in parameters.items():
                expression = re.sub(
                    rf"(?<![A-Za-z0-9_.]){re.escape(name)}(?![A-Za-z0-9_.])",
                    f"({value})",
                    expression,
                    flags=re.IGNORECASE,
                )
            return "{" + expression + "}"

        rendered = re.sub(r"\{([^{}]+)\}", substitute_in_expression, rendered)
        if rendered == previous:
            break
    return rendered


def _expanded_refdes(refdes: str, prefix: str) -> str:
    raw_suffix = re.sub(r"[^A-Za-z0-9]", "", f"{prefix}{refdes[1:]}")
    ascii_letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
    letters = "".join(char for char in raw_suffix if char in ascii_letters)[:14]
    digits = "".join(char for char in raw_suffix if char.isdigit())[:4]
    digest = str(
        int(uuid.uuid5(uuid.NAMESPACE_OID, raw_suffix).hex[:8], 16) % 1_000_000
    )
    # Multisim normalizes names such as RXU1__DOM or RXU1DOM back to RXU1.
    # Keeping all alphabetic characters before the final numeric suffix makes
    # the generated reference stable across XML encode/open/export round-trips.
    # Native ReportNetlist also canonicalizes the trailing number (X0, X01, ...).
    number = (digits + digest.zfill(6)).lstrip("0") or "0"
    return f"{refdes[0]}{letters}{number}"


def _expanded_node(
    node: str,
    pins: dict[str, str],
    prefix: str,
    global_nodes: frozenset[str],
) -> str:
    normalized, _ = normalize_net(node)
    if normalized == "0" or normalized in global_nodes:
        return normalized
    if normalized in pins:
        return pins[normalized]
    safe = re.sub(r"[^A-Za-z0-9_]", "_", normalized)
    return f"{prefix}__{safe}"


def _rewrite_expression_nodes(
    text: str,
    pins: dict[str, str],
    prefix: str,
    global_nodes: frozenset[str],
) -> str:
    def replace(match: re.Match[str]) -> str:
        function = match.group(1)
        arguments = [item.strip() for item in match.group(2).split(",")]
        if function.lower() == "v":
            mapped = [
                _expanded_node(item, pins, prefix, global_nodes)
                for item in arguments
            ]
        else:
            mapped = [_expanded_refdes(item, prefix) for item in arguments]
        return f"{function}({','.join(mapped)})"

    return re.sub(r"\b([VI])\(([^()]+)\)", replace, text, flags=re.IGNORECASE)


_EXPANDABLE_NODE_COUNTS: dict[str, int] = {
    "R": 2,
    "C": 2,
    "L": 2,
    "V": 2,
    "I": 2,
    "E": 4,
    "G": 4,
    "F": 2,
    "H": 2,
    "B": 2,
    "T": 4,
    "D": 2,
    "Q": 3,
    "M": 4,
    "S": 4,
    "J": 3,
    "Z": 3,
    "W": 2,
    "O": 4,
    "U": 3,
}


def _expand_subcircuit_instance(
    node_tokens: list[str],
    instance_parameters: list[str],
    definition: SubcircuitDefinition,
    definitions: dict[str, SubcircuitDefinition],
    *,
    prefix: str,
    global_parameters: dict[str, str],
    global_nodes: frozenset[str],
    function_names: frozenset[str],
    depth: int = 0,
) -> tuple[list[str] | None, str | None]:
    if depth > 16:
        return None, "subcircuit nesting exceeds 16 levels"
    if len(node_tokens) != len(definition.pins):
        return (
            None,
            f"{definition.name} expects {len(definition.pins)} pins, "
            f"received {len(node_tokens)}",
        )
    parameters = dict(global_parameters)
    parameters.update(definition.parameters)
    parameters.update(_parse_parameter_assignments(instance_parameters))
    pins = {
        pin.lower(): normalize_net(node)[0]
        for pin, node in zip(definition.pins, node_tokens)
    }
    body = logical_netlist_lines(definition.text)[1:-1]
    expanded: list[str] = []
    for raw_line in body:
        line = raw_line.strip()
        if not line or line.startswith(("*", ";", "#")):
            continue
        lowered = line.lower()
        if lowered.startswith(".param"):
            local = _parse_parameter_assignments(
                _substitute_parameters(line, parameters).split()[1:]
            )
            parameters.update(local)
            continue
        if lowered.startswith(".model"):
            continue
        if lowered.startswith((".if", ".elseif", ".else", ".endif")):
            return None, "conditional .if model blocks are not yet expandable"
        if lowered.startswith("."):
            return None, f"directive {line.split()[0]} is not expandable"

        substituted = _substitute_parameters(line, parameters)
        referenced_function = next(
            (
                name
                for name in function_names
                if re.search(
                    rf"(?<![A-Za-z0-9_.]){re.escape(name)}\s*\(",
                    substituted,
                    flags=re.IGNORECASE,
                )
            ),
            None,
        )
        if referenced_function:
            return None, f".func call {referenced_function!r} is not expandable"
        parts = substituted.split()
        if not parts:
            continue
        kind = parts[0][0].upper()
        if kind == "X":
            child_nodes, child_model, child_parameters = _split_subcircuit_instance(
                parts, definitions
            )
            child = definitions.get(child_model.lower())
            if child is None:
                return None, f"nested subcircuit {child_model!r} is not defined inline"
            mapped_nodes = [
                _expanded_node(node, pins, prefix, global_nodes)
                for node in child_nodes
            ]
            child_prefix = re.sub(
                r"[^A-Za-z0-9_]", "_", f"{prefix}__{parts[0]}"
            )
            child_lines, error = _expand_subcircuit_instance(
                mapped_nodes,
                child_parameters,
                child,
                definitions,
                prefix=child_prefix,
                global_parameters=global_parameters,
                global_nodes=global_nodes,
                function_names=function_names,
                depth=depth + 1,
            )
            if child_lines is None:
                return None, error
            expanded.extend(child_lines)
            continue
        if kind == "K":
            if len(parts) != 4:
                return None, f"unsupported coupled-inductor record: {line}"
            parts[0] = _expanded_refdes(parts[0], prefix)
            parts[1] = _expanded_refdes(parts[1], prefix)
            parts[2] = _expanded_refdes(parts[2], prefix)
            expanded.append(" ".join(parts))
            continue
        node_count = _EXPANDABLE_NODE_COUNTS.get(kind)
        if node_count is None or len(parts) < node_count + 2:
            return None, f"unsupported subcircuit device record: {line}"
        if kind != "B" and ("{" in substituted or "}" in substituted):
            return None, f"parameter expression is not expandable: {line}"
        parts[0] = _expanded_refdes(parts[0], prefix)
        for index in range(1, node_count + 1):
            parts[index] = _expanded_node(
                parts[index], pins, prefix, global_nodes
            )
        if kind in {"F", "H", "W"} and len(parts) > 3:
            parts[3] = _expanded_refdes(parts[3], prefix)
        remainder = " ".join(parts[node_count + 1 :])
        if remainder:
            remainder = _rewrite_expression_nodes(
                remainder, pins, prefix, global_nodes
            )
            parts = parts[: node_count + 1] + remainder.split()
        expanded.append(" ".join(parts))
    return expanded, None


def _expand_top_level_subcircuits(
    logical_lines: list[str], definitions: dict[str, SubcircuitDefinition]
) -> tuple[list[str], list[dict[str, Any]], list[dict[str, str]], dict[str, str]]:
    global_parameters: dict[str, str] = {}
    global_nodes: set[str] = set()
    function_names: set[str] = set()
    context_depth = 0
    for line in logical_lines:
        stripped = line.strip()
        lowered = stripped.lower()
        if lowered.startswith(".subckt"):
            context_depth += 1
            continue
        if lowered.startswith(".ends"):
            context_depth = max(0, context_depth - 1)
            continue
        if context_depth:
            continue
        if lowered.startswith(".param"):
            global_parameters.update(
                _parse_parameter_assignments(stripped.split()[1:])
            )
        elif lowered.startswith(".global"):
            global_nodes.update(
                normalize_net(item)[0] for item in stripped.split()[1:]
            )
        elif lowered.startswith(".func"):
            match = re.match(
                r"(?i)^\.func\s+([A-Za-z_][A-Za-z0-9_.]*)\s*\(",
                stripped,
            )
            if match:
                function_names.add(match.group(1).lower())

    rendered: list[str] = []
    expanded_records: list[dict[str, Any]] = []
    instance_by_refdes: dict[str, str] = {}
    failures: list[dict[str, str]] = []
    in_subcircuit = 0
    for line in logical_lines:
        stripped = line.strip()
        lowered = stripped.lower()
        if lowered.startswith(".subckt"):
            in_subcircuit += 1
            continue
        if lowered.startswith(".ends"):
            in_subcircuit = max(0, in_subcircuit - 1)
            continue
        if in_subcircuit:
            continue
        parts = stripped.split()
        if parts and parts[0][0].upper() == "X":
            nodes, model, parameters = _split_subcircuit_instance(parts, definitions)
            definition = definitions.get(model.lower())
            if definition is not None:
                prefix = re.sub(r"[^A-Za-z0-9_]", "_", parts[0])
                expanded, error = _expand_subcircuit_instance(
                    nodes,
                    parameters,
                    definition,
                    definitions,
                    prefix=prefix,
                    global_parameters=global_parameters,
                    global_nodes=frozenset(global_nodes),
                    function_names=frozenset(function_names),
                )
                if expanded is not None:
                    rendered.extend(expanded)
                    for device in expanded:
                        instance_by_refdes[device.split(maxsplit=1)[0]] = parts[0]
                    expanded_records.append(
                        {
                            "refdes": parts[0],
                            "model": definition.name,
                            "components": len(expanded),
                        }
                    )
                    continue
                failures.append(
                    {"refdes": parts[0], "model": definition.name, "reason": str(error)}
                )
        rendered.append(stripped)
    return rendered, expanded_records, failures, instance_by_refdes


def normalize_net(name: str) -> tuple[str, str]:
    stripped = name.strip()
    if stripped.lower() in {"0", "gnd"}:
        return "0", "0"
    return stripped.lower(), stripped


def parse_spice_value(token: str) -> tuple[float, str]:
    """Return (ohms/volts, display token) from a SPICE value like 4.7k."""
    raw = token.strip()
    lowered = raw.lower()
    if lowered.endswith("v"):
        lowered = lowered[:-1]
    match = _VALUE_RE.match(lowered)
    if not match:
        raise ValueError(f"Unsupported SPICE value: {token!r}")
    number = float(match.group(1))
    suffix = match.group(2)
    if suffix == "m" and match.group(1) in {"1", "10", "100"} and len(match.group(1)) <= 3:
        pass
    scale = _SUFFIX_SCALE.get(suffix)
    if scale is None:
        raise ValueError(f"Unsupported SPICE value suffix: {suffix!r}")
    return number * scale, raw


def plain_sine_parameters(expression: str) -> tuple[str, str, str] | None:
    """Recognize only three scalar SIN arguments, leaving extended SPICE syntax intact."""
    sine = re.fullmatch(r"(?i)SIN\s*\(([^()]*)\)", expression.strip())
    if not sine:
        return None
    tokens = re.split(r"\s*,\s*|\s+", sine[1].strip())
    if len(tokens) != 3 or not all(_VALUE_RE.fullmatch(v) for v in tokens):
        return None
    return tokens[0], tokens[1], tokens[2]


def parse_netlist(text: str) -> ParsedNetlist:
    text = expand_component_adapters(text)
    parsed = ParsedNetlist()
    logical_lines = logical_netlist_lines(text)
    subcircuits, subcircuit_library = _collect_subcircuits(logical_lines)
    parsed.subcircuits = subcircuits
    parse_lines, expanded_records, expansion_failures, parsed.instance_by_refdes = _expand_top_level_subcircuits(
        logical_lines, subcircuits
    )
    parsed.expanded_subcircuits = expanded_records
    parsed.subcircuit_expansion_failures = expansion_failures
    model_types: dict[str, str] = {}
    model_definitions: dict[str, str] = {}
    for raw_line in logical_lines:
        parts = raw_line.strip().split()
        if len(parts) >= 3 and parts[0].lower() == ".model":
            model_types[parts[1].lower()] = parts[2].split("(", 1)[0].upper()
            model_definitions[parts[1].lower()] = " ".join(parts[2:])

    in_subcircuit = 0
    title_consumed = False
    for raw_line in parse_lines:
        line = raw_line.strip()
        if not line or line.startswith(("*", ";")):
            continue
        lower = line.lower()
        if not title_consumed:
            title_consumed = True
            if not lower.startswith(".") and not _looks_like_spice_record(line):
                parsed.title = line
                continue
        if lower.startswith("."):
            if lower.startswith(".subckt"):
                in_subcircuit += 1
                continue
            if lower.startswith(".ends"):
                in_subcircuit = max(0, in_subcircuit - 1)
                continue
            if lower.startswith(".end"):
                break
            continue
        if in_subcircuit:
            continue
        parts = line.split()
        if not parts:
            continue
        refdes = parts[0]
        kind = refdes[0].upper()
        if refdes.upper() == "POT" and len(parts) >= 6:
            # POT <refdes> <end1> <wiper> <end2> <value> [percent]
            # SPICE has no potentiometer element, so this statement names the
            # three native terminals explicitly instead of guessing an order.
            parsed.components.append(
                ComponentSpec(
                    kind="POT",
                    refdes=parts[1],
                    nodes=[normalize_net(item)[0] for item in parts[2:5]],
                    value=parts[5],
                    parameters=[parts[6]] if len(parts) > 6 else [],
                )
            )
            continue
        if kind in {"R", "C", "L"} and len(parts) >= 4:
            parsed.components.append(
                ComponentSpec(
                    kind=kind,
                    refdes=refdes,
                    nodes=[normalize_net(parts[1])[0], normalize_net(parts[2])[0]],
                    value=parts[3],
                )
            )
        elif kind == "K" and len(parts) == 4:
            parsed.components.append(
                ComponentSpec(
                    kind="K",
                    refdes=refdes,
                    nodes=[],
                    value=parts[3],
                    parameters=[parts[1], parts[2]],
                )
            )
        elif kind in {"V", "I"} and len(parts) >= 4:
            source_tokens = parts[3:]
            scalar_value: str | None = None
            if len(source_tokens) == 1 and not (kind == "V" and plain_sine_parameters(source_tokens[0])):
                scalar_value = source_tokens[0]
            elif len(source_tokens) == 2 and source_tokens[0].upper() == "DC":
                scalar_value = source_tokens[1]
            source_spec = " ".join(source_tokens)
            parsed.components.append(
                ComponentSpec(
                    kind=kind,
                    refdes=refdes,
                    nodes=[normalize_net(parts[1])[0], normalize_net(parts[2])[0]],
                    value=scalar_value,
                    model=None if scalar_value is not None else source_spec,
                )
            )
        elif kind in {"E", "G"} and len(parts) == 6:
            # Linear voltage-controlled sources:
            # E/G name out+ out- control+ control- gain
            parsed.components.append(
                ComponentSpec(
                    kind=kind,
                    refdes=refdes,
                    nodes=[normalize_net(item)[0] for item in parts[1:5]],
                    value=parts[5],
                )
            )
        elif kind in {"F", "H"} and len(parts) == 5:
            # Linear current-controlled sources. The controlling voltage-source
            # reference is not a physical terminal and is kept as a parameter.
            parsed.components.append(
                ComponentSpec(
                    kind=kind,
                    refdes=refdes,
                    nodes=[normalize_net(parts[1])[0], normalize_net(parts[2])[0]],
                    value=parts[4],
                    parameters=[parts[3]],
                )
            )
        elif kind == "B" and len(parts) >= 4:
            expression = " ".join(parts[3:]).strip()
            expression_match = re.match(r"(?i)^([VI])\s*=", expression)
            if expression_match:
                parsed.components.append(
                    ComponentSpec(
                        kind=f"B{expression_match.group(1).upper()}",
                        refdes=refdes,
                        nodes=[
                            normalize_net(parts[1])[0],
                            normalize_net(parts[2])[0],
                        ],
                        model=expression,
                    )
                )
            else:
                parsed.unsupported.append(line)
        elif kind == "T" and len(parts) >= 6:
            line_parameters = " ".join(parts[5:]).strip()
            parsed.components.append(
                ComponentSpec(
                    kind="T",
                    refdes=refdes,
                    nodes=[normalize_net(item)[0] for item in parts[1:5]],
                    model=line_parameters,
                )
            )
        elif kind == "O" and len(parts) >= 6:
            model = parts[5]
            parsed.components.append(
                ComponentSpec(
                    kind="O",
                    refdes=refdes,
                    nodes=[normalize_net(item)[0] for item in parts[1:5]],
                    model=model,
                    model_definition=model_definitions.get(model.lower()),
                    parameters=parts[6:],
                )
            )
        elif kind == "U" and len(parts) >= 5:
            model = parts[4]
            parsed.components.append(
                ComponentSpec(
                    kind="U",
                    refdes=refdes,
                    nodes=[normalize_net(item)[0] for item in parts[1:4]],
                    model=model,
                    model_definition=model_definitions.get(model.lower()),
                    parameters=parts[5:],
                )
            )
        elif kind == "D" and len(parts) >= 4:
            parsed.components.append(
                ComponentSpec(
                    kind="D",
                    refdes=refdes,
                    nodes=[normalize_net(parts[1])[0], normalize_net(parts[2])[0]],
                    model=parts[3],
                    model_definition=model_definitions.get(parts[3].lower()),
                    parameters=parts[4:],
                )
            )
        elif kind == "Q" and len(parts) >= 5:
            model = parts[4]
            model_type = model_types.get(model.lower(), "")
            variant = (
                "QPNP"
                if model_type == "PNP" or "PNP" in model.upper() or model.upper() in {"2N3906"}
                else "QNPN"
            )
            parsed.components.append(
                ComponentSpec(
                    kind=variant,
                    refdes=refdes,
                    nodes=[normalize_net(item)[0] for item in parts[1:4]],
                    model=model,
                    model_definition=model_definitions.get(model.lower()),
                    parameters=parts[5:],
                )
            )
        elif kind == "M" and len(parts) >= 6:
            model = parts[5]
            model_type = model_types.get(model.lower(), "")
            variant = (
                "MPMOS"
                if model_type in {"PMOS", "PMOS4"} or "PMOS" in model.upper()
                else "MNMOS"
            )
            parsed.components.append(
                ComponentSpec(
                    kind=variant,
                    refdes=refdes,
                    nodes=[normalize_net(item)[0] for item in parts[1:5]],
                    model=model,
                    model_definition=model_definitions.get(model.lower()),
                    parameters=parts[6:],
                )
            )
        elif kind == "S" and len(parts) >= 6:
            model = parts[5]
            # A netlist line "S1 ctrlp ctrln sw1 sw2 SWB" asks for the native
            # NI SPST-bounce switch.  The refdes prefix is still "S", so the
            # generic branch above would resolve it to kind "S" -- which is
            # mapped to mnmos_element.xml (an N-MOS symbol/template) and would
            # emit  s%p %tD %tG %tS %tSUB SWB  plus the MOSFET geometry params
            # (L/W/AD/AS/PD/PS/NRD/NRS).  SPICE reads a leading lowercase "s"
            # as a *voltage-controlled switch* card, which does not accept
            # those params, hence:
            #   Error: RefDes 's1', element 'ss1': Unable to parse parameter name
            # Detect the carrier from the model token and switch to SWB.
            variant = "SWB" if model.upper() == "SWB" else "S"
            parsed.components.append(
                ComponentSpec(
                    kind=variant,
                    refdes=refdes,
                    nodes=[normalize_net(item)[0] for item in parts[1:5]],
                    model=model,
                    model_definition=model_definitions.get(model.lower()),
                    # SWB carries its own vendor body in the template; the
                    # trailing tokens after the model name are MOSFET geometry
                    # and must NOT be forwarded.
                    parameters=[] if variant == "SWB" else parts[6:],
                )
            )
        elif kind in {"J", "Z"} and len(parts) >= 5:
            model = parts[4]
            model_type = model_types.get(model.lower(), "")
            if kind == "J":
                variant = "JP" if model_type == "PJF" else "JN"
            else:
                variant = "ZP" if model_type in {"PMF", "PMES"} else "ZN"
            parsed.components.append(
                ComponentSpec(
                    kind=variant,
                    refdes=refdes,
                    nodes=[normalize_net(item)[0] for item in parts[1:4]],
                    model=model,
                    model_definition=model_definitions.get(model.lower()),
                    parameters=parts[5:],
                )
            )
        elif kind == "W" and len(parts) >= 6:
            model = parts[4]
            parsed.components.append(
                ComponentSpec(
                    kind="W",
                    refdes=refdes,
                    nodes=[normalize_net(parts[1])[0], normalize_net(parts[2])[0]],
                    model=model,
                    model_definition=model_definitions.get(model.lower()),
                    parameters=[parts[3], *parts[5:]],
                )
            )
        elif kind == "A" and len(parts) >= 4:
            digital_kind = DIGITAL_MODEL_KINDS.get(parts[-1].upper())
            expected_ports = (
                len(COMPONENT_DEFINITIONS[digital_kind].port_templates)
                if digital_kind
                else 0
            )
            if digital_kind and len(parts[1:-1]) == expected_ports:
                parsed.components.append(
                    ComponentSpec(
                        kind=digital_kind,
                        refdes=refdes,
                        nodes=[normalize_net(item)[0] for item in parts[1:-1]],
                        model=parts[-1],
                    )
                )
            else:
                parsed.unsupported.append(line)
        elif (
            kind == "X"
            and len(parts) >= 5
            and re.fullmatch(r"XFG[A-Za-z0-9_.-]*", refdes, re.IGNORECASE)
            and parts[4].upper() in {"FGEN", "FUNCTION_GENERATOR", "XFG"}
        ):
            parsed.components.append(
                ComponentSpec(
                    kind="XFG3",
                    refdes=refdes,
                    nodes=[normalize_net(item)[0] for item in parts[1:4]],
                    model="FGEN",
                    parameters=parts[5:],
                )
            )
        elif (
            kind == "X"
            and len(parts) == 8
            and re.fullmatch(r"XSC[A-Za-z0-9_.-]*", refdes, re.IGNORECASE)
            and parts[-1].upper() in {"OSC", "OSCILLOSCOPE", "XSC"}
        ):
            parsed.components.append(
                ComponentSpec(
                    kind="OSC6",
                    refdes=refdes,
                    nodes=[normalize_net(item)[0] for item in parts[1:-1]],
                    model="OSCILLOSCOPE",
                )
            )
        elif kind == "X" and 4 <= len(parts) <= 66:
            node_tokens, model, instance_parameters = _split_subcircuit_instance(
                parts, subcircuits
            )
            nodes = [normalize_net(item)[0] for item in node_tokens]
            definition = subcircuits.get(model.lower())
            if definition and len(nodes) != len(definition.pins):
                parsed.unsupported.append(
                    f"{line} [subcircuit {definition.name} expects "
                    f"{len(definition.pins)} pins, received {len(nodes)}]"
                )
                continue
            if definition and 2 <= len(nodes) <= 16:
                parsed.components.append(
                    ComponentSpec(
                        kind="XSUBN",
                        refdes=refdes,
                        nodes=nodes,
                        model=model,
                        model_definition=subcircuit_library,
                        parameters=instance_parameters,
                    )
                )
            elif len(nodes) == 8 and model.upper() in {
                "TIMER8", "LM555CN", "LM555", "NE555", "HE555",
            }:
                parsed.components.append(
                    ComponentSpec(
                        kind="TIMER8",
                        # Multisim's native timer carrier is a U-device even
                        # though the portable SPICE instance uses the X
                        # prefix. Normalize XU1 -> U1 so the exported native
                        # netlist retains the vendor macro instead of treating
                        # it as an unresolved generic subcircuit.
                        refdes=(
                            refdes[1:]
                            if refdes[:1].upper() == "X"
                            and len(refdes) > 1
                            else refdes
                        ),
                        nodes=nodes,
                        model=model,
                        parameters=instance_parameters,
                    )
                )
            elif len(nodes) == 8 and model.upper() in {
                "DFF8", "7474N", "7474", "74LS74N", "74LS74D",
            }:
                parsed.components.append(
                    ComponentSpec(
                        kind="DFF8",
                        # Multisim's extracted 7474 section is a U-device;
                        # normalize portable XU1 notation to native U1.
                        refdes=(
                            refdes[1:]
                            if refdes[:1].upper() == "X"
                            and len(refdes) > 1
                            else refdes
                        ),
                        nodes=nodes,
                        model=model,
                        parameters=instance_parameters,
                    )
                )
            elif len(nodes) == 16 and model.upper() in {
                "CD4017", "CD4017B", "4017B", "4017B_5", "4017BD_5V",
            }:
                parsed.components.append(
                    ComponentSpec(
                        kind="CD4017",
                        # Native CMOS carrier is a U-device even though the
                        # portable SPICE instance carries the X prefix.
                        refdes=(
                            refdes[1:]
                            if refdes[:1].upper() == "X"
                            and len(refdes) > 1
                            else refdes
                        ),
                        nodes=nodes,
                        model=model,
                        parameters=instance_parameters,
                    )
                )
            elif len(nodes) == 5 and model.upper() in NATIVE_OPAMP_MODELS:
                parsed.components.append(ComponentSpec(
                    kind=model.upper(), refdes=refdes[1:] if refdes.upper().startswith("XU") else refdes,
                    nodes=nodes, model=model, parameters=instance_parameters,
                ))
            elif len(nodes) == 4 and model.upper() == "HDR1X4":
                # The native sample uses refdes J1.  Keep the portable
                # netlist unambiguous by accepting XJ1 ... HDR1X4 and
                # normalizing the leading X before emitting the native part.
                parsed.components.append(
                    ComponentSpec(
                        kind="HDR1X4",
                        refdes=(
                            refdes[1:]
                            if refdes[:2].upper() == "XJ"
                            else refdes
                        ),
                        nodes=nodes,
                        model=model,
                        parameters=instance_parameters,
                    )
                )
            elif len(nodes) == 5 and model.upper() in {
                "OPAMP5",
                "IDEALOPAMP",
                "LM741",
                "LM358",
                "LM258",
                "LM324M",
            }:
                parsed.components.append(
                    ComponentSpec(
                        kind="OPAMP5",
                        refdes=refdes,
                        nodes=nodes,
                        model=model,
                        parameters=instance_parameters,
                    )
                )
            elif 2 <= len(nodes) <= 5:
                parsed.components.append(
                    ComponentSpec(
                        kind=f"XSUB{len(nodes)}",
                        refdes=refdes,
                        nodes=nodes,
                        model=model,
                        model_definition=(
                            subcircuit_library if definition else None
                        ),
                        parameters=instance_parameters,
                    )
                )
            elif 6 <= len(nodes) <= 16:
                parsed.components.append(
                    ComponentSpec(
                        kind="XSUBN",
                        refdes=refdes,
                        nodes=nodes,
                        model=model,
                        model_definition=(
                            subcircuit_library if definition else None
                        ),
                        parameters=instance_parameters,
                    )
                )
            else:
                parsed.unsupported.append(line)
        else:
            parsed.unsupported.append(line)
    parsed.grounded = any(
        net == "0" for comp in parsed.components for net in comp.nodes
    )
    return parsed
