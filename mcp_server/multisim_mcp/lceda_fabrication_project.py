"""Read physical registration witnesses from the LCEDA Pro 4.1.105 V3 PCB, in mm."""

from collections import Counter, defaultdict
import json
import math
from zipfile import ZipFile

from .lceda_board import VERSION, board_from_documents, project_documents

MIL = 0.0254
TOL_MM = 0.002
RECORDS = {"CANVAS", "LAYER", "LAYER_PHYS", "FILL", "POLY", "HOLE", "DRILL"}


class EvidenceGap(ValueError):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.issue = {"code": code, "reason": message, **details}


def number(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise EvidenceGap("invalid_coordinate", "A finite coordinate or measurement is required")
    return float(value)


def mm(x, y):
    return (number(x) * MIL, number(y) * MIL)


def placement(part, x, y):
    if part["layerId"] not in (1, 2):
        raise EvidenceGap("placement_side", "Expected a top- or bottom-mounted footprint")
    if part["layerId"] == 2:
        y = -y  # LCEDA reflects the footprint's local Y before applying its board rotation.
    angle = math.radians(number(part["angle"]))
    return mm(
        part["x"] + x * math.cos(angle) - y * math.sin(angle),
        part["y"] + x * math.sin(angle) + y * math.cos(angle),
    )


def copper_stack(pcb):
    layers = {}
    for (kind, key), value in pcb.items():
        if kind != "LAYER":
            continue
        layer_id = value.get("layerId")
        if "layerId" in value and type(layer_id) is not int:
            raise EvidenceGap("source_stack", "Invalid native layer identity")
        if isinstance(key, str) and key.startswith("["):
            identity = json.loads(key)
            if (not isinstance(identity, list) or len(identity) != 2 or identity[0] != kind
                    or type(identity[1]) is not int or (layer_id is not None and layer_id != identity[1])):
                raise EvidenceGap("source_stack", "Conflicting or malformed native layer identity")
            layer_id = identity[1]
        if type(layer_id) is not int or layer_id in layers:
            raise EvidenceGap("source_stack", "Missing or duplicate native layer identity")
        layers[layer_id] = value
    physical = {json.loads(i)[1]: v.get("zIndex") for (k, i), v in pcb.items() if k == "LAYER_PHYS"}
    copper_ids = {1, 2, *range(15, 47)}
    active = {i for i in copper_ids if layers.get(i, {}).get("use") is True}
    if active != copper_ids.intersection(physical) or active not in ({1, 2}, {1, 15, 16, 2}):
        raise EvidenceGap("source_stack", "Need matching enabled and physical copper records for two or four layers",
                          enabled=sorted(active), physical=sorted(copper_ids.intersection(physical)))
    ids = [1, 15, 16, 2] if 15 in active else [1, 2]
    zs = [number(physical[i]) for i in ids]
    kinds = [layers[i]["layerType"] for i in ids]
    if (zs != sorted(set(zs)) or kinds[0] != "TOP" or kinds[-1] != "BOTTOM"
            or any(k not in ("SIGNAL", "PLANE") for k in kinds[1:-1])):
        raise EvidenceGap("source_stack", "Cannot bind native copper stack order and types to manufacturing layer numbers")
    names = ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"] if len(ids) == 4 else ["F.Cu", "B.Cu"]
    return [{"id": i, "layer": n, "native_type": layers[i]["layerType"], "z_index": physical[i]} for i, n in zip(ids, names)]


def cutout_drill(fill):
    """The editor exports circular multilayer cutouts up to 6.5 mm to the NPTH file."""
    if fill.get("layerId") != 12:
        return None
    path = fill.get("path")
    if (fill.get("fillStyle") == "SOLID" and not fill.get("netName") and isinstance(path, list)
            and len(path) == 1 and isinstance(path[0], list) and len(path[0]) == 4 and path[0][0] == "CIRCLE"):
        _, x, y, radius = path[0]
        diameter = 2 * number(radius) * MIL
        if 0 < diameter <= 6.5:
            return number(x), number(y), diameter
    raise EvidenceGap("cutout_geometry", "Unqualified multilayer cutout shape or size requires board-profile registration")


def project_geometry(path, pcb_id):
    with ZipFile(path) as zip_file:
        header = json.loads(zip_file.read("project2.json"))
    if header.get("editorVersion") != VERSION:
        raise EvidenceGap("editor_version", f"Project metadata must identify EasyEDA Pro {VERSION}")
    docs = project_documents(path, pcb_record_types=RECORDS, footprint_record_types={"FILL", "HOLE", "DRILL"})
    context = {}
    board = board_from_documents(docs, pcb_id=pcb_id, diagnostics=context)
    pcb_id = context["pcb_document"]
    pcb = docs["PCB", pcb_id]
    stack = copper_stack(pcb)
    canvas = pcb.get(("CANVAS", "CANVAS"), {})
    origin = mm(canvas.get("originX"), canvas.get("originY"))
    attrs = defaultdict(dict)
    for (kind, _), obj in pcb.items():
        if kind == "ATTR":
            attrs[obj["parentId"]][obj["key"]] = obj.get("value")
    pads = defaultdict(list)
    holes = {True: [], False: []}
    standalone = Counter()
    named_standalone = set()
    free_pads = defaultdict(list)
    vias = []
    via_names = []
    bridges = []
    outline = []

    def hole(pad, center, instance_angle=0, *, flipped=False):
        drill = pad.get("hole")
        if not drill:
            return
        width, height = mm(drill["width"], drill["height"])
        if width == height == 0 and pad.get("layerId") in (1, 2):
            return
        if min(width, height) <= 0 or type(pad.get("plated")) is not bool:
            raise EvidenceGap("unsupported_drill", "Invalid source drilling dimensions or plating")
        if math.hypot(*mm(pad.get("padOffsetX", 0), pad.get("padOffsetY", 0))) > TOL_MM:
            raise EvidenceGap("pad_offset", "Independent pad and offset drill centres require registration")
        if drill.get("holeType") == "ROUND" and width == height:
            holes[pad["plated"]].append((*center, width))
        elif drill.get("holeType") == "SLOT" and width != height:
            local_angle = number(pad.get("padAngle", 0)) + number(pad.get("relativeAngle", 0))
            angle = instance_angle - local_angle if flipped else instance_angle + local_angle
            holes[pad["plated"]].append((*center, width, height, angle))
        else:
            raise EvidenceGap("unsupported_drill", "Only round through holes and straight slots are qualified")

    for (kind, ident), obj in pcb.items():
        if kind in ("HOLE", "DRILL"):
            raise EvidenceGap("unsupported_drill", f"Unregistered drilling primitive {ident} on the PCB")
        if kind == "VIA":
            if obj.get("viaType") != "NORMAL":
                raise EvidenceGap("unsupported_drill", "A non-through via requires layer-pair evidence")
            drill = (*mm(obj["centerX"], obj["centerY"]), number(obj["holeDiameter"]) * MIL)
            holes[True].append(drill)
            vias.append(drill)
            via_names.append({"id": ident, "net": obj.get("netName")})
        elif kind == "PAD":
            hole(obj, mm(obj["centerX"], obj["centerY"]))
            standalone["named" if obj.get("netName") else "unassigned"] += 1
            if obj.get("netName"):
                if obj.get("num") and obj["layerId"] in (1, 2):
                    free_pads[str(obj["num"])].append((obj, ident))
                else:
                    named_standalone.add(obj["netName"])
        elif kind == "FILL" and obj.get("layerId") == 12:
            x, y, diameter = cutout_drill(obj)
            holes[False].append((*mm(x, y), diameter))
        elif kind == "FILL" and obj.get("isBridgingCopper") is True:
            bridges.append(
                {
                    "id": ident,
                    "nets": obj.get("networkList", []),
                    "layer": obj.get("layerId"),
                    "path": obj.get("path"),
                }
            )
        elif kind == "POLY" and obj.get("layerId") == 11:
            outline.append(obj.get("path"))
        elif kind == "COMPONENT":
            props = {**obj.get("attrs", {}), **attrs[ident]}
            ref = props["Designator"]
            device = docs.get(("DEVICE", props.get("Device")), {}).get(("META", "META"), {})
            footprint = docs[
                "FOOTPRINT", props.get("Footprint") or device.get("attributes", {}).get("Footprint")
            ]
            if obj.get("pinSwap"):
                raise EvidenceGap("pin_swap", f"{ref} has an instance pin swap")
            flipped = obj["layerId"] == 2
            for (ptype, _), pad in footprint.items():
                if ptype in ("HOLE", "DRILL"):
                    raise EvidenceGap("unsupported_drill", f"Unregistered drilling primitive in {ref}")
                if ptype == "FILL" and pad.get("layerId") == 12:
                    x, y, diameter = cutout_drill(pad)
                    holes[False].append((*placement(obj, x, y), diameter))
                    continue
                if ptype == "VIA":
                    raise EvidenceGap(
                        "footprint_via", f"Embedded footprint via at {ref} needs independent registration"
                    )
                if ptype != "PAD":
                    continue
                x, y = number(pad["centerX"]), number(pad["centerY"])
                point = placement(obj, x, y)
                hole(pad, point, number(obj["angle"]), flipped=flipped)
                if not pad.get("num"):
                    continue
                if math.hypot(*mm(pad.get("padOffsetX", 0), pad.get("padOffsetY", 0))) > TOL_MM:
                    raise EvidenceGap(
                        "pad_offset", f"{ref}.{pad['num']} requires separate drill and pad centres"
                    )
                side = pad.get("layerId")
                if side not in (1, 2, 12):
                    raise EvidenceGap("pad_layer", f"Unsupported layer {side} for {ref}.{pad['num']}")
                if flipped and side != 12:
                    side = 3 - side
                pads[ref, str(pad["num"])].append((point, side))
    if set(pads) != set(board.pins):
        raise EvidenceGap("pad_identity", "The placement and logical terminal inventories differ")
    pins = dict(board.pins)
    for pin, items in free_pads.items():
        if len(items) != 1 or ("@board", pin) in pins:
            raise EvidenceGap("pad_identity", f"Ambiguous standalone test pad {pin}")
        obj, _ = items[0]
        pads["@board", pin].append((mm(obj["centerX"], obj["centerY"]), obj["layerId"]))
        pins["@board", pin] = obj["netName"]
    return {
        "pcb": pcb_id,
        "name": header.get("title"),
        "origin_mm": origin,
        "pins": pins,
        "stack": stack,
        "pads": pads,
        "holes": holes,
        "vias": vias,
        "via_names": via_names,
        "bridges": bridges,
        "outline": outline,
        "standalone": dict(standalone),
        "free_nets": named_standalone,
    }
