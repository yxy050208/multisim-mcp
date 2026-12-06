"""Read physical registration witnesses from the LCEDA Pro 4.1.105 V3 PCB, in mm."""

from collections import Counter, defaultdict
import json
import math
from zipfile import ZipFile

from .lceda_board import VERSION, board_from_documents, project_documents

MIL = 0.0254
TOL_MM = 0.002
RECORDS = {"CANVAS", "LAYER", "LAYER_PHYS", "FILL", "POLY"}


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
    if part["layerId"] != 1:
        raise EvidenceGap("placement_side", "Bottom-side footprint transforms have not been qualified")
    angle = math.radians(number(part["angle"]))
    return mm(
        part["x"] + x * math.cos(angle) - y * math.sin(angle),
        part["y"] + x * math.sin(angle) + y * math.cos(angle),
    )


def project_geometry(path, pcb_id):
    with ZipFile(path) as zip_file:
        header = json.loads(zip_file.read("project2.json"))
    if header.get("editorVersion") != VERSION:
        raise EvidenceGap("editor_version", f"Project metadata must identify EasyEDA Pro {VERSION}")
    docs = project_documents(path, pcb_record_types=RECORDS)
    context = {}
    board = board_from_documents(docs, pcb_id=pcb_id, diagnostics=context)
    pcb_id = context["pcb_document"]
    pcb = docs["PCB", pcb_id]
    layers = {v["layerId"]: v for (k, _), v in pcb.items() if k == "LAYER"}
    physical = {json.loads(i)[1] for k, i in pcb if k == "LAYER_PHYS"}
    if not {1, 2} <= physical or any(
        layers.get(i, {}).get("layerType") != kind or layers[i].get("use") is not True
        for i, kind in ((1, "TOP"), (2, "BOTTOM"))
    ):
        raise EvidenceGap(
            "source_stack", "Board must identify both outer copper layers in its physical stack"
        )
    if any(15 <= i <= 46 and (v.get("use") or i in physical) for i, v in layers.items()) or any(
        15 <= i <= 46 for i in physical
    ):
        raise EvidenceGap("source_stack", "Inner copper layers require a multilayer connectivity model")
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
    vias = []
    bridges = []
    outline = []

    def hole(pad, center):
        drill = pad.get("hole")
        if not drill:
            return
        if (
            drill.get("holeType") != "ROUND"
            or drill.get("width") != drill.get("height")
            or type(pad.get("plated")) is not bool
        ):
            raise EvidenceGap(
                "unsupported_drill", "Source drill plating or round-hole geometry is unresolved"
            )
        holes[pad["plated"]].append((*center, number(drill["width"]) * MIL))

    for (kind, ident), obj in pcb.items():
        if kind == "VIA":
            if obj.get("viaType") != "NORMAL":
                raise EvidenceGap("unsupported_drill", "A non-through via requires layer-pair evidence")
            drill = (*mm(obj["centerX"], obj["centerY"]), number(obj["holeDiameter"]) * MIL)
            holes[True].append(drill)
            vias.append(drill)
        elif kind == "PAD":
            hole(obj, mm(obj["centerX"], obj["centerY"]))
            standalone["named" if obj.get("netName") else "unassigned"] += 1
            if obj.get("netName"):
                named_standalone.add(obj["netName"])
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
            for (ptype, _), pad in footprint.items():
                if ptype == "VIA":
                    raise EvidenceGap(
                        "footprint_via", f"Embedded footprint via at {ref} needs independent registration"
                    )
                if ptype != "PAD":
                    continue
                x, y = number(pad["centerX"]), number(pad["centerY"])
                point = placement(obj, x, y)
                hole(pad, point)
                if not pad.get("num"):
                    continue
                if math.hypot(*mm(pad.get("padOffsetX", 0), pad.get("padOffsetY", 0))) > TOL_MM:
                    raise EvidenceGap(
                        "pad_offset", f"{ref}.{pad['num']} requires separate drill and pad centres"
                    )
                side = pad.get("layerId")
                if side not in (1, 2, 12):
                    raise EvidenceGap("pad_layer", f"Unsupported layer {side} for {ref}.{pad['num']}")
                pads[ref, str(pad["num"])].append((point, side))
    if set(pads) != set(board.pins):
        raise EvidenceGap("pad_identity", "The placement and logical terminal inventories differ")
    return {
        "pcb": pcb_id,
        "name": header.get("title"),
        "origin_mm": origin,
        "pins": board.pins,
        "pads": pads,
        "holes": holes,
        "vias": vias,
        "bridges": bridges,
        "outline": outline,
        "standalone": dict(standalone),
        "free_nets": named_standalone,
    }
