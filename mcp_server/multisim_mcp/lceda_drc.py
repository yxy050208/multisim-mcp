"""Locate native PCB rule findings in the two 4.1.105 report interfaces."""
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

from .board_revisions import digest, save_json
from .lceda_board import VERSION, is_v3_project, project_documents
from .lceda_rules import ENGINE, text
from .platform_profiles import selected_platform
from .revision_dc import finite

SCHEMA = "lceda-pro-drc-source-v1"
DETAILED = "pcb_Drc.checkDetailed"
VERBOSE = "pcb_Drc.check/verbose-nonconnection"


def xy(point, name):
    if not isinstance(point, dict):
        raise ValueError(f"Missing {name} coordinate")
    return {key: finite(point.get(key), f"{name}.{key}") for key in ("x", "y")}


def finding(item, *, interface, source, pointer, document, row=None):
    if not isinstance(item, dict):
        raise ValueError("Invalid native PCB violation")
    verbose = interface == VERBOSE
    rule = text(item.get("errorType"), "DRC type")
    rule_name = item.get("name" if verbose else "ruleName")
    if rule_name:
        rule += "/" + text(rule_name, "DRC rule")
    object_ids = [text(item[k], "PCB object") for k in ("obj1", "obj2") if item.get(k)]
    net_pair = None
    if item.get("net_P") or item.get("net_N"):
        net_pair = {label: text(item.get(key), key) for label, key in (("positive", "net_P"), ("negative", "net_N"))}
        if net_pair["positive"] == net_pair["negative"]:
            raise ValueError("Differential pair requires distinct positive and negative nets")
    if not object_ids and not net_pair:
        raise ValueError("Native PCB finding lacks object IDs or a differential net pair")
    ids = object_ids or ["net_P:" + net_pair["positive"], "net_N:" + net_pair["negative"]]
    layers = item.get("layerIds", [] if verbose or net_pair else None)
    if not isinstance(layers, list) or any(type(layer) is not int for layer in layers):
        raise ValueError("Invalid native PCB layer IDs")
    loc = {"file": source, "pointer": pointer, "document": document, "interface": interface,
           "native_id": item.get("globalIndex"), "layer_ids": layers, "object_ids": object_ids,
           "granularity": "objects" if object_ids else "differential_net_pair", "net_pair": net_pair,
           "description": row["explanation"].get("str") if verbose else item.get("explanation")}
    if item.get("position") is not None or object_ids or (verbose and row.get("pos_mm") is not None):
        position = xy(item.get("position"), "native position")
        scale = 10.0 if verbose else 1.0
        mil = {k: finite(v * scale, k) for k, v in position.items()}
        mm = {k: finite(v * 0.0254, k) for k, v in mil.items()}
        loc.update(position_native=position, position_unit="10mil" if verbose else "mil",
                   position_mil=mil, position_mm=mm, position_pointer=pointer + "/position")
        if verbose:
            observed = xy(row.get("pos_mm"), "exported pos_mm")
            error = max(abs(observed[k] - mm[k]) for k in mm)
            if error > 0.005000001:
                raise ValueError("Native coordinate disagrees with exported pos_mm at its 0.01 mm precision")
            loc.update(exported_position_mm=observed, max_axis_residual_mm=error)
    return {"section": "pcb", "rule": rule, "severity": "error", "objects": sorted(ids), "location": loc}


def verbose_findings(raw, pcb):
    items = raw.get("nonConnDrcErrors")
    count = raw.get("nonConnDrcCount")
    if not isinstance(items, list) or type(count) is not int or count != len(items):
        raise ValueError("Non-connection DRC count and violation list are required and must agree")
    rows = []
    for i, row in enumerate(items):
        if not isinstance(row, dict) or not isinstance(row.get("explanation"), dict):
            raise ValueError("Missing native verbose PCB explanation")
        pointer = f"/nonConnDrcErrors/{i}/explanation/errData"
        rows.append(finding(row["explanation"].get("errData"), interface=VERBOSE, source="native-drc.json",
                            pointer=pointer, document=pcb, row=row))
    return rows


def import_drc(manifest, project, output, *, pcb_id=None, version=None, whole=False):
    from .lceda_rules import drc_findings

    if selected_platform() not in (None, "lceda-pro"):
        raise ValueError("Select LCEDA Pro to import its native DRC report")
    path, project = Path(manifest), Path(project)
    manifest_bytes = path.read_bytes()
    spec = json.loads(manifest_bytes)
    if not isinstance(spec, dict) or spec.get("schema") != SCHEMA:
        raise ValueError(f"Expected a {SCHEMA} manifest")
    interface = spec.get("interface")
    if interface not in (DETAILED, VERBOSE):
        raise ValueError("Unsupported native PCB DRC interface")
    if whole and interface == VERBOSE:
        raise ValueError("Non-connection reports cover only a subset of DRC; use scope=drc")
    if version not in (None, VERSION) or spec.get("version") != VERSION:
        raise ValueError(f"Expected LCEDA Pro {VERSION}")
    version_source = text(spec.get("version_source"), "version source")
    board_hash = digest(project)
    if board_hash != spec.get("board_sha256"):
        raise ValueError("Native DRC evidence belongs to another board revision")
    pcb = text(spec.get("pcb_document"), "PCB document")
    if pcb_id is not None and pcb_id != pcb:
        raise ValueError("DRC report differs from the selected PCB document")
    if is_v3_project(project):
        if ("PCB", pcb) not in project_documents(project):
            raise ValueError("DRC PCB document is absent from the project")
        with ZipFile(project) as archive:
            meta = json.loads(archive.read("project2.json"))
        name = meta.get("title")
        source_kind = "EasyEDA Pro V3"
    else:
        ref = json.loads(project.read_bytes())
        if not isinstance(ref, dict) or ref.get("pcbUuid") != pcb:
            raise ValueError("DRC PCB document differs from the project reference")
        text(ref.get("projectUuid"), "project UUID")
        name = text(ref.get("projectName"), "project name")
        source_kind = "project reference"

    body = (path.parent / text(spec.get("report"), "report path")).read_bytes()
    report_hash = hashlib.sha256(body).hexdigest()
    if report_hash != spec.get("report_sha256"):
        raise ValueError("Native DRC report SHA-256 differs from the manifest")
    raw = json.loads(body)
    if not isinstance(raw, dict) or raw.get("version", VERSION) != VERSION:
        raise ValueError("Invalid native DRC report or editor version")
    if interface == VERBOSE:
        if not name or raw.get("project") != name:
            raise ValueError("Native DRC report and target project names differ")
        rows = verbose_findings(raw, pcb)
        scope = "non-connection PCB DRC"
    else:
        rows = drc_findings({"document": pcb, "result": raw}, source="native-drc.json", root="/violations")
        scope = "full PCB DRC"
    if board_hash != digest(project):
        raise ValueError("Target project changed during DRC import")
    binding = {"pcb_document": pcb}
    if source_kind == "project reference":
        binding["project_uuid"] = ref["projectUuid"]
    record = {"schema": "eda-review-evidence-v1", "source_schema": SCHEMA, "engine": ENGINE, "version": VERSION,
              "version_source": version_source, "scope": scope, "interface": interface, "source_kind": source_kind,
              "board_sha256": board_hash, "binding": binding, "erc": None, "drc": rows,
              "native_report": {"file": "native-drc.json", "sha256": report_hash},
              "manifest": {"file": "drc-manifest.json", "sha256": hashlib.sha256(manifest_bytes).hexdigest()}}
    (output/"native-drc.json").write_bytes(body)
    (output/"drc-manifest.json").write_bytes(manifest_bytes)
    save_json(output/"evidence.json", record)
    return record
