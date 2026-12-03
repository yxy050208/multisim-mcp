"""CLI arguments and execution for waveform experiments and workbench handoffs."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .cli_common import _cli_error, _read_bounded_utf8


def register_waveform_parsers(subparsers: argparse._SubParsersAction) -> None:
    course_demo = subparsers.add_parser(
        "course-demo",
        help=(
            "build the bilingual five-waveform course-design contract and, "
            "optionally, run its verified reference experiment"
        ),
    )
    course_demo.add_argument(
        "--output",
        required=True,
        help="bundle directory for the manifest, spec, netlist, and commands",
    )
    course_demo.add_argument(
        "--netlist",
        help="optional custom netlist file; default is the behavioral reference",
    )
    course_demo.add_argument(
        "--commands",
        help="optional analysis-command file; default is tran 50n 400u",
    )
    course_demo.add_argument(
        "--netlist-kind",
        choices=("behavioral-reference", "native-multisim", "user-supplied"),
        default="behavioral-reference",
        help="evidence scope label recorded in the manifest",
    )
    course_demo.add_argument(
        "--backend-note",
        default="Requires a real local simulator for measured evidence.",
        help="bounded evidence note recorded in the manifest",
    )
    course_demo.add_argument(
        "--component-evidence",
        help=(
            "JSON object with HE555, 74LS74, LM324, and 1N4007 identity, "
            "license, backend, and artifact hashes"
        ),
    )
    course_demo.add_argument(
        "--experiment-evidence",
        help=(
            "previously exported course experiment evidence JSON; cannot be "
            "combined with --run"
        ),
    )
    course_demo.add_argument(
        "--run",
        action="store_true",
        help="run the verified experiment after creating the bundle",
    )
    course_demo.add_argument(
        "--experiment-output",
        help="separate output directory for run artifacts (default: OUTPUT/experiment)",
    )
    course_demo.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="simulation timeout in seconds when --run is used (default: 120)",
    )
    course_demo.add_argument(
        "--max-points",
        type=int,
        default=20_000,
        help="maximum exported points when --run is used (default: 20000)",
    )
    course_demo.add_argument(
        "--overwrite",
        action="store_true",
        help="allow writing into a non-empty bundle/output directory",
    )
    course_demo.add_argument(
        "--json",
        dest="json_command",
        action="store_true",
        help="emit a stable JSON result envelope",
    )

    behavioral_reference = subparsers.add_parser(
        "behavioral-reference",
        help=(
            "convert a supported native DFF carrier and run its explicit "
            "ngspice behavioral reference"
        ),
    )
    behavioral_reference.add_argument(
        "--netlist", required=True, help="UTF-8 native DFF carrier netlist file"
    )
    behavioral_reference.add_argument(
        "--commands", required=True, help="UTF-8 safe ngspice analysis command file"
    )
    behavioral_reference.add_argument(
        "--output", required=True, help="directory for ngspice artifacts"
    )
    behavioral_reference.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="simulation timeout in seconds (default: 120)",
    )
    behavioral_reference.add_argument(
        "--max-points",
        type=int,
        default=2000,
        help="maximum returned waveform points (default: 2000)",
    )
    behavioral_reference.add_argument(
        "--overwrite",
        action="store_true",
        help="allow overwriting existing output artifacts",
    )
    behavioral_reference.add_argument(
        "--json",
        dest="json_command",
        action="store_true",
        help="emit a stable JSON result envelope",
    )


def register_handoff_parser(subparsers: argparse._SubParsersAction) -> None:
    execute_handoff_parser = subparsers.add_parser(
        "execute-handoff",
        help=(
            "validate a workbench controlled-execution handoff; use --confirm "
            "to run schematic generation followed by verified simulation"
        ),
    )
    execute_handoff_parser.add_argument(
        "--handoff", required=True, help="JSON handoff downloaded from the workbench"
    )
    execute_handoff_parser.add_argument(
        "--root",
        required=True,
        help="project root containing the handoff's relative output directory",
    )
    execute_handoff_parser.add_argument(
        "--confirm",
        action="store_true",
        help="explicitly execute both steps after validation (default is dry-run validation)",
    )
    execute_handoff_parser.add_argument(
        "--submit",
        action="store_true",
        help="after schematic generation, enqueue the simulation in the durable worker",
    )
    execute_handoff_parser.add_argument(
        "--job-timeout",
        type=float,
        default=600.0,
        help="maximum durable-job runtime in seconds when --submit is used (default: 600)",
    )
    execute_handoff_parser.add_argument(
        "--heartbeat-timeout",
        type=float,
        default=180.0,
        help="worker heartbeat timeout in seconds when --submit is used (default: 180)",
    )
    execute_handoff_parser.add_argument(
        "--allow-overwrite",
        action="store_true",
        help="allow the handoff to overwrite existing artifacts; otherwise fail closed",
    )
    execute_handoff_parser.add_argument(
        "--json",
        dest="json_command",
        action="store_true",
        help="emit a stable JSON result envelope",
    )


def _summarize_course_demo_experiment(execution: dict[str, Any]) -> dict[str, Any]:
    """Keep CLI JSON bounded while leaving complete artifacts on disk."""

    summary: dict[str, Any] = {
        key: execution[key]
        for key in (
            "success",
            "experiment_id",
            "resources",
            "report",
            "plot",
            "output_dir",
            "backend_id",
            "verification",
            "verification_path",
            "spice_compatibility_path",
        )
        if key in execution
    }
    schematic = execution.get("schematic")
    if isinstance(schematic, dict):
        summary["schematic"] = {
            key: schematic[key]
            for key in ("success", "ms14", "image", "xml", "maturity")
            if key in schematic
        }
    simulation = execution.get("simulation")
    if isinstance(simulation, dict):
        summary["simulation"] = {
            key: simulation[key]
            for key in (
                "success",
                "backend_id",
                "n_points",
                "columns",
                "csv",
                "raw",
                "netlist",
                "commands",
                "log",
                "output_dir",
            )
            if key in simulation
        }
    if not execution.get("success") and isinstance(execution.get("error"), dict):
        summary["error"] = execution["error"]
    return summary


def _run_course_demo(args: argparse.Namespace) -> dict[str, Any]:
    """Build the bounded five-waveform course demo and optionally run it."""

    from multisim_mcp.course_demo import (
        build_course_demo_spec,
        load_course_experiment_evidence,
        write_course_demo_bundle,
    )

    def read_evidence(path: str | None, label: str) -> dict[str, Any] | None:
        if not path:
            return None
        text = _read_bounded_utf8(path, label)

        def strict_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
            result: dict[str, Any] = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError(f"{label} contains duplicate field: {key}")
                result[key] = value
            return result

        try:
            payload = json.loads(
                text,
                object_pairs_hook=strict_object,
                parse_constant=lambda value: (_ for _ in ()).throw(
                    ValueError(f"non-finite number: {value}")
                ),
            )
        except (json.JSONDecodeError, RecursionError, TypeError, ValueError) as exc:
            raise ValueError(f"invalid {label} JSON: {exc}") from exc
        if not isinstance(payload, dict):
            raise ValueError(f"{label} JSON must contain one object")
        return payload

    netlist = (
        Path(args.netlist).expanduser().read_text(encoding="utf-8")
        if args.netlist
        else None
    )
    commands = (
        Path(args.commands).expanduser().read_text(encoding="utf-8")
        if args.commands
        else None
    )
    component_evidence = read_evidence(
        args.component_evidence, "course component evidence"
    )
    experiment_evidence = read_evidence(
        args.experiment_evidence, "course experiment evidence"
    )
    if args.run and experiment_evidence is not None:
        raise ValueError("--experiment-evidence cannot be combined with --run")
    result = write_course_demo_bundle(
        args.output,
        netlist=netlist,
        commands=commands,
        netlist_kind=args.netlist_kind,
        backend_note=args.backend_note,
        component_evidence=component_evidence,
        experiment_evidence=experiment_evidence,
        overwrite=args.overwrite,
    )
    if not args.run:
        return {"command": "course-demo", "success": True, **result}

    from multisim_mcp import server

    output_dir = Path(args.output).expanduser().resolve()
    experiment_output = (
        Path(args.experiment_output).expanduser().resolve()
        if args.experiment_output
        else output_dir / "experiment"
    )
    spec = build_course_demo_spec(netlist, commands)
    execution = server.run_verified_circuit_experiment(
        spec,
        str(experiment_output),
        timeout=args.timeout,
        max_points=args.max_points,
        overwrite=args.overwrite,
    )
    if execution.get("success"):
        experiment_evidence = load_course_experiment_evidence(experiment_output)
        result = write_course_demo_bundle(
            args.output,
            netlist=netlist,
            commands=commands,
            netlist_kind=args.netlist_kind,
            backend_note=args.backend_note,
            component_evidence=component_evidence,
            experiment_evidence=experiment_evidence,
            overwrite=True,
        )
    return {
        "command": "course-demo",
        "success": bool(execution.get("success")),
        **result,
        "experiment": _summarize_course_demo_experiment(execution),
    }


def _run_execute_handoff(args: argparse.Namespace) -> dict[str, Any]:
    """Validate and, only after explicit confirmation, execute a UI handoff."""
    from multisim_mcp.handoff_execution import (
        execute_handoff,
        load_handoff,
        submit_handoff,
        validate_handoff,
    )

    payload = load_handoff(args.handoff)
    handoff = validate_handoff(payload, args.root)
    overwrite_requested = bool(
        handoff.schematic.get("overwrite") or handoff.simulation.get("overwrite")
    )
    if overwrite_requested and not args.allow_overwrite:
        raise ValueError(
            "handoff requests overwrite; repeat with --allow-overwrite only after reviewing the target"
        )
    if args.submit and not args.confirm:
        raise ValueError("--submit requires --confirm")
    result: dict[str, Any] = {
        "command": "execute-handoff",
        "success": True,
        "mode": "execute" if args.confirm else "validate",
        "project_root": str(handoff.project_root),
        "output_dir": str(handoff.output_dir),
        "approval_identity": handoff.approval_identity,
        "simulation_started": False,
    }
    if not args.confirm:
        result["next_step"] = (
            "review the handoff and repeat with --confirm to execute schematic then simulation"
        )
        return result
    execution = (
        submit_handoff(
            handoff,
            allow_overwrite=bool(args.allow_overwrite),
            job_timeout=args.job_timeout,
            heartbeat_timeout=args.heartbeat_timeout,
        )
        if args.submit
        else execute_handoff(
            handoff,
            allow_overwrite=bool(args.allow_overwrite),
        )
    )
    result.update(execution)
    return result


def _run_behavioral_reference(args: argparse.Namespace) -> dict[str, Any]:
    """Run one explicit native-DFF-to-ngspice behavioral reference experiment."""
    netlist = _read_bounded_utf8(args.netlist, "behavioral-reference netlist")
    commands = _read_bounded_utf8(args.commands, "behavioral-reference commands")
    from multisim_mcp import server

    result = server.run_behavioral_reference(
        netlist,
        commands,
        output_dir=str(Path(args.output).expanduser().resolve()),
        timeout=args.timeout,
        max_points=args.max_points,
        overwrite=args.overwrite,
    )
    return {"command": "behavioral-reference", **result}


COMMANDS = {
    "course-demo": _run_course_demo,
    "behavioral-reference": _run_behavioral_reference,
    "execute-handoff": _run_execute_handoff,
}


def run(args: argparse.Namespace, json_output: bool) -> int:
    try:
        result = COMMANDS[args.command](args)
    except (OSError, RuntimeError, ValueError) as exc:
        if json_output:
            print(json.dumps(_cli_error(args.command, exc), ensure_ascii=False, indent=2))
        else:
            print(f"{args.command}: {exc}", file=sys.stderr)
        return 2

    if json_output:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.command == "course-demo":
        print(result["output_dir"])
        print(result["requirement_count"])
        if args.run:
            experiment = result.get("experiment", {})
            print(
                experiment.get("verification", {}).get(
                    "overall_status", "unverified"
                )
            )
            print(experiment.get("report", ""))
    elif args.command == "behavioral-reference":
        print("PASS" if result.get("success") else "FAIL")
        print(result.get("output_dir", ""))
        if result.get("raw"):
            print(result["raw"])
    else:
        print(result["mode"])
        print(result["output_dir"])
        if result.get("mode") == "validate":
            print(result["next_step"])
        else:
            print("succeeded" if result.get("success") else "failed")
            print(f"simulation_started={result.get('simulation_started', False)}")
            if result.get("stage") == "queue" and isinstance(result.get("job"), dict):
                print(result["job"].get("job_id", ""))
                print(result["job"].get("status_uri", ""))
    return 0 if result.get("success") else 1
