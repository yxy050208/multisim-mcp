"""Project-local KiCad symbols. Pin order follows the source circuit contract."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from .eda_core import CircuitComponent


RECORDED_VERSIONS = ("9.0.9", "10.0.8")
LIBRARY = "MultisimMCP"
EFFECTS = "(effects (font (size 1.27 1.27)))"
STROKE = "(stroke (width 0.254) (type default))"
NO_FILL = "(fill (type none))"


def quote(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)


def mm(grid: int) -> str:
    """Render a point on the 50 mil schematic grid in millimetres."""
    return f"{grid * 1.27:.2f}"


def _line(*points: tuple[float, float]) -> str:
    vertices = " ".join(f"(xy {x} {y})" for x, y in points)
    return f"(polyline (pts {vertices}) {STROKE} {NO_FILL})"


@dataclass(frozen=True)
class Pin:
    number: str
    name: str
    x: int
    y: int = 0  # library coordinates, positive upwards


@dataclass(frozen=True)
class Symbol:
    name: str
    prefix: str
    pins: tuple[Pin, ...]
    graphic: str
    datasheet: str = ""

    def definition(self, embedded: bool) -> str:
        name = f"{LIBRARY}:{self.name}" if embedded else self.name
        pins = []
        for pin in self.pins:
            direction = 0 if pin.x < 0 else 180
            pins.append(
                f"(pin passive line (at {mm(pin.x)} {mm(pin.y)} {direction}) (length 5.08)"
                f" (name {quote(pin.name)} {EFFECTS}) (number {quote(pin.number)} {EFFECTS}))"
            )
        return (
            f'(symbol {quote(name)} (pin_names (offset 0) hide) (pin_numbers hide)'
            f' (in_bom yes) (on_board yes)\n'
            f' (property "Reference" "{self.prefix}" (at 0 6.35 0) {EFFECTS})\n'
            f' (property "Value" {quote(self.name)} (at 0 3.81 0) {EFFECTS})\n'
            f' (property "Datasheet" {quote(self.datasheet)} (at 0 0 0) (effects (font (size 1.27 1.27)) (hide yes)))\n'
            f' (symbol "{self.name}_1_1" {self.graphic}\n  ' + "\n  ".join(pins) + "))"
        )


_PAIR = (Pin("1", "~", -6), Pin("2", "~", 6))
_SOURCE = (Pin("1", "+", -6), Pin("2", "-", 6))
_CIRCLE = f"(circle (center 0 0) (radius 2.54) {STROKE} {NO_FILL})"
_COIL = " ".join(
    f"(arc (start {start} 0) (mid {start + 0.635} 0.635) (end {start + 1.27} 0) {STROKE} {NO_FILL})"
    for start in (-2.54, -1.27, 0, 1.27)
)
SYMBOLS = {
    "R": Symbol("R", "R", _PAIR, f"(rectangle (start -2.54 1.016) (end 2.54 -1.016) {STROKE} {NO_FILL})"),
    "C": Symbol("C", "C", _PAIR, " ".join((
        _line((-2.54, 0), (-0.635, 0)), _line((-0.635, 1.905), (-0.635, -1.905)),
        _line((0.635, 1.905), (0.635, -1.905)), _line((0.635, 0), (2.54, 0)),
    ))),
    "L": Symbol("L", "L", _PAIR, _COIL),
    "V": Symbol("VDC", "V", _SOURCE, " ".join((
        _CIRCLE, _line((-1.78, 0), (-0.51, 0)), _line((-1.145, -0.635), (-1.145, 0.635)),
        _line((0.51, 0), (1.78, 0)),
    ))),
    "I": Symbol("IDC", "I", _SOURCE, " ".join((
        _CIRCLE, _line((-1.6, 0), (1.6, 0), (0.5, 0.8)), _line((1.6, 0), (0.5, -0.8)),
    ))),
    "D": Symbol("1N4001GP", "D", (Pin("2", "A", -6), Pin("1", "K", 6)), " ".join((
        _line((-2.54, 0), (-1.27, 0)), _line((-1.27, 1.27), (1.27, 0), (-1.27, -1.27), (-1.27, 1.27)),
        _line((1.27, 1.27), (1.27, -1.27)), _line((1.27, 0), (2.54, 0)),
    )), "https://www.vishay.com/docs/88504/1n4001gp.pdf"),
    "QNPN": Symbol("2N3904", "Q", (Pin("3", "C", 6, 2), Pin("2", "B", -6), Pin("1", "E", 6, -2)), " ".join((
        _line((-2.54, 0), (-1.27, 0)), _line((-1.27, -1.905), (-1.27, 1.905)),
        _line((-1.27, 0.635), (2.54, 2.54)), _line((-1.27, -0.635), (2.54, -2.54)),
        _line((1.0, -2.54), (2.54, -2.54), (1.905, -1.27)),
    )), "https://www.onsemi.com/pdf/datasheet/2n3904-d.pdf"),
}


def symbol_value(component: CircuitComponent) -> tuple[Symbol, str]:
    kind = component.kind.upper()
    symbol = SYMBOLS.get(kind)
    if symbol is None or len(component.nodes) != len(symbol.pins):
        raise ValueError(f"{component.refdes}: no KiCad symbol for {kind} with {len(component.nodes)} pins")
    if component.parameters:
        raise ValueError(f"{component.refdes}: KiCad symbol does not model instance parameters")
    if symbol.datasheet:
        if (component.model or "").upper() != symbol.name or component.value is not None:
            raise ValueError(f"{component.refdes}: supported {kind} schematic model is {symbol.name}")
        return symbol, symbol.name
    value = component.value
    if kind in {"I", "V"} and value is None:
        value = re.sub(r"^DC\s+", "", component.model or "", flags=re.I)
    elif component.model:
        raise ValueError(f"{component.refdes}: cannot represent an additional model on {kind}")
    if not value or not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?[a-zA-ZµΩ]*", value):
        raise ValueError(f"{component.refdes}: KiCad export requires a scalar {kind} value")
    return symbol, value
