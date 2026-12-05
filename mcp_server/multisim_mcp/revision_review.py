"""Review both revisions with one native EDA or its revision-bound exported evidence."""
from collections import Counter
import json
from pathlib import Path

from .board_revisions import digest, save_json
from .revision_dc import UnmodeledFixture, dc_operating_point, finite

SIDES = ("baseline", "candidate")


def load_review(path):
    spec = json.loads(path.read_text(encoding="utf-8-sig"))
    if isinstance(spec, dict) and isinstance(spec.get("rules"), dict):
        for side, value in spec["rules"].items():
            if isinstance(value, str):
                spec["rules"][side] = str((path.parent/value).resolve())
    return spec


def text(obj, key):
    value = obj.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Expected nonempty {key}")
    return value


def verify_project_inputs(record, filename):
    if "inputs_sha256" not in record:
        return
    hashes = record["inputs_sha256"]
    if not isinstance(hashes, dict) or not hashes:
        raise ValueError("Expected a nonempty project input digest map")
    root = Path(filename).resolve().parent
    for name, expected in hashes.items():
        path = (root/name).resolve()
        if not path.is_relative_to(root) or not path.is_file() or digest(path) != expected:
            raise ValueError(f"Project input differs from the rule evidence: {name}")


def evidence(spec, side, filename, output, version, board_hash):
    if spec == "kicad":
        from .revision_rules import native_evidence

        record = native_evidence(filename, output, version)
        save_json(output/"evidence.json", record)
    else:
        if not isinstance(spec, dict) or set(spec) != set(SIDES):
            raise ValueError("rules must be 'kicad' or a baseline/candidate evidence file pair")
        if not isinstance(spec[side], str) or not spec[side].strip():
            raise ValueError(f"Expected {side} evidence file path")
        body = Path(spec[side]).read_bytes()
        record = json.loads(body)
        (output/"evidence.json").write_bytes(body)
    if not isinstance(record, dict) or record.get("schema") != "eda-review-evidence-v1":
        raise ValueError("Supply an eda-review-evidence-v1 record")
    if record.get("board_sha256") != board_hash or digest(Path(filename)) != board_hash:
        raise ValueError(f"{side} evidence belongs to another board revision")
    verify_project_inputs(record, filename)
    for key in ("engine", "version", "scope"):
        text(record, key)
    if version and record["version"] != version:
        raise ValueError(f"{side} evidence version differs from the requested version")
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
    return {"status": "compared", "baseline": sum(before.values()), "candidate": sum(after.values()),
            "retained": sum((before & after).values()), "added": occurrence_list(after-before),
            "resolved": occurrence_list(before-after)}


def metric_change(records, tolerances):
    if not isinstance(tolerances, dict) or not tolerances:
        raise ValueError("metric_tolerances must name the required native simulation metrics")
    if any(r.get("metrics") is None for r in records):
        return {"status": "not_run", "reason": "missing simulation metrics"}
    if text(records[0], "test_condition") != text(records[1], "test_condition"):
        raise ValueError("Simulation fixture or analysis conditions differ")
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
    return {"status": "not_run" if missing else "compared", "method": "supplied_native_metrics",
            "metrics": output, "missing": missing, "changed": None if missing else any(m["changed"] for m in output.values())}


def review_checks(spec, files, boards, stage, version, board_hashes):
    if not isinstance(spec, dict) or set(spec)-{"rules","dc_fixture","dc_engine","metric_tolerances"}:
        raise ValueError("Review supports rules and either dc_fixture or metric_tolerances")
    if "dc_fixture" in spec and "metric_tolerances" in spec:
        raise ValueError("Choose a DC fixture or native metrics")
    engine = spec.get("dc_engine", "nodal")
    if engine not in ("nodal", "kicad-ngspice") or ("dc_engine" in spec and "dc_fixture" not in spec):
        raise ValueError("dc_engine requires dc_fixture and must be nodal or kicad-ngspice")
    rules = spec.get("rules")
    records = [{}, {}]
    result = {"evidence": {}}
    if rules is not None:
        for i, (side, file) in enumerate(zip(SIDES, files)):
            records[i] = evidence(rules, side, file, stage/side, version, board_hashes[i])
            result["evidence"][side] = {key: records[i][key] for key in ("engine","version","scope","board_sha256")}
            result["evidence"][side].update(file=f"{side}/evidence.json", sha256=digest(stage/side/"evidence.json"),
                                            origin="native_run" if rules == "kicad" else "supplied")
        if any(records[0][k] != records[1][k] for k in ("engine","version","scope")):
            raise ValueError("Both rule reports must use the same engine, version and scope")
    for name in ("erc", "drc"):
        result[name] = rule_change(*records, name)
    if "dc_fixture" in spec:
        fixture = spec["dc_fixture"]
        models = {}
        if engine == "kicad-ngspice":
            from .kicad_backend import resolve_kicad_cli
            from .platform_profiles import selected_platform
            from .revision_spice import kicad_dc

            if selected_platform() not in (None, "kicad"):
                raise ValueError("Choose the portable nodal simulation or evidence from the selected platform")
            cli, _ = resolve_kicad_cli(version)
        for side, board in zip(SIDES, boards):
            try:
                model, deck = dc_operating_point(board, fixture)
            except UnmodeledFixture as exc:
                models[side] = {"reason": str(exc)}
                continue
            path = stage/side/"fixture.cir"
            path.write_text(deck, encoding="ascii")
            if engine == "kicad-ngspice":
                point = kicad_dc(path, model["probe_node"], cli)
                model["nodal_v"] = model["voltage_v"]
                model["voltage_v"] = point["voltage_v"]
                if abs(model["nodal_v"]-model["voltage_v"]) > 1e-7 * max(1, abs(model["nodal_v"])):
                    raise ValueError(f"{side} native SPICE and the independent nodal solution disagree")
                save_json(stage/side/"ngspice.json", point)
                model["native_output_sha256"] = digest(stage/side/"ngspice.json")
            models[side] = {**model, "deck": f"{side}/fixture.cir", "deck_sha256": digest(path)}
        simulation = {"status": "not_run", "method": engine, "fixture": fixture, **models}
        if all("voltage_v" in models[s] for s in SIDES):
            delta = models["candidate"]["voltage_v"]-models["baseline"]["voltage_v"]
            simulation.update(status="compared", delta_v=delta, changed=abs(delta) > fixture["tolerance_v"])
        result["simulation"] = simulation
    elif "metric_tolerances" in spec:
        result["simulation"] = metric_change(records, spec["metric_tolerances"])
    else:
        result["simulation"] = {"status": "not_run"}
    result["complete"] = all(result[k]["status"] == "compared" for k in ("erc", "drc", "simulation"))
    return result
