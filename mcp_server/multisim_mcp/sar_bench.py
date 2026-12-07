"""Retest the two inputs of the simultaneous AD7866 board against its native model."""
import json
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from .board_revisions import digest
from .bridge_acquisition import TI_MODEL_SHA256, table
from .dual_acquisition import PAIR_RATE_HZ
from .sar_bench_capture import field_text, finite, read_capture, read_json
from .sar_bench_signal import coupling, fit_capture, phase_run
from .sar_filter_matching import PHASE_LIMIT_NS
from .sar_reference_trace import reference_trace
from .sar_signal_quality import dc_noise, sine_quality


def _simulation_reference(root, dual=False):
    report, report_hash = read_json(root/"board-report.json")
    measurements, measurements_hash = read_json(root/"analog"/"measurements.json")
    info = report["verification"]
    req = report["plan"]["requirements"]
    if (req.get("family") != "simultaneous-sar" or req.get("adc") != "AD7866BRUZ"
            or not str(measurements.get("engine", "")).lower().startswith("ngspice-")
            or info.get("analog") != "passed" or measurements.get("model_sha256") != TI_MODEL_SHA256
            or measurements.get("assumed_interchannel_pf") != 2):
        raise ValueError("Use a simulated simultaneous SAR project with its 2 pF reference sweeps")
    pcb_hash = digest(root/"project"/"simultaneous_sar.kicad_pcb")
    netlist_hash = digest(root/"netlist.xml")
    if pcb_hash != info["board_sha256"] or netlist_hash != measurements["netlist_sha256"]:
        raise ValueError("Board or netlist SHA-256 differs from the native simulation evidence")
    assembly, assembly_hash = read_json(root/"filter-assembly.json")
    if assembly != report["plan"]["filter_assembly"]:
        raise ValueError("Filter assembly record differs from the generated board")
    reference = {}
    if "reference_source" in req:
        from .sar_reference import reference_assembly
        config, config_hash = read_json(root/"reference-assembly.json")
        if config != reference_assembly(req["reference_source"]) or config != report["plan"]["reference_assembly"]:
            raise ValueError("Reference assembly differs from the generated board")
        reference = {"reference_source": req["reference_source"], "reference_assembly_sha256": config_hash}
    paths = {row["driven"]: row["coupling_db"] for row in measurements["crosstalk"]}
    if set(paths) != {"A","B"}:
        raise ValueError("Missing a native directional response")
    for k, lane in enumerate("AB"):
        name = f"ac-{k}-2pf/sweep.tsv"
        path = root/"analog"/name
        if digest(path) != measurements["waveform_sha256"][name]:
            raise ValueError(f"Native AC sweep SHA-256 mismatch for {lane}")
        rows = table(path, 3)
        for hz in (1000,10000):
            matches = [(d,v) for f,d,v in rows if math.isclose(f, hz, rel_tol=1e-8)]
            if len(matches) != 1 or min(matches[0]) <= 0:
                raise ValueError(f"Missing native sweep sample at {hz} Hz")
            drive, victim = matches[0]
            if not math.isclose(20*math.log10(victim/drive), paths[lane][str(hz)], abs_tol=1e-6):
                raise ValueError("Reported coupling disagrees with the native waveform")
    result = {**reference, "board_sha256": pcb_hash, "netlist_sha256": netlist_hash, "board_report_sha256": report_hash,
            "assembly_sha256": assembly_hash, "assembly_board_id": assembly.get("board_id"),
            "measurements_sha256": measurements_hash, "model_sha256": TI_MODEL_SHA256,
            "engine": measurements["engine"], "kicad_version": info["kicad_version"],
            "temperature_c": measurements["temperature_c"], "reference_v": measurements["external_reference_v"],
            "nominal_pairs_per_second": measurements["pairs_per_second"], "coupling_pf": 2, "coupling_db": paths,
            "selected_filter_bound_1khz_ns": measurements["input_filter"]["loaded_phase_bound_ns"]["1000"]}
    if dual:
        from .sar_bench_model import dual_solver_reference
        if not reference:
            raise ValueError("Synchronized retests require the protected board with a declared reference source")
        result["dual_solver"] = dual_solver_reference(root, report, result)
        result["trim_ohm"] = {ref: assembly["channels"][lane]["trim_ohm"] for lane, ref in assembly["trim_positions"].items()}
    return result


def simulation_reference(root, dual=False):
    try:
        return _simulation_reference(root, dual)
    except (KeyError, TypeError, AttributeError, IndexError) as exc:
        raise ValueError("Incomplete or invalid native simulation evidence") from exc


def time_difference(group, source, rate, cal):
    runs = {role: phase_run(group[role]) for role in ("common", "common_swapped") if role in group}
    board = source == "project_board"
    result = {"limit_ns": PHASE_LIMIT_NS, "board_verdict": "inconclusive" if board else "not_measured",
              "interval_verdict": "inconclusive", "runs": runs, "b_minus_a_ns": None, "guard_ns": None, "absolute_interval_ns": None}
    if not runs:
        return {**result, "reason": "missing_common_capture"}

    def average(key):
        return sum(row[key] for row in runs.values()) / len(runs)

    fitted = next(iter(runs.values()))["b_minus_a_ns"]
    if len(runs) == 2:
        # Work on one phase branch before averaging two cable orientations.
        period_ns = 1e6
        change = math.remainder(runs["common_swapped"]["b_minus_a_ns"]-fitted, period_ns)
        fitted = math.remainder(fitted+change/2, period_ns)
        result["estimated_cable_contribution_ns"] = -change/2
    result.update(b_minus_a_ns=fitted, repeatability_ns=average("max_block_deviation_ns"),
                  worst_rounding_ns=average("worst_rounding_ns"))
    on_frequency = all(abs(v-1000) <= 1 for row in runs.values() for v in row["frequency_range_hz"])
    result["within_1hz_of_1khz"] = on_frequency
    if not on_frequency or (board and abs(rate/PAIR_RATE_HZ-1) > .001):
        return {**result, "reason": "outside_nominal_frequency_or_pair_rate"}
    if len(runs) != 2 or cal is None:
        return {**result, "reason": "need_both_cable_orientations_and_calibration"}
    code_bound = result["worst_rounding_ns"]
    if "code_bias_bound_ns" in cal:
        code_bound = min(code_bound, cal["code_bias_bound_ns"])
    guard = result["repeatability_ns"] + code_bound + cal["fixture_bound_ns"]
    lo, hi = max(0., abs(fitted)-guard), abs(fitted)+guard
    verdict = "pass" if hi <= PHASE_LIMIT_NS else "fail" if lo > PHASE_LIMIT_NS else "inconclusive"
    return {**result, "board_verdict": verdict if board else "not_measured", "interval_verdict": verdict,
            "reason": "guarded_interval", "guard_ns": guard,
            "code_bound_used_ns": code_bound, "absolute_interval_ns": [lo,hi]}


def read_groups(root, manifest, source, reference_v, timelines=None):
    captures = manifest.get("captures", [])
    if not isinstance(captures, list) or (not captures and not manifest.get("reference_traces")):
        raise ValueError("Supply paired captures or independent voltage reference traces")
    groups, rates, inputs, windows = {}, {}, [], {}
    quality = []
    for spec in captures:
        if not isinstance(spec, dict):
            raise ValueError("Each capture must be an object")
        role = field_text(spec, "role")
        rate = finite(spec.get("sample_rate_hz", manifest.get("sample_rate_hz")), "sample_rate_hz")
        if rate <= 0:
            raise ValueError("sample_rate_hz must be positive")
        hz = None if role in ("dc_noise", "alignment") else finite(spec.get("frequency_hz", 1000), "frequency_hz")
        standalone = role in ("sine", "dc_noise") or (role == "alignment" and timelines is not None)
        if role not in ("common", "common_swapped", "drive_a", "drive_b", "quiet") and not standalone:
            raise ValueError(f"Unknown capture role {role}")
        extra = spec.get("quality", False)
        if type(extra) is not bool or (extra and role not in ("common", "common_swapped", "quiet")):
            raise ValueError("Use quality=true with common, common_swapped or quiet")
        if not standalone:
            if hz not in (1000, 10000) or (role.startswith("common") and hz != 1000):
                raise ValueError("Use 1 kHz for skew and 1 or 10 kHz for crosstalk")
            hz = int(hz)
            if rates.setdefault(hz, rate) != rate:
                raise ValueError("Use the same paired sample rate for captures at a given frequency")
            group = groups.setdefault(hz, {})
            if role in group:
                raise ValueError(f"Duplicate {role} capture at {hz} Hz")
        if hz is not None and (hz <= 0 or rate <= 2*hz):
            raise ValueError("Capture tone must be positive and strictly below Nyquist")
        cap = read_capture(root, spec, rate, synchronized=timelines is not None)
        info = cap.info
        if source == "project_board" and info["format"] == "pcm16_wav":
            raise ValueError("Use original AD7866 words or 12-bit payloads for project board evidence")
        if any(previous["paired_counts_sha256"] == info["paired_counts_sha256"] for previous in inputs):
            raise ValueError("Identical paired samples reused for different stimulus conditions")
        entry = windows.setdefault(info["sha256"], [])
        start, stop = info["start"], info["start"]+info["frames"]
        if any(start < end and begin < stop for begin,end in entry):
            raise ValueError("Overlapping frames reused for different stimulus conditions")
        entry.append((start,stop))
        if timelines is not None:
            info["reference_alignment"] = timelines.bind(cap, spec)
            if source == "synthetic" and role.startswith("common"):
                info["identical_lane_codes"] = cap.a == cap.b
        inputs.append(dict(info, role=role, frequency_hz=hz))
        if not standalone:
            group[role] = fit_capture(cap, hz, role)
        if (standalone and role != "alignment") or extra:
            if role in ("dc_noise", "quiet"):
                scale = reference_v
                if scale is None and timelines is not None and source == "project_board":
                    scale = cap.info["reference_alignment"]["reference_at_frames_v"]["mean"]
                volts_per_count = scale/4096 if scale is not None and scale > 0 else None
                measurement = dc_noise(cap, volts_per_count)
            else:
                measurement = sine_quality(cap, hz)
            quality.append({"capture_index": len(inputs)-1, "role": role, **measurement})
    return groups, rates, inputs, quality


def _analyze_run(path, manifest, manifest_hash, simulation_dir, reference_source, include_aligned_frames):
    version = manifest.get("schema_version")
    source = manifest.get("evidence_kind")
    if type(version) is not int or version not in (1, 2) or source not in ("project_board","public_capture","synthetic"):
        raise ValueError("Expected bench schema 1 or 2 and a declared evidence_kind")
    identity = {k: field_text(manifest, k) for k in ("board_id","source","instrument")}
    model = simulation_reference(Path(simulation_dir), dual=version == 2)
    if version == 2 and field_text(manifest, "reference_source") != model["reference_source"]:
        raise ValueError("Manifest reference source disagrees with the simulated JP1 assembly")
    if reference_source and model.get("reference_source") != reference_source:
        raise ValueError("Requested reference source disagrees with the simulated board assembly")
    if source == "project_board":
        identity.update(captured_at=field_text(manifest,"captured_at"), temperature_c=finite(manifest.get("temperature_c"),"temperature_c"))
        if version == 1 or "reference_v" in manifest:
            identity["reference_v"] = finite(manifest.get("reference_v"), "reference_v")
            if identity["reference_v"] <= 0:
                raise ValueError("The measured board reference must be positive")
        if (manifest.get("board_sha256") != model["board_sha256"]
                or model["assembly_board_id"] not in (None, identity["board_id"])):
            raise ValueError("Bench board revision, serial number or reference disagrees with the model/assembly")
    trim_comparison = None
    if version == 2 and source == "project_board" and "fitted_trim_ohm" in manifest:
        fitted = manifest["fitted_trim_ohm"]
        if not isinstance(fitted, dict) or fitted.keys() != model["trim_ohm"].keys():
            raise ValueError("Identify the fitted nominal resistance of R6 and R7")
        for ref, value in fitted.items():
            if value is not None and finite(value, ref) <= 0:
                raise ValueError(f"{ref} must be positive")
        if any(value is not None and value != model["trim_ohm"][ref] for ref, value in fitted.items()):
            trim_comparison = "different_filter_population"
        elif None in fitted.values() and model["assembly_board_id"] is None:
            trim_comparison = "unconfirmed_nominal_filter_population"
        identity["fitted_trim_ohm"] = fitted
    cal = manifest.get("calibration")
    if cal is not None:
        if not isinstance(cal,dict):
            raise ValueError("Calibration must be an object")
        field_text(cal,"reference")
        bound = finite(cal.get("fixture_bound_ns"), "fixture_bound_ns")
        if bound < 0 or (bound == 0 and source != "synthetic"):
            raise ValueError("Physical acquisition requires a positive residual fixture bound")
        if "code_bias_bound_ns" in cal:
            field_text(cal,"code_bias_reference")
            code_bound = finite(cal["code_bias_bound_ns"],"code_bias_bound_ns")
            if code_bound < 0 or (code_bound == 0 and (version != 2 or source != "synthetic")):
                raise ValueError("Provide a positive independently calibrated code bias bound")
    trace_specs = manifest.get("reference_traces", [])
    if not isinstance(trace_specs, list):
        raise ValueError("reference_traces must be a list")
    nominal = model["reference_v"] if source == "project_board" else None
    references, timelines = [], None
    if version == 2:
        from .sar_bench_timeline import ReferenceTimelines
        timelines = ReferenceTimelines(path.parent, trace_specs, identity["board_id"], model["reference_source"],
                                       source, nominal, include_aligned_frames)
    else:
        references = [reference_trace(path.parent, record, identity["board_id"], nominal) for record in trace_specs]
        if len({row["sha256"] for row in references}) != len(references):
            raise ValueError("A reference trace was reused for multiple measurement conditions")
    groups, rates, inputs, quality = read_groups(path.parent, manifest, source, identity.get("reference_v"), timelines)
    if timelines is not None:
        references = timelines.summaries()
        if source == "project_board" and "reference_v" not in identity:
            total = sum(cap["frames"] for cap in inputs)
            identity["reference_v"] = math.fsum(cap["reference_alignment"]["reference_at_frames_v"]["mean"] *
                                                (cap["frames"] / total) for cap in inputs)
            identity["reference_v_source"] = "frame_weighted_C11"
    if cal is not None and cal.get("code_bias_bound_ns") == 0:
        common = [cap for cap in inputs if cap["role"].startswith("common")]
        if len(common) != 2 or not all(cap.get("identical_lane_codes") for cap in common):
            raise ValueError("Zero digital code bias requires identical lanes in both common captures")
    timing = time_difference(groups.get(1000,{}), source, rates.get(1000), cal)
    if version == 2 and source == "project_board":
        common = [cap for cap in inputs if cap["role"].startswith("common")]
        if any(not cap["reference_alignment"]["within_reference_spec"] for cap in common):
            timing.update(board_verdict="inconclusive", reason="common_capture_reference_outside_spec")
    crosstalk = {}
    for hz, group in sorted(groups.items()):
        at_hz = {}
        for lane, direction in (("A","A_to_B"), ("B","B_to_A")):
            role = "drive_"+lane.lower()
            sim_db = model["coupling_db"][lane][str(hz)]
            at_hz[direction] = (coupling(lane, group[role], group.get("quiet"), sim_db) if role in group
                                else {"status": "missing_drive", "simulated_db": sim_db, "measured_db": None,
                                      "measured_minus_simulated_db": None})
            row = at_hz[direction]
            if source != "project_board":
                row.update(comparison="different_source", measured_minus_simulated_db=None)
            elif role not in group:
                row["comparison"] = "missing_drive"
            elif any(abs(block.hz/hz-1) > .001 for block in group[role]):
                row.update(comparison="off_frequency", measured_minus_simulated_db=None)
            elif trim_comparison:
                row["comparison"] = trim_comparison
            elif version == 2 and any(not cap["reference_alignment"]["within_reference_spec"] for cap in inputs
                                      if cap["frequency_hz"] == hz and cap["role"] in (role, "quiet")):
                row["comparison"] = "observed_reference_outside_spec"
            elif not (math.isclose(identity["reference_v"], model["reference_v"], rel_tol=.01 if version == 2 else 1e-9)
                      and math.isclose(identity["temperature_c"], model["temperature_c"])):
                row["comparison"] = "different_reference_or_temperature"
            else:
                row["comparison"] = "board_and_fixture_vs_tracking_model"
            if version == 2:
                from .sar_bench_model import compare_direction
                if row["comparison"] != "board_and_fixture_vs_tracking_model":
                    row["measured_minus_simulated_db"] = None
                compare_direction(row, model["dual_solver"], hz, direction)
        crosstalk[str(hz)] = at_hz
    result = {"schema_version": version, "evidence_kind": source, "identity": identity, "manifest_sha256": manifest_hash,
              "captures": inputs, "calibration": cal, "simulation": model, "timing_1khz": timing, "crosstalk": crosstalk,
              "comparison_scope": "declared_board_and_fixture" if source == "project_board" else "pipeline_reference_only"}
    if version == 2:
        result["reference_source"] = model["reference_source"]
    if quality or references:
        scope = {"project_board": "board_and_fixture", "public_capture": "external_measurement",
                 "synthetic": "digital_control"}[source]
        result["signal_quality"] = {"scope": scope, "adc_captures": quality, "reference_traces": references}
    return result


def analyze_sar_bench(manifest_path, simulation_dir, output_path=None, *, reference_source=None, include_aligned_frames=False):
    path = Path(manifest_path).resolve()
    manifest, manifest_hash = read_json(path)
    if "configurations" in manifest:
        from .sar_bench_pair import analyze_pair
        result = analyze_pair(path, manifest, manifest_hash, Path(simulation_dir), reference_source,
                              include_aligned_frames, _analyze_run)
    else:
        if include_aligned_frames and manifest.get("schema_version") != 2:
            raise ValueError("Per-frame reference export requires bench schema 2")
        result = _analyze_run(path, manifest, manifest_hash, simulation_dir, reference_source, include_aligned_frames)
    if output_path is not None:
        dest = Path(output_path).resolve()
        dest.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=dest.parent) as directory:
            tmp = Path(directory)/"report.json"
            tmp.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2)+"\n", encoding="utf-8")
            os.link(tmp, dest)  # Publish the complete file once, preserving any previous report or input.
    return result
