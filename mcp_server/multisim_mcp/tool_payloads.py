"""Compact MCP discovery and default JSON text without changing tool data."""
from __future__ import annotations

import re
from typing import Any

from .dsh_schema import normalize_dsh_tool_schema


# Keep detailed engineering examples in the Python docstrings. Do not blindly
# truncate descriptions: gates, units and opt-ins often appear at the end.
DESCRIPTIONS = {
    "register_experiment_artifacts": "Expose a completed experiment's standard artifacts as MCP resources.",
    "build_behavioral_reference": "Preview an ngspice @DFF reference with inverted active-low controls. No execution or edits.",
    "run_behavioral_reference": "Run a DFF8/7474N behavioral reference in ngspice only. No native timing or equivalence claim.",
    "plan_design_options": "Compare design options, tradeoffs and assumptions without generating or running a circuit.",
    "review_design_requirements": "Check an optimization contract for conflicting limits and separate hard constraints from objectives. No simulation.",
    "bind_requirement_review_to_design": "Match reviewed signals to nets and parts in a snapshot. Report unresolved aliases without edits.",
    "select_design_option": "Lock a planning option by digest. No generation or execution.",
    "prepare_design_specification": "Preview parameters, modules and validation gates for a digest-verified selection.",
    "prepare_netlist_draft": "Draft non-executable logical connections after explicit specification approval.",
    "resolve_component_requirements": "Preview part candidates and ratings. Compilation requires model provenance and human approval.",
    "approve_component_resolution": "Record explicit human approval of a complete part selection. No generation or simulation.",
    "compile_executable_netlist": (
        "Preview an approved pin-level netlist in memory. Recheck local model hashes. Optional signal-active/14.3 "
        "experiment_fixture needs schema_version, target_version, dc_voltage_v, source_impedance_ohm and included_load_ohm. "
        "Review with confirm_fixture and fixture_sha256."
    ),
    "approve_executable_netlist": "Record explicit human approval of one immutable design and SPICE digest. No generation or simulation.",
    "approve_simulation_plan": "Record explicit approval binding an approved netlist to exact ExperimentSpec commands and checks. No execution.",
    "build_course_waveform_demo": "Preview five waveform requirements with a behavioral or supplied native model. Use run_verified_circuit_experiment to measure.",
    "submit_circuit_experiment": "Queue a cancellable isolated experiment. Revalidate all three approvals if supplied. Poll get_experiment_job.",
    "export_kicad_schematic": "Export CircuitDesign v1/v2 to a new KiCad project. Check pins, sheets, ERC, BOM and PDF unless verify=false. engine_version must match exactly.",
    "run_transient": (
        "Simulate the bound circuit once. For PNG, CSV and metrics use new output_dir with a project_path copy or netlist + probe_net. "
        "compact=false returns rows. large_signal on a copy takes source, probes, gain, frequency_hz, amplitudes_vpk, required_vpk and step_peak_v. "
        'Queue copies with batch={"projects":["a.ms14","b.ms14"]} + new output_dir. Poll batch={"job_id":"…"} or add cancel=true.'
    ),
    "run_ac_sweep": (
        'AC rows or project_path copy + new output_dir. For [Vin,Vout] log sweep try acceptance={"points":[{"hz":100,"gain":3,'
        '"tolerance_pct":2}]}. Supports phase, cutoff_hz, bandwidth_hz, passive corners and SI trials via adjust_component + candidate_values. '
        'For [sense,drive,in,out,fb] use loop_stability={"loads_f":[1e-9],"gain":3}, optional compensation="auto". '
        'With output_names=[] use active_filter={"order":6,"family":"butterworth","cutoff_hz":1000,"gain":2}, optional selection or robustness. '
        'Use negative gain for inverting MFB. Omit output_dir to preview filter design.'
    ),
    "run_ac_single_frequency": "AC at frequency (Hz). For [Vin,Vout] test or tune a project_path copy with new output_dir, target_gain (V/V), tolerance_pct and optional SI candidates.",
    "snapshot_open_circuit": "Save a validated snapshot, netlist and COM evidence under output_dir. Preserve the source.",
    "do_command_line": "Run an unrestricted Multisim command file. Filesystem and engine access. Disabled by default, requires explicit opt-in.",
    "run_spice_netlist": (
        "Run SPICE/design on Multisim or ngspice, linear designs on GNUCAP (op) or LTspice (op, dc, ac). "
        'For dual-opamp-v1–2 or rail-sar-v1–17 use ngspice, commands="verify_substitution" and new output_dir. '
        "Rail v5+ also uses LTspice 26.1.1. Unsafe commands require unsafe_commands and a server opt-in."
    ),
    "plan_multiboard_engineering_request": "Validate a multi-board plan without files, native generation or simulation.",
    "run_native_multiboard_acceptance": (
        "Preview or execute native save, reopen, readback and dc/tran/ac per board against fixtures and full design. "
        'Compares aligned samples. Opt into analysis_options.series_alignment="linear" for adaptive axes.'
    ),
    "plan_model_engineering_request": "Ask a configured model for a bounded requirement proposal. Validate locally without execution.",
    "submit_model_engineering_request": "Queue a model-to-Multisim job. Save the plan before native execution.",
    "run_natural_engineering_request": "Preview RC assumptions or explicitly execute native OP/AC/TRAN in a new directory. No model or solver fallback.",
    "plan_natural_engineering_request": "Validate a natural-language circuit plan and proposed netlist. Review and native measurements still required.",
    "plan_natural_rlc_engineering_request": "Preview an RLC contract and SPICE netlist. No native execution.",
    "run_generated_analog_project": (
        "Preview or execute a Multisim 14.3 proposal with title, application, netlist, probe_nets, experiments and checks. "
        "Up to 64 RLC, DC/AC sources, ideal OPAMP5 or licensed LM324AJ. Checks use analysis, net, quantity, min/max, optional "
        "reference_net and AC frequency_min_hz/max_hz. LM324AJ requires OP/AC and checks per analysis. "
        "Missing checks imply reference only. Optional executable_netlist + netlist_approval must bind the exact fixture netlist. "
        "Execution uses proposal and execute flag, without a separate plan approval."
    ),
    "generate_functional_board": (
        "Plan a bridge, dual SAR or 8/16-bit shift-register board in Chinese or English. New output_dir builds KiCad + ERC/DRC. "
        "Use OPAx192 for analog, Icarus for digital timing. SAR supports onboard/J4, solver comparison and bench_manifest + "
        "simulation_dir for C11 and paired codes. bench_kit actions prepare/import use a shared directory."
    ),
    "compare_board_revisions": (
        "Compare BOM, footprints and pad nets. Check summary.unassessed and schematic_pcb_parity. has_changes covers only BOM/pad nets. "
        "KiCad shared sheets need project roots. review accepts geometry, cut_fixture, ERC/DRC evidence and matched waveforms. "
        "LCEDA Pro 4.1.105 .epro/.epro2 accepts native-rules.json or scoped erc/drc manifests. For manufacturing copper use "
        'project vs ZIP with review={"scope":"fabrication","rails":[{"net":"GND","source":["J1","1"]}],"drc":REPORT}. '
        "Also reads IPC-2581 and EAGLE. Altium, PADS and EasyEDA Standard require KiCad 10. Use a new report directory."
    ),
    "design_bridge_preamplifier": "Analyze a three-op-amp bridge with two DC inputs, gain 2–1001 V/V, tolerances and 3.3 V ADC headroom. Select nominal/minimum/maximum for CircuitDesign.",
    "run_natural_common_emitter": "Verify sampled 2N3904 amplifier OP/AC/pulse results in Multisim. Requires licensed VDC and VPULSE. Review visuals separately.",
    "run_natural_rectifier": "Preview or run a Multisim bridge with licensed AC_VOLTAGE and 1N4001GP. Verify OP, transient and ripple. No hardware certification.",
    "optimize_natural_rectifier": "Preview or minimize bridge capacitance over nine native candidates, tolerances and saved-file replay. May take minutes. No hardware certification.",
    "create_schematic_from_netlist": (
        "Build editable Multisim from SPICE. See schematic_component_catalog for carriers. Probes are experimental. "
        "component_positions maps refdes to [x,y], component_orientations to vertical, vertical-flip, horizontal-flip or native. "
        "critical_nets reports crossings and lengths. require_layout_pass blocks .ms14 on geometry errors. "
        "Optional executable_netlist + netlist_approval must match SPICE exactly. No simulation approval or execution."
    ),
    "run_circuit_experiment": "Build a schematic, run a safe analysis and export a report synchronously. Prefer submit_circuit_experiment for long jobs.",
    "run_verified_circuit_experiment": "Run ExperimentSpec and save verdicts. Revalidate all three approvals if provided. Direct specs lack that provenance.",
    "diagnose_design": "Read-only structural diagnosis. Provide experiment_dir for verified simulation evidence or simulation_failure for a failed run.",
    "evaluate_design_patch": "Run baseline and patch under identical requirements. Return diagnoses and inverse patch. Adoption requires separate approval.",
    "approve_design_patch": "Approve exactly one patch_path or revert_transaction. Write one-time bearer token only to token_output. No design edits.",
    "optimize_design": "Test explicit or E-series values under hard electrical, stock and cost limits. Baseline counts toward max_experiments. Applying a patch requires approval.",
    "evaluate_optimization_layout": "Rank saved single-board candidates by layout and electrical results. materialize writes .ms14 copies. Native acceptance remains separate.",
    "global_optimize_design": "Search mixed topology/value Pareto candidates with verified experiments and hard limits. No automatic adoption.",
    "submit_global_optimization": "Queue resumable Pareto optimization with evidence checks. No automatic adoption.",
    "autonomous_correct_design": "Diagnose, model-plan and locally verify bounded repairs. Return a passing reversible patch for separate approval.",
    "submit_autonomous_correction": "Queue resumable model repairs. Supply endpoint, model and environment variable names only, never API keys. No automatic adoption.",
    "submit_design_optimization": "Queue recoverable candidate tests. resume_existing requires a matching interrupted folder. No automatic adoption.",
    "compare_design_variants": "Rank passing measured variants under one contract. Send variant_id + design or variant_id + patch with base_design. No source edits.",
    "list_component_positions": "Read .ms14 sheet x,y by refdes offline. output_xml optionally saves decoded XML.",
    "set_component_positions": (
        "Move refdes to [x,y] sheet units and reroute fixed endpoints. relative uses deltas, pin_center matches builder, snap sets grid. "
        "Check overlaps_after. Omitting output_ms14 edits in place with a one-time backup."
    ),
    "check_component_overlap": "Check .ms14 pin-hull overlap and clearance offline before routing.",
    "validate_layout_positions": "Dry-run routing, overlaps and sheet geometry offline. optimize + materialize + output_ms14 writes a new candidate for native verification.",
    "set_sheet_size": "Resize both page stores in inches at 96 dpi without moving parts. Omitting output_ms14 edits in place with a one-time backup.",
}


def discovery_entry(tool: Any) -> Any:
    """Drop only generated labels that restate a tool or argument name."""
    schema = normalize_dsh_tool_schema(tool.input_schema)
    if schema.get("title") == tool.name + "Arguments":
        del schema["title"]
    for name, prop in schema.get("properties", {}).items():
        if isinstance(prop, dict) and prop.get("title") == name.replace("_", " ").title():
            del prop["title"]
    return tool.model_copy(update={
        "input_schema": schema, "description": DESCRIPTIONS.get(tool.name, tool.description),
    })


def compact_json_response(result: Any) -> Any:
    """Strip layout from SDK-indented JSON objects only, leaving structured data intact."""
    if getattr(result, "is_error", True) or len(result.content) != 1:
        return result
    block = result.content[0]
    if block.type != "text" or not block.text.startswith('{\n  "'):
        return result
    # JSON strings escape LF. Removing only real line breaks and indentation
    # preserves numeric lexemes, embedded newlines, spaces and Unicode exactly.
    text = re.sub(r"\n *", "", block.text)
    return result.model_copy(update={"content": [block.model_copy(update={"text": text})]})
