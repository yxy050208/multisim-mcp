"""Compile the restricted linear device subset shared by native batch adapters."""
import math
import re

from .eda_core import CircuitDesign
from .spice_adapter import circuit_design_to_spice
from .spice_parser import parse_spice_value

_NAME = re.compile(r"[A-Za-z0-9_]+", re.ASCII)
_NUMBER = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
_SCALAR = re.compile(_NUMBER + r"(?:meg|[tgkmunpf])?", re.I | re.ASCII)
_EXCITATION = re.compile(rf"(?:DC[ \t]+({_SCALAR.pattern})[ \t]+)?AC[ \t]+({_SCALAR.pattern})", re.I | re.ASCII)


def finite_scalar(token):
    if not _SCALAR.fullmatch(token):
        raise ValueError(f"Invalid SPICE scalar {token!r}")
    value = parse_spice_value(token)[0]
    if not math.isfinite(value):
        raise ValueError(f"Nonfinite SPICE scalar {token!r}")
    return value


def linear_netlist(design: CircuitDesign, engine: str, *, ac_sources=False) -> str:
    if not isinstance(design, CircuitDesign):
        raise ValueError(f"{engine} requires a CircuitDesign")
    if design.source_netlist is not None or design.parameters or design.model_references:
        raise ValueError(f"{engine} requires structured components with fixed scalar values and local modules")
    modules = {m.name.casefold(): m.components for m in design.modules}
    for module in design.modules:
        if not all(_NAME.fullmatch(n) for n in (module.name, *module.ports)):
            raise ValueError(f"Unsupported {engine} module name or port in {module.name}")
    for scope in (design.components, *(m.components for m in design.modules)):
        for part in scope:
            kind = part.kind.upper()
            if (not all(_NAME.fullmatch(n) for n in (part.refdes, *part.nodes)) or part.parameters
                    or part.refdes[0].upper() != kind):
                raise ValueError(f"{part.refdes}: unsupported {engine} name, reference prefix or parameters")
            if kind == "X" and part.model and part.model.casefold() in modules and part.value is None:
                continue
            if ac_sources and kind in ("V", "I") and (part.value is None or part.model is None):
                source = part.value or part.model or ""
                match = _EXCITATION.fullmatch(source)
                if match and all(math.isfinite(parse_spice_value(v)[0]) for v in match.groups() if v is not None):
                    continue
            if (kind not in {"R", "C", "L", "V", "I", "E", "G"} or part.model
                    or not _SCALAR.fullmatch(part.value or "") or not math.isfinite(parse_spice_value(part.value)[0])):
                raise ValueError(f"{part.refdes}: {engine} requires a linear device with a fixed scalar value")
    pending = [design.components]
    while pending:
        parts = pending.pop()
        if any("0" in part.nodes for part in parts):
            break
        for part in parts:
            if part.kind.upper() == "X" and part.model.casefold() in modules:
                pending.append(modules.pop(part.model.casefold()))
    else:
        raise ValueError(f"{engine} requires a ground reference (node 0) in the instantiated circuit")
    return circuit_design_to_spice(design)
