"""Summarize KiCad schematic changes and locate the native PCB parity findings."""
from collections import defaultdict, deque
import json
import re
import xml.etree.ElementTree as ET


def schematic_components(path):
    root = ET.parse(path).getroot()
    if root.tag != "export" or any(root.find(tag) is None for tag in ("design", "components", "nets")):
        raise ValueError("Expected a complete KiCad schematic XML netlist")
    components = {}
    for part in root.findall("components/comp"):
        ref = part.get("ref")
        if not ref or ref in components:
            raise ValueError(f"Missing or repeated native schematic reference: {ref!r}")
        sheet = part.find("sheetpath")
        item = {"value": part.findtext("value"), "footprint": part.findtext("footprint"),
                "sheet": sheet.get("names") if sheet is not None else None}
        for field in part.findall("fields/field"):
            if field.get("name", "").casefold() == "lcsc" and field.text:
                item["lcsc"] = field.text
        components[ref] = item
    return components


def parity_findings(report, symbols, board, side):
    findings = []
    for index, row in enumerate(report["schematic_parity"]):
        if row.get("excluded") or row["severity"] not in ("error", "warning"):
            continue
        refs = set()
        missing = re.fullmatch(r"Missing footprint (\S+)(?: \(.*\))?", row["description"])
        if row["type"] == "missing_footprint" and missing:
            refs.add(missing[1])
        for item in row["items"]:
            label = item["description"]
            footprint = re.fullmatch(r"Footprint (.+)", label)
            if footprint:
                refs.add(footprint[1])
            elif " of " in label:
                owner = label.rsplit(" of ", 1)[1]
                if owner in board.components or (symbols is not None and owner in symbols):
                    refs.add(owner)
        findings.append({
            "rule": row["type"], "severity": row["severity"], "description": row["description"],
            "components": [{"ref": ref, "pcb": board.components.get(ref),
                            **({"schematic": symbols.get(ref)} if symbols is not None else {})}
                           for ref in sorted(refs)],
            "items": row["items"], "coordinate_units": report["coordinate_units"],
            "source": f"{side}/drc.json#/schematic_parity/{index}",
        })
    return findings


def finding_key(row):
    # Native arrays can reorder between revisions. Keep repeated findings and ignore motion of the same object.
    items = tuple(sorted(item.get("uuid") or item["description"] for item in row["items"]))
    return row["rule"], row["severity"], row["description"], tuple(c["ref"] for c in row["components"]), items


def compare_schematic_pcb(stage, records, boards):
    sides = ("baseline", "candidate")
    missing = [side for side, rec in zip(sides, records) if rec.get("engine") != "KiCad"
               or not rec.get("reports_sha256", {}).get("drc") or not (stage/side/"drc.json").is_file()]
    if missing:
        return {"status": "not_run", "missing": missing, "schematic_status": "not_run"}
    symbols, findings = [], []
    netlists = {}
    for side, board, record in zip(sides, boards, records):
        components = None
        if "netlist" in record["reports_sha256"]:
            netlists[side] = f"{side}/netlist.xml"
            components = schematic_components(stage/netlists[side])
        symbols.append(components)
        raw = json.loads((stage/side/"drc.json").read_bytes())
        findings.append(parity_findings(raw, components, board, side))
    before, after = symbols
    changes = None
    if before is not None and after is not None:
        changes = [{"ref": ref, "before": before.get(ref), "after": after.get(ref)}
                   for ref in sorted(before.keys() | after.keys()) if before.get(ref) != after.get(ref)]
    remaining = defaultdict(deque)
    for row in findings[0]:
        remaining[finding_key(row)].append(row)
    added, retained = [], []
    for row in findings[1]:
        matches = remaining.get(finding_key(row))
        if matches:
            previous = matches.popleft()
            retained.append({**row, "baseline_source": previous["source"]})
        else:
            added.append(row)
    resolved = [row for group in remaining.values() for row in group]
    return {"status": "compared", "netlists": netlists, "schematic_status": "compared" if changes is not None else "not_run",
            "schematic_changes": changes, "added": added, "resolved": resolved, "retained": retained}
