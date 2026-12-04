"""Read immediate S-expression children while preserving source offsets for board ECOs."""
from __future__ import annotations

from dataclasses import dataclass
import re


STRUCTURE = re.compile(r'"(?:[^"\\]|\\.)*"|[()]')
ATOM = re.compile(r'\s*("(?:[^"\\]|\\.)*"|[^\s()"]+)')
ESCAPES = {'"': '"', '\\': '\\', 'n': '\n', 'r': '\r', 't': '\t'}


@dataclass(frozen=True)
class Record:
    source: str
    start: int
    end: int

    def tokens(self, count):
        pos, atoms = self.start + 1, []
        for _ in range(count):
            match = ATOM.match(self.source, pos, self.end)
            if not match:
                raise ValueError(f"Missing field at offset {pos}")
            atoms.append(match)
            pos = match.end()
        return atoms

    def values(self, count):
        def decode(text):
            if not text.startswith('"'):
                return text
            return re.sub(r'\\(["\\nrt])', lambda m: ESCAPES[m[1]], text[1:-1])
        return [decode(m[1]) for m in self.tokens(count)]

    def children(self, *names):
        depth, start = 0, 0
        for item in STRUCTURE.finditer(self.source, self.start + 1, self.end - 1):
            if item[0] == "(":
                if depth == 0:
                    start = item.start()
                depth += 1
            elif item[0] == ")":
                depth -= 1
                if depth < 0:
                    raise ValueError("Unbalanced KiCad record")
                if depth == 0:
                    match = ATOM.match(self.source, start+1, item.end())
                    if match and match[1] in names:
                        yield Record(self.source, start, item.end())
        if depth != 0:
            raise ValueError("Truncated KiCad record")


def document(source, kind):
    start, end = len(source) - len(source.lstrip()), len(source.rstrip())
    root = Record(source, start, end)
    if not source[start:end].startswith("(") or not source[start:end].endswith(")") or root.values(1) != [kind]:
        raise ValueError(f"Expected {kind} document")
    return root


def properties(record):
    return {p.values(2)[1]: p for p in record.children("property")}


def replace_values(source, kind, values):
    """Edit whole Value tokens on named top-level instances, leaving copper and pin UUIDs intact."""
    root = document(source, kind)
    edits = {}
    for obj in root.children("footprint" if kind == "kicad_pcb" else "symbol"):
        props = properties(obj)
        ref = props["Reference"].values(3)[2]
        if ref not in values:
            continue
        if ref in edits:
            raise ValueError(f"Repeated reference {ref}")
        old, new = values[ref]
        if props["Value"].values(3)[2] != old:
            raise ValueError(f"Unexpected starting value at {ref}")
        token = props["Value"].tokens(3)[2]
        edits[ref] = (token.start(1), token.end(1), '"' + new + '"')
    if edits.keys() != values.keys():
        raise ValueError("Source does not contain every required circuit element")
    for a,b,new in sorted(edits.values(), reverse=True):
        source = source[:a] + new + source[b:]
    return source
