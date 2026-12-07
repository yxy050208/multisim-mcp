"""Import published strict schematic checks with a revision and page provenance manifest."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .board_revisions import digest, save_json
from .lceda_board import VERSION, is_v3_project, project_documents, schematic_pages
from .lceda_rules import ENGINE, erc_findings, text
from .platform_profiles import selected_platform

SCHEMA = "lceda-pro-erc-source-v1"


def checked_pages(values):
    if not isinstance(values, list) or not values:
        raise ValueError("Expected a nonempty list of native ERC page UUIDs")
    pages = {text(page, "page UUID") for page in values}
    if len(pages) != len(values):
        raise ValueError("Duplicate native ERC page UUID")
    return pages


def import_erc(manifest, project, output, *, pcb_id=None, version=None, whole=False):
    if selected_platform() not in (None, "lceda-pro"):
        raise ValueError("Select LCEDA Pro to import its native ERC report")
    path = Path(manifest)
    manifest_bytes = path.read_bytes()
    spec = json.loads(manifest_bytes)
    if not isinstance(spec, dict) or spec.get("schema") != SCHEMA:
        raise ValueError(f"Expected a {SCHEMA} manifest binding the original strictPass/verbose report")
    if spec.get("version") != VERSION or version not in (None, VERSION):
        raise ValueError(f"Native ERC report requires LCEDA Pro {VERSION}")
    project = Path(project)
    project_hash = digest(project)
    if project_hash != spec.get("board_sha256"):
        raise ValueError("Native ERC evidence belongs to another board revision (project SHA-256 mismatch)")
    pcb = text(spec.get("pcb_document"), "PCB document")
    schematic = text(spec.get("schematic_document"), "schematic document")
    if pcb_id is not None and pcb_id != pcb:
        raise ValueError("Native ERC report PCB document differs from the selected PCB")
    pages = checked_pages(spec.get("pages"))
    binding = {"pcb_document": pcb, "schematic_document": schematic, "pages": sorted(pages)}
    if is_v3_project(project):
        available = schematic_pages(project_documents(project), pcb, schematic)
        source_kind = "EasyEDA Pro V3"
    else:
        ref = json.loads(project.read_bytes())
        if not isinstance(ref, dict) or not isinstance(ref.get("pages"), dict):
            raise ValueError("Supply an EasyEDA Pro V3 project or its native project reference with document UUIDs")
        binding["project_uuid"] = text(ref.get("projectUuid"), "project UUID")
        if (ref.get("pcbUuid"), ref.get("schUuid")) != (pcb, schematic):
            raise ValueError("Native ERC report PCB or schematic differs from the target project reference")
        available = checked_pages(list(ref["pages"].values()))
        source_kind = "project reference"
    if not pages <= available:
        raise ValueError("Native ERC report page coverage differs from the target project")
    if whole and pages != available:
        raise ValueError("Whole-board review needs every schematic page; use scope=erc for a page selection")

    report_bytes = (path.parent / text(spec.get("report"), "report file")).read_bytes()
    report_hash = hashlib.sha256(report_bytes).hexdigest()
    if report_hash != spec.get("report_sha256"):
        raise ValueError("Native ERC report SHA-256 differs from the bound original")
    raw = json.loads(report_bytes)
    if not isinstance(raw, dict) or "strictPass" not in raw or "verbose" not in raw:
        raise ValueError("Expected an original native ERC report with strictPass and verbose")
    findings = erc_findings({"document": schematic, "passed": raw["strictPass"], "violations": raw["verbose"]},
                            source="native-erc.json", root="/verbose", pages=pages, require_sheet=True)
    if digest(project) != project_hash:
        raise ValueError("Target project changed during ERC import")
    (output/"native-erc.json").write_bytes(report_bytes)
    (output/"erc-manifest.json").write_bytes(manifest_bytes)
    record = {"schema": "eda-review-evidence-v1", "source_schema": SCHEMA, "engine": ENGINE, "version": VERSION,
              "scope": "strict schematic ERC", "board_sha256": project_hash, "source_kind": source_kind,
              "binding": binding, "whole_schematic": pages == available, "strict_pass": raw["strictPass"],
              "erc": findings, "drc": None, "native_report": {"file": "native-erc.json", "sha256": report_hash},
              "manifest": {"file": "erc-manifest.json", "sha256": hashlib.sha256(manifest_bytes).hexdigest()}}
    save_json(output/"evidence.json", record)
    return record


def import_report(project, manifest, output_dir, pcb_id=None, version=None, *, importer=import_erc):
    dest = Path(output_dir).resolve()
    if dest.exists():
        raise FileExistsError(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent, prefix=".rule-import-") as tmp:
        stage = Path(tmp)/"report"
        stage.mkdir()
        record = importer(manifest, project, stage, pcb_id=pcb_id, version=version)
        stage.rename(dest)
    return record


def same_scope(left, right):
    a, b = left["binding"], right["binding"]
    if (any(a.get(field) != b.get(field) for field in ("pcb_document", "schematic_document", "pages"))
            or ("project_uuid" in a and "project_uuid" in b and a["project_uuid"] != b["project_uuid"])
            or any(left.get(k) != right.get(k) for k in ("source_schema", "whole_schematic", "scope", "interface"))):
        raise ValueError("Native rule reports cover different boards, schematics or pages, or use different rule scopes")


def compare_native_rules(files, stage, review, version):
    from .lceda_drc import import_drc
    from .revision_review import SIDES, rule_change

    kind = review["scope"]
    importer = {"erc": import_erc, "drc": import_drc}[kind]
    if set(review) - {"scope", "rules", "lceda_pcb"}:
        raise ValueError(f"scope={kind} accepts only the rules pair and an optional lceda_pcb")
    manifests = review.get("rules")
    if not isinstance(manifests, dict) or set(manifests) != set(SIDES):
        raise ValueError(f"Supply a baseline and candidate {kind.upper()} manifest")
    records = {}
    for side, project in zip(SIDES, files):
        directory = stage/side
        directory.mkdir()
        records[side] = importer(text(manifests[side], f"{side} manifest"), project, directory,
                                 pcb_id=review.get("lceda_pcb"), version=version)
    left, right = (records[side] for side in SIDES)
    same_scope(left, right)
    changes = rule_change(left, right, kind)
    complete = changes["status"] == "compared"
    changed = bool(changes.get("added") or changes.get("resolved"))
    return {"schema_version": 1, "scope": kind, **records, "has_changes": changed if complete else None,
            "review": {kind: changes, "assessed_domains": [kind] if complete else [],
                       "changed_domains": [kind] if changed else [], "unassessed_domains": [] if complete else [kind],
                       "complete": complete, "outcome": ("incomplete" if not complete else
                                                        "changes_detected" if changed else "no_changes_detected")}}
