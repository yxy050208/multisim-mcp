"""Compare two jumper settings measured on a single assembled board."""
from .sar_bench_capture import field_text, read_json
from .sar_filter_matching import PHASE_LIMIT_NS
from .sar_reference import SHUNTS


def _distinct_acquisitions(first, second):
    epochs = {trace["sha256"]: trace["timeline_id"] for trace in first["signal_quality"]["reference_traces"]}
    for ref in second["signal_quality"]["reference_traces"]:
        if ref["sha256"] in epochs and epochs[ref["sha256"]] != ref["timeline_id"]:
            raise ValueError("A shared reference recording must use the same hardware timeline in both settings")
    for a in first["captures"]:
        for b in second["captures"]:
            x, y = a["reference_alignment"], b["reference_alignment"]
            if (a["sha256"] == b["sha256"] and a["start"] < b["start"]+b["frames"]
                    and b["start"] < a["start"]+a["frames"]):
                raise ValueError("The same raw ADC window was reused across JP1 settings")
            if x["timeline_id"] == y["timeline_id"] and x["start_s"] <= y["end_s"] and y["start_s"] <= x["end_s"]:
                raise ValueError("Conflicting JP1 settings at overlapping times on the same board")


def common_board(first, second):
    pcb = first["dual_solver"]["common_pcb_sha256"]
    if pcb != second["dual_solver"]["common_pcb_sha256"] or first["assembly_sha256"] != second["assembly_sha256"]:
        raise ValueError("The PCB or populated filter assembly differs between the two JP1 settings")
    return pcb


def analyze_pair(path, manifest, manifest_hash, simulation_dir, requested_mode, include_frames, analyze):
    entries = manifest["configurations"]
    if manifest.get("schema_version") != 2 or not isinstance(entries, dict) or entries.keys() != SHUNTS.keys():
        raise ValueError("Paired bench schema 2 requires both onboard and j4 configurations")
    if requested_mode is not None:
        raise ValueError("Use a single-mode manifest with a mode-specific request, or a generic description for both")
    serial = field_text(manifest, "board_id")
    runs = {}
    for mode, entry in entries.items():
        if not isinstance(entry, dict):
            raise ValueError(f"Supply manifest and simulation paths for {mode}")
        file = path.parent/field_text(entry, "manifest")
        record, sha = read_json(file)
        if (record.get("schema_version") != 2 or "configurations" in record or record.get("board_id") != serial
                or record.get("reference_source") != mode):
            raise ValueError(f"{mode} manifest must name the same board ID and the correct JP1 source")
        runs[mode] = analyze(file, record, sha, simulation_dir/field_text(entry, "simulation"), mode, include_frames)
    a, b = runs["onboard"], runs["j4"]
    evidence = a["evidence_kind"]
    if evidence != b["evidence_kind"] or manifest.get("evidence_kind", evidence) != evidence:
        raise ValueError("Both JP1 settings must have the same evidence kind")
    models = a["simulation"], b["simulation"]
    pcb = common_board(*models)
    _distinct_acquisitions(a, b)
    verdicts = {mode: run["timing_1khz"]["board_verdict"] for mode, run in runs.items()}
    if evidence != "project_board":
        verdict = "not_measured"
    elif "fail" in verdicts.values():
        verdict = "fail"
    else:
        verdict = "pass" if all(v == "pass" for v in verdicts.values()) else "inconclusive"
    return {"schema_version": 2, "board_id": serial, "evidence_kind": evidence, "manifest_sha256": manifest_hash,
            "common_pcb_sha256": pcb, "filter_assembly_sha256": models[0]["assembly_sha256"],
            "timing_1khz": {"limit_ns": PHASE_LIMIT_NS, "board_verdict": verdict, "by_configuration": verdicts},
            "configurations": runs}
