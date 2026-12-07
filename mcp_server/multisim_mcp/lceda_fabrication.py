"""Single-platform review of a native LCEDA project and its two- or four-layer fabrication artwork."""

import json
import re
from datetime import datetime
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


def indexed_native_drc(record, release, model, hashes):
    """Bind an author's saved editor response to all three originals in its release index."""
    deliverables = release["current_deliverables"]
    origin, check = release["native_origin"], release["checks"]["pcb_complete_drc"]
    if (deliverables["native_project"]["sha256"] != hashes["project"] or deliverables["gerber"]["sha256"] != hashes["artwork"]
            or record.get("nativeSaved") is not True or origin.get("saved") is not True
            or origin["pcb_uuid"] != model["pcb"] or record["pcbUuid"] != model["pcb"]
            or record["projectUuid"] != origin["project_uuid"]
            or not any(item.get("sha256") == hashes["drc"] for item in check["reports"])):
        raise EvidenceGap("drc_revision", "Release index does not bind this saved PCB, source, artwork and DRC")
    result, lines = record["result"], record["ratlines"]
    rows, total = result["violations"], result["totalCount"]
    if (type(total) is not int or total < 0 or not isinstance(rows, list) or len(rows) != total
            or type(result["failedItems"]) is not int or result["failedItems"] != 0
            or result["state"] != ("failed" if total else "passed")
            or check["raw_native_state"] != result["state"] or check["raw_total_items"] != total
            or lines["hasMore"] is not False or type(lines["total"]) is not int
            or not isinstance(lines["items"], list) or lines["total"] != len(lines["items"])):
        raise EvidenceGap("drc_incomplete", "Incomplete or contradictory native DRC and ratline readback")
    groups = [g["count"] for g in result["groups"] if g["name"] == "Connection Error"]
    connection = sum(row["errorType"] == "Connection Error" for row in rows)
    if len(groups) != 1 or type(groups[0]) is not int or groups[0] < 0 or bool(groups[0]) != bool(connection):
        raise EvidenceGap("drc_incomplete", "Connection rule coverage is absent or inconsistent with the native findings")
    return {"status": "assessed", "method": "publisher_indexed_native_drc",
            "binding": "release index SHA-256 for project, artwork and raw DRC plus saved PCB UUID",
            "state": result["state"], "total": total, "connection": connection, "other": total-connection,
            "ratlines": lines["total"], "findings": rows, "generated_at": record.get("checkedAt"),
            "counts_only": False}


def compare_drc(record, project, model, hashes, release=None):
    """Keep a hash-bound publisher readback distinct from a locally captured editor response."""
    from .lceda_rules import RAW_SCHEMA, normalize

    if release is not None:
        return indexed_native_drc(record, release, model, hashes)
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


def read_drc_report(path):
    raw = path.read_bytes()
    if not raw.startswith((b"DRC Check Complete", b"\xef\xbb\xbfDRC Check Complete")):
        return json.loads(raw)
    lines = raw.decode("utf-8-sig").splitlines()
    if (len(lines) != 7 or lines[0] != "DRC Check Complete - No issues found"
            or lines[1::2] != ["Check Item", "Duration", "Time"]
            or not re.fullmatch(r"[1-9]\d*item\(s\)", lines[2])
            or not re.fullmatch(r"\d{2,}:[0-5]\d", lines[4])):
        raise EvidenceGap("drc_format", "Unrecognized or incomplete native DRC text summary")
    checked_at = datetime.strptime(lines[6], "%Y-%m-%d %H:%M:%S")
    # The editor's printed summary gives no PCB ID, hashes, per-rule counts or ratline tree.
    raise EvidenceGap("drc_unbound_summary", "Printed results require separate revision evidence",
                      method="native_text_summary", reported_state="no_issues_found", reported_findings=0,
                      checked_items=int(lines[2].split("item")[0]), duration=lines[4],
                      reported_at_local=checked_at.isoformat(), counts_only=True)


def review_fabrication(project, artwork, rails, output_dir, *, drc=None, drc_release=None, pcb_id=None, engine_version=None):
    if selected_platform() not in (None, "lceda-pro") or engine_version not in (None, VERSION):
        raise ValueError(f"Use the LCEDA Pro {VERSION} profile for this operation")
    validate_rails(rails)
    project, artwork = Path(project).resolve(strict=True), Path(artwork).resolve(strict=True)
    paths = {"project": project, "artwork": artwork}
    if drc is not None:
        paths["drc"] = Path(drc).resolve(strict=True)
    if drc_release is not None:
        if drc is None:
            raise ValueError("A DRC release index requires the original native DRC")
        paths["drc_release"] = Path(drc_release).resolve(strict=True)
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
            record = read_drc_report(paths["drc"])
            if not isinstance(record, dict):
                raise EvidenceGap("drc_format", "Expected a native DRC JSON object")
            release = json.loads(paths["drc_release"].read_bytes()) if "drc_release" in paths else None
            if "drc_release" in paths and not isinstance(release, dict):
                raise EvidenceGap("drc_format", "Expected an original release index JSON object")
            native = compare_drc(record, project, model, hashes, release)
        except (EvidenceGap, ValueError, KeyError, TypeError, AttributeError) as exc:
            issue = exc.issue if isinstance(exc, EvidenceGap) else {"code": "drc_format", "reason": str(exc)}
            issues.append(issue)
            native = {"status": "unassessed", **issue}
        evidence = copper["rails"]
        copper_fault = any(r["status"] == "open" or r["isolation"] == "unexpected_contact" for r in evidence)
        incomplete = any(r["status"] == "unassessed" or r["isolation"] == "unassessed" for r in evidence)
        copper_status = "fail" if copper_fault else "unassessed" if incomplete else "pass"
        status = (
            "fail"
            if copper_fault or (native["status"] == "assessed" and (native["total"] > 0 or native.get("ratlines", 0) > 0))
            else "unassessed" if incomplete or native["status"] != "assessed" else "pass"
        )
        agreement = "unassessed"
        if copper_status != "unassessed" and native["status"] == "assessed":
            if not native["total"] and not native.get("ratlines"):
                agreement = "discrepancy_with_clean_drc" if copper_fault else "consistent_with_clean_drc"
            else:
                agreement = "native_findings_require_localization"
        connection_comparison = "unassessed"
        if native.get("connection") == 0 and native.get("ratlines") == 0 and copper_status != "unassessed":
            connection_comparison = "consistent_with_zero_connection_errors_and_ratlines" if not copper_fault else "discrepancy_with_native_connectivity"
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
            "connection_comparison": connection_comparison,
            "issues": issues,
            **{k: v for k, v in copper.items() if k != "issues"},
        }
        if any(digest(path) != hashes[key] for key, path in paths.items()):
            raise ValueError("Fabrication inputs changed during review")
        save_json(stage / "fabrication.json", result)
        stage.rename(dest)
    return result
