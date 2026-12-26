"""Platform-specific MCP connections to EDA software supplied by the host."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import os
from pathlib import Path
import sys
from typing import Any


PLATFORM_ENV = "MULTISIM_MCP_PLATFORM"
MULTISIM_GUIDANCE = (
    " For multi-frequency gain, phase or bandwidth use run_ac_sweep with acceptance."
    " For AC gain acceptance use run_ac_single_frequency on a private project copy with "
    "[input, output] voltage probes, target_gain (V/V), frequency (Hz) and tolerance_pct. "
    "For an isolated .ms14 copy or netlist + probe_net, use run_transient with a new output_dir "
    "for PNG, waveform and metrics. For a schematic image use get_circuit_image. "
    "For a transient on the current circuit "
    "use run_transient directly. Omit output_name only for an unambiguous probe. "
    "Prefer a compact result. Do not restart a timed-out simulation. "
    "On failure read the diagnostic and runtime_status yourself. File generation alone "
    "does not verify simulation. Report unavailable tools, preserve the user's circuit, "
    "never take desktop control, and require consent to change solvers."
)


def selected_platform(environment: Mapping[str, str] | None = None) -> str | None:
    source = os.environ if environment is None else environment
    value = source.get(PLATFORM_ENV, "all").strip().casefold()
    if value in ("", "all"):
        return None
    if value not in PLATFORM_PROFILES:
        raise ValueError(f"Unknown EDA platform {value!r}. Choose all or one of {', '.join(PLATFORM_PROFILES)}.")
    return value


def connection_name(platform: str | None) -> str:
    if platform is None:
        return "multisim"
    return "eda" if platform == "all" else f"eda-{platform}"


@dataclass(frozen=True)
class PlatformProfile:
    instructions: str
    tools: frozenset[str]
    probe: Callable[[], dict[str, Any]]
    runtime_variables: tuple[str, ...]

    @property
    def supports_experiments(self) -> bool:
        return "run_circuit_experiment" in self.tools


def _multisim_runtime() -> dict[str, Any]:
    from .cli_doctor import collect_doctor_report

    report = collect_doctor_report(connect=False)
    return {
        "available": report["automation_ready"],
        "full_workflow_ready": report["full_workflow_ready"],
        "activation_checked": report["activation_checked"],
        "support_summary": report["support_summary"],
        "checks": report["checks"],
    }


def _kicad_runtime() -> dict[str, Any]:
    from .kicad_backend import resolve_kicad_cli

    try:
        executable, version = resolve_kicad_cli()
    except FileNotFoundError as exc:
        return {"available": False, "reason": str(exc)}
    return {"available": True, "executable": str(executable), "version": version}


def _ngspice_runtime() -> dict[str, Any]:
    from .ngspice_backend import probe_ngspice

    return probe_ngspice()


def _ltspice_runtime() -> dict[str, Any]:
    from .ltspice_backend import LtspiceBackend
    version = LtspiceBackend().probe_version()
    return {"available": version is not None, "version": version}


def _gnucap_runtime() -> dict[str, Any]:
    from .gnucap_backend import GnucapBackend

    if not sys.platform.startswith("linux"):
        return {"available": False, "reason": "The GNUCAP backend supports Linux."}
    version = GnucapBackend().probe_version()
    return {"available": version is not None, "version": version}


_SHARED = frozenset({"runtime_status", "design_bridge_preamplifier", "compare_board_revisions"})
_EXPERIMENTS = _SHARED | {
    "lookup_component_mapping", "run_spice_netlist", "run_circuit_experiment",
    "run_verified_circuit_experiment", "register_experiment_artifacts",
    "list_experiment_artifacts", "read_experiment_artifact", "export_experiment_artifact",
    "get_experiment_summary", "measure_experiment", "verify_experiment_requirements",
    "read_virtual_multimeter", "analyze_bode_response", "analyze_logic_signals",
    "export_formal_experiment_report",
}

def _lceda_runtime() -> dict[str, Any]:
    from .lceda_rules import probe
    return probe()


PLATFORM_PROFILES = {
    "lceda-pro": PlatformProfile(
        "Review EasyEDA Pro project revisions, compare physical pins, trace manufacturing copper, and locate native ERC/DRC findings.",
        frozenset({"runtime_status", "compare_board_revisions"}), _lceda_runtime, ("MULTISIM_MCP_LCEDA_CLI",),
    ),
    "multisim": PlatformProfile(
        "Use the local NI Multisim COM worker to create editable schematics, run simulations and read experiment artifacts."
        + MULTISIM_GUIDANCE,
        _EXPERIMENTS | {
            "connect", "disconnect", "open_circuit", "new_circuit", "save_circuit", "circuit_info",
            "enum_components", "enum_inputs", "enum_outputs", "get_rlc_value", "set_rlc_value",
            "get_circuit_image", "report_netlist", "report_bom", "schematic_component_catalog",
            "create_schematic_from_netlist", "run_transient", "run_dc_operating_point",
            "run_ac_sweep", "run_ac_single_frequency", "set_output_request", "get_output_data",
            "set_input_data_sampled", "set_input_data_raw", "clear_input_data", "stop_simulation",
        },
        _multisim_runtime,
        ("MULTISIM_MCP_WORKER_PYTHON", "MULTISIM_MCP_TEMPLATE_DIR", "MULTISIM_MCP_EWD", "MULTISIM_MCP_EWE",
         "MULTISIM_MCP_TEMPLATE_AUTO_REPAIR", "MULTISIM_MCP_SAMPLES_ROOT", "MULTISIM_MCP_LICENSED_PACK",
         "MULTISIM_MCP_PACK_HOME"),
    ),
    "kicad": PlatformProfile(
        "Export editable KiCad projects and check their physical pins, ERC, BOM and PDF with the local KiCad CLI.",
        _SHARED | {"export_kicad_schematic", "lookup_component_mapping",
                   "generate_functional_board"},
        _kicad_runtime,
        ("MULTISIM_MCP_KICAD_CLI",),
    ),
    "ngspice": PlatformProfile(
        "Run SPICE simulations and complete circuit experiments with the local ngspice executable.",
        _EXPERIMENTS | {"component_adapter_catalog", "build_behavioral_reference", "run_behavioral_reference"},
        _ngspice_runtime,
        ("MULTISIM_MCP_NGSPICE",),
    ),
    "ltspice": PlatformProfile(
        "Run structured linear OP, DC and AC analyses with the local Windows LTspice batch solver.",
        _SHARED | {"run_spice_netlist"}, _ltspice_runtime, ("MULTISIM_MCP_LTSPICE",),
    ),
    "gnucap": PlatformProfile(
        "Run a structured linear DC operating point with the local Linux GNUCAP executable.",
        _SHARED | {"run_spice_netlist"},
        _gnucap_runtime,
        ("MULTISIM_MCP_GNUCAP", "GNUCAP_PLUGPATH"),
    ),
}


def platform_environment(platform: str, source: Mapping[str, str]) -> dict[str, str]:
    """Forward only the EDA runtime settings declared by selected profiles."""
    profiles = PLATFORM_PROFILES.values() if platform == "all" else (PLATFORM_PROFILES[platform],)
    return {key: source[key] for profile in profiles for key in profile.runtime_variables if source.get(key)}


def build_launch(
    platform: str | None,
    compact: bool,
    python_executable: str,
    worker_python: str | None,
    template_dir: str | None,
    work_dir: str | None,
    tool_profile: str | None,
    artifact_export_dir: str | None,
    runtime_environment: dict[str, str] | None = None,
) -> dict[str, Any]:
    from .tool_profiles import TOOL_PROFILES, TOOL_PROFILE_ENV

    if platform is not None and platform not in ("all", *PLATFORM_PROFILES):
        raise ValueError(f"unsupported EDA platform: {platform}")
    if tool_profile is not None and tool_profile not in TOOL_PROFILES:
        raise ValueError(f"unsupported tool profile: {tool_profile}")

    def normalize(value: str) -> str:
        return os.path.abspath(os.path.expanduser(value))

    runtime = runtime_environment or {}
    environment = platform_environment(platform or "all", runtime)
    if runtime.get("PYTHONPATH"):
        environment["PYTHONPATH"] = runtime["PYTHONPATH"]
    native = platform in (None, "all", "multisim")
    if platform:
        environment[PLATFORM_ENV] = platform
    if compact and native:
        environment["MULTISIM_MCP_COMPACT_TRANSIENT"] = "1"
    if native and worker_python:
        from .com_worker_client import WORKER_PYTHON_ENV

        environment[WORKER_PYTHON_ENV] = normalize(worker_python)
    if native and template_dir:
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
