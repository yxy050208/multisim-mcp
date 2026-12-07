"""Compare KiCad routing, drilled features and silkscreen objects, in millimetres."""

from collections import Counter
import json
import math
from pathlib import Path
import re

from .board_revisions import digest, save_json
from .kicad_records import document, properties, ESCAPES

GRAPHICS = ("line", "rect", "circle", "arc", "curve", "poly", "text", "text_box")
DOMAINS = ("routing", "outline", "holes", "silkscreen")
TOKENS = re.compile(r'"(?:[^"\\]|\\.)*"|[()]|[^\s()"]+')


def syntax(record):
    stack, data = [], []
    for match in TOKENS.finditer(record.source, record.start, record.end):
        atom = match[0]
        if atom == "(":
            stack.append(data)
            data = []
        elif atom == ")":
            parent = stack.pop()
            parent.append(data)
            data = parent
        elif atom.startswith('"'):
            data.append(re.sub(r'\\(["\\nrt])', lambda m: ESCAPES[m[1]], atom[1:-1]))
        else:
            data.append(atom)
    return data[0]


def field(obj, key):
    return next((v[1:] for v in obj if isinstance(v, list) and v[0] == key), [])


def number(value):
    v = float(value)
    if not math.isfinite(v):
        raise ValueError("Non-finite PCB coordinate")
    return round(v, 9) or 0.0


def position(obj, key):
    return [number(v) for v in field(obj, key)[:2]]


def placement(at, xy):
    angle = math.radians(at[2])
    return [
        round(at[0] + math.cos(angle) * xy[0] + math.sin(angle) * xy[1], 9),
        round(at[1] - math.sin(angle) * xy[0] + math.cos(angle) * xy[1], 9),
    ]


def collect_geometry(path):
    root = document(path.read_text(encoding="utf-8-sig"), "kicad_pcb")
    nets = {r.values(3)[1]: r.values(3)[2] for r in root.children("net")}
    nets.setdefault("0", "")
    result = {kind: Counter() for kind in DOMAINS}

    def add(group, row):
        result[group][json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))] += 1

    def graphic(raw, owner=None):
        obj = syntax(raw)
        layer = field(obj, "layer")
        if not layer or layer[0] not in ("Edge.Cuts", "F.SilkS", "B.SilkS"):
            return
        kind = obj[0].split("_", 1)[1]
        row = {"kind": kind, "layer": layer[0]}
        if owner:
            row.update(owner)
        if kind in ("text", "text_box"):
            if "hide" in obj or field(obj, "hide") == ["yes"]:
                return
            row["text"] = obj[2] if obj[0] == "fp_text" else obj[1]
            row["at"] = [number(x) for x in field(obj, "at") if x != "unlocked"]
            row["style"] = field(obj, "effects")
        for key in ("start", "mid", "end", "center"):
            if field(obj, key):
                row[key] = position(obj, key)
        if kind == "line":
            row["start"], row["end"] = sorted((row["start"], row["end"]))
        if kind == "circle":
            row["diameter_mm"] = round(2 * math.dist(row["center"], row.pop("end")), 9)
        if field(obj, "pts"):
            row["points"] = [
                [number(v) for v in point[1:]] for point in field(obj, "pts") if point[0] == "xy"
            ]
        stroke = field(obj, "stroke")
        width = field(stroke, "width") or field(obj, "width")
        if width:
            row["width_mm"] = number(width[0])
        if stroke and field(stroke, "type"):
            row["stroke"] = field(stroke, "type")[0]
        if field(obj, "fill"):
            row["fill"] = field(obj, "fill")
        add("outline" if layer[0] == "Edge.Cuts" else "silkscreen", row)

    for raw in root.children("segment", "via", "arc"):
        obj = syntax(raw)
        kind = obj[0]
        net = field(obj, "net")
        if net and net[0].isdigit() and net[0] not in nets:
            # Numeric quoted net names are valid in the modern named-net grammar.
            native_net = next(raw.children("net"))
            if not native_net.tokens(2)[1][1].startswith('"'):
                raise ValueError(f"Unknown KiCad net index {net[0]}")
        netname = net[0] if net else ""
        if net:
            native_net = next(raw.children("net"))
            if not native_net.tokens(2)[1][1].startswith('"'):
                netname = nets[netname]
        row = {"kind": kind, "net": netname}
        if kind == "via":
            row.update(
                at=position(obj, "at"),
                layers=field(obj, "layers"),
                diameter_mm=number(field(obj, "size")[0]),
                drill_mm=[number(x) for x in field(obj, "drill")],
                via_type=next((x for x in obj[1:] if x in ("blind", "micro")), "through"),
            )
            add("holes", row)
        else:
            row.update(layer=field(obj, "layer")[0], width_mm=number(field(obj, "width")[0]))
            row["start"], row["end"] = sorted((position(obj, "start"), position(obj, "end")))
            if kind == "arc":
                row["mid"] = position(obj, "mid")
        add("routing", row)
    for raw in root.children(*("gr_" + typ for typ in GRAPHICS)):
        graphic(raw)
    for fp in root.children("footprint"):
        props = properties(fp)
        ref = (
            props["Reference"].values(3)[2]
            if "Reference" in props
            else next((t.values(3)[2] for t in fp.children("fp_text") if t.values(2)[1] == "reference"), "")
        )
        at_record = next(fp.children("at"), None)
        at = [number(x) for x in syntax(at_record)[1:]] if at_record else [0, 0]
        if len(at) == 2:
            at.append(0)
        face = next(fp.children("layer"), None)
        owner = {"ref": ref, "footprint_at": at, "footprint_layer": face.values(2)[1] if face else None}
        for raw in fp.children(*("fp_" + typ for typ in GRAPHICS)):
            graphic(raw, owner)
        for raw in fp.children("property"):
            # KiCad 8+ stores visible footprint references and values as properties.
            layer = next(raw.children("layer"), None)
            if layer and layer.values(2)[1] in ("F.SilkS", "B.SilkS"):
                obj = syntax(raw)
                if "hide" not in obj and field(obj, "hide") != ["yes"]:
                    add(
                        "silkscreen",
                        {
                            **owner,
                            "kind": "text",
                            "layer": layer.values(2)[1],
                            "text": obj[2],
                            "at": [number(v) for v in field(obj, "at") if v != "unlocked"],
                            "style": field(obj, "effects"),
                        },
                    )
        for raw in fp.children("pad"):
            obj = syntax(raw)
            if obj[2] not in ("thru_hole", "np_thru_hole"):
                continue
            drill = field(obj, "drill")
            if not drill:
                continue
            local = position(obj, "at")
            oval = drill[0] == "oval"
            sizes = [number(x) for x in drill if isinstance(x, str) and x != "oval"]
            row = {
                "kind": "PTH" if obj[2] == "thru_hole" else "NPTH",
                "ref": ref,
                "pin": obj[1],
                "local_mm": local,
                "pad_xy_mm": placement(at, local),
                "drill_shape": "oval" if oval else "round",
                "drill_mm": sizes,
                "offset_mm": position(drill, "offset"),
            }
            if oval:
                angle = field(obj, "at")
                row["angle_deg"] = number(angle[2]) % 180 if len(angle) > 2 else 0
            add("holes", row)
    return result


def compare_layout(paths, stage, board_hashes):
    files = [Path(p) for p in paths]
    if any(p.suffix.lower() != ".kicad_pcb" for p in files):
        return {"status": "not_run", "reason": "KiCad PCB geometry is required on both sides"}
    before, after = map(collect_geometry, files)
    if [digest(p) for p in files] != list(board_hashes):
        raise ValueError("Board changed during layout review")
    groups, counts = {}, {}
    for kind in DOMAINS:
        rows = {}
        for change, items in (("removed", before[kind] - after[kind]), ("added", after[kind] - before[kind])):
            rows[change] = [{**json.loads(key), "count": n} for key, n in sorted(items.items())]
        groups[kind] = rows
        counts[kind] = {change: sum(x["count"] for x in items) for change, items in rows.items()}
    target = stage / "layout-delta.json"
    save_json(
        target,
        {
            "schema": "eda-layout-delta-v1",
            "units": "mm",
            "coordinates": "KiCad board XY, Y down",
            "board_sha256": dict(zip(("baseline", "candidate"), board_hashes)),
            "domains": groups,
        },
    )
    return {
        "status": "compared",
        "counts": counts,
        "file": target.name,
        "sha256": digest(target),
        "changed": any(any(v.values()) for v in counts.values()),
    }
