"""Multisim MCP command-line entrypoint and client configuration helpers."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Sequence

from multisim_mcp import __version__, cli_capabilities, cli_doctor
from multisim_mcp.cli_common import SCHEMA_VERSION, _cli_error, _load_module
# Retain the Python diagnostics interface exposed by earlier CLI versions.
from multisim_mcp.cli_doctor import (
    LOCAL_PACK_SCHEMA_VERSION,
    REQUIRED_TEMPLATES,
    collect_doctor_report,
)
from multisim_mcp.command_defaults import (
    DEFAULT_APPROVAL_TTL_SECONDS,
    DEFAULT_SEARCH_PLAN_APPROVAL_TTL_SECONDS,
    DEFAULT_WORKBENCH_API_HOST,
    DEFAULT_WORKBENCH_API_PORT,
)
from multisim_mcp.tool_profiles import TOOL_PROFILE_ENV, TOOL_PROFILES


CLIENTS = ("claude-desktop", "codex", "deepseek-harness", "generic")
MODEL_PROVIDERS = ("deepseek", "openai", "ollama", "openai-compatible")
_SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_HARNESS_SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def _server_spec(
    python_executable: str,
    worker_python: str | None,
    template_dir: str | None,
    work_dir: str | None,
    tool_profile: str | None,
    artifact_export_dir: str | None,
) -> dict[str, Any]:
    def normalize(value: str) -> str:
        return os.path.abspath(os.path.expanduser(value))

    environment: dict[str, str] = {}
    if worker_python:
        from .com_worker_client import WORKER_PYTHON_ENV

        environment[WORKER_PYTHON_ENV] = normalize(worker_python)
    if template_dir:
        environment["MULTISIM_MCP_TEMPLATE_DIR"] = normalize(template_dir)
    if work_dir:
        resolved_work_dir = normalize(work_dir)
        if " " in resolved_work_dir:
            raise ValueError("work directory must not contain spaces")
        environment["MULTISIM_MCP_WORKDIR"] = resolved_work_dir
    if tool_profile:
        environment[TOOL_PROFILE_ENV] = tool_profile
    if artifact_export_dir:
        from .experiment_resources import ARTIFACT_EXPORT_DIR_ENV

        resolved_export_dir = Path(normalize(artifact_export_dir))
        if resolved_export_dir == Path(resolved_export_dir.anchor):
            raise ValueError("artifact export directory must not be a filesystem root")
        environment[ARTIFACT_EXPORT_DIR_ENV] = str(resolved_export_dir)
    result: dict[str, Any] = {
        "command": normalize(python_executable),
        "args": ["-m", "multisim_mcp.server"],
    }
    if environment:
        result["env"] = environment
    return result


def _toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _render_deepseek_harness_config(
    server_name: str, spec: dict[str, Any]
) -> str:
    """Render a Cordis insert patch for the official Harness MCP client."""
    if not _HARNESS_SERVER_NAME_RE.fullmatch(server_name):
        raise ValueError(
            "DeepSeek Harness server name must be 1-32 characters and contain "
            "only letters, digits, underscore, and hyphen"
        )

    # JSON string literals are valid YAML scalars and avoid path escaping bugs on
    # Windows. Keep this fragment dependency-free so it works in the 32-bit host.
    lines = [
        "- insert:",
        f"    - id: {_toml_string(f'mcp-{server_name}')}",
        '      name: "@deepseek-ai/dsh-mcp-client"',
        "      config:",
        f"        serverName: {_toml_string(server_name)}",
        '        transport: "stdio"',
        f"        command: {_toml_string(spec['command'])}",
        "        args:",
    ]
    lines.extend(f"          - {_toml_string(item)}" for item in spec["args"])
    if spec.get("env"):
        lines.append("        env:")
        lines.extend(
            f"          {key}: {_toml_string(value)}"
            for key, value in sorted(spec["env"].items())
        )
    lines.extend(
        [
            "        failOnStartupError: true",
            "        toolCallTimeoutMs: 120000",
            "        reconnect:",
            "          enabled: true",
            "          initialDelayMs: 500",
            "          maxDelayMs: 30000",
            "          maxAttempts: 10",
        ]
    )
    return "\n".join(lines) + "\n"


def render_client_config(
    client: str,
    server_name: str = "multisim",
    python_executable: str | None = None,
    worker_python: str | None = None,
    template_dir: str | None = None,
    work_dir: str | None = None,
    tool_profile: str | None = None,
    artifact_export_dir: str | None = None,
) -> str:
    """Render a copy-pasteable MCP client configuration fragment."""
    if client not in CLIENTS:
        raise ValueError(f"unsupported client: {client}")
    if not _SERVER_NAME_RE.fullmatch(server_name):
        raise ValueError(
            "server name may contain only letters, digits, dot, underscore, and hyphen"
        )
    if tool_profile is not None and tool_profile not in TOOL_PROFILES:
        raise ValueError(f"unsupported tool profile: {tool_profile}")
    spec = _server_spec(
        python_executable or sys.executable,
        worker_python,
        template_dir,
        work_dir,
        tool_profile,
        artifact_export_dir,
    )
    if client == "deepseek-harness":
        return _render_deepseek_harness_config(server_name, spec)
    if client == "codex":
        lines = [
            f"[mcp_servers.{server_name}]",
            f"command = {_toml_string(spec['command'])}",
            "args = [" + ", ".join(_toml_string(item) for item in spec["args"]) + "]",
        ]
        if spec.get("env"):
            lines.append("")
            lines.append(f"[mcp_servers.{server_name}.env]")
            lines.extend(
                f"{key} = {_toml_string(value)}"
                for key, value in sorted(spec["env"].items())
            )
        return "\n".join(lines) + "\n"
    payload: dict[str, Any]
    if client == "claude-desktop":
        payload = {"mcpServers": {server_name: spec}}
    else:
        payload = spec
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def _write_config(path: str, content: str, force: bool) -> Path:
    output = Path(path).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    mode = "w" if force else "x"
    try:
        with output.open(mode, encoding="utf-8", newline="\n") as handle:
            handle.write(content)
    except FileExistsError as exc:
        raise FileExistsError(
            f"output already exists; pass --force to replace it: {output}"
        ) from exc
    return output


def _run_server() -> None:
    _load_module("multisim_mcp.server").main()


def _patch_target_arguments(command: argparse.ArgumentParser) -> None:
    target = command.add_mutually_exclusive_group(required=True)
    target.add_argument(
        "--in-place",
        action="store_true",
        help="replace the approved CircuitDesign JSON in place",
    )
    target.add_argument(
        "--output",
        help="create a new CircuitDesign JSON and preserve the input",
    )
    command.add_argument(
        "--receipt", required=True, help="create a new immutable transaction receipt"
    )
    command.add_argument(
        "--regenerate-source-netlist",
        action="store_true",
        help=(
            "explicitly authorize safe source-netlist regeneration when the "
            "patch changes source-relevant fields"
        ),
    )
    command.add_argument(
        "--approval-store",
        help="private approval-record directory (defaults to per-user state)",
    )
    command.add_argument(
        "--json",
        dest="json_command",
        action="store_true",
        help="emit a stable JSON result envelope",
    )


def _patch_token_input_arguments(command: argparse.ArgumentParser) -> None:
    token = command.add_mutually_exclusive_group(required=True)
    token.add_argument(
        "--approval-token-file",
        help="read the one-time bearer token from a bounded ASCII file",
    )
    token.add_argument(
        "--approval-token-env",
        metavar="NAME",
        help="read the one-time bearer token from environment variable NAME",
    )


def _patch_verification_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--verification-plan",
        required=True,
        help="netlist-free JSON plan containing commands and explicit requirements",
    )
    command.add_argument(
        "--experiment-output",
        required=True,
        help="new directory for the complete candidate experiment evidence",
    )
    command.add_argument(
        "--workflow-manifest",
        required=True,
        help="new durable JSON manifest for the verified patch workflow",
    )
    command.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="Multisim experiment timeout in seconds (default: 120)",
    )
    command.add_argument(
        "--max-points",
        type=int,
        default=2000,
        help="maximum points exported by the experiment (default: 2000)",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="multisim-mcp",
        description="NI Multisim MCP server, diagnostics, and client configuration",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    parser.add_argument(
        "--json", dest="json_global", action="store_true", help="emit stable JSON"
    )
    subparsers = parser.add_subparsers(dest="command")

    subparsers.add_parser("serve", help="start the MCP stdio server")

    cli_capabilities.register_parser(subparsers)

    natural = subparsers.add_parser("natural-engineering", help="plan or execute a bounded natural-language RC design")
    source = natural.add_mutually_exclusive_group(required=True)
    source.add_argument("--text", help="natural-language RC requirements")
    source.add_argument("--input", help="UTF-8 text file containing requirements")
    natural.add_argument("--output", required=True, help="new evidence directory")
    natural.add_argument("--execute", action="store_true", help="generate native projects, simulate and select component values")
    natural.add_argument("--planner", choices=("rules", "model"), default="rules", help="use local rules or a configured model with original-requirement verification")
    natural.add_argument("--provider-config", help="model provider configuration file; requires --planner model")
    natural.add_argument("--provider", help="configured model provider ID; default is the active provider")
    natural.add_argument("--model-timeout", type=float, help="model request timeout in seconds, maximum 120; default 60")
    natural.add_argument("--json", dest="json_command", action="store_true")

    native_project = subparsers.add_parser(
        "native-project-run", help="preview or execute an engineering request on a new .ms14 copy",
    )
    native_project.add_argument("--request", required=True, help="structured engineering request JSON")
    native_project.add_argument("--source", required=True, help="existing .ms14 file")
    native_project.add_argument("--output", required=True, help="new evidence directory")
    native_project.add_argument("--set", dest="component_values", action="append", default=[], metavar="REF=VALUE")
    native_project.add_argument("--execute", action="store_true", help="run Multisim; default is read-only preview")
    native_project.add_argument("--json", dest="json_command", action="store_true")

    cli_doctor.register_parser(subparsers)

    inspect = subparsers.add_parser(
        "inspect-project",
        help="build a bounded read-only snapshot of manifest-backed project folders",
    )
    inspect.add_argument("--root", required=True, help="project/workspace directory")
    inspect.add_argument(
        "--max-entries",
        type=int,
        default=256,
        help="maximum manifest entries to inspect (default: 256)",
    )
    inspect.add_argument(
        "--max-depth",
        type=int,
        default=5,
        help="maximum child-directory depth (default: 5)",
    )
    inspect.add_argument(
        "--no-verify",
        action="store_true",
        help="load manifests without hashing their referenced artifacts",
    )
    inspect.add_argument(
        "--json",
        dest="json_command",
        action="store_true",
        help="emit a stable JSON result envelope",
    )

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

    workbench_api = subparsers.add_parser(
        "workbench-api",
        help="serve the loopback Workbench API (read-only unless --enable-writes is set)",
    )
    workbench_api.add_argument("--root", required=True, help="project/workspace directory")
    workbench_api.add_argument(
        "--host",
        default=DEFAULT_WORKBENCH_API_HOST,
        help="loopback bind host (default: 127.0.0.1)",
    )
    workbench_api.add_argument(
        "--port",
        type=int,
        default=DEFAULT_WORKBENCH_API_PORT,
        help="HTTP port (default: 8787; use 0 for an ephemeral test port)",
    )
    workbench_api.add_argument(
        "--max-entries",
        type=int,
        default=256,
        help="maximum manifest entries per snapshot (default: 256)",
    )
    workbench_api.add_argument(
        "--max-depth",
        type=int,
        default=5,
        help="maximum child-directory depth (default: 5)",
    )
    workbench_api.add_argument(
        "--no-verify",
        action="store_true",
        help="load manifests without hashing referenced artifacts",
    )
    workbench_api.add_argument(
        "--enable-writes",
        action="store_true",
        help="enable explicitly approved DesignPatch write/recovery routes",
    )

    workbench = subparsers.add_parser(
        "workbench",
        help="start the local Workbench UI and its loopback API with one command",
    )
    workbench.add_argument("--root", required=True, help="project/workspace directory")
    workbench.add_argument(
        "--ui-root",
        help=(
            "built Workbench dist directory (default: repository workbench/dist; "
            "run npm run build first)"
        ),
    )
    workbench.add_argument(
        "--host",
        default=DEFAULT_WORKBENCH_API_HOST,
        help="loopback bind host (default: 127.0.0.1)",
    )
    workbench.add_argument(
        "--port",
        type=int,
        default=DEFAULT_WORKBENCH_API_PORT,
        help="HTTP port (default: 8787; use 0 for an ephemeral test port)",
    )
    workbench.add_argument(
        "--max-entries",
        type=int,
        default=256,
        help="maximum manifest entries per snapshot (default: 256)",
    )
    workbench.add_argument(
        "--max-depth",
        type=int,
        default=5,
        help="maximum child-directory depth (default: 5)",
    )
    workbench.add_argument(
        "--no-verify",
        action="store_true",
        help="load manifests without hashing referenced artifacts",
    )
    workbench.add_argument(
        "--enable-writes",
        action="store_true",
        help="enable explicitly approved DesignPatch write/recovery routes",
    )
    workbench.add_argument(
        "--open",
        action="store_true",
        help="open the local Workbench URL in the system browser after startup",
    )
    workbench.add_argument(
        "--json",
        dest="json_command",
        action="store_true",
        help="emit one JSON startup envelope before serving",
    )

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

    deterministic_diagnosis = subparsers.add_parser(
        "diagnose-design",
        help="run deterministic read-only design and experiment-evidence diagnosis",
    )
    deterministic_diagnosis.add_argument(
        "--design", required=True, help="strict versioned CircuitDesign JSON file"
    )
    deterministic_diagnosis.add_argument(
        "--experiment",
        help="optional completed experiment directory bound to the same design",
    )
    deterministic_diagnosis.add_argument(
        "--failure",
        help="optional JSON object with code/type/stage/message from a failed simulation",
    )
    deterministic_diagnosis.add_argument(
        "--json",
        dest="json_command",
        action="store_true",
        help="emit a stable JSON result envelope",
    )

    optimize = subparsers.add_parser(
        "optimize-design",
        help=(
            "run budgeted explicit/E-series component optimization with optional "
            "stock and cost constraints"
        ),
    )
    optimize.add_argument(
        "--design", required=True, help="strict versioned CircuitDesign JSON file"
    )
    optimize.add_argument(
        "--spec", required=True, help="strict OptimizationSpec v1 JSON file"
    )
    optimize.add_argument(
        "--output", required=True, help="new auditable optimization directory"
    )
    optimize.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="timeout for each baseline/candidate experiment (default: 120)",
    )
    optimize.add_argument(
        "--max-points",
        type=int,
        default=2000,
        help="maximum exported points per experiment (default: 2000)",
    )
    optimize.add_argument(
        "--resume",
        action="store_true",
        help=(
            "resume a matching interrupted optimization directory; completed "
            "candidate evidence is verified and reused"
        ),
    )
    optimize.add_argument(
        "--json",
        dest="json_command",
        action="store_true",
        help="emit a stable JSON result envelope",
    )

    global_optimize = subparsers.add_parser(
        "global-optimize-design",
        help="run mixed topology/value multi-objective global optimization",
    )
    global_optimize.add_argument(
        "--design", required=True, help="strict versioned CircuitDesign JSON file"
    )
    global_optimize.add_argument(
        "--spec", required=True, help="strict GlobalOptimizationSpec v1 JSON file"
    )
    global_optimize.add_argument(
        "--output", required=True, help="new auditable global optimization directory"
    )
    global_optimize.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="timeout for each baseline/candidate experiment (default: 120)",
    )
    global_optimize.add_argument(
        "--max-points",
        type=int,
        default=2000,
        help="maximum exported points per experiment (default: 2000)",
    )
    global_optimize.add_argument(
        "--json",
        dest="json_command",
        action="store_true",
        help="emit a stable JSON result envelope",
    )

    autonomous = subparsers.add_parser(
        "autonomous-correct-design",
        help="run a bounded model-planned diagnose/simulate/select correction loop",
    )
    autonomous.add_argument(
        "--design", required=True, help="strict versioned CircuitDesign JSON file"
    )
    autonomous.add_argument(
        "--spec", required=True, help="strict AutonomousCorrectionSpec v1 JSON file"
    )
    autonomous.add_argument(
        "--output", required=True, help="new auditable autonomous correction directory"
    )
    autonomous.add_argument("--provider", help="provider ID (defaults to active_provider)")
    autonomous.add_argument(
        "--fallback",
        action="append",
        default=[],
        metavar="PROVIDER_ID",
        help="explicit fallback provider; repeat to define order",
    )
    autonomous.add_argument(
        "--allow-failover",
        action="store_true",
        help="authorize provider fallback for retryable model errors",
    )
    autonomous.add_argument("--config-path", help="provider config path")
    autonomous.add_argument("--model-timeout", type=float, default=60.0)
    autonomous.add_argument("--max-tokens", type=int)
    autonomous.add_argument("--temperature", type=float, default=0.1)
    autonomous.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="timeout for each candidate experiment (default: 120)",
    )
    autonomous.add_argument(
        "--max-points",
        type=int,
        default=2000,
        help="maximum exported points per experiment (default: 2000)",
    )
    autonomous.add_argument(
        "--json",
        dest="json_command",
        action="store_true",
        help="emit a stable JSON result envelope",
    )

    benchmark = subparsers.add_parser(
        "benchmark-suite",
        help="validate or run the standard RC/RLC/op-amp/BJT/power correction suite",
    )
    benchmark.add_argument(
        "--case",
        action="append",
        default=[],
        metavar="CASE_ID",
        help="select one benchmark case; repeat to select several",
    )
    benchmark.add_argument(
        "--run-real",
        action="store_true",
        help="execute experiment-backed searches on local Multisim",
    )
    benchmark.add_argument(
        "--output",
        help="new suite directory; required with --run-real",
    )
    benchmark.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="timeout for each real benchmark experiment (default: 120)",
    )
    benchmark.add_argument(
        "--max-points",
        type=int,
        default=2000,
        help="maximum exported points per real experiment (default: 2000)",
    )
    benchmark.add_argument(
        "--json",
        dest="json_command",
        action="store_true",
        help="emit a stable JSON result envelope",
    )

    compare = subparsers.add_parser(
        "compare-designs",
        help="run one verified experiment across complete CircuitDesign variants",
    )
    compare.add_argument(
        "--variant",
        action="append",
        required=True,
        metavar="ID=DESIGN_JSON",
        help="ordered variant identifier and strict CircuitDesign file; repeat 2-16 times",
    )
    compare.add_argument(
        "--spec", required=True, help="strict ComparisonSpec v1 JSON file"
    )
    compare.add_argument(
        "--output", required=True, help="new auditable comparison directory"
    )
    compare.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="timeout for each variant experiment (default: 120)",
    )
    compare.add_argument(
        "--max-points",
        type=int,
        default=2000,
        help="maximum exported points per experiment (default: 2000)",
    )
    compare.add_argument(
        "--json",
        dest="json_command",
        action="store_true",
        help="emit a stable JSON result envelope",
    )

    evaluate_patch = subparsers.add_parser(
        "evaluate-design-patch",
        help="retest an explicit in-memory patch against its unchanged baseline",
    )
    evaluate_patch.add_argument(
        "--design", required=True, help="strict versioned CircuitDesign JSON file"
    )
    evaluate_patch.add_argument(
        "--patch", required=True, help="strict DesignPatch JSON file"
    )
    evaluate_patch.add_argument(
        "--spec", required=True, help="strict PatchEvaluationSpec v1 JSON file"
    )
    evaluate_patch.add_argument(
        "--output", required=True, help="new auditable patch evaluation directory"
    )
    evaluate_patch.add_argument(
        "--regenerate-source-netlist",
        action="store_true",
        help="explicitly rebuild only the in-memory candidate's authoritative netlist",
    )
    evaluate_patch.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="timeout for each of the two experiments (default: 120)",
    )
    evaluate_patch.add_argument(
        "--max-points",
        type=int,
        default=2000,
        help="maximum exported points per experiment (default: 2000)",
    )
    evaluate_patch.add_argument(
        "--json",
        dest="json_command",
        action="store_true",
        help="emit a stable JSON result envelope",
    )

    patch_approve = subparsers.add_parser(
        "patch-approve",
        help="issue a short-lived one-time approval for one exact patch transaction",
    )
    patch_approve.add_argument(
        "--design", required=True, help="strict versioned CircuitDesign JSON file"
    )
    approval_source = patch_approve.add_mutually_exclusive_group(required=True)
    approval_source.add_argument("--patch", help="DesignPatch JSON to approve")
    approval_source.add_argument(
        "--revert-transaction",
        help="completed transaction receipt whose exact inverse should be approved",
    )
    _patch_target_arguments(patch_approve)
    patch_approve.add_argument(
        "--ttl-seconds",
        type=int,
        default=DEFAULT_APPROVAL_TTL_SECONDS,
        help="approval lifetime from 60 through 86400 seconds (default: 900)",
    )
    patch_approve.add_argument(
        "--token-output",
        required=True,
        help="create a private one-time token file; the token is never printed",
    )

    search_plan_approve = subparsers.add_parser(
        "search-plan-approve",
        help="issue a short-lived one-time approval for one exact bounded search draft",
    )
    search_plan_approve.add_argument(
        "--spec-draft", required=True, help="read-only, non-executable search-plan JSON draft"
    )
    search_plan_approve.add_argument(
        "--source-design", required=True, help="exact source design JSON used by the optimization"
    )
    search_plan_approve.add_argument(
        "--source-spec", required=True, help="exact source optimization specification JSON"
    )
    search_plan_approve.add_argument(
        "--entry-handle", required=True, help="opaque optimization-entry handle"
    )
    search_plan_approve.add_argument(
        "--optimization-id", required=True, help="optimization ID bound to the draft"
    )
    search_plan_approve.add_argument(
        "--optimization-kind",
        required=True,
        choices=("design-optimization", "global-optimization"),
        help="source optimization kind bound to the draft",
    )
    search_plan_approve.add_argument(
        "--exploration-budget", required=True, type=int, help="exact draft exploration budget"
    )
    search_plan_approve.add_argument(
        "--max-experiments", required=True, type=int, help="exact draft experiment cap"
    )
    search_plan_approve.add_argument(
        "--ttl-seconds",
        type=int,
        default=DEFAULT_SEARCH_PLAN_APPROVAL_TTL_SECONDS,
        help="approval lifetime from 60 through 86400 seconds (default: 900)",
    )
    search_plan_approve.add_argument(
        "--token-output",
        required=True,
        help="create a private one-time token file; the token is never printed",
    )
    search_plan_approve.add_argument(
        "--approval-store",
        help="private search approval-record directory (defaults to per-user state)",
    )
    search_plan_approve.add_argument(
        "--json", dest="json_command", action="store_true", help="emit a stable JSON result envelope"
    )

    search_plan_verify = subparsers.add_parser(
        "search-plan-verify",
        help="verify one search-plan approval without consuming or executing it",
    )
    search_plan_verify.add_argument(
        "--spec-draft", required=True, help="the exact read-only search-plan JSON draft"
    )
    search_plan_verify.add_argument(
        "--source-design", required=True, help="exact source design JSON used by the optimization"
    )
    search_plan_verify.add_argument(
        "--source-spec", required=True, help="exact source optimization specification JSON"
    )
    search_plan_verify.add_argument(
        "--entry-handle", required=True, help="opaque optimization-entry handle"
    )
    search_plan_verify.add_argument(
        "--optimization-id", required=True, help="optimization ID bound to the draft"
    )
    search_plan_verify.add_argument(
        "--optimization-kind",
        required=True,
        choices=("design-optimization", "global-optimization"),
    )
    search_plan_verify.add_argument(
        "--exploration-budget", required=True, type=int, help="exact draft exploration budget"
    )
    search_plan_verify.add_argument(
        "--max-experiments", required=True, type=int, help="exact draft experiment cap"
    )
    search_plan_token = search_plan_verify.add_mutually_exclusive_group(required=True)
    search_plan_token.add_argument(
        "--approval-token-file", help="read the one-time bearer token from a bounded ASCII file"
    )
    search_plan_token.add_argument(
        "--approval-token-env", metavar="NAME", help="read the bearer token from environment variable NAME"
    )
    search_plan_verify.add_argument(
        "--approval-store",
        help="private search approval-record directory (defaults to per-user state)",
    )
    search_plan_verify.add_argument(
        "--json", dest="json_command", action="store_true", help="emit a stable JSON result envelope"
    )

    search_plan_submit = subparsers.add_parser(
        "search-plan-submit",
        help="consume one exact search-plan approval and enqueue its bounded durable optimization",
    )
    search_plan_submit.add_argument(
        "--spec-draft", required=True, help="the exact read-only search-plan JSON draft"
    )
    search_plan_submit.add_argument(
        "--source-design", required=True, help="exact source design JSON used by the optimization"
    )
    search_plan_submit.add_argument(
        "--source-spec", required=True, help="exact source optimization specification JSON"
    )
    search_plan_submit.add_argument(
        "--entry-handle", required=True, help="opaque optimization-entry handle"
    )
    search_plan_submit.add_argument(
        "--optimization-id", required=True, help="optimization ID bound to the draft"
    )
    search_plan_submit.add_argument(
        "--optimization-kind",
        required=True,
        choices=("design-optimization", "global-optimization"),
        help="source optimization kind bound to the draft",
    )
    search_plan_submit.add_argument(
        "--exploration-budget", required=True, type=int, help="exact draft exploration budget"
    )
    search_plan_submit.add_argument(
        "--max-experiments", required=True, type=int, help="exact draft experiment cap"
    )
    search_plan_submit.add_argument(
        "--output", required=True, help="new durable optimization output directory"
    )
    search_plan_submit_token = search_plan_submit.add_mutually_exclusive_group(required=True)
    search_plan_submit_token.add_argument(
        "--approval-token-file", help="read the one-time bearer token from a bounded ASCII file"
    )
    search_plan_submit_token.add_argument(
        "--approval-token-env", metavar="NAME", help="read the bearer token from environment variable NAME"
    )
    search_plan_submit.add_argument(
        "--approval-store",
        help="private search approval-record directory (defaults to per-user state)",
    )
    search_plan_submit.add_argument(
        "--job-dir",
        help="durable job state directory (defaults to MULTISIM_MCP_JOB_DIR)",
    )
    search_plan_submit.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="timeout for each baseline/candidate experiment (default: 120)",
    )
    search_plan_submit.add_argument(
        "--max-points",
        type=int,
        default=2000,
        help="maximum exported points per experiment (default: 2000)",
    )
    search_plan_submit.add_argument(
        "--job-timeout",
        type=float,
        default=7200.0,
        help="maximum total job runtime in seconds (default: 7200)",
    )
    search_plan_submit.add_argument(
        "--heartbeat-timeout",
        type=float,
        default=180.0,
        help="worker heartbeat timeout in seconds (default: 180)",
    )
    search_plan_submit.add_argument(
        "--resume-existing",
        action="store_true",
        help="resume a matching interrupted output directory",
    )
    search_plan_submit.add_argument(
        "--json", dest="json_command", action="store_true", help="emit a stable JSON result envelope"
    )

    patch_apply = subparsers.add_parser(
        "patch-apply", help="atomically persist one exactly approved DesignPatch"
    )
    patch_apply.add_argument(
        "--design", required=True, help="strict versioned CircuitDesign JSON file"
    )
    patch_apply.add_argument("--patch", required=True, help="DesignPatch JSON file")
    _patch_target_arguments(patch_apply)
    _patch_token_input_arguments(patch_apply)

    patch_revert = subparsers.add_parser(
        "patch-revert", help="atomically apply a separately approved inverse patch"
    )
    patch_revert.add_argument(
        "--design", required=True, help="current CircuitDesign JSON file"
    )
    patch_revert.add_argument(
        "--transaction", required=True, help="transaction receipt to revert"
    )
    _patch_target_arguments(patch_revert)
    _patch_token_input_arguments(patch_revert)

    patch_recover = subparsers.add_parser(
        "patch-recover",
        help="verify and recover one abandoned durable patch transaction journal",
    )
    recovery_source = patch_recover.add_mutually_exclusive_group(required=True)
    recovery_source.add_argument(
        "--journal", help="exact hidden patch journal JSON file"
    )
    recovery_source.add_argument(
        "--target", help="target design path with exactly one adjacent journal"
    )
    patch_recover.add_argument(
        "--action",
        choices=("auto", "commit", "rollback"),
        default="auto",
        help=(
            "auto commits only a fully published transaction and otherwise "
            "rolls back (default: auto)"
        ),
    )
    patch_recover.add_argument(
        "--approval-store",
        help="must match the approval store recorded by the journal",
    )
    patch_recover.add_argument(
        "--json",
        dest="json_command",
        action="store_true",
        help="emit a stable JSON result envelope",
    )

    patch_verify_approve = subparsers.add_parser(
        "patch-verify-approve",
        help=(
            "approve one exact DesignPatch plus its Multisim verification "
            "and persistence contract"
        ),
    )
    patch_verify_approve.add_argument(
        "--design", required=True, help="strict versioned CircuitDesign JSON file"
    )
    patch_verify_approve.add_argument(
        "--patch", required=True, help="DesignPatch JSON file"
    )
    _patch_target_arguments(patch_verify_approve)
    _patch_verification_arguments(patch_verify_approve)
    patch_verify_approve.add_argument(
        "--ttl-seconds",
        type=int,
        default=DEFAULT_APPROVAL_TTL_SECONDS,
        help="approval lifetime from 60 through 86400 seconds (default: 900)",
    )
    patch_verify_approve.add_argument(
        "--token-output",
        required=True,
        help="create a private one-time token file; the token is never printed",
    )

    patch_verify_apply = subparsers.add_parser(
        "patch-verify-apply",
        help=(
            "simulate an approved in-memory candidate and persist it only "
            "when every requirement passes"
        ),
    )
    patch_verify_apply.add_argument(
        "--design", required=True, help="strict versioned CircuitDesign JSON file"
    )
    patch_verify_apply.add_argument(
        "--patch", required=True, help="DesignPatch JSON file"
    )
    _patch_target_arguments(patch_verify_apply)
    _patch_verification_arguments(patch_verify_apply)
    _patch_token_input_arguments(patch_verify_apply)

    patch_verify_recover = subparsers.add_parser(
        "patch-verify-recover",
        help="finalize or safely abort one interrupted verified patch workflow",
    )
    patch_verify_recover.add_argument(
        "--workflow-manifest",
        required=True,
        help="durable verified-patch workflow manifest",
    )
    patch_verify_recover.add_argument(
        "--json",
        dest="json_command",
        action="store_true",
        help="emit a stable JSON result envelope",
    )

    config = subparsers.add_parser(
        "config", help="generate an MCP client configuration fragment"
    )
    config.add_argument("--client", choices=CLIENTS, required=True)
    config.add_argument("--name", default="multisim", help="MCP server name")
    config.add_argument(
        "--python", default=sys.executable, help="MCP frontend Python executable"
    )

    configure = subparsers.add_parser(
        "configure",
        help="discover and safely configure a model provider for the local workbench",
    )
    mode = configure.add_mutually_exclusive_group()
    mode.add_argument(
        "--auto",
        action="store_true",
        help="discover complete settings from known environment variables (default)",
    )
    mode.add_argument(
        "--show", action="store_true", help="show the stored, secret-free config"
    )
    mode.add_argument("--provider", choices=MODEL_PROVIDERS)
    configure.add_argument(
        "--name", help="provider ID (defaults to the provider preset name)"
    )
    configure.add_argument("--base-url", help="OpenAI-compatible API base URL")
    configure.add_argument("--model", help="model ID")
    configure.add_argument(
        "--models-path", help="models endpoint path relative to the base URL"
    )
    credential = configure.add_mutually_exclusive_group()
    credential.add_argument(
        "--api-key-env",
        help="environment variable containing the API key; the value is never stored",
    )
    credential.add_argument(
        "--no-api-key",
        action="store_true",
        help="configure a provider that does not require authentication",
    )
    configure.add_argument(
        "--path", help="provider config path (defaults to the per-user config path)"
    )
    configure.add_argument(
        "--apply", action="store_true", help="atomically persist the previewed config"
    )
    configure.add_argument(
        "--replace",
        action="store_true",
        help="replace rather than merge an existing config (requires --apply)",
    )
    configure.add_argument(
        "--probe",
        nargs="?",
        const="*",
        metavar="PROVIDER_ID",
        help="connect to all providers, or only the optional provider ID",
    )
    configure.add_argument(
        "--timeout", type=float, default=5.0, help="probe timeout in seconds"
    )
    configure.add_argument(
        "--json",
        dest="json_command",
        action="store_true",
        help="emit a stable JSON result envelope",
    )

    model = subparsers.add_parser(
        "model",
        help="make one explicit, tool-free model request from stdin or a UTF-8 file",
    )
    model_input = model.add_mutually_exclusive_group(required=True)
    model_input.add_argument(
        "--stdin",
        action="store_true",
        help="read the user message from standard input",
    )
    model_input.add_argument("--input", help="read the user message from a UTF-8 file")
    model.add_argument("--system-file", help="optional UTF-8 system message file")
    model.add_argument("--provider", help="provider ID (defaults to active_provider)")
    model.add_argument(
        "--fallback",
        action="append",
        default=[],
        metavar="PROVIDER_ID",
        help="explicit fallback provider; repeat to define order",
    )
    model.add_argument(
        "--allow-failover",
        action="store_true",
        help="authorize fallback after retryable network, 408, 409, 429, or 5xx errors",
    )
    model.add_argument("--config-path", help="provider config path")
    model.add_argument("--max-tokens", type=int)
    model.add_argument("--temperature", type=float)
    model.add_argument("--timeout", type=float, default=60.0)
    model.add_argument(
        "--json",
        dest="json_command",
        action="store_true",
        help="emit a stable JSON result envelope",
    )

    diagnose = subparsers.add_parser(
        "model-diagnose",
        help=(
            "analyze one CircuitDesign through bounded read-only EDA tools, "
            "optionally with completed-experiment evidence"
        ),
    )
    diagnose_input = diagnose.add_mutually_exclusive_group(required=True)
    diagnose_input.add_argument(
        "--stdin",
        action="store_true",
        help="read the user analysis request from standard input",
    )
    diagnose_input.add_argument(
        "--input", help="read the user analysis request from a UTF-8 file"
    )
    diagnose_source = diagnose.add_mutually_exclusive_group(required=True)
    diagnose_source.add_argument(
        "--design", help="strict versioned CircuitDesign UTF-8 JSON file"
    )
    diagnose_source.add_argument(
        "--netlist",
        help="safe UTF-8 SPICE netlist to parse without executing",
    )
    diagnose.add_argument(
        "--system-file", help="optional additional UTF-8 analysis context file"
    )
    diagnose.add_argument(
        "--experiment-dir",
        help=(
            "attach bounded read-only evidence from one completed experiment "
            "directory; does not run Multisim"
        ),
    )
    diagnose.add_argument(
        "--enable-patch-preview",
        action="store_true",
        help=(
            "expose one in-memory DesignPatch preview tool; never writes, "
            "applies, simulates, or approves a patch"
        ),
    )
    diagnose.add_argument(
        "--provider", help="provider ID (defaults to active_provider)"
    )
    diagnose.add_argument(
        "--fallback",
        action="append",
        default=[],
        metavar="PROVIDER_ID",
        help="explicit fallback provider; repeat to define order",
    )
    diagnose.add_argument(
        "--allow-failover",
        action="store_true",
        help="authorize fallback after retryable network, 408, 409, 429, or 5xx errors",
    )
    diagnose.add_argument("--config-path", help="provider config path")
    diagnose.add_argument("--max-tokens", type=int)
    diagnose.add_argument("--temperature", type=float)
    diagnose.add_argument("--timeout", type=float, default=60.0)
    diagnose.add_argument("--max-rounds", type=int, default=8)
    diagnose.add_argument("--max-tool-calls", type=int, default=16)
    diagnose.add_argument(
        "--audit-output",
        help=(
            "write a privacy-bounded JSON audit without prompts, responses, "
            "reasoning, credentials, or full tool results"
        ),
    )
    diagnose.add_argument(
        "--audit-overwrite",
        action="store_true",
        help="replace an existing --audit-output file",
    )
    diagnose.add_argument(
        "--json",
        dest="json_command",
        action="store_true",
        help="emit a stable JSON result envelope without the full transcript",
    )
    config.add_argument(
        "--worker-python",
        help="32-bit Python executable (auto-discovered through py launcher by default)",
    )
    config.add_argument("--template-dir", help="local component template pack")
    config.add_argument(
        "--work-dir", help="space-free Multisim experiment work directory"
    )
    config.add_argument(
        "--tool-profile",
        choices=TOOL_PROFILES,
        help="limit tools/list to a task-oriented profile (default: full)",
    )
    config.add_argument(
        "--artifact-export-dir",
        help="approved root for export_experiment_artifact",
    )
    config.add_argument("--output", help="write the fragment to this file")
    config.add_argument(
        "--force", action="store_true", help="replace an existing output file"
    )
    config.add_argument(
        "--json",
        dest="json_command",
        action="store_true",
        help="emit a JSON result envelope",
    )

    harness_skills = subparsers.add_parser(
        "harness-skills",
        help="install the bundled DeepSeek Harness skills into a project",
    )
    harness_skills.add_argument(
        "--output",
        default=".dsh/skills",
        help="Harness skill discovery root (default: .dsh/skills)",
    )
    harness_skills.add_argument(
        "--force",
        action="store_true",
        help="replace existing copies of the five bundled skills",
    )
    harness_skills.add_argument(
        "--json",
        dest="json_command",
        action="store_true",
        help="emit a JSON result envelope",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if not arguments:
        _run_server()
        return 0
    parser = build_parser()
    args = parser.parse_args(arguments)
    json_output = bool(
        getattr(args, "json_global", False) or getattr(args, "json_command", False)
    )

    if args.command == "serve":
        _run_server()
        return 0
    if args.command is None:
        parser.print_help()
        return 2
    if args.command == "capabilities":
        return cli_capabilities.run(args, json_output)
    if args.command == "doctor":
        return cli_doctor.run(args, json_output)
    if args.command == "config":
        try:
            content = render_client_config(
                args.client,
                server_name=args.name,
                python_executable=args.python,
                worker_python=args.worker_python,
                template_dir=args.template_dir,
                work_dir=args.work_dir,
                tool_profile=args.tool_profile,
                artifact_export_dir=args.artifact_export_dir,
            )
            output = (
                _write_config(args.output, content, args.force) if args.output else None
            )
        except (OSError, ValueError) as exc:
            if json_output:
                print(
                    json.dumps(
                        {
                            **_cli_error("config", exc),
                        },
                        ensure_ascii=False,
                    )
                )
            else:
                parser.error(str(exc))
            return 2
        if json_output:
            print(
                json.dumps(
                    {
                        "schema_version": SCHEMA_VERSION,
                        "command": "config",
                        "success": True,
                        "client": args.client,
                        "server_name": args.name,
                        "output": str(output) if output else None,
                        "content": content,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        elif output:
            print(output)
        else:
            print(content, end="")
        return 0

    from multisim_mcp.cli_commands import run_workflow_command

    return run_workflow_command(args, json_output, parser)


if __name__ == "__main__":
    raise SystemExit(main())
