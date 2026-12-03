"""Write editable KiCad sheets from a structured CircuitDesign."""

from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from .eda_core import CircuitDesign
from .kicad_footprints import PATTERNS
from .kicad_symbols import EFFECTS, LIBRARY, mm, quote, symbol_value


_VECTOR = re.compile(r"([A-Za-z][A-Za-z0-9_]{0,31})\[(0|[1-9]\d{0,2})\.\.(0|[1-9]\d{0,2})\]")


@dataclass
class Instance:
    path: str                 # KiCad UUID path for annotations
    sheet_path: str           # Human-readable path reported by the native netlist
    page: int
    refs: dict[str, str] = field(default_factory=dict)
    children: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Terminal:
    net: str
    x: int
    y: int
    side: int                 # -1 on the left, +1 on the right
    column: int
    owner: str


def project_uuid(design_id: str, *parts: object) -> str:
    """Stable KiCad item identity shared by the writer and native readback."""
    key = json.dumps(["multisim-mcp/kicad", design_id, *parts], ensure_ascii=False)
    return str(uuid5(NAMESPACE_URL, key))


def _at(x: int, y: int, angle: int = 0) -> str:
    return f"(at {mm(x)} {mm(y)} {angle})"


def _file(path: Path, body: str) -> None:
    path.write_text(body + "\n", encoding="utf-8", newline="\n")


def _vector_members(vectors, labels: dict[str, str]) -> dict[str, str]:
    if not isinstance(vectors, (tuple, list)):
        raise ValueError("KiCad bus declarations must be an array of vector labels")
    members = {}
    for vector in vectors:
        match = _VECTOR.fullmatch(vector) if isinstance(vector, str) else None
        if not match:
            raise ValueError(f"Invalid KiCad vector bus {vector!r}")
        base, low, high = match[1], int(match[2]), int(match[3])
        if not 2 <= high - low + 1 <= 32 or base.casefold() in labels:
            raise ValueError(f"Invalid vector width or conflicting scalar name for {vector}")
        for bit in range(low, high + 1):
            member = f"{base}{bit}"
            if labels.get(member.casefold()) != member or member in members:
                raise ValueError(f"Missing, mis-cased or overlapping bus member {member}")
            members[member] = vector
    return members


class KiCadProject:
    """One sheet file per reachable module, one electrical scope per instance."""

    def __init__(self, design: CircuitDesign, name: str) -> None:
        if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", name)
                or re.fullmatch(r"CON|PRN|AUX|NUL|(?:LPT|COM)[1-9]", name, re.I)):
            raise ValueError("KiCad project name must be a portable file stem of up to 64 characters")
        if design.source_netlist is not None or design.parameters or design.model_references:
            raise ValueError("KiCad export requires structured components with explicit values and models")
        self.design = design
        self.name = name
        self.modules = {module.name.casefold(): module for module in design.modules}
        self.parts = {"": design.components, **{key: module.components for key, module in self.modules.items()}}
        self.files = {"": name + ".kicad_sch"}
        for index, (key, module) in enumerate(self.modules.items(), 1):
            slug = re.sub(r"[^A-Za-z0-9_-]", "_", module.name)[:40]
            self.files[key] = f"{name}-{index}-{slug}.kicad_sch"
        self.labels = {}
        for scope, parts in self.parts.items():
            ports = self.modules[scope].ports if scope else ()
            labels = {port.casefold(): port for port in ports}
            for component in parts:
                for node in component.nodes:
                    labels.setdefault(node.casefold(), node)
            if any(not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.+-]*", node) for node in labels.values()):
                raise ValueError("KiCad export requires scalar net names made of letters, digits, _, ., + or -")
            self.labels[scope] = labels
        unattached = [node for node in design.nets if node.casefold() not in self.labels[""]]
        if unattached:
            raise ValueError(f"KiCad export requires a terminal for each declared net: {unattached[:8]}")
        self.bus_members = {"": _vector_members(design.annotations.get("kicad_buses", ()), self.labels[""])}
        sheet_buses = design.annotations.get("kicad_sheet_buses", {})
        if not isinstance(sheet_buses, Mapping) or set(sheet_buses) - {m.name for m in design.modules}:
            raise ValueError("kicad_sheet_buses must map declared module names to vectors")
        for key, module in self.modules.items():
            members = _vector_members(sheet_buses.get(module.name, ()), self.labels[key])
            if not members.keys() <= set(module.ports):
                raise ValueError(f"{module.name}: every sheet bus member must be a module port")
            connected = {node.casefold() for part in module.components for node in part.nodes}
            if any(member.casefold() not in connected for member in members):
                raise ValueError(f"{module.name}: sheet bus members need connected terminals")
            self.bus_members[key] = members
        self.instances: dict[str, list[Instance]] = defaultdict(list)
        self.components: dict[str, dict] = {}
        self.nets: dict[str, set[tuple[str, str]]] = defaultdict(set)
        self.symbols = {}
        self._pages = 0
        self._reserved = {c.refdes.upper() for c in design.components if c.kind.upper() != "X"}
        self._sequence: Counter[str] = Counter()
        self._visit("", "/" + self.uid("document", ""), "", {})
        # Vector sheets expose their named lanes and often reuse control names.
        # Keep those root signals local so all inter-sheet connections use pins.
        self.vector_sheet_names = {name for key in self.instances if key and self.bus_members[key]
                                   for name in self.labels[key]}

    def uid(self, *parts: object) -> str:
        return project_uuid(self.design.design_id, *parts)

    def _visit(self, scope: str, path: str, source_path: str, ports: dict[str, str]) -> int:
        self._pages += 1
        if self._pages > 1000 or path.count("/") > 32:
            raise ValueError("KiCad project exceeds 1000 sheet instances or 32 hierarchy levels")
        instance = Instance(path, source_path + "/", self._pages)
        self.instances[scope].append(instance)
        for component in self.parts[scope]:
            nodes = []
            for node in component.nodes:
                label = self.labels[scope][node.casefold()]
                nodes.append("0" if label == "0" else ports.get(node.casefold(), f"{source_path}/{label}"))
            origin = f"{source_path}/{component.refdes}"
            if component.kind.upper() == "X":
                key = (component.model or "").casefold()
                if key not in self.modules:
                    raise ValueError(f"{origin}: KiCad requires a declared module for each sheet instance")
                bindings = dict(zip((p.casefold() for p in self.modules[key].ports), nodes))
                child_path = f"{path}/{self.uid('item', scope, component.refdes)}"
                instance.children[component.refdes] = self._visit(key, child_path, origin, bindings)
                continue
            if len(self.components) >= 10000:
                raise ValueError("KiCad project exceeds 10000 expanded components")
            symbol, value = symbol_value(component)
            self.symbols[symbol.name] = symbol
            if not scope and re.fullmatch(r"[A-Za-z]+[1-9][0-9]*", component.refdes):
                ref = component.refdes
            else:
                while True:
                    self._sequence[symbol.prefix] += 1
                    ref = f"{symbol.prefix}{self._sequence[symbol.prefix]}"
                    if ref not in self._reserved:
                        break
                self._reserved.add(ref)
            instance.refs[component.refdes] = ref
            self.components[ref] = {"source": origin, "symbol": symbol.name, "value": value}
            if symbol.package:
                self.components[ref]["footprint"] = f"{LIBRARY}:{symbol.package}"
            for pin, net in zip(symbol.pins, nodes):
                self.nets[net].add((ref, pin.number))
        return instance.page

    def write(self, directory: Path) -> None:
        lib = "\n".join(s.definition(False) for s in self.symbols.values())
        _file(directory / "circuit-symbols.kicad_sym",
              f"(kicad_symbol_lib (version 20231120) (generator multisim_mcp)\n{lib}\n)")
        _file(directory / "sym-lib-table", '(sym_lib_table (version 7)\n'
              f' (lib (name "{LIBRARY}")(type "KiCad")(uri "${{KIPRJMOD}}/circuit-symbols.kicad_sym")'
              '(options "")(descr "Project schematic symbols")))')
        _file(directory / (self.name + ".kicad_pro"), "{}")
        packages = {s.package for s in self.symbols.values() if s.package}
        if packages:
            library = directory / "circuit-footprints.pretty"
            library.mkdir()
            _file(directory / "fp-lib-table", '(fp_lib_table (version 7)\n'
                  f' (lib (name "{LIBRARY}")(type "KiCad")(uri "${{KIPRJMOD}}/circuit-footprints.pretty")'
                  '(options "")(descr "Project land patterns")))')
            for package in sorted(packages):
                _file(library / f"{package}.kicad_mod", PATTERNS[package].render())
        for scope in self.instances:
            _file(directory / self.files[scope], self.render_sheet(scope))

    def _sheet_pins(self, scope, module, nodes):
        """Collapse declared scalar ports into one native sheet pin per vector."""
        child_members = self.bus_members[module.name.casefold()]
        pins = []
        drawn = set()
        for port, node in zip(module.ports, nodes):
            vector = child_members.get(port)
            if vector is None:
                pins.append((port, node))
            else:
                if node != port or self.bus_members[scope].get(node) != vector:
                    raise ValueError(f"{module.name}: sheet bus {vector} requires {port} on its matching parent lane")
                if vector not in drawn:
                    pins.append((vector, vector))
                    drawn.add(vector)
        return pins

    def _draw_vector_buses(self, scope, terminals: list[Terminal], sheet_pins: list[Terminal], wire) -> list[str]:
        """Break each member wire into its vector and join adjacent facing trunks."""
        objects = []
        groups = defaultdict(list)
        bus_ends = {}
        members = self.bus_members[scope]
        ports = set(members.values()) if scope else set()

        def uid(*parts):
            return self.uid(scope, *parts) if scope else self.uid(*parts)

        def bus(x, y, end_x, end_y, key):
            objects.append(f'(bus (pts (xy {mm(x)} {mm(y)}) (xy {mm(end_x)} {mm(end_y)}))'
                           f' (stroke (width 0) (type default)) (uuid {key}))')

        for pin in sheet_pins:
            end_x = pin.x + pin.side * 5
            bus(pin.x, pin.y, end_x, pin.y, uid("sheet-bus", pin.owner, pin.net))
            bus_ends[pin.column, pin.y, pin.side, pin.net] = end_x
        for pin in terminals:
            groups[pin.owner, pin.side].append(pin)
        for (owner, side), pins in groups.items():
            vectors = {members[t.net] for t in pins}
            if len(vectors) != 1:
                raise ValueError(f"{owner}: a symbol side can carry one vector bus")
            vector = vectors.pop()
            xs = {t.x for t in pins}
            if len(xs) != 1:
                raise ValueError(f"{owner}: bus pins require a common horizontal anchor")
            end_x = xs.pop() + side * (4 + max(len(t.net) for t in pins))
            bus_x = end_x + side * 2
            ys = sorted(t.y - 2 for t in pins)
            for t in pins:
                wire(t.x, t.y, end_x, t.y)
                align = "left" if side > 0 else "right"
                objects.append(f'(label {quote(t.net)} {_at(t.x, t.y, 0 if side > 0 else 180)}'
                               f' (effects (font (size 1.27 1.27)) (justify {align} bottom))'
                               f' (uuid {uid("bus", owner, "member", side, t.y)}))')
                objects.append(f'(bus_entry (at {mm(end_x)} {mm(t.y)}) (size {mm(side * 2)} {mm(-2)})'
                               f' (stroke (width 0) (type default)) (uuid {uid("bus", owner, "entry", side, t.y)}))')
            points = [ys[0] - 3, *ys]
            for start, stop in zip(points, points[1:]):
                bus(bus_x, start, bus_x, stop, uid("bus", owner, "bus", side, start))
            bus_ends[pins[0].column, points[0], side, vector] = bus_x
        for (column, y, side, vector), bus_x in bus_ends.items():
            neighbor = bus_ends.get((column + side, y, -side, vector))
            if neighbor is not None:
                if side < 0:
                    continue
                bus(bus_x, y, neighbor, y, uid("bus-link", bus_x, y))
            if vector in ports:
                ports.remove(vector)
                objects.append(f'(hierarchical_label {quote(vector)} (shape passive) {_at(bus_x, y)}'
                               f' (effects (font (size 1.27 1.27)) (justify left))'
                               f' (uuid {uid("vector", bus_x, y)}))')
            else:
                objects.append(f'(label {quote(vector)} {_at(bus_x, y)}'
                               f' (effects (font (size 1.27 1.27)) (justify left bottom))'
                               f' (uuid {uid("vector", bus_x, y)}))')
        if ports:
            raise ValueError(f"{scope}: sheet buses have no terminals: {sorted(ports)}")
        return objects

    def render_sheet(self, scope: str) -> str:
        parts = self.parts[scope]
        ports = self.modules[scope].ports if scope else ()
        members = self.bus_members[scope]
        available_ports = {p.casefold() for p in ports if p not in members}
        objects = []
        used_symbols = {}
        terminals = []
        sheet_buses = []
        width = max(60, 38 + 2 * max(map(len, self.labels[scope].values()), default=0))
        if members:
            width = max(width, 70 + 2 * max(map(len, members.values())))
        for part in parts:
            if part.kind.upper() == "X":
                port_width = max(map(len, self.modules[part.model.casefold()].ports))
                width = max(width, 30 + 2 * (port_width + max(map(len, part.nodes))))
        columns = max(1, min(len(parts), 3))
        row_y = 24
        for offset in range(0, len(parts), columns):
            height = 20
            for column, part in enumerate(parts[offset:offset + columns]):
                x = 15 + width // 2 + column * width
                label_names = [self.labels[scope][n.casefold()] for n in part.nodes]
                uid = self.uid("item", scope, part.refdes)
                if part.kind.upper() == "X":
                    module = self.modules[part.model.casefold()]
                    bindings = self._sheet_pins(scope, module, label_names)
                    half = (len(bindings) + 1) // 2
                    half_width = max(13, 5 + max(len(port) for port, _ in bindings))
                    box_height = 4 * (half + 1)
                    top = row_y
                    left = x - half_width
                    pins = []
                    for i, (port, net) in enumerate(bindings):
                        side = -1 if i < half else 1
                        px, py = x + side * half_width, top + 4 * (i % half + 1)
                        align = "left" if side < 0 else "right"
                        pins.append(f"(pin {quote(port)} passive {_at(px, py, 180 if side < 0 else 0)}"
                                    f" (effects (font (size 1.27 1.27)) (justify {align}))"
                                    f" (uuid {self.uid(uid, 'pin', i)}))")
                        target = sheet_buses if "[" in port else terminals
                        target.append(Terminal(net, px, py, side, column, part.refdes))
                    paths = " ".join(f'(path "{i.path}" (page "{i.children[part.refdes]}"))'
                                     for i in self.instances[scope])
                    objects.append(
                        f'(sheet (at {mm(left)} {mm(top)}) (size {mm(2 * half_width)} {mm(box_height)})'
                        f' (stroke (width 0) (type default)) (fill (color 0 0 0 0)) (uuid {uid})\n'
                        f' (property "Sheetname" {quote(part.refdes)} {_at(left, top - 2)} {EFFECTS})\n'
                        f' (property "Sheetfile" {quote(self.files[part.model.casefold()])}'
                        f' {_at(left, top + box_height + 2)} (effects (font (size 1.27 1.27)) (hide yes)))\n'
                        + "\n ".join(pins) + f'\n (instances (project {quote(self.name)} {paths})))'
                    )
                    height = max(height, box_height + 12)
                else:
                    symbol, value = symbol_value(part)
                    used_symbols[symbol.name] = symbol
                    y = row_y + 4
                    field_y = y - (8 if symbol.simulation_only else 6)
                    if symbol.package and len(symbol.pins) > 2:
                        pin_extent = max(abs(pin.y) for pin in symbol.pins)
                        y = row_y + pin_extent + 6
                        field_y = row_y - 1
                        height = max(height, 2 * pin_extent + 16)
                    refs = self.instances[scope]
                    paths = " ".join(f'(path "{i.path}" (reference {quote(i.refs[part.refdes])}) (unit 1))'
                                     for i in refs)
                    pins = " ".join(f'(pin "{pin.number}" (uuid {self.uid(uid, "pin", pin.number)}))'
                                    for pin in symbol.pins)
                    datasheet = (f'(property "Datasheet" {quote(symbol.datasheet)} {_at(x, y)}'
                                 ' (effects (font (size 1.27 1.27)) (hide yes)))')
                    footprint = (f'(property "Footprint" "{LIBRARY}:{symbol.package}" {_at(x, y)}'
                                 ' (effects (font (size 1.27 1.27)) (hide yes)))') if symbol.package else ""
                    objects.append(
                        f'(symbol (lib_id "{LIBRARY}:{symbol.name}") {_at(x, y)} (unit 1)'
                        f' {symbol.assembly_flags} (uuid {uid})\n'
                        f' (property "Reference" {quote(refs[0].refs[part.refdes])} {_at(x, field_y)} {EFFECTS})\n'
                        f' (property "Value" {quote(value)} {_at(x, field_y + 2)} {EFFECTS})\n'
                        f' {datasheet} {footprint} {pins} (instances (project {quote(self.name)} {paths})))'
                    )
                    for pin, net in zip(symbol.pins, label_names):
                        terminals.append(Terminal(net, x + pin.x, y - pin.y, -1 if pin.x < 0 else 1, column, part.refdes))
            row_y += height

        def label(net: str, x: int, y: int, side: int) -> None:
            if net == "0" or (not scope and net.casefold() not in self.vector_sheet_names):
                kind = "global_label"
            elif net.casefold() in available_ports:
                kind = "hierarchical_label"
                available_ports.remove(net.casefold())
            else:
                kind = "label"
            shape = " (shape passive)" if kind != "label" else ""
            justify = "right" if side < 0 else "left"
            if kind == "label":
                justify += " bottom"
            effects = f"(effects (font (size 1.27 1.27)) (justify {justify}))"
            objects.append(f"({kind} {quote(net)}{shape} {_at(x, y, 180 if side < 0 else 0)}"
                           f" {effects} (uuid {self.uid(scope, 'label', x, y)}))")

        def wire(x: int, y: int, end_x: int, end_y: int) -> None:
            objects.append(f"(wire (pts (xy {mm(x)} {mm(y)}) (xy {mm(end_x)} {mm(end_y)}))"
                           f" (stroke (width 0) (type default)) (uuid {self.uid(scope, 'wire', x, y, end_x, end_y)}))")

        if members:
            bus_pins = [t for t in terminals if t.net in members]
            objects.extend(self._draw_vector_buses(scope, bus_pins, sheet_buses, wire))
            terminals = [t for t in terminals if t.net not in members]
        left_pins = {(t.column, t.y, t.net): t for t in terminals if t.side == -1}
        joined = set()
        for terminal in terminals:
            if terminal.side < 0:
                continue
            following = left_pins.get((terminal.column + 1, terminal.y, terminal.net))
            if following:
                middle = (terminal.x + following.x) // 2
                y = terminal.y
                wire(terminal.x, y, middle, y)
                wire(middle, y, following.x, y)
                label_y = y
                if not scope or terminal.net == "0" or terminal.net.casefold() in available_ports:
                    label_y -= 3
                    wire(middle, y, middle, label_y)
                    objects.append(f"(junction (at {mm(middle)} {mm(y)}) (diameter 0) (color 0 0 0 0)"
                                   f" (uuid {self.uid(scope, 'junction', middle, y)}))")
                label(terminal.net, middle, label_y, 1)
                joined.update((terminal, following))
        for terminal in terminals:
            if terminal not in joined:
                end = terminal.x + 5 * terminal.side
                wire(terminal.x, terminal.y, end, terminal.y)
                label(terminal.net, end, terminal.y, terminal.side)
        unused_ports = sorted(available_ports)
        for index, port in enumerate(unused_ports):
            label(self.labels[scope][port], 20, row_y + 4 * index, 1)
        page_width = math.ceil((30 + columns * width) * 1.27)
        page_height = math.ceil((row_y + 20 + len(unused_ports) * 4) * 1.27)
        if max(page_width, page_height) > 1200:
            raise ValueError("KiCad sheet exceeds 1200 mm; divide this design into modules")
        paper = f'"User" {max(297, page_width)} {max(210, page_height)}'
        for size, w, h in (("A5", 210, 148), ("A4", 297, 210)):
            if page_width <= w and page_height <= h:
                paper = quote(size)
                break
        title = self.modules[scope].name if scope else self.design.title
        lib = "\n".join(s.definition(True) for s in used_symbols.values())
        root_instance = '(sheet_instances (path "/" (page "1")))' if not scope else ""
        return (f'(kicad_sch (version 20231120) (generator multisim_mcp) (uuid {self.uid("document", scope)})\n'
                f' (paper {paper}) (title_block (title {quote(title)})) (lib_symbols\n{lib})\n'
                + "\n".join(objects) + "\n" + root_instance + "\n)")
