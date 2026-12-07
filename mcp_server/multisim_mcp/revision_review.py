"""Review both revisions with one native EDA or its revision-bound exported evidence."""
from collections import Counter
import json
from pathlib import Path
import shutil

from .board_revisions import digest, save_json
from .revision_dc import UnmodeledFixture, dc_operating_point, finite

SIDES = ("baseline", "candidate")


def load_review(path):
    spec = json.loads(path.read_text(encoding="utf-8-sig"))
    if isinstance(spec, dict) and isinstance(spec.get("rules"), dict):
        for side, value in spec["rules"].items():
            if isinstance(value, str):
                spec["rules"][side] = str((path.parent/value).resolve())
    if isinstance(spec, dict) and isinstance(spec.get("lceda_waveforms"), dict):
        for side in SIDES:
            source = spec["lceda_waveforms"].get(side)
            if isinstance(source, dict) and isinstance(source.get("file"), str):
                source["file"] = str((path.parent/source["file"]).resolve())
    return spec


def text(obj, key):
    value = obj.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Expected nonempty {key}")
    return value


def verify_project_inputs(record, filename, project_root=None):
    if "inputs_sha256" not in record:
        if "board_input" in record:
            raise ValueError("Expected the board and its project input digests")
        return
    hashes = record["inputs_sha256"]
    if not isinstance(hashes, dict) or not hashes:
        raise ValueError("Expected a nonempty project input digest map")
    pcb = Path(filename).resolve()
    root = pcb.parent
    if "board_input" in record:
        from .revision_rules import project_directory

        root = project_directory(pcb, project_root)
        board_input = pcb.relative_to(root).as_posix()
        if record["board_input"] != board_input or hashes.get(board_input) != record["board_sha256"]:
            raise ValueError("Project input path or digest differs from the rule evidence. Supply the matching project root.")
    for name, expected in hashes.items():
        path = (root/name).resolve()
        if (Path(name).anchor or ".." in Path(name).parts or not path.is_relative_to(root)
                or not path.is_file() or digest(path) != expected):
            raise ValueError(f"Project input differs from the rule evidence: {name}")


def evidence(spec, side, filename, output, version, board_hash, sessions=None, pcb_id=None, project_root=None):
    if spec == "kicad":
        from .revision_rules import native_evidence

        record = native_evidence(filename, output, version, project_root)
        save_json(output/"evidence.json", record)
    elif spec == "lceda-pro":
        from .lceda_rules import archive_contents, capture, normalize

        if not isinstance(sessions, dict) or set(sessions) != set(SIDES):
            raise ValueError("LCEDA Pro live capture requires baseline and candidate sessions")
        captured = capture(text(sessions, side), output/"capture", pcb_id)
        if archive_contents(filename) != archive_contents(captured["board"]):
            raise ValueError("The open editor session differs from the supplied revision")
        native_path = output/"native-rules.json"
        raw = json.loads(Path(captured["rules"]).read_bytes())
        raw["board_sha256"] = board_hash  # Same design members, possibly different ZIP timestamps.
        save_json(native_path, raw)
        record = normalize(raw, filename, pcb_id)
        record["native_rules_sha256"] = digest(native_path)
        save_json(output/"evidence.json", record)
    else:
        if not isinstance(spec, dict) or set(spec) != set(SIDES):
            raise ValueError("rules must be 'kicad', 'lceda-pro' or a baseline/candidate evidence file pair")
        if not isinstance(spec[side], str) or not spec[side].strip():
            raise ValueError(f"Expected {side} evidence file path")
        evidence_path = Path(spec[side]).resolve(strict=True)
        body = evidence_path.read_bytes()
        record = json.loads(body)
        from .lceda_erc import SCHEMA as ERC_SCHEMA, import_erc
        from .lceda_drc import SCHEMA as DRC_SCHEMA, import_drc
        from .lceda_rules import RAW_SCHEMA, normalize
        if isinstance(record, dict) and record.get("schema") == ERC_SCHEMA:
            record = import_erc(evidence_path, filename, output, pcb_id=pcb_id, version=version, whole=True)
        elif isinstance(record, dict) and record.get("schema") == DRC_SCHEMA:
            record = import_drc(evidence_path, filename, output, pcb_id=pcb_id, version=version, whole=True)
        elif isinstance(record, dict) and record.get("schema") == RAW_SCHEMA:
            from .lceda_board import is_v3_project
            from .platform_profiles import selected_platform
            if selected_platform() not in (None, "lceda-pro"):
                raise ValueError("Select LCEDA Pro to review its native rule report")
            if not is_v3_project(filename):
                raise ValueError("LCEDA Pro native reports require the matching EasyEDA Pro V3 project")
            (output/"native-rules.json").write_bytes(body)
            record = normalize(record, filename, pcb_id)
            record["native_rules_sha256"] = digest(output/"native-rules.json")
            save_json(output/"evidence.json", record)
        else:
            from .platform_profiles import selected_platform
            if selected_platform() == "lceda-pro":
                raise ValueError("Supply the original LCEDA Pro native-rules.json for each revision")
            (output/"evidence.json").write_bytes(body)
    if not isinstance(record, dict) or record.get("schema") != "eda-review-evidence-v1":
        raise ValueError("Supply an eda-review-evidence-v1 record")
    if record.get("board_sha256") != board_hash or digest(Path(filename)) != board_hash:
        raise ValueError(f"{side} evidence belongs to another board revision")
    verify_project_inputs(record, filename, project_root)
    for key in ("engine", "version", "scope"):
        text(record, key)
    if version and record["version"] != version:
        raise ValueError(f"{side} evidence version differs from the requested version")
    if isinstance(spec, dict) and record["engine"] == "KiCad" and "reports_sha256" in record:
        from .revision_rules import findings

        hashes = record["reports_sha256"]
        for kind, name in (("erc", "erc.json"), ("drc", "drc.json"), ("netlist", "netlist.xml")):
            source = evidence_path.parent/name
            # Older manifests could travel alone. Recover located parity when their original DRC is available.
            if "netlist" not in hashes and (kind != "drc" or kind not in hashes or not source.is_file()):
                continue
            archived = output/name
            shutil.copyfile(source, archived)
            if digest(archived) != hashes.get(kind):
                raise ValueError(f"{side} KiCad {kind} report digest differs")
            if kind in ("erc", "drc"):
                raw = json.loads(archived.read_bytes())
                if (raw.get("kicad_version") != record["version"] or set(raw.get("included_severities", [])) != {"error", "warning"}
                        or findings(raw, kind) != record.get(kind)):
                    raise ValueError(f"{side} KiCad {kind} report differs from the normalized evidence")
    if isinstance(spec, dict) and "simulation_source" in record:
        source = record["simulation_source"]
        if not isinstance(source, dict):
            raise ValueError("Expected native simulation source metadata")
        for key in ("engine", "version", "file", "sha256"):
            text(source, key)
        name = Path(source["file"])
        path = (evidence_path.parent/name).resolve(strict=True)
        if name.is_absolute() or ".." in name.parts or not path.is_relative_to(evidence_path.parent):
            raise ValueError("Native simulation source must be inside its evidence directory")
        copied = output/"simulation-input"/name.name
        copied.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, copied)
        if digest(copied) != source["sha256"]:
            raise ValueError(f"{side} native simulation source digest differs")
        archived_path = copied.relative_to(output).as_posix()
        if source["file"] != archived_path:
            (output/"source-evidence.json").write_bytes(body)
            source["file"] = archived_path
            save_json(output/"evidence.json", record)
    return record


def rule_counts(rows):
    if not isinstance(rows, list):
        raise ValueError("Rule findings must be an array or null for unavailable")
    counts = Counter()
    for row in rows:
        if not isinstance(row, dict) or row.get("severity") not in ("error", "warning"):
            raise ValueError("Expected an error or warning with stable rule and object identifiers")
        objects = row.get("objects")
        if not isinstance(objects, list) or not objects or not all(isinstance(k, str) and k.strip() for k in objects):
            raise ValueError("Missing stable rule object identifiers")
        counts[(text(row, "section"), text(row, "rule"), row["severity"], tuple(sorted(objects)))] += 1
    return counts


def occurrence_list(counts):
    return [{"section": section, "rule": rule, "severity": severity, "objects": list(items), "count": count}
            for (section, rule, severity, items), count in sorted(counts.items())]


def rule_change(left, right, kind):
    if left.get(kind) is None or right.get(kind) is None:
        return {"status": "not_run", "missing": [s for s, r in zip(SIDES, (left, right)) if r.get(kind) is None]}
    before, after = (rule_counts(row[kind]) for row in (left, right))
    added, resolved = occurrence_list(after-before), occurrence_list(before-after)
    for changes, record in ((added, right), (resolved, left)):
        locations = {}
        for row in record[kind]:
            if "location" in row:
                key = (row["section"], row["rule"], row["severity"], tuple(sorted(row["objects"])))
                locations.setdefault(key, []).append(row["location"])
        for change in changes:
            key = (change["section"], change["rule"], change["severity"], tuple(change["objects"]))
            if key in locations:
                change["locations"] = locations[key]
    return {"status": "compared", "baseline": sum(before.values()), "candidate": sum(after.values()),
            "retained": sum((before & after).values()), "added": added, "resolved": resolved}


def metric_change(records, tolerances):
    if not isinstance(tolerances, dict) or not tolerances:
        raise ValueError("metric_tolerances must name the required native simulation metrics")
    if any(r.get("metrics") is None for r in records):
        return {"status": "not_run", "reason": "missing simulation metrics"}
    if text(records[0], "test_condition") != text(records[1], "test_condition"):
        raise ValueError("Simulation fixture or analysis conditions differ")
    sources = [r.get("simulation_source") for r in records]
    if any(s is not None for s in sources):
        if (not all(isinstance(s, dict) for s in sources)
                or any(text(sources[0], k) != text(sources[1], k) for k in ("engine", "version"))):
            raise ValueError("Native simulation sources must use the same engine and version")
    output = {}
    missing = []
    for name, tol in tolerances.items():
        if not isinstance(tol, dict):
            raise ValueError(f"Expected absolute tolerance and unit for {name}")
        limit, unit = finite(tol.get("absolute"), name), text(tol, "unit")
        if limit < 0:
            raise ValueError("Negative metric tolerance")
        values = []
        for r in records:
            if not isinstance(r["metrics"], dict):
                raise ValueError("metrics must be a mapping of names to value and unit")
            if name not in r["metrics"]:
                continue
            point = r["metrics"][name]
            if not isinstance(point, dict) or point.get("unit") != unit:
                raise ValueError(f"Metric {name} unit differs from contract")
            values.append(finite(point.get("value"), name))
        if len(values) != 2:
            missing.append(name)
            continue
        delta = values[1]-values[0]
        output[name] = {"baseline": values[0], "candidate": values[1], "unit": unit, "delta": delta,
                        "absolute_tolerance": limit, "changed": abs(delta) > limit}
    return {"status": "not_run" if missing else "compared",
            "method": "supplied_native_metrics" if sources[0] else "supplied_metrics", "sources": sources,
            "metrics": output, "missing": missing, "changed": None if missing else any(m["changed"] for m in output.values())}


def review_checks(spec, files, boards, stage, version, board_hashes, project_roots=(None, None)):
    if not isinstance(spec, dict) or set(spec)-{"rules","dc_fixture","dc_engine","metric_tolerances","lceda_waveforms","sessions","lceda_pcb","cut_fixture","geometry"}:
        raise ValueError("Review supports rules and either dc_fixture or metric_tolerances")
    if "sessions" in spec and spec.get("rules") != "lceda-pro":
        raise ValueError("Editor sessions apply only to LCEDA Pro live capture")
    if sum(k in spec for k in ("dc_fixture", "metric_tolerances", "lceda_waveforms")) > 1:
        raise ValueError("Choose one simulation input: dc_fixture, metric_tolerances or lceda_waveforms")
    engine = spec.get("dc_engine", "nodal")
    engines = ("nodal", "kicad-ngspice", "ngspice", "ltspice", "gnucap")
    if engine not in engines or ("dc_engine" in spec and "dc_fixture" not in spec):
        raise ValueError("dc_engine requires dc_fixture and one of " + ", ".join(engines))
    rules = spec.get("rules")
    records = [{}, {}]
    result = {"evidence": {}}
    if "cut_fixture" in spec:
        from .revision_cut import compare_cut

        result["cut_continuity"] = compare_cut(spec["cut_fixture"], files, boards, stage, version, board_hashes)
    if rules is not None:
        from .revision_rules import NativeRulesUnavailable

        if rules == "lceda-pro":
            from .lceda_board import is_v3_project
            from .platform_profiles import selected_platform
            if selected_platform() not in (None, "lceda-pro") or not all(is_v3_project(f) for f in files):
                raise ValueError("Use LCEDA Pro with two EasyEDA Pro V3 projects")
        for i, (side, file) in enumerate(zip(SIDES, files)):
            try:
                records[i] = evidence(rules, side, file, stage/side, version, board_hashes[i],
                                      spec.get("sessions"), spec.get("lceda_pcb"), project_roots[i])
            except NativeRulesUnavailable as exc:
                result["evidence"][side] = {"origin": "unavailable", "reason": str(exc)}
                continue
            result["evidence"][side] = {key: records[i][key] for key in ("engine","version","scope","board_sha256")}
            result["evidence"][side].update(file=f"{side}/evidence.json", sha256=digest(stage/side/"evidence.json"),
                                            origin="native_run" if isinstance(rules, str) else "supplied")
        if all(records) and any(records[0][k] != records[1][k] for k in ("engine","version","scope")):
            raise ValueError("Both rule reports must use the same engine, version and scope")
        from .lceda_erc import same_scope
        if any("binding" in rec and "source_schema" in rec for rec in records):
            if not all("binding" in rec and "source_schema" in rec for rec in records):
                raise ValueError("Both revisions require bound native rule manifests")
            same_scope(*records)
    for name in ("erc", "drc"):
        result[name] = rule_change(*records, name)
    geometry = spec.get("geometry", rules == "kicad" and all(records))
    if not isinstance(geometry, bool):
        raise ValueError("geometry must be a boolean")
    if geometry:
        from .revision_geometry import compare_layout

        result["layout_geometry"] = compare_layout(files, stage, board_hashes)
    from .revision_parity import compare_schematic_pcb

    result["schematic_pcb_parity"] = compare_schematic_pcb(stage, records, boards)
    if "dc_fixture" in spec:
        fixture = spec["dc_fixture"]
        models = {}
        if engine != "nodal":
            from .platform_profiles import selected_platform

            owner = "kicad" if engine == "kicad-ngspice" else engine
            if selected_platform() not in (None, owner):
                raise ValueError("Choose the portable nodal simulation or evidence from the selected platform")
        if engine == "kicad-ngspice":
            from .kicad_backend import resolve_kicad_cli
            from .revision_spice import kicad_dc

            cli, _ = resolve_kicad_cli(version)
        for side, board in zip(SIDES, boards):
            try:
                model, deck = dc_operating_point(board, fixture)
            except UnmodeledFixture as exc:
                models[side] = {"reason": str(exc)}
                continue
            path = stage/side/"fixture.cir"
            path.write_text(deck, encoding="ascii")
            if engine != "nodal":
                if engine == "kicad-ngspice":
                    point = kicad_dc(path, model["probe_node"], cli)
                    native_file = "ngspice.json"
                else:
                    from .revision_batch import batch_dc

                    point = batch_dc(engine, path, model["probe_node"])
                    native_file = f"{engine}-op.json"
                model["nodal_v"] = model["voltage_v"]
                model["voltage_v"] = finite(point["voltage_v"], "native voltage")
                if abs(model["nodal_v"]-model["voltage_v"]) > 1e-7 * max(1, abs(model["nodal_v"])):
                    raise ValueError(f"{side} native SPICE and the independent nodal solution disagree")
                save_json(stage/side/native_file, point)
                model["native_output"] = f"{side}/{native_file}"
                model["native_output_sha256"] = digest(stage/side/native_file)
            models[side] = {**model, "deck": f"{side}/fixture.cir", "deck_sha256": digest(path)}
        simulation = {"status": "not_run", "method": engine, "fixture": fixture, **models}
        if all("voltage_v" in models[s] for s in SIDES):
            delta = models["candidate"]["voltage_v"]-models["baseline"]["voltage_v"]
            simulation.update(status="compared", delta_v=delta, changed=abs(delta) > fixture["tolerance_v"])
        result["simulation"] = simulation
    elif "lceda_waveforms" in spec:
        from .lceda_waveform import compare_waveforms
        result["simulation"] = compare_waveforms(spec["lceda_waveforms"], files, board_hashes, stage, spec.get("lceda_pcb"))
    elif "metric_tolerances" in spec:
        result["simulation"] = metric_change(records, spec["metric_tolerances"])
    else:
        result["simulation"] = {"status": "not_run"}
    return result
