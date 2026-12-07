"""Recover both solver predictions from the raw AC sweeps for this assembly."""
from dataclasses import replace
import hashlib
import math

from .board_revisions import digest
from .bridge_hardware import read_board_netlist
from .dual_acquisition import SIMULTANEOUS_PINS, expected_parts
from .kicad_records import replace_values
from .sar_bench_capture import field_text, read_json
from .sar_reference import PIN_FUNCTIONS, SHUNTS
from .sar_reference_validation import measure_case, shared_coupling
from .spice_raw import parse_raw


def dual_solver_reference(root, board, model):
    directory = root/"solver-comparison"
    if board["verification"].get("solver_comparison") != "solver-comparison/comparison.json":
        raise ValueError("Generate this assembly with compare_solvers before a synchronized retest")
    report, report_hash = read_json(directory/"comparison.json")
    shunt = SHUNTS[model["reference_source"]]
    if (report["netlist_sha256"] != model["netlist_sha256"] or report["opamp_model_sha256"] != model["model_sha256"]
            or report["shunt"] != shunt):
        raise ValueError("Dual-solver result has a different netlist, shunt or op-amp model")
    conditions = report["conditions"]
    if any(conditions[k] != v for k, v in {"temperature_c": model["temperature_c"], "interchannel_pf": 2,
            "j4_source_v": 2.5, "quiet_input_v": 1.25, "signal_dependent_ref_load_ua_per_v": 10,
            "source_port_ohm": {"onboard": .05, "j4": 1.}}.items()):
        raise ValueError("Unsupported dual-solver crosstalk conditions")
    assembly = board["plan"]["filter_assembly"]
    expected = expected_parts("simultaneous-sar", True)
    for lane, ref in assembly["trim_positions"].items():
        expected[ref] = replace(expected[ref], value=str(assembly["channels"][lane]["trim_ohm"]))
    expected["JP1"] = replace(expected["JP1"], value=shunt)
    parts = read_board_netlist(root/"netlist.xml", expected, {**SIMULTANEOUS_PINS, **PIN_FUNCTIONS})
    pcb = (root/"project"/"simultaneous_sar.kicad_pcb").read_text(encoding="utf-8")
    common_pcb = replace_values(pcb, "kicad_pcb", {"JP1": (shunt, SHUNTS["onboard"])})
    engines, hashes = {}, {}
    for engine, raw in (("ngspice", "ngspice.raw"), ("ltspice", "case.raw")):
        field_text(report["versions"], engine)
        levels, sweeps = {}, {}
        for case in ("a-to-b", "b-to-a", "ref-ac"):
            saved = report["cases"][case]
            deck_hash = digest(directory/case/"case.cir")
            raw_hash = digest(directory/case/raw)
            if deck_hash != saved["deck_sha256"] or raw_hash != saved["raw_sha256"][engine]:
                raise ValueError(f"{engine} {case}: deck or raw waveform SHA-256 mismatch")
            hashes.setdefault(case, {"deck_sha256": deck_hash})[engine] = raw_hash
            sweeps[case] = parse_raw(str(directory/case/raw))
            measured = measure_case(case, sweeps[case], parts)
            if any(not math.isclose(v, saved[engine][k], abs_tol=1e-8, rel_tol=0) for k, v in measured.items()):
                raise ValueError(f"{engine} {case}: stored response disagrees with its native waveform")
            levels[case] = measured
        combined = shared_coupling(sweeps, parts["U2"].nets[1])
        predictions = {}
        for case, direction in (("a-to-b", "A_to_B"), ("b-to-a", "B_to_A")):
            for freq, entry in combined[case].items():
                saved = report["shared_reference_crosstalk"][engine][case][freq]
                if any(not math.isclose(v, saved[k], abs_tol=1e-8, rel_tol=0) for k, v in entry.items()):
                    raise ValueError(f"{engine} {case}: stored shared-reference response disagrees with its native data")
                predictions.setdefault(freq, {})[direction] = {
                    "input_path_db": levels[case][f"{int(freq)//1000}khz_db"], **entry}
        engines[engine] = {"version": report["versions"][engine], "predictions": predictions}
    return {"common_pcb_sha256": hashlib.sha256(common_pcb.encode("utf-8")).hexdigest(),
            "comparison_sha256": report_hash, "waveform_hashes": hashes, "conditions": conditions, "engines": engines}


def compare_direction(row, model, freq, direction):
    predictions = {}
    comparable = row["comparison"] == "board_and_fixture_vs_tracking_model" and row["status"] == "resolved"
    for engine, result in model["engines"].items():
        values = result["predictions"][str(freq)][direction]
        predictions[engine] = {**values, "measured_minus_combined_db": (
            row["measured_db"]-values["combined_db"] if comparable else None),
            "model_below_resolution": (values["combined_db"] < row["resolution_db"] if "resolution_db" in row else None)}
    row["solvers"] = predictions
