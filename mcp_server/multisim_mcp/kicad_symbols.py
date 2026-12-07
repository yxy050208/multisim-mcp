"""Project-local KiCad symbols. Pin order follows the source circuit contract."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace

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
    electrical: str = "passive"


@dataclass(frozen=True)
class Symbol:
    name: str
    prefix: str
    pins: tuple[Pin, ...]
    graphic: str
    datasheet: str = ""
    package: str = ""
    simulation_only: bool = False
    order_code: str = ""

    @property
    def part_number(self) -> str:
        return self.order_code or self.name

    @property
    def assembly_flags(self) -> str:
        flag = "no" if self.simulation_only else "yes"
        return f"(in_bom {flag}) (on_board {flag})"

    def definition(self, embedded: bool) -> str:
        name = f"{LIBRARY}:{self.name}" if embedded else self.name
        pins = []
        for pin in self.pins:
            direction = 0 if pin.x < 0 else 180
            pins.append(
                f"(pin {pin.electrical} line (at {mm(pin.x)} {mm(pin.y)} {direction}) (length 5.08)"
                f" (name {quote(pin.name)} {EFFECTS}) (number {quote(pin.number)} {EFFECTS}))"
            )
        pin_display = ('(pin_names (offset 0.508))' if self.package or self.simulation_only
                       else '(pin_names (offset 0) hide) (pin_numbers hide)')
        footprint = f'{LIBRARY}:{self.package}' if self.package else ""
        ref_y, value_y = (26.67, 24.13) if self.package else (6.35, 3.81)
        if self.simulation_only:
            ref_y, value_y = 10.16, 7.62
        return (
            f'(symbol {quote(name)} {pin_display}'
            f' {self.assembly_flags}\n'
            f' (property "Reference" "{self.prefix}" (at 0 {ref_y} 0) {EFFECTS})\n'
            f' (property "Value" {quote(self.part_number)} (at 0 {value_y} 0) {EFFECTS})\n'
            f' (property "Footprint" {quote(footprint)} (at 0 0 0) (effects (font (size 1.27 1.27)) (hide yes)))\n'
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
    # Linear SPICE E source: output pair first, controlling voltage second.
    "E": Symbol("VCVS", "E", (Pin("1", "OUT+", 10, 2), Pin("2", "OUT-", 10, -2),
                              Pin("3", "IN+", -10, 2), Pin("4", "IN-", -10, -2)),
                f"(rectangle (start -7.62 4.445) (end 7.62 -4.445) {STROKE} {NO_FILL})",
                simulation_only=True),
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


def _packaged_ic(name, left, right, package, datasheet, order_code=""):
    pins = []
    top = 2 * (max(len(left), len(right)) - 1)
    for x, side in ((-14, left), (14, right)):
        for row, (number, role, electrical) in enumerate(side):
            pins.append(Pin(str(number), role, x, top - row * 4, electrical))
    body = f"(rectangle (start -12.7 {mm(top + 2)}) (end 12.7 {mm(-top - 2)}) {STROKE} {NO_FILL})"
    return Symbol(name, "U", tuple(sorted(pins, key=lambda p: int(p.number))), body, datasheet, package,
                  order_code=order_code)


ICS = {
    "SN74HC595DWR": _packaged_ic("SN74HC595DWR",
        [(14, "SER", "input"), (11, "SRCLK", "input"), (12, "RCLK", "input"), (10, "~{SRCLR}", "input"),
         (13, "~{OE}", "input"), (9, "QH'", "output"), (16, "VCC", "power_in"), (8, "GND", "power_in")],
        [(n, "Q" + letter, "tri_state") for n, letter in zip((15, 1, 2, 3, 4, 5, 6, 7), "ABCDEFGH")],
        "DW0016A", "https://www.ti.com/lit/ds/symlink/sn74hc595.pdf"),
    "SN74HC165DBR": _packaged_ic("SN74HC165DBR",
        [(n, letter, "input") for n, letter in zip((11, 12, 13, 14, 3, 4, 5, 6), "ABCDEFGH")],
        [(1, "SH/~{LD}", "input"), (2, "CLK", "input"), (15, "CLK_INH", "input"), (10, "SER", "input"),
         (9, "QH", "output"), (7, "~{QH}", "output"), (16, "VCC", "power_in"), (8, "GND", "power_in")],
        "DB0016A", "https://www.ti.com/lit/ds/symlink/sn74hc165.pdf"),
    "OPA4192ID": _packaged_ic("OPA4192ID",
        [(3, "+INA", "input"), (2, "-INA", "input"), (5, "+INB", "input"), (6, "-INB", "input"),
         (10, "+INC", "input"), (9, "-INC", "input"), (4, "V+", "power_in")],
        [(1, "OUTA", "output"), (7, "OUTB", "output"), (8, "OUTC", "output"), (12, "+IND", "input"),
         (13, "-IND", "input"), (14, "OUTD", "output"), (11, "V-", "power_in")],
        "D0014A", "https://www.ti.com/lit/ds/symlink/opa4192.pdf"),
    "MCP3201-CI/SN": _packaged_ic("MCP3201-CI_SN",
        [(1, "VREF", "power_in"), (2, "IN+", "input"), (3, "IN-", "input"), (4, "VSS", "power_in")],
        [(8, "VDD", "power_in"), (7, "CLK", "input"), (6, "DOUT", "tri_state"), (5, "~{CS}/SHDN", "input")],
        "SOIC8_SN", "https://ww1.microchip.com/downloads/en/DeviceDoc/21290F.pdf", "MCP3201-CI/SN"),
    "AD7866BRUZ": _packaged_ic("AD7866BRUZ",
        [(7, "VA1", "input"), (6, "VA2", "input"), (5, "VB1", "input"), (4, "VB2", "input"),
         (9, "DCAPA", "passive"), (2, "DCAPB", "passive"), (10, "VREF", "passive"),
         (1, "REF_SELECT", "input"), (11, "RANGE", "input"), (20, "A0", "input")],
        [(19, "~{CS}", "input"), (18, "SCLK", "input"), (15, "DOUTA", "tri_state"),
         (16, "DOUTB", "tri_state"), (12, "AVDD", "power_in"), (13, "DVDD", "power_in"),
         (17, "VDRIVE", "power_in"), (3, "AGND", "power_in"), (8, "AGND", "power_in"),
         (14, "DGND", "power_in")],
        "RU20", "https://www.analog.com/media/en/technical-documentation/data-sheets/ad7866.pdf"),
    "OPA2192ID": _packaged_ic("OPA2192ID",
        [(3, "+INA", "input"), (2, "-INA", "input"), (5, "+INB", "input"), (6, "-INB", "input")],
        [(1, "OUTA", "output"), (7, "OUTB", "output"), (8, "V+", "power_in"), (4, "V-", "power_in")],
        "D0008A", "https://www.ti.com/lit/ds/symlink/opa2192.pdf"),
    "MCP3202-CI/SN": _packaged_ic("MCP3202-CI_SN",
        [(1, "~{CS}/SHDN", "input"), (2, "CH0", "input"), (3, "CH1", "input"), (4, "VSS", "power_in")],
        [(8, "VDD/VREF", "power_in"), (7, "CLK", "input"), (6, "DOUT", "tri_state"), (5, "DIN", "input")],
        "SOIC8_SN", "https://www.microchip.com/content/dam/mchp/documents/APID/ProductDocuments/DataSheets/21034F.pdf",
        "MCP3202-CI/SN"),
}
ICS["OPA4192IDR"] = replace(ICS["OPA4192ID"], name="OPA4192IDR")
for _family in ("MCP3201", "MCP3202"):
    _order = _family + "-BI/SN"
    ICS[_order] = replace(ICS[_family + "-CI/SN"], name=_order.replace("/", "_"), order_code=_order)
_DC_SUPPLY = Symbol("DC_SUPPLY", "V", (Pin("1", "+", -6, electrical="power_out"),
                    Pin("2", "-", 6, electrical="power_out")), SYMBOLS["V"].graphic)


def symbol_value(component: CircuitComponent) -> tuple[Symbol, str]:
    kind = component.kind.upper()
    symbol = SYMBOLS.get(kind)
    if kind == "IC":
        symbol = ICS.get((component.model or "").upper())
        if not symbol:
            raise ValueError(f"{component.refdes}: unlisted KiCad IC model {component.model!r}")
    if "kicad_power_source" in component.annotations:
        flag = component.annotations["kicad_power_source"]
        if kind != "V" or not isinstance(flag, bool):
            raise ValueError("kicad_power_source requires a boolean on a DC voltage source")
        if flag:
            symbol = _DC_SUPPLY
    if symbol is None or len(component.nodes) != len(symbol.pins):
        raise ValueError(f"{component.refdes}: no KiCad symbol for {kind} with {len(component.nodes)} pins")
    if component.parameters:
        raise ValueError(f"{component.refdes}: KiCad symbol does not model instance parameters")
    if symbol.datasheet:
        if (component.model or "").upper() != symbol.part_number or component.value is not None:
            raise ValueError(f"{component.refdes}: supported {kind} schematic model is {symbol.part_number}")
        return symbol, symbol.part_number
    value = component.value
    if kind in {"I", "V"} and value is None:
        value = re.sub(r"^DC\s+", "", component.model or "", flags=re.I)
    elif component.model:
        raise ValueError(f"{component.refdes}: cannot represent an additional model on {kind}")
    if not value or not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?[a-zA-ZµΩ]*", value):
        raise ValueError(f"{component.refdes}: KiCad export requires a scalar {kind} value")
    return symbol, value
