"""Compare board BOM values, package names and named physical pin nets across EDA files."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

from .kicad_backend import resolve_kicad_cli
from .kicad_records import document, properties


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save_json(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")


def kicad_environment(directory, version):
    config = directory / "config" / ".".join(version.split(".")[:2])
    config.mkdir(parents=True, exist_ok=True)
    for kind in ("fp", "sym"):
        (config / f"{kind}-lib-table").write_text(f"({kind}_lib_table (version 7))\n", encoding="ascii")
    return {**os.environ, "KICAD_CONFIG_HOME": str(config.parent), "LC_ALL": "C"}


def native(cli, env, *args, timeout=180):
    result = subprocess.run([cli, *args], env=env, capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=timeout)
    if result.returncode:
        raise ValueError(f"KiCad {args[0]} {args[1]} exited {result.returncode}: "
                         f"{(result.stderr or result.stdout).strip()[-1800:]}")


@dataclass
class Board:
    components: dict
    pins: dict

    def counts(self):
        return {"components": len(self.components), "named_pins": len(self.pins),
                "connected_pins": sum(n is not None for n in self.pins.values()),
                "nets": len({n for n in self.pins.values() if n is not None})}


def eagle_board(path):
    board = ET.parse(path).find("./drawing/board")
    if board is None:
        raise ValueError("Expected an EAGLE XML board")
    packages = {}
    for lib in board.findall("libraries/library"):
        for pkg in lib.findall("packages/package"):
            key = lib.attrib["name"], pkg.attrib["name"]
            packages[key] = {p.attrib["name"] for p in pkg if p.tag in ("pad", "smd")}
    parts, pins = {}, {}
    for elem in board.findall("elements/element"):
        ref, package = elem.attrib["name"], elem.attrib["package"]
        if ref in parts:
            raise ValueError(f"Duplicate EAGLE reference {ref}")
        parts[ref] = {"value": elem.get("value"), "package": package}
        for pad in packages[elem.attrib["library"], package]:
            pins[ref, pad] = None
    for sig in board.findall("signals/signal"):
        for c in sig.findall("contactref"):
            key = c.attrib["element"], c.attrib["pad"]
            if key not in pins or pins[key] is not None:
                raise ValueError(f"Unexpected EAGLE contact {key}")
            pins[key] = sig.attrib["name"]
    if not parts or not pins:
        raise ValueError("EAGLE board has no populated reference or named pad")
    return Board(parts, pins)


def ipc_board(path):
    root = ET.parse(path).getroot()
    if root.tag != "{http://webstds.ipc.org/2581}IPC-2581":
        raise ValueError("Expected an IPC-2581 manufacturing document")
    for elem in root.iter():
        elem.tag = elem.tag.rsplit("}", 1)[-1]
    steps = root.findall("Ecad/CadData/Step")
    if len(steps) != 1:
        raise ValueError("Select a single board step for the revision comparison")
    step = steps[0]
    copper = {layer.attrib["name"] for layer in root.findall("Ecad/CadData/Layer")
              if layer.get("layerFunction") == "CONDUCTOR"}
    if not copper:
        raise ValueError("IPC-2581 has no copper layers")
    bom = {}
    for item in root.findall("Bom/BomItem"):
        val = item.find("Characteristics/Textual[@textualCharacteristicName='Value']")
        for ref in item.findall("RefDes"):
            key = ref.attrib["name"]
            if key in bom:
                raise ValueError(f"Duplicate BOM reference {key}")
            bom[key] = (val.get("textualCharacteristicValue") if val is not None else None, ref.get("packageRef"))
    packages = {pkg.attrib["name"]: pkg for pkg in step.findall("Package")}
    parts, pins = {}, {}
    for c in step.findall("Component"):
        ref, package = c.attrib["refDes"], c.attrib["packageRef"]
        if ref in parts or package not in packages:
            raise ValueError(f"Duplicate reference or missing physical package for {ref}")
        value, bom_package = bom.get(ref, (None, None))
        parts[ref] = {"value": value, "package": bom_package or package}
        for pin in packages[package].findall("Pin"):
            if pin.get("number"):
                pins[ref, pin.attrib["number"]] = None
    observed = set()
    for layer in step.findall("LayerFeature"):
        if layer.get("layerRef") not in copper:
            continue
        for group in layer.findall("Set"):
            net = group.get("net") or None
            for p in group.findall("Pad/PinRef"):
                key = p.attrib["componentRef"], p.attrib["pin"]
                if not key[1]:
                    continue
                if key not in pins or (net is not None and pins[key] not in (None, net)):
                    raise ValueError(f"Inconsistent IPC-2581 pad {key}")
                observed.add(key)
                if net is not None:
                    pins[key] = net
    if not parts or not pins:
        raise ValueError("IPC-2581 contains no populated reference or named pad")
    if pins.keys() != observed:
        raise ValueError(f"IPC-2581 lacks physical copper pad records for {len(pins.keys() - observed)} named pins")
    return Board(parts, pins)


def kicad_board(path):
    root = document(path.read_text(encoding="utf-8-sig"), "kicad_pcb")
    parts, pins = {}, {}
    for fp in root.children("footprint"):
        ident = fp.values(2)[1]
        props = properties(fp)
        texts = {p.values(2)[1].lower(): p.values(3)[2] for p in fp.children("fp_text")}
        ref = props["Reference"].values(3)[2] if "Reference" in props else texts.get("reference", "")
        value = props["Value"].values(3)[2] if "Value" in props else texts.get("value")
        pads = list(fp.children("pad"))
        attrs = next(fp.children("attr"), None)
        flags = attrs.source[attrs.start+1:attrs.end-1].split() if attrs else []
        if not pads and ("*" in ref or "exclude_from_bom" in flags):
            # Board-only artwork often repeats a placeholder reference across logos.
            continue
        if not ref:
            # IPC exporters can invent fresh random identifiers for unannotated mounting hardware.
            xy = next(fp.children("at")).values(3)[1:]
            layer = next(fp.children("layer")).values(2)[1]
            ref = f"@{layer}/{','.join(xy)}/{ident}"
        if ref in parts:
            raise ValueError(f"Ambiguous board reference {ref}")
        parts[ref] = {"value": value, "package": ident.split(":", 1)[-1]}
        for pad in pads:
            number = pad.values(2)[1]
            if not number:
                continue
            net = next(pad.children("net"), None)
            name = None
            if net is not None:
                # KiCad 9 uses (net 1 "VCC"), KiCad 10 uses (net "VCC").
                first = net.tokens(2)[1][1]
                name = net.values(2 if first.startswith('"') else 3)[-1] or None
            key = (ref, number)
            if key in pins and pins[key] != name:
                raise ValueError(f"Physical pads disagree on the signal at {ref}.{number}")
            pins[key] = name
    if not parts or not pins:
        raise ValueError("KiCad board has no footprints or named pads")
    return Board(parts, pins)


IMPORTS = {".pcbdoc": ("altium", "Altium Designer"), ".asc": ("pads", "PADS"), ".json": ("auto", "EasyEDA")}


def load_board(path, stage, required_version=None, *, portable=False, lceda_pcb=None):
    from .lceda_board import VERSION, is_v3_project, read_board

    path = Path(path).resolve(strict=True)
    ext = path.suffix.lower()
    stage.mkdir()
    source = {"file": path.name, "sha256": digest(path)}
    if is_v3_project(path):
        if required_version and required_version != VERSION:
            raise ValueError(f"LCEDA Pro review targets {VERSION}")
        diagnostics = {}
        board = read_board(path, pcb_id=lceda_pcb, diagnostics=diagnostics)
        return board, {**source, "diagnostics": diagnostics, "format": "EasyEDA Pro V3", "reader": "lceda-pro-project",
                                  "target_version": VERSION}
    if lceda_pcb is not None:
        raise ValueError("lceda_pcb requires an EasyEDA Pro V3 project for each revision")
    if ext == ".brd":
        return eagle_board(path), {**source, "format": "EAGLE XML", "reader": "eagle-xml"}
    if ext in (".xml", ".ipc2581"):
        return ipc_board(path), {**source, "format": "IPC-2581", "reader": "ipc-2581"}
    if portable and ext == ".kicad_pcb":
        return kicad_board(path), {**source, "format": "KiCad", "reader": "kicad-file"}
    if portable and ext in IMPORTS:
        raise ValueError("This reader requires KiCad 10. Use an IPC-2581 export from your own PCB editor for portable review.")
    if ext != ".kicad_pcb" and ext not in IMPORTS:
        raise ValueError("Expected an EasyEDA Pro V3 .epro/.epro2, .kicad_pcb, .PcbDoc, PADS ASCII .asc, EasyEDA Standard PCB .json, EAGLE XML .brd or IPC-2581 .xml")
    try:
        cli, version = resolve_kicad_cli(required_version, required_major=10 if ext in IMPORTS else None)
    except FileNotFoundError as exc:
        if ext != ".kicad_pcb":
            raise
        return kicad_board(path), {**source, "format": "KiCad", "reader": "kicad-file",
                                   "native_unavailable_reason": str(exc)}
    env = kicad_environment(stage, version)
    warnings = []
    if ext in IMPORTS:
        hint, expected = IMPORTS[ext]
        pcb, report = stage/"imported.kicad_pcb", stage/"import.json"
        native(cli, env, "pcb", "import", "--format", hint, "--report-format", "json",
               "--report-file", report, "-o", pcb, path)
        info = json.loads(report.read_text(encoding="utf-8"))
        fmt = info["source_format"]
        if info["errors"] or expected.lower() not in fmt.lower():
            raise ValueError(f"Unexpected import {fmt}: {info['errors']}")
        warnings = info["warnings"]
    else:
        fmt = "KiCad"
        # Export in our workspace. The native CLI can write editor preferences beside its input.
        pcb = stage/path.name
        shutil.copyfile(path, pcb)
        if path.with_suffix(".kicad_pro").is_file():
            shutil.copyfile(path.with_suffix(".kicad_pro"), pcb.with_suffix(".kicad_pro"))
    test_netlist = stage/"fabrication.d356"
    native(cli, env, "pcb", "export", "ipcd356", "-o", test_netlist, pcb)
    return kicad_board(pcb), {**source, "format": fmt, "reader": "kicad-cli", "kicad_version": version,
                              "native_export_sha256": digest(test_netlist), "import_warnings": warnings}


def check_contract(board, contract):
    """An optional per-project list of independent BOM and pin assertions."""
    if not isinstance(contract, dict) or contract.keys() - {"components", "pins"}:
        raise ValueError("Expected a contract with components and/or pins")
    checks = []
    for key, data, identity, fields in (
        ("components", board.components, ("ref",), {"package", "value"}),
        ("pins", board.pins, ("ref", "pin"), {"net"}),
    ):
        entries = contract.get(key, [])
        if not isinstance(entries, list):
            raise ValueError(f"{key} must be a list")
        seen = set()
        for entry in entries:
            if (not isinstance(entry, dict) or not set(identity) <= entry.keys()
                    or not all(isinstance(entry[f], str) and entry[f] for f in identity)):
                raise ValueError(f"Invalid {key} identity")
            named = entry.keys() - set(identity)
            if not named or named - fields:
                raise ValueError(f"Invalid {key} fields: {named}")
            ident = tuple(entry[f] for f in identity)
            index = ident[0] if len(ident) == 1 else ident
            for field in sorted(named):
                want = entry[field]
                if not isinstance(want, str) and not (field == "net" and want is None):
                    raise ValueError(f"Invalid expected {field} for {ident}")
                if (index, field) in seen:
                    raise ValueError(f"Repeated expectation for {ident} {field}")
                seen.add((index, field))
                got = (data[index][field] if key == "components" else data[index]) if index in data else None
                checks.append({**dict(zip(identity, ident)), "field": field, "expected": want, "actual": got,
                               "present": index in data, "pass": index in data and got == want})
    return checks


def board_delta(before, after):
    added = sorted(after.components.keys() - before.components.keys())
    removed = sorted(before.components.keys() - after.components.keys())
    changes = []
    for ref in sorted(before.components.keys() & after.components.keys()):
        fields = ("value", "package", "manufacturer_part", "supplier_part")
        for key in fields:
            if key not in before.components[ref] or key not in after.components[ref]:
                continue
            a, b = before.components[ref][key], after.components[ref][key]
            if a != b:
                changes.append({"ref": ref, "field": key, "before": a, "after": b})
    pins = []
    for key in sorted(before.pins.keys() | after.pins.keys()):
        if key not in before.pins or key not in after.pins or before.pins[key] != after.pins[key]:
            pins.append({"ref": key[0], "pin": key[1], "before": before.pins.get(key), "after": after.pins.get(key),
                         "before_present": key in before.pins, "after_present": key in after.pins})
    return {"added": added, "removed": removed, "component_changes": changes, "pin_changes": pins}


def revision_summary(result, parity):
    review = result.get("review", {})
    native_checks = {kind: review.get(kind, {}).get("status") == "compared" for kind in ("erc", "drc", "simulation")}
    native_checks.update(schematic_components=parity["schematic_status"] == "compared",
                         schematic_pcb_parity=parity["status"] == "compared")
    if "cut_continuity" in review:
        native_checks["cut_continuity"] = review["cut_continuity"]["status"] == "compared"
    assessed = {"pcb_bom": not any(result["missing_bom_values"].values()), "numbered_pad_nets": True, **native_checks}
    unassessed = [name for name, checked in assessed.items() if not checked]
    if review.get("layout_geometry", {}).get("status") == "compared":
        assessed.update(routed_segments_arcs_vias=True, board_profile_and_drills=True, silkscreen_objects=True)
        unassessed.extend(("zone_fill_differences", "rendered_silkscreen"))
    else:
        unassessed.extend(("copper_routing_geometry", "board_outline_and_holes", "silkscreen"))
    unassessed.append("functional_behavior")
    observed = result["has_changes"] or review.get("changed_domains") or any(
        review.get(kind, {}).get("resolved") for kind in ("erc", "drc"))
    reasons = {side: source["reason"] for side, source in review.get("evidence", {}).items() if "reason" in source}
    for side in ("baseline", "candidate"):
        if "native_unavailable_reason" in result[side]:
            reasons.setdefault(side, result[side]["native_unavailable_reason"])
    return {"mode": "review" if any(native_checks.values()) or "routed_segments_arcs_vias" in assessed else "file_only",
            "outcome": "changes_detected" if observed else "incomplete",
            "has_changes_scope": ["pcb_bom", "numbered_pad_nets"],
            "pcb_file_bytes_differ": result["baseline"]["sha256"] != result["candidate"]["sha256"],
            "checked": [name for name, checked in assessed.items() if checked], "unassessed": unassessed,
            "fallback_reasons": reasons, "schematic_pcb_parity": parity}


def compare_boards(baseline, candidate, output_dir, contract=None, engine_version=None, *, review=None,
                   baseline_project_root=None, candidate_project_root=None):
    from .platform_profiles import selected_platform

    platform = selected_platform()
    native_rules = isinstance(review, dict) and review.get("rules") == "kicad"
    if native_rules and platform not in (None, "kicad"):
        raise ValueError("Use rule evidence from the selected platform or run the KiCad connection.")
    project_roots = (baseline_project_root, candidate_project_root)
    for file, root in zip((baseline, candidate), project_roots):
        if root is not None:
            from .revision_rules import project_directory

            if Path(file).suffix.lower() != ".kicad_pcb" or not isinstance(review, dict) or not review.get("rules"):
                raise ValueError("A project root applies to a KiCad PCB and its native rule review")
            project_directory(Path(file).resolve(strict=True), root)
    portable = platform not in (None, "kicad") or (review is not None and not native_rules)
    dest = Path(output_dir).resolve()
    if dest.exists():
        raise FileExistsError(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent, prefix=".board-review-") as tmp:
        stage = Path(tmp)/"review"
        stage.mkdir()
        if isinstance(review, dict) and review.get("scope") in ("erc", "drc"):
            from .lceda_erc import compare_native_rules

            if contract is not None:
                raise ValueError("A BOM or pin contract requires full board review")
            result = compare_native_rules((baseline, candidate), stage, review, engine_version)
            save_json(stage/"revision.json", result)
            stage.rename(dest)
            return result
        selection = review.get("lceda_pcb") if isinstance(review, dict) else None
        if selection is not None and (not isinstance(selection, str) or not selection.strip()):
            raise ValueError("lceda_pcb must be a nonempty PCB document UUID")
        before, left = load_board(baseline, stage/"baseline", engine_version, portable=portable, lceda_pcb=selection)
        after, right = load_board(candidate, stage/"candidate", engine_version, portable=portable, lceda_pcb=selection)
        checks = check_contract(after, {} if contract is None else contract)
        delta = board_delta(before, after)
        result = {"schema_version": 1, "baseline": {**left, **before.counts()}, "candidate": {**right, **after.counts()},
                  "delta": delta, "has_changes": any(delta.values()), "checks": checks,
                  "contract_passed": all(c["pass"] for c in checks) if checks else None,
                  "missing_bom_values": {label: sorted(r for r,v in b.components.items() if v["value"] is None)
                                         for label,b in (("baseline", before), ("candidate", after))}}
        parity = {"status": "not_run", "missing": ["baseline", "candidate"], "schematic_status": "not_run"}
        if review is not None:
            from .revision_review import review_checks

            checks = review_checks(review, (baseline, candidate), (before, after), stage, engine_version,
                                   (left["sha256"], right["sha256"]), project_roots)
            parity = checks.pop("schematic_pcb_parity")
            changes = {"bom": bool(delta["added"] or delta["removed"] or delta["component_changes"]),
                       "pins": bool(delta["pin_changes"])}
            for kind in ("erc", "drc"):
                changes[kind] = bool(checks[kind].get("added"))
            changes["simulation"] = checks["simulation"].get("changed")
            if parity["status"] == "compared":
                changes["schematic_components"] = bool(parity["schematic_changes"])
                changes["schematic_pcb_parity"] = bool(parity["added"] or parity["resolved"])
            missing = [k for k in ("erc", "drc", "simulation") if checks[k]["status"] != "compared"]
            if "layout_geometry" in checks:
                changes["layout_geometry"] = checks["layout_geometry"].get("changed")
                if checks["layout_geometry"]["status"] != "compared":
                    missing.append("layout_geometry")
            if "cut_continuity" in checks:
                changes["cut_continuity"] = checks["cut_continuity"].get("changed")
                if checks["cut_continuity"]["status"] != "compared":
                    missing.append("cut_continuity")
            if any(result["missing_bom_values"].values()):
                missing.append("bom")
            checks["changed_domains"] = [k for k, changed in changes.items() if changed]
            checks["unassessed_domains"] = missing
            checks["complete"] = not missing
            checks["outcome"] = ("incomplete" if missing else
                                 "changes_detected" if checks["changed_domains"] else "no_changes_detected")
            result["review"] = checks
        result["summary"] = revision_summary(result, parity)
        save_json(stage/"revision.json", result)
        stage.rename(dest)
    return result
