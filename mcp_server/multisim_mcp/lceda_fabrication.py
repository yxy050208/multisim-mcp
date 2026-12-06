"""Single-platform review of a native LCEDA project and its two- or four-layer fabrication artwork."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

from .board_revisions import digest, save_json
from .lceda_board import VERSION, is_v3_project
from .lceda_fabrication_project import EvidenceGap, project_geometry
from .platform_profiles import selected_platform


def validate_rails(rails):
    if not isinstance(rails, list) or not rails:
        raise ValueError("Supply at least one rail with a net and physical source [reference, pad]")
    names = set()
    for rail in rails:
        if not isinstance(rail, dict) or set(rail) != {"net", "source"}:
            raise ValueError("Each rail requires a net and source [reference, pad]")
        net, src = rail["net"], rail["source"]
        if (
            not isinstance(net, str)
            or not net.strip()
            or net in names
            or not isinstance(src, list)
            or len(src) != 2
            or any(not isinstance(v, str) or not v.strip() for v in src)
        ):
            raise ValueError("Expected distinct rail names and physical source [reference, pad]")
        names.add(net)


def compare_drc(record, project, model, hashes):
    """Keep a hash-bound publisher readback distinct from a locally captured editor response."""
    from .lceda_rules import RAW_SCHEMA, normalize

    if record.get("schema") == RAW_SCHEMA:
        if record.get("board_sha256") != hashes["project"]:
            raise EvidenceGap("drc_revision", "Native capture was made from another project")
        normalized = normalize(record, project, model["pcb"])
        rows = normalized["drc"]
        if rows is None:
            raise EvidenceGap("drc_incomplete", "Native detailed DRC was incomplete")
        return {
            "status": "assessed",
            "method": "archived_checkDetailed",
            "board_sha256": hashes["project"],
            "binding": "project hash and PCB document",
            "total": len(rows),
            "findings": rows,
        }
    if not isinstance(record.get("exports"), dict):
        raise EvidenceGap(
            "drc_format", "Need native-rules.json or a release readback with both export hashes"
        )
    if (
        record.get("pcbUuid") != model["pcb"]
        or record.get("project") != model["name"]
        or any(
            not isinstance(record["exports"].get(k), dict)
            or record["exports"][k].get("sha256") != hashes[role]
            for k, role in (("gerberZip", "artwork"), ("eproArchive", "project"))
        )
    ):
        raise EvidenceGap("drc_revision", "Release DRC PCB identity or project/manufacturing SHA-256 differs")
    total, conn, other = (
        record.get(k) for k in ("totalErrors", "connectionDrcCount", "nonConnectionDrcCount")
    )
    if (
        not all(type(n) is int and n >= 0 for n in (total, conn, other))
        or total != conn + other
        or type(record.get("strictPass")) is not bool
        or record["strictPass"] != (total == 0)
    ):
        raise EvidenceGap("drc_incomplete", "Release readback lacks consistent strict native DRC counters")
    return {
        "status": "assessed",
        "method": "publisher_native_drc_readback",
        "binding": "project and Gerber SHA-256 and PCB identity",
        "total": total,
        "connection": conn,
        "other": other,
        "strict_pass": record["strictPass"],
        "generated_at": record.get("generatedAt"),
        "counts_only": True,
    }


def review_fabrication(project, artwork, rails, output_dir, *, drc=None, pcb_id=None, engine_version=None):
    if selected_platform() not in (None, "lceda-pro") or engine_version not in (None, VERSION):
        raise ValueError(f"Use the LCEDA Pro {VERSION} profile for this operation")
    validate_rails(rails)
    project, artwork = Path(project).resolve(strict=True), Path(artwork).resolve(strict=True)
    paths = {"project": project, "artwork": artwork}
    if drc is not None:
        paths["drc"] = Path(drc).resolve(strict=True)
    hashes = {k: digest(v) for k, v in paths.items()}
    dest = Path(output_dir).resolve()
    if dest.exists():
        raise FileExistsError(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    issues = []
    model = None
    with TemporaryDirectory(dir=dest.parent, prefix=".fabrication-") as temp:
        stage = Path(temp) / "review"
        stage.mkdir()
        try:
            if not is_v3_project(project):
                raise EvidenceGap("project_format", "Need a native LCEDA Pro V3 project archive")
            model = project_geometry(project, pcb_id)
            try:
                from .lceda_cam import analyse_cam
            except ImportError as exc:
                raise EvidenceGap(
                    "geometry_dependency", "Install the pcb-geometry extra in the MCP frontend"
                ) from exc
            from shapely.errors import GEOSException

            try:
                copper = analyse_cam(artwork, Path(temp), model, rails)
            except GEOSException as exc:
                raise EvidenceGap("unusable_geometry", str(exc)) from exc
            issues.extend(copper["issues"])
        except (EvidenceGap, BadZipFile, ValueError, KeyError, TypeError, IndexError) as exc:
            issue = (
                exc.issue
                if isinstance(exc, EvidenceGap)
                else {"code": "unusable_evidence", "reason": str(exc)}
            )
            issues.append(issue)
            copper = {
                **({"copper_stack": model["stack"]} if model else {}),
                "rails": [
                    {**r, "status": "unassessed", "isolation": "unassessed", "reasons": [issue["reason"]]}
                    for r in rails
                ]
            }
        try:
            if "drc" not in paths:
                raise EvidenceGap("missing_drc", "No native DRC report supplied")
            if model is None:
                raise EvidenceGap("drc_board", "Cannot identify the native project and PCB")
            record = json.loads(paths["drc"].read_bytes())
            if not isinstance(record, dict):
                raise EvidenceGap("drc_format", "Expected a native DRC JSON object")
            native = compare_drc(record, project, model, hashes)
        except (EvidenceGap, ValueError, KeyError, TypeError) as exc:
            issue = exc.issue if isinstance(exc, EvidenceGap) else {"code": "drc_format", "reason": str(exc)}
            issues.append(issue)
            native = {"status": "unassessed", **issue}
        evidence = copper["rails"]
        copper_fault = any(r["status"] == "open" or r["isolation"] == "unexpected_contact" for r in evidence)
        incomplete = any(r["status"] == "unassessed" or r["isolation"] == "unassessed" for r in evidence)
        copper_status = "fail" if copper_fault else "unassessed" if incomplete else "pass"
        status = (
            "fail"
            if copper_fault or (native["status"] == "assessed" and native["total"] > 0)
            else "unassessed" if incomplete or native["status"] != "assessed" else "pass"
        )
        agreement = "unassessed"
        if copper_status != "unassessed" and native["status"] == "assessed":
            if not native["total"]:
                agreement = "discrepancy_with_clean_drc" if copper_fault else "consistent_with_clean_drc"
            else:
                agreement = "native_findings_require_localization"
        result = {
            "schema": "lceda-fabrication-review-v1",
            "engine": "lceda-pro",
            "version": VERSION,
            "pcb_document": model["pcb"] if model else None,
            "project": model["name"] if model else None,
            "inputs": {k: {"file": v.name, "sha256": hashes[k]} for k, v in paths.items()},
            "status": status,
            "continuity_review": copper_status,
            "native_drc": native,
            "comparison": agreement,
            "issues": issues,
            **{k: v for k, v in copper.items() if k != "issues"},
        }
        if any(digest(path) != hashes[key] for key, path in paths.items()):
            raise ValueError("Fabrication inputs changed during review")
        save_json(stage / "fabrication.json", result)
        stage.rename(dest)
    return result
