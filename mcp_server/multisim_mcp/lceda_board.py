"""Physical BOM and pad connectivity in an EasyEDA Pro V3 project archive."""
from collections import defaultdict
import json
from pathlib import Path
import re
from zipfile import BadZipFile, ZipFile, is_zipfile

from .board_revisions import Board

VERSION = "4.1.105"


def project_log(archive):
    names = archive.namelist()
    logs = [name for name in names if name.lower().endswith(".epru")]
    if names.count("project2.json") != 1 or len(logs) != 1:
        raise ValueError("Expected a single EasyEDA Pro V3 project with project2.json and one .epru log")
    try:
        project = json.loads(archive.read("project2.json"))
    except (UnicodeError, ValueError) as exc:
        raise ValueError("Invalid EasyEDA Pro V3 project2.json metadata") from exc
    if not isinstance(project, dict):
        raise ValueError("Invalid EasyEDA Pro V3 project2.json metadata")
    return logs[0]


def is_v3_project(path):
    """Recognize the archive contents. Report older or damaged EDA archives explicitly."""
    path = Path(path)
    expected = path.suffix.lower() in (".epro", ".epro2")
    if is_zipfile(path):
        try:
            with ZipFile(path) as archive:
                if expected or "project2.json" in archive.namelist():
                    project_log(archive)
                    return True
        except BadZipFile as exc:
            raise ValueError("Damaged EasyEDA Pro V3 project archive") from exc
    if expected:
        raise ValueError("Expected an EasyEDA Pro V3 ZIP project with project2.json and an .epru log")
    return False


def project_documents(path, *, pcb_record_types=(), footprint_record_types=()):
    """Replay the supported native log records, including tombstones and ticket ordering."""
    documents = {}
    kinds = {"PCB", "FOOTPRINT", "DEVICE", "SCH_PAGE", "SCH", "BOARD"}
    keep = {"META", "COMPONENT", "ATTR", "PAD", "VIA", "PAD_NET"}
    with ZipFile(path) as archive:
        log = project_log(archive)
        current = None
        client = ""
        with archive.open(log) as stream:
            for number, line in enumerate(stream, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    header, payload = line.removesuffix(b"|").split(b"||", 1)
                    header = json.loads(header)
                    kind = header["type"]
                    if kind in ("DOCHEAD", "DOCTYPE"):
                        info = json.loads(payload)
                        key = (info["docType"], info["uuid"])
                        current = documents.setdefault(key, {}) if key[0] in kinds else None
                        client = str(info.get("client", ""))
                    elif kind == "DELETE_DOC":
                        raise ValueError("Project contains a deleted document; export a compacted revision")
                    elif current is not None and (kind in keep or (key[0] == "PCB" and kind in pcb_record_types)
                                                  or (key[0] == "FOOTPRINT" and kind in footprint_record_types)):
                        item = (kind, header.get("id", kind))
                        ticket = header["ticket"]
                        prev = current.get(item)
                        if prev is None or ticket > prev[0] or (ticket == prev[0] and client < prev[1]):
                            current[item] = (ticket, client, json.loads(payload) if payload else None)
                except (KeyError, TypeError, ValueError) as exc:
                    raise ValueError(f"Invalid EasyEDA Pro project record {number}: {exc}") from exc
    if not documents:
        raise ValueError("No supported EasyEDA Pro documents in the V3 project log")
    return {key: {k: v[2] for k, v in records.items() if isinstance(v[2], dict)}
            for key, records in documents.items()}


def metadata(records):
    return records.get(("META", "META"), {})


def schematic_pages(documents, pcb, schematic):
    if ("PCB", pcb) not in documents:
        raise ValueError("Native report PCB document differs from the selected PCB")
    owner = metadata(documents["PCB", pcb]).get("board")
    schematics = {uid: metadata(data).get("board") for (kind, uid), data in documents.items() if kind == "SCH"}
    ambiguous = not owner and (len(schematics) != 1 or sum(kind == "PCB" for kind, _ in documents) != 1)
    if schematic not in schematics or (owner and schematics[schematic] != owner) or ambiguous:
        raise ValueError("Native report schematic does not identify the selected board")
    return {uid for (kind, uid), data in documents.items() if kind == "SCH_PAGE"
            and metadata(data).get("schematic") == schematic}


def component_value(attrs, device):
    for field in ("Value", "Resistance", "Capacitance", "Inductance", "Manufacturer Part", "Name"):
        value = attrs.get(field)
        if isinstance(value, str):
            template = re.fullmatch(r"=?\{([^{}]+)\}", value.strip())
            if template:
                value = attrs.get(template[1])
        if value is not None and str(value).strip():
            return str(value)
    return device.get("title") or None


def read_board(path, *, pcb_id=None, diagnostics=None):
    return board_from_documents(project_documents(path), pcb_id=pcb_id, diagnostics=diagnostics)


def board_from_documents(docs, *, pcb_id=None, diagnostics=None):
    pcbs = {uid: data for (kind, uid), data in docs.items() if kind == "PCB"}
    if pcb_id is None and len(pcbs) == 1:
        pcb_id = next(iter(pcbs))
    if not isinstance(pcb_id, str) or pcb_id not in pcbs:
        choices = {uid: metadata(data).get("title") for uid, data in pcbs.items()}
        raise ValueError(f"Select an explicit lceda_pcb UUID from {choices}")
    pcb = pcbs[pcb_id]
    if diagnostics is not None:
        diagnostics.update(pcb_document=pcb_id, pcb_title=metadata(pcb).get("title"))

    attrs = defaultdict(dict)
    for (kind, _), item in pcb.items():
        if kind == "ATTR":
            attrs[item["parentId"]][item["key"]] = item.get("value")
    components, pins, refs = {}, {}, {}
    unnumbered = set()
    for (kind, ident), item in pcb.items():
        if kind != "COMPONENT":
            continue
        instance = {**item.get("attrs", {}), **attrs[ident]}
        ref = instance.get("Designator")
        if not ref:
            raise ValueError(f"PCB component {ident} lacks a designator")
        if ref in components:
            raise ValueError(f"Duplicate PCB designator {ref}")
        device = metadata(docs.get(("DEVICE", instance.get("Device")), {}))
        fields = {**device.get("attributes", {}), **instance}
        footprint = docs.get(("FOOTPRINT", fields.get("Footprint")))
        if not footprint or not metadata(footprint).get("title"):
            raise ValueError(f"Embedded footprint unavailable for {ref}")
        components[ref] = {"value": component_value(fields, device), "package": metadata(footprint)["title"],
                           "manufacturer_part": fields.get("Manufacturer Part") or None,
                           "supplier_part": fields.get("Supplier Part") or None}
        refs[ident] = ref
        for (ptype, pad_id), pad in footprint.items():
            if ptype == "VIA" or (ptype == "PAD" and not pad.get("num")):
                unnumbered.add((ref, pad_id))
            if ptype == "PAD" and str(pad.get("num") or ""):
                pins[ref, str(pad["num"])] = None
    for (kind, ident), item in pcb.items():
        if kind != "PAD_NET":
            continue
        if ident.startswith("["):
            address = json.loads(ident)
            if not isinstance(address, list) or len(address) < 3 or address[0] != "PAD_NET":
                raise ValueError("Invalid footprint pad address")
            parent, pad = address[1:3]
        else:
            parent, pad = ident, item["padNum"]
        if parent not in refs:
            # A compacted project can retain pad records for a removed component.
            if diagnostics is not None:
                key = "pad_records_without_placed_component"
                diagnostics[key] = diagnostics.get(key, 0) + 1
            continue
        key = refs[parent], str(pad)
        if key not in pins and key in unnumbered:
            continue
        if key not in pins:
            raise ValueError(f"Connection refers to an unknown physical pad {key}")
        net = item.get("padNet") or None
        if net is not None:
            if pins[key] not in (None, net):
                raise ValueError(f"Conflicting nets on physical pad {key}")
            pins[key] = net
    if not components or not pins:
        raise ValueError("EasyEDA Pro PCB contains no components with named physical pads")
    return Board(components, pins)
