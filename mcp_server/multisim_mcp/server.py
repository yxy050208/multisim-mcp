"""MCP stdio entry point for Multisim."""

from __future__ import annotations

import asyncio
import contextlib
import csv
import functools
import json
import math
import os
import re
import shutil
import tempfile
import threading
import uuid
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from multisim_mcp.tool_payloads import compact_json_response, discovery_entry
from multisim_mcp import __version__
from multisim_mcp.api_contract import build_capabilities
from multisim_mcp.runtime_summary import compact_runtime_status
from multisim_mcp.engineering_capabilities import (
    component_mapping_capabilities,
    engineering_runtime_readiness,
    lookup_component_mapping as _lookup_component_mapping,
)
from multisim_mcp.experiment_resources import (
    ExperimentResourceIndex,
    ExperimentResult,
    VerifiedExperimentResult,
    export_artifact as export_registered_artifact,
    experiment_manifest,
    list_artifacts,
    read_artifact_page,
    read_binary_artifact,
    read_text_artifact,
    register_experiment,
    registered_experiment_root,
    summarize_experiment,
)
from multisim_mcp.component_adapters import (
    component_adapter_catalog as adapter_catalog,
    expand_component_adapters,
)
from multisim_mcp.formal_report import export_formal_reports
from multisim_mcp.virtual_instruments import bode_plotter, logic_analyzer, multimeter
from multisim_mcp.design_verification import (
    DesignRequirement,
    ExperimentSpec,
    MeasurementRequest,
    measure_many,
    validate_experiment_spec,
    validate_measurement_requests,
    verify_requirements,
)
from multisim_mcp.course_demo import (
    build_course_demo_manifest,
    build_course_demo_spec,
)
from multisim_mcp.backend_differential import compare_registered_experiments
from multisim_mcp.design_optimization import (
    DesignOptimizationService,
    evaluate_optimization_layout as evaluate_optimization_layout_directory,
    validate_optimization_spec,
)
from multisim_mcp.global_optimization import (
    GlobalDesignOptimizationService,
    validate_global_optimization_spec,
)
from multisim_mcp.autonomous_correction import (
    AutonomousDesignCorrectionService,
    ModelRepairPlanner,
    validate_autonomous_correction_spec,
)
from multisim_mcp.design_diagnosis import (
    DesignDiagnosisService,
    load_experiment_diagnosis_evidence,
)
from multisim_mcp.design_comparison import DesignVariantComparisonService
from multisim_mcp.design_patch_evaluation import DesignPatchEvaluationService
from multisim_mcp.design_patch_service import prepare_design_patch
from multisim_mcp.design_patch_application import DesignPatchApplicationService
from multisim_mcp.design_patch_transactions import (
    DEFAULT_APPROVAL_TTL_SECONDS,
    read_approval_token,
    write_approval_token,
)
from multisim_mcp.design_plans import (
    plan_design_options as build_design_plan_options,
    select_design_option as select_planned_design_option,
)
from multisim_mcp.requirement_contract import (
    apply_requirement_review_to_optimization_spec,
    review_design_requirements as build_requirement_review,
)
from multisim_mcp.design_binding import (
    build_existing_design_snapshot,
    enrich_snapshot_with_com_parameters,
    enrich_snapshot_with_native_metadata,
    bind_requirement_review_to_design as build_requirement_binding,
)
from multisim_mcp.native_sweep import (
    prepare_native_sweep,
    prepare_native_sweep_patch as build_native_sweep_patch,
    rank_native_sweep_results as rank_native_sweep_records,
    validate_native_sweep_patch_draft,
)
from multisim_mcp.preferred_values import parse_spice_scalar
from multisim_mcp.natural_engineering import parse_natural_request
from multisim_mcp.natural_rlc import parse_natural_rlc_request
from multisim_mcp.natural_opamp import parse_natural_opamp_request
from multisim_mcp.model_engineering import model_plan_engineering_request
from multisim_mcp.engineering_planner import (
    build_engineering_plan,
    select_multiboard_engineering_candidate as select_multiboard_candidate_plan,
)
from multisim_mcp.native_sweep_report import (
    compare_native_sweep_baseline as compare_native_sweep_records,
    export_native_sweep_report as write_native_sweep_report,
)
from multisim_mcp.native_multiboard_acceptance import (
    run_native_multiboard_acceptance as run_native_multiboard_acceptance_gate,
)
from multisim_mcp.native_metadata import extract_native_component_metadata
from multisim_mcp.design_specifications import (
    prepare_design_specification as build_design_specification,
)
from multisim_mcp.netlist_drafts import (
    prepare_netlist_draft as build_netlist_draft,
)
from multisim_mcp.component_resolution import (
    resolve_component_requirements as build_component_resolution,
)
from multisim_mcp.component_approvals import (
    approve_component_resolution as build_component_resolution_approval,
)
from multisim_mcp.executable_netlists import (
    MODEL_ROOT_ENV,
    compile_executable_netlist as build_executable_netlist,
)
from multisim_mcp.executable_approvals import (
    approve_executable_netlist as build_executable_netlist_approval,
    validate_executable_netlist_approval as validate_approved_executable_netlist,
)
from multisim_mcp.simulation_approvals import (
    approve_simulation_plan as build_simulation_plan_approval,
    build_experiment_approval_provenance,
    validate_simulation_plan_approval as validate_approved_simulation_plan,
)
from multisim_mcp.eda_backend import (
    BackendCompatibilityRequest,
    BackendExecution,
    SchematicRequest,
    SimulationRequest,
)
from multisim_mcp.eda_core import CircuitComponent, CircuitDesign
from multisim_mcp.model_provider import ModelProviderRegistry
from multisim_mcp.provider_config import read_provider_config
from multisim_mcp.eda_service import BackendCompatibilityError, EdaApplicationService
from multisim_mcp.experiment_sweep import plan_experiment_sweep as expand_sweep
from multisim_mcp.experiment_service import (
    ExperimentApplicationService,
    ExperimentRequest,
)
from multisim_mcp.experiment_pipeline import MultisimExperimentPipeline
from multisim_mcp.digital_observation import build_digital_observation_evidence
from multisim_mcp.behavioral_reference import build_behavioral_reference_netlist
from multisim_mcp.com_worker_client import (
    MultisimWorkerProcess,
    WorkerMs14Codec,
    WorkerMultisimClient,
    worker_runtime_diagnostics,
)
from multisim_mcp.multisim_catalog import NATIVE_OPAMP_MODELS
from multisim_mcp.native_diagnostics import describe, error_diagnostic, support_summary
from multisim_mcp.multisim_backend import MultisimBackend
from multisim_mcp.ngspice_backend import NgspiceBackend, cancellable_process_runner
from multisim_mcp.gnucap_backend import GnucapBackend
from multisim_mcp.lceda_backend import LcedaReviewBackend
from multisim_mcp.ltspice_backend import LtspiceBackend
from multisim_mcp.kicad_backend import KiCadBackend
from multisim_mcp.platform_profiles import MULTISIM_GUIDANCE, PLATFORM_PROFILES, connection_name, selected_platform
from multisim_mcp import component_placement
from multisim_mcp.backend_selection import (
    EXPERIMENT_BACKEND_ENV,
    selected_experiment_backend,
)
from multisim_mcp.portable_schematic import render_portable_schematic
from multisim_mcp.job_engine import (
    ExperimentJobManager,
    JobSubmission,
    output_lease,
)
from multisim_mcp.safety import (
    UNSAFE_COMMANDS_ENV,
    unsafe_commands_enabled,
    validate_analysis_commands,
    validate_spice_netlist,
)
from multisim_mcp.schematic_builder import (
    COMPONENT_DEFINITIONS,
    build_schematic,
    parse_netlist,
    template_completeness,
    template_status,
    template_search_paths,
)
from multisim_mcp.topology_validation import (
    compare_pin_connections,
    compare_roundtrip_topology,
    source_port_net_map,
)
from multisim_mcp.simulation_netlist import prepare_simulation_netlist
from multisim_mcp.spice_raw import parse_raw, summarize_columns, write_csv
from multisim_mcp.spice_adapter import circuit_design_from_spice, circuit_design_to_spice
from multisim_mcp.spice_provenance import (
    audit_spice_compatibility as build_spice_compatibility_audit,
)
from multisim_mcp.sweep_resources import (
    read_sweep_summary,
    read_sweep_text,
    register_sweep,
    sweep_id_for_output_dir,
)
from multisim_mcp.tool_discovery import DISCOVERY_ENV, ToolWindow, enabled as discovery_enabled
from multisim_mcp.tool_profiles import (
    PROFILE_TOOL_NAMES,
    selected_tool_profile,
    tool_enabled,
    tool_profile_status,
)
from multisim_mcp.workspace_manifest import (
    DIRECTORY_MANIFEST_NAME,
    write_directory_manifest,
)


_WORKER_EXECUTOR = ThreadPoolExecutor(
    max_workers=1,
    thread_name_prefix="multisim-worker",
)
_SUBMISSION_LOCK = threading.RLock()
_PENDING_CALLS = 0
_MAX_PENDING_CALLS = 16
_BINDING_PENDING = False
_CHANGES_BINDING = frozenset({
    "connect", "disconnect", "open_circuit", "new_circuit", "save_circuit",
    "create_schematic_from_netlist", "apply_native_sweep_patch_to_copy", "do_command_line",
})
_STATEFUL = _CHANGES_BINDING | {
    "run_transient", "run_dc_operating_point", "run_ac_sweep", "run_ac_single_frequency",
    "run_native_parameter_sweep", "stop_simulation", "set_input_data_sampled",
    "set_input_data_raw", "clear_input_data", "set_output_request", "set_rlc_value",
}


def _call_finished(_future: Any, *, binding: bool) -> None:
    global _PENDING_CALLS, _BINDING_PENDING
    with _SUBMISSION_LOCK:
        _PENDING_CALLS -= 1
        if binding:
            _BINDING_PENDING = False


_TOOL_PROFILE = selected_tool_profile()
_PLATFORM_ID = selected_platform()
_PLATFORM = PLATFORM_PROFILES.get(_PLATFORM_ID)
_ALLOWED = PROFILE_TOOL_NAMES[_TOOL_PROFILE]
_WINDOW = ToolWindow(_ALLOWED & _PLATFORM.tools if _PLATFORM else _ALLOWED,
                     discovery_enabled(os.getenv(DISCOVERY_ENV)))
_DEFAULT_SPICE_BACKEND = _PLATFORM_ID if _PLATFORM and "run_spice_netlist" in _PLATFORM.tools else "multisim"


# Preserve deliberate tool errors so clients receive the actionable message
# instead of the generic MCP ``UnexpectedToolError`` surface.
_EXPECTED_TOOL_ERRORS: tuple[type[BaseException], ...] = (
    OSError,
    RuntimeError,
    TimeoutError,
    InterruptedError,
    ValueError,
)


def _tool_error(exc: BaseException) -> ToolError:
    info = error_diagnostic(exc)
    return ToolError(describe(info) if info else str(exc) or type(exc).__name__)


def _wrap_with_tool_error_reporting(function: Any) -> Any:
    @functools.wraps(function)
    def with_tool_error_reporting(*args: Any, **kwargs: Any) -> Any:
        try:
            return function(*args, **kwargs)
        except _EXPECTED_TOOL_ERRORS as exc:
            raise _tool_error(exc) from exc

    return with_tool_error_reporting


def _invoke_tool_on_worker_thread(function: Any, args: tuple, kwargs: dict) -> Any:
    """Keep blocking, stateful worker calls off the MCP event loop."""
    return function(*args, **kwargs)


class MultisimMCPServer(MCPServer):
    """MCPServer that serializes calls to the isolated Multisim worker."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._deferred: dict[str, Callable[[], Any]] = {}
        super().__init__(*args, **kwargs)

    def register_visible(self, names: list[str]) -> None:
        """Compile validated schemas only for pages selected on this stdio connection."""
        for name in names:
            if name in _WINDOW.visible and name in self._deferred:
                self._deferred[name]()
                del self._deferred[name]

    def resource(self, uri: str, **kwargs: Any) -> Any:
        if _PLATFORM and not (_PLATFORM.supports_experiments and uri.startswith("multisim://experiments/")):
            return lambda function: function
        return super().resource(uri, **kwargs)

    def prompt(self, *args: Any, **kwargs: Any) -> Any:
        if _PLATFORM:
            return lambda function: function
        return super().prompt(*args, **kwargs)

    async def run_stdio_async(self) -> None:
        if not _WINDOW.active:
            return await super().run_stdio_async()
        # Legacy MCP needs listChanged explicitly advertised at initialization.
        from mcp.server.lowlevel.server import NotificationOptions
        from mcp.server.stdio import stdio_server

        options = self._lowlevel_server.create_initialization_options(
            notification_options=NotificationOptions(tools_changed=True))
        async with stdio_server() as (reader, writer):
            await self._lowlevel_server.run(reader, writer, options)

    async def call_tool(self, name: str, arguments: dict[str, Any],
                        context: Context | None = None) -> Any:
        if _WINDOW.active and name not in _WINDOW.visible:
            raise ToolError("Tool unavailable. Use discover_tools and refresh tools/list.")
        result = await super().call_tool(name, arguments, context)
        if (arguments.get("compact") is False or arguments.get("include_aligned_frames")
                or name in {"get_output_data", "read_experiment_artifact"}
                or (name not in _WINDOW.allowed and name != "discover_tools")):
            return result
        return compact_json_response(result)

    async def list_tools(self) -> list[Any]:
        """List tools with schemas normalized for the DSH registration subset."""
        tools = await super().list_tools()
        return [
            discovery_entry(tool)
            for tool in tools if not _WINDOW.active or tool.name in _WINDOW.visible
        ]

    def tool(self, *decorator_args: Any, **decorator_kwargs: Any) -> Any:
        com_serialized = bool(decorator_kwargs.pop("com_serialized", True))
        register = super().tool(*decorator_args, **decorator_kwargs)

        def decorator(function: Any) -> Any:
            name = function.__name__
            if not tool_enabled(name, _TOOL_PROFILE) or (_PLATFORM and name not in _PLATFORM.tools):
                # Keep the original callable available to internal code and unit
                # tests while omitting it from MCP tools/list for this process.
                return function
            reporting = _wrap_with_tool_error_reporting(function)

            def publish(handler: Any) -> None:
                if _WINDOW.active and name not in _WINDOW.visible:
                    self._deferred[name] = functools.partial(register, handler)
                else:
                    register(handler)

            if not com_serialized:
                publish(reporting)
                return function

            @functools.wraps(reporting)
            async def serialized(*args: Any, **kwargs: Any) -> Any:
                loop = asyncio.get_running_loop()
                invoke = functools.partial(
                    _invoke_tool_on_worker_thread,
                    reporting,
                    args,
                    kwargs,
                )
                global _PENDING_CALLS, _BINDING_PENDING
                with _SUBMISSION_LOCK:
                    # Never queue writes across a project change, even after
                    # cancellation of the client that requested the switch.
                    if (_BINDING_PENDING or _PENDING_CALLS >= _MAX_PENDING_CALLS
                            or (_PENDING_CALLS and name in _STATEFUL)):
                        raise ToolError("后台任务忙，本次请求未提交。Worker busy. Request not queued.")
                    binding = name in _CHANGES_BINDING
                    pending = _WORKER_EXECUTOR.submit(invoke)
                    _PENDING_CALLS += 1
                    _BINDING_PENDING = binding
                    # A cancelled client must not unlock an active COM operation.
                    pending.add_done_callback(functools.partial(_call_finished, binding=binding))
                return await asyncio.wrap_future(pending, loop=loop)

            publish(serialized)
            # Direct imports and unit tests retain the original synchronous API.
            return function

        return decorator


mcp = MultisimMCPServer(
    connection_name(_PLATFORM_ID),
    title="EDA-mcp",
    version=__version__,
    instructions=(
        "Use discover_tools with a task or tool name, then refresh tools/list. "
        "Each successful search replaces the previous page. Never take desktop control."
        + (MULTISIM_GUIDANCE if _PLATFORM_ID in (None, "multisim") else "")
    ) if _WINDOW.active else _PLATFORM.instructions if _PLATFORM else (
        "Design and review circuits across EDA platforms. Use compare_board_revisions for board, ERC and DRC review. "
        "Generate editable Multisim circuits, run validated experiments, and "
        "read completed experiment artifacts through multisim:// resources. "
        "Use submit_circuit_experiment for resilient long runs and "
        "run_verified_circuit_experiment for explicit design verdicts. Preview "
        "batch work with plan_experiment_sweep, then submit_experiment_sweep. "
        "Use optimize_design for short bounded explicit/E-series value searches, "
        "or submit_design_optimization for durable candidate-level recovery; "
        "optional stock/cost constraints are supported and no selected patch is "
        "persisted automatically. "
        "Use compare_design_variants to rank complete designs under one verified "
        "experiment contract without modifying any source design. "
        "Use diagnose_design for deterministic read-only topology, requirement, "
        "convergence, and evidence-backed bias/saturation findings. "
        "Use evaluate_design_patch to retest an explicit reversible patch against "
        "the baseline without modifying or automatically adopting the design. "
        "In full profile, use approve_design_patch and the file-backed "
        "approval_token_file adapters for explicit patch persistence; use "
        "approve_verified_design_patch and apply_verified_design_patch to run "
        "the bound experiment before committing, and recover_* only for a "
        "journal-checked interrupted workflow. "
        "Use global_optimize_design for bounded mixed topology/value Pareto "
        "search, or autonomous_correct_design for model-proposed repairs that "
        "must compile and pass real experiment gates; neither persists a patch. "
        "Use component_adapter_catalog for portable @KIND models; completed "
        "experiments include bilingual HTML/PDF and data-backed instruments."
        " Use build_course_waveform_demo to obtain the bounded five-channel "
        "course-design contract before connecting a native 555/74LS74/LM324 "
        "schematic."
        " Use audit_spice_compatibility before a run when dialect/model provenance "
        "matters; completed experiments retain source/executed-netlist hashes and "
        "solver evidence for compare_experiment_backends."
        + MULTISIM_GUIDANCE
    ),
)
if _WINDOW.active:
    # A stdio process has one client. Register the async helper outside the COM queue.
    @MCPServer.tool(mcp)
    async def discover_tools(ctx: Context, query: str, offset: int = 0) -> dict:
        """Load up to six tools. Search by name, keyword, 仿真, 截图 or * for all pages."""
        from mcp_types.version import MODERN_PROTOCOL_VERSIONS

        try:
            result = _WINDOW.search(query, offset)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
        # Complete registration synchronously before notifying a client that
        # may immediately call the selected tool without another tools/list.
        mcp.register_visible(result["tools"])
        if result["changed"]:
            if ctx.protocol_version in MODERN_PROTOCOL_VERSIONS:
                await ctx.notify_tools_changed()
            else:
                await ctx.session.send_tool_list_changed()
        return result


_MULTISIM_WORKER = MultisimWorkerProcess()
client = WorkerMultisimClient(_MULTISIM_WORKER)
codec = WorkerMs14Codec(_MULTISIM_WORKER)
_JOB_MANAGER: ExperimentJobManager | None = None
_JOB_MANAGER_LOCK = threading.Lock()


def _job_manager() -> ExperimentJobManager:
    """Create the durable scheduler lazily, keeping introspection side-effect free."""
    global _JOB_MANAGER
    with _JOB_MANAGER_LOCK:
        if _JOB_MANAGER is None:
            _JOB_MANAGER = ExperimentJobManager()
        return _JOB_MANAGER


@mcp.resource(
    "multisim://experiments/{experiment_id}/manifest",
    name="experiment_manifest",
    title="Experiment manifest",
    description="Hashes, sizes, and resource links for a completed experiment.",
    mime_type="application/json",
)
def experiment_manifest_resource(experiment_id: str) -> dict[str, object]:
    return experiment_manifest(experiment_id)


@mcp.resource(
    "multisim://experiments/{experiment_id}/report",
    name="experiment_report",
    title="Experiment report",
    description="Markdown report generated for a completed experiment.",
    mime_type="text/markdown",
)
def experiment_report_resource(experiment_id: str) -> str:
    return read_text_artifact(experiment_id, "report")


@mcp.resource(
    "multisim://experiments/{experiment_id}/schematic",
    name="experiment_schematic",
    title="Experiment schematic",
    description="PNG schematic exported from Multisim.",
    mime_type="image/png",
)
def experiment_schematic_resource(experiment_id: str) -> bytes:
    return read_binary_artifact(experiment_id, "schematic")


@mcp.resource(
    "multisim://experiments/{experiment_id}/data",
    name="experiment_data",
    title="Experiment data",
    description="CSV data exported from the Multisim analysis.",
    mime_type="text/csv",
)
def experiment_data_resource(experiment_id: str) -> str:
    return read_text_artifact(experiment_id, "data")


@mcp.resource(
    "multisim://experiments/{experiment_id}/plot",
    name="experiment_plot",
    title="Experiment plot",
    description="SVG waveform plot generated from the experiment data.",
    mime_type="image/svg+xml",
)
def experiment_plot_resource(experiment_id: str) -> str:
    return read_text_artifact(experiment_id, "plot")


@mcp.resource(
    "multisim://experiments/{experiment_id}/netlist",
    name="experiment_netlist",
    title="Experiment netlist",
    description="Validated SPICE netlist used for the experiment.",
    mime_type="text/x-spice",
)
def experiment_netlist_resource(experiment_id: str) -> str:
    return read_text_artifact(experiment_id, "netlist")


@mcp.resource(
    "multisim://experiments/{experiment_id}/circuit",
    name="experiment_circuit",
    title="Editable Multisim circuit",
    description="Binary .ms14 design generated for the experiment.",
    mime_type="application/octet-stream",
)
def experiment_circuit_resource(experiment_id: str) -> bytes:
    return read_binary_artifact(experiment_id, "circuit")


@mcp.resource(
    "multisim://experiments/{experiment_id}/raw",
    name="experiment_raw_data",
    title="Raw simulation data",
    description="Raw analysis output emitted by Multisim.",
    mime_type="application/octet-stream",
)
def experiment_raw_resource(experiment_id: str) -> bytes:
    return read_binary_artifact(experiment_id, "raw")


@mcp.resource(
    "multisim://experiments/{experiment_id}/commands",
    name="experiment_commands",
    title="Experiment commands",
    description="Validated Multisim command sequence used for the experiment.",
    mime_type="text/plain",
)
def experiment_commands_resource(experiment_id: str) -> str:
    return read_text_artifact(experiment_id, "commands")


@mcp.resource(
    "multisim://experiments/{experiment_id}/log",
    name="experiment_log",
    title="Experiment log",
    description="Multisim command-engine log for the experiment.",
    mime_type="text/plain",
)
def experiment_log_resource(experiment_id: str) -> str:
    return read_text_artifact(experiment_id, "log")


@mcp.resource(
    "multisim://experiments/{experiment_id}/spice-compatibility",
    name="experiment_spice_compatibility",
    title="SPICE compatibility and model provenance",
    description=(
        "Machine-readable SPICE dialect, model hash/license, backend risk, and "
        "solver-version evidence."
    ),
    mime_type="application/json",
)
def experiment_spice_compatibility_resource(experiment_id: str) -> str:
    return read_text_artifact(experiment_id, "spice_compatibility")


@mcp.resource(
    "multisim://experiments/{experiment_id}/verification",
    name="experiment_verification",
    title="Design verification results",
    description="Machine-readable PASS, FAIL, and unverified requirement verdicts.",
    mime_type="application/json",
)
def experiment_verification_resource(experiment_id: str) -> str:
    return read_text_artifact(experiment_id, "verification")


@mcp.resource(
    "multisim://experiments/{experiment_id}/formal-html-zh",
    name="experiment_formal_html_zh",
    title="中文正式实验报告 / Formal report in Chinese",
    description="Self-contained Chinese HTML report.",
    mime_type="text/html",
)
def experiment_formal_html_zh_resource(experiment_id: str) -> str:
    return read_text_artifact(experiment_id, "formal_html_zh")


@mcp.resource(
    "multisim://experiments/{experiment_id}/formal-html-en",
    name="experiment_formal_html_en",
    title="English formal experiment report",
    description="Self-contained English HTML report.",
    mime_type="text/html",
)
def experiment_formal_html_en_resource(experiment_id: str) -> str:
    return read_text_artifact(experiment_id, "formal_html_en")


@mcp.resource(
    "multisim://experiments/{experiment_id}/formal-pdf-zh",
    name="experiment_formal_pdf_zh",
    title="中文 PDF 实验报告 / Chinese PDF report",
    description="Portable Chinese PDF report.",
    mime_type="application/pdf",
)
def experiment_formal_pdf_zh_resource(experiment_id: str) -> bytes:
    return read_binary_artifact(experiment_id, "formal_pdf_zh")


@mcp.resource(
    "multisim://experiments/{experiment_id}/formal-pdf-en",
    name="experiment_formal_pdf_en",
    title="English PDF experiment report",
    description="Portable English PDF report.",
    mime_type="application/pdf",
)
def experiment_formal_pdf_en_resource(experiment_id: str) -> bytes:
    return read_binary_artifact(experiment_id, "formal_pdf_en")


@mcp.resource(
    "multisim://experiments/{experiment_id}/reproducibility-manifest",
    name="experiment_reproducibility_manifest",
    title="Reproducibility manifest",
    description="Portable manifest with SHA-256 hashes and reproduction inputs.",
    mime_type="application/json",
)
def experiment_reproducibility_manifest_resource(experiment_id: str) -> str:
    return read_text_artifact(experiment_id, "reproducibility_manifest")


@mcp.resource(
    "multisim://sweeps/{sweep_id}/summary",
    name="experiment_sweep_summary",
    title="Experiment sweep summary",
    description="Sweep plan, variables, measurements, and per-run status.",
    mime_type="application/json",
)
def experiment_sweep_summary_resource(sweep_id: str) -> dict[str, Any]:
    return read_sweep_summary(sweep_id)


@mcp.resource(
    "multisim://sweeps/{sweep_id}/data",
    name="experiment_sweep_data",
    title="Experiment sweep data",
    description="Flat CSV table of sweep variables and measured metrics.",
    mime_type="text/csv",
)
def experiment_sweep_data_resource(sweep_id: str) -> str:
    return read_sweep_text(sweep_id, "data")


@mcp.resource(
    "multisim://jobs/{job_id}",
    name="experiment_job_status",
    title="Experiment job status",
    description="Durable state, progress, diagnostics, and result of an experiment job.",
    mime_type="application/json",
)
def experiment_job_status_resource(job_id: str) -> dict[str, object]:
    return _job_manager().get(job_id)


def _prompt_instructions(zh: str, en: str, language: str) -> str:
    selected = language.strip().lower()
    if selected in {"zh", "zh-cn", "chinese", "中文"}:
        return zh
    if selected in {"en", "english", "英文"}:
        return en
    raise ValueError("language must be zh or en")


@mcp.prompt(
    name="create_circuit_experiment",
    title="创建 Multisim 电路实验 / Create circuit experiment",
)
def create_circuit_experiment_prompt(
    requirements: str,
    output_dir: str,
    language: str = "zh",
) -> str:
    """Turn user requirements into the complete Multisim experiment workflow."""
    return _prompt_instructions(
        (
            "根据以下实验要求设计一个安全、可复现的 SPICE 网表，然后调用 "
            "run_circuit_experiment。先说明器件选择、分析类型和测量节点；成功后读取返回的 "
            "manifest、report、schematic、data 和 plot Resources，并核对理论值与仿真值。\n\n"
            f"实验要求：{requirements}\n输出目录：{output_dir}"
        ),
        (
            "Design a safe, reproducible SPICE netlist for the requirements below, then "
            "call run_circuit_experiment. Explain the component choices, analysis type, "
            "and measurement nodes first. After success, read the returned manifest, "
            "report, schematic, data, and plot resources and compare theory with simulation.\n\n"
            f"Requirements: {requirements}\nOutput directory: {output_dir}"
        ),
        language,
    )


@mcp.prompt(name="debug_circuit", title="调试 Multisim 电路 / Debug circuit")
def debug_circuit_prompt(
    problem: str,
    netlist: str = "",
    language: str = "zh",
) -> str:
    """Guide a reproducible diagnosis of a circuit or simulation failure."""
    return _prompt_instructions(
        (
            "诊断下面的 Multisim 电路问题。先检查网表语法、接地、节点连通性、模型、分析命令和量纲，"
            "再使用最小修改修复。不要启用不安全命令。若需要重新实验，调用 run_circuit_experiment "
            "并用 Resources 比较修复前后的数据。\n\n"
            f"问题：{problem}\n网表：\n{netlist or '(未提供)'}"
        ),
        (
            "Diagnose the Multisim circuit problem below. Check netlist syntax, ground, "
            "connectivity, models, analysis commands, and units before making the smallest "
            "safe correction. Do not enable unsafe commands. If a rerun is needed, call "
            "run_circuit_experiment and compare artifacts through Resources.\n\n"
            f"Problem: {problem}\nNetlist:\n{netlist or '(not provided)'}"
        ),
        language,
    )


@mcp.prompt(
    name="compare_simulation_results",
    title="比较实验结果 / Compare experiments",
)
def compare_simulation_results_prompt(
    first_experiment_id: str,
    second_experiment_id: str,
    language: str = "zh",
) -> str:
    """Compare two registered experiment artifact sets."""
    return _prompt_instructions(
        (
            "读取下面两个实验的 manifest、report、data 和 plot Resources。比较电路、分析设置、"
            "采样点、关键测量值和误差；指出变化原因，并给出表格化结论。\n\n"
            f"实验 A：{first_experiment_id}\n实验 B：{second_experiment_id}"
        ),
        (
            "Read the manifest, report, data, and plot resources for both experiments. "
            "Compare circuits, analysis settings, sample counts, key measurements, and "
            "errors; explain the causes and finish with a compact table.\n\n"
            f"Experiment A: {first_experiment_id}\nExperiment B: {second_experiment_id}"
        ),
        language,
    )


@mcp.prompt(name="write_lab_report", title="撰写实验报告 / Write lab report")
def write_lab_report_prompt(
    experiment_id: str,
    requirements: str = "",
    language: str = "zh",
) -> str:
    """Create a polished report from registered experiment resources."""
    return _prompt_instructions(
        (
            "读取该实验的 manifest、report、schematic、data、plot 和 netlist Resources，"
            "在不编造数据的前提下撰写中文实验报告。报告应包含目的、原理、器件、步骤、结果、"
            "理论与仿真误差、异常、结论和复现信息。\n\n"
            f"实验 ID：{experiment_id}\n补充要求：{requirements or '(无)'}"
        ),
        (
            "Read the experiment manifest, report, schematic, data, plot, and netlist "
            "resources. Write a polished lab report without inventing data. Include the "
            "objective, theory, components, procedure, results, theory-versus-simulation "
            "error, anomalies, conclusion, and reproduction details.\n\n"
            f"Experiment ID: {experiment_id}\nAdditional requirements: {requirements or '(none)'}"
        ),
        language,
    )


@mcp.prompt(
    name="verify_design_requirements",
    title="验证设计指标 / Verify design requirements",
)
def verify_design_requirements_prompt(
    requirements: str,
    experiment_id: str,
    language: str = "zh",
) -> str:
    """Check measured experiment data against explicit design requirements."""
    return _prompt_instructions(
        (
            "读取实验的 manifest、data、plot 和 report Resources，把每一项设计要求转成可计算的"
            "判据。逐项列出目标、测量方法、实测值、容差和 PASS/FAIL；无法从数据证明的项目必须标为"
            "未验证，不能猜测。\n\n"
            f"设计要求：{requirements}\n实验 ID：{experiment_id}"
        ),
        (
            "Read the experiment manifest, data, plot, and report resources. Convert every "
            "requirement into a measurable criterion and list its target, method, measured "
            "value, tolerance, and PASS/FAIL result. Mark anything unsupported by the data "
            "as unverified instead of guessing.\n\n"
            f"Requirements: {requirements}\nExperiment ID: {experiment_id}"
        ),
        language,
    )


@mcp.tool()
def connect() -> dict:
    """Connect to the local Multisim Automation API."""
    return client.connect()


def _backend_status(service: EdaApplicationService, requirements: dict[str, Any] | None) -> dict:
    status = {"eda_backends": [profile.to_dict() for profile in service.discover_backends()]}
    if requirements is not None:
        request = BackendCompatibilityRequest.from_dict(requirements)
        try:
            selected = service.negotiate(request)
            status["backend_selection"] = {"selected": selected.to_dict(), "diagnostics": {}}
        except BackendCompatibilityError as exc:
            status["backend_selection"] = {
                "selected": None,
                "diagnostics": {key: [item.to_dict() for item in items] for key, items in exc.diagnostics.items()},
            }
    return status


@mcp.tool()
def runtime_status(
    target_version: str | None = None,
    backend_requirements: dict[str, Any] | None = None,
    compact: bool | None = None,
) -> dict:
    """Check EDA prerequisites without activating Multisim. Use compact=false for full diagnostics."""
    if compact is None:
        compact = (_TOOL_PROFILE == "experiment" or _WINDOW.active
                   or os.environ.get("MULTISIM_MCP_COMPACT_TRANSIENT") == "1")
    profile = tool_profile_status(_TOOL_PROFILE)
    if _WINDOW.active:
        profile.update(on_demand=True, visible_count=len(_WINDOW.visible),
                       visible_tools=sorted(_WINDOW.visible))
    if not _PLATFORM or _PLATFORM_ID == "multisim":
        profile["native_tools"] = {
            name: tool_enabled(name, _TOOL_PROFILE) and (not _PLATFORM or name in _PLATFORM.tools)
            for name in ("connect", "open_circuit", "get_circuit_image", "enum_outputs",
                         "run_transient", "run_circuit_experiment")
        }
    if _PLATFORM:
        profile["tool_count"] = sum(tool_enabled(name, _TOOL_PROFILE) for name in _PLATFORM.tools)
        requirements = backend_requirements
        if target_version and not (requirements or {}).get("engine_version"):
            requirements = {**(requirements or {}), "engine_version": target_version}
        result = {
            "platform": _PLATFORM_ID,
            "tool_profile": profile,
            "native_runtime": _PLATFORM.probe(),
            **_backend_status(_eda_application_service(), requirements),
        }
        if _PLATFORM_ID == "multisim":
            timing = _MULTISIM_WORKER.transient_timing()
            if timing["completed"]:
                result["transient_session"] = timing
        return compact_runtime_status(result) if compact else result
    contract = build_capabilities(
        server_version=__version__, tool_profile=profile,
        target_version=target_version,
    )
    result = worker_runtime_diagnostics(_MULTISIM_WORKER)
    completeness = template_completeness()
    paths = completeness["search_paths"]
    required = ("minimal.ms14.xml", "wire.xml", "r_element.xml")
    missing = [
        name for name in required if not any((path / name).is_file() for path in paths)
    ]
    result["schematic_templates_ready"] = not missing and completeness["complete"]
    if completeness.get("maintenance"):
        result["template_maintenance"] = completeness["maintenance"]
    result["schematic_templates_status"] = (
        "fail" if missing else template_status(paths)
    )
    result["missing_schematic_templates"] = missing
    result["unavailable_component_kinds"] = completeness["unavailable_kinds"]
    result["missing_component_templates"] = completeness["missing_by_kind"]
    result["core_missing_component_kinds"] = completeness["core_missing_kinds"]
    result["extended_missing_component_kinds"] = completeness["extended_missing_kinds"]
    result["tool_profile"] = profile
    result["api_contract"] = contract
    result["engineering_runtime"] = engineering_runtime_readiness(result)
    result["support_summary"] = support_summary(result)
    result.update(_backend_status(_eda_application_service(), backend_requirements))
    result["ngspice_runtime"] = NgspiceBackend().probe_runtime()
    result["experiment_backend"] = {
        "selected": selected_experiment_backend(),
        "environment_variable": EXPERIMENT_BACKEND_ENV,
        "default": "multisim",
    }
    if completeness.get("maintenance", {}).get("state") == "pending":
        result["template_setup_hint"] = "First native build or doctor --connect will initialize local templates."
    elif missing:
        result["template_setup_hint"] = (
            "Run tools/bootstrap_local_component_pack.py and set "
            "MULTISIM_MCP_TEMPLATE_DIR."
        )
    return compact_runtime_status(result) if compact else result


@mcp.tool()
def register_experiment_artifacts(output_dir: str) -> ExperimentResourceIndex:
    """Register an existing complete experiment directory as MCP Resources.

    Use this after a server restart when the experiment was generated earlier.
    Only the fixed high-level experiment artifact set is exposed.
    """
    return register_experiment(output_dir)


@mcp.tool(com_serialized=False)
def list_experiment_artifacts(experiment_id: str) -> dict[str, Any]:
    """List artifact metadata, hashes, MIME types, and safe access capabilities."""
    return list_artifacts(experiment_id)


@mcp.tool(com_serialized=False)
def read_experiment_artifact(
    experiment_id: str,
    name: str,
    offset: int = 0,
    max_chars: int = 20_000,
) -> dict[str, Any]:
    """Read one bounded page from an allowlisted text experiment artifact."""
    return read_artifact_page(experiment_id, name, offset, max_chars)


@mcp.tool(com_serialized=False)
def export_experiment_artifact(
    experiment_id: str,
    name: str,
    destination_subdir: str = "",
    overwrite: bool = False,
) -> dict[str, Any]:
    """Export an artifact beneath MULTISIM_MCP_ARTIFACT_EXPORT_DIR."""
    return export_registered_artifact(
        experiment_id, name, destination_subdir, overwrite
    )


@mcp.tool(com_serialized=False)
def get_experiment_summary(experiment_id: str) -> dict[str, Any]:
    """Return a compact report, verification, and artifact summary for agents."""
    return summarize_experiment(experiment_id)


@mcp.tool(com_serialized=False)
def audit_spice_compatibility(
    netlist: str,
    backend: str = "multisim",
    model_references: list[dict[str, Any]] | None = None,
    declared_dialect: str | None = None,
) -> dict[str, Any]:
    """Audit SPICE dialect, model hashes/licenses, and static backend risks."""
    return build_spice_compatibility_audit(
        netlist,
        backend_id=backend,
        model_references=model_references,
        declared_dialect=declared_dialect,
    )


@mcp.tool(com_serialized=False)
def compare_experiment_backends(
    reference_experiment_id: str,
    candidate_experiment_id: str,
    signals: list[str] | None = None,
    absolute_tolerance: float = 1e-6,
    relative_tolerance_percent: float = 1.0,
    max_points: int = 2000,
) -> dict[str, Any]:
    """Numerically compare common signals from two registered EDA experiments."""
    return compare_registered_experiments(
        reference_experiment_id,
        candidate_experiment_id,
        signals=signals,
        absolute_tolerance=absolute_tolerance,
        relative_tolerance_percent=relative_tolerance_percent,
        max_points=max_points,
    )


@mcp.tool(com_serialized=False)
def register_sweep_artifacts(output_dir: str) -> dict[str, Any]:
    """Register a completed sweep directory and return opaque MCP Resources."""
    return register_sweep(output_dir)


@mcp.tool(com_serialized=False)
def measure_experiment(
    experiment_id: str, measurements: list[MeasurementRequest]
) -> dict[str, Any]:
    """Compute explicit metrics from a registered experiment's raw data."""
    normalized = validate_measurement_requests(measurements)
    root = registered_experiment_root(experiment_id)
    return {
        "schema_version": 1,
        "experiment_id": experiment_id,
        "measurements": measure_many(parse_raw(str(root / "result.raw")), normalized),
    }


@mcp.tool(com_serialized=False)
def read_virtual_multimeter(
    experiment_id: str, signal: str, reference_signal: str | None = None
) -> dict[str, Any]:
    """Read DC, true RMS, AC RMS and range from experiment data."""
    root = registered_experiment_root(experiment_id)
    return {
        **multimeter(parse_raw(str(root / "result.raw")), signal, reference_signal),
        "experiment_id": experiment_id,
    }


@mcp.tool(com_serialized=False)
def analyze_bode_response(
    experiment_id: str, input_signal: str, output_signal: str,
    frequency_signal: str | None = None, max_points: int = 2000,
) -> dict[str, Any]:
    """Use the Bode Plotter adapter on an AC-sweep experiment."""
    root = registered_experiment_root(experiment_id)
    return {
        **bode_plotter(
            parse_raw(str(root / "result.raw")),
            input_signal,
            output_signal,
            frequency_signal,
            max_points,
        ),
        "experiment_id": experiment_id,
    }


@mcp.tool(com_serialized=False)
def analyze_logic_signals(
    experiment_id: str, signals: list[str], threshold: float = 2.5,
    time_signal: str | None = None, max_events: int = 10_000,
) -> dict[str, Any]:
    """Use the Logic Analyzer adapter to digitize traces and list edges."""
    root = registered_experiment_root(experiment_id)
    return {
        **logic_analyzer(
            parse_raw(str(root / "result.raw")),
            signals,
            threshold,
            time_signal,
            max_events,
        ),
        "experiment_id": experiment_id,
    }


@mcp.tool(com_serialized=False)
def export_formal_experiment_report(experiment_id: str) -> dict[str, Any]:
    """Export bilingual HTML/PDF reports and a reproducibility manifest."""
    root = registered_experiment_root(experiment_id)
    with output_lease(str(root), f"formal-report-{uuid.uuid4().hex}"):
        return export_formal_reports(root, experiment_id)


@mcp.tool(com_serialized=False)
def component_adapter_catalog() -> dict[str, Any]:
    """List portable built-in and local declarative component adapters."""
    return adapter_catalog()


@mcp.tool(com_serialized=False)
def build_behavioral_reference(netlist: str) -> dict[str, Any]:
    """Convert supported native DFF carriers into an explicit ngspice reference.

    The returned netlist is not run automatically and never replaces the
    source design. It maps native ``D, ~PR, ~CLR, CLK, Q, ~Q, GND, VCC`` pins
    to the portable ``@DFF`` adapter, inserts explicit control inverters for
    active-low ``~PR/~CLR``, and records the behavioral-only claim.
    Pass the returned ``netlist`` explicitly to ``run_spice_netlist`` with
    ``backend='ngspice'`` when a reference run is desired.
    """
    return build_behavioral_reference_netlist(netlist)


@mcp.tool(com_serialized=False)
def run_behavioral_reference(
    netlist: str,
    commands: str,
    output_dir: str | None = None,
    timeout: float = 120.0,
    max_points: int = 2000,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Build and run an explicit ngspice behavioral reference in one call.

    This workflow is intentionally opt-in: it only accepts a netlist containing
    a supported native ``DFF8``/``7474N``-family carrier, converts that carrier
    to the portable ``@DFF`` reference, and then runs the converted netlist
    through the explicitly selected ngspice backend. The source design is not
    modified, and the result must not be interpreted as native Multisim
    74LS74 timing or electrical-equivalence evidence.
    """
    conversion = build_behavioral_reference_netlist(netlist)
    if int(conversion.get("converted_count", 0)) <= 0:
        raise ValueError(
            "netlist does not contain a supported native DFF carrier; "
            "use build_behavioral_reference for conversion metadata first"
        )

    reference_netlist = conversion["netlist"]
    simulation = run_spice_netlist(
        reference_netlist,
        commands,
        output_dir=output_dir,
        timeout=timeout,
        max_points=max_points,
        unsafe_commands=False,
        overwrite=overwrite,
        backend="ngspice",
    )
    behavioral_metadata = {
        key: value for key, value in conversion.items() if key != "netlist"
    }
    return {
        **simulation,
        "behavioral_reference": behavioral_metadata,
        "reference_netlist": reference_netlist,
    }


@mcp.tool(com_serialized=False)
def verify_experiment_requirements(
    experiment_id: str,
    requirements: list[DesignRequirement],
    theoretical_values: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Evaluate explicit design requirements; unsupported evidence stays unverified."""
    root = registered_experiment_root(experiment_id)
    result = verify_requirements(
        parse_raw(str(root / "result.raw")), requirements, theoretical_values
    )
    return {**result, "experiment_id": experiment_id}


@mcp.tool(com_serialized=False)
def plan_experiment_sweep(spec: dict[str, Any]) -> dict[str, Any]:
    """Validate and preview parameter, tolerance, temperature, or Monte Carlo runs."""
    return expand_sweep(spec)


@mcp.tool(com_serialized=False)
def plan_design_options(
    requirements: str,
    constraints: dict[str, Any] | None = None,
    objectives: dict[str, Any] | None = None,
    context: dict[str, Any] | None = None,
    max_options: int = 3,
) -> dict[str, Any]:
    """Return comparable technical方案 without generating or executing a circuit.

    The result is a bounded planning-only ``DesignPlan``.  It contains a
    deterministic recommendation, alternative implementation paths, trade-offs,
    and explicit assumptions.  Netlists, schematics, files, and simulations are
    intentionally deferred until a caller selects an option in a later step.
    """
    return build_design_plan_options(
        requirements,
        constraints=constraints,
        objectives=objectives,
        context=context,
        max_options=max_options,
    )


@mcp.tool(com_serialized=False)
def review_design_requirements(
    hard_constraints: list[dict[str, Any]],
    soft_objectives: list[dict[str, Any]] | None = None,
    preferences: list[dict[str, Any]] | None = None,
    assumptions: list[str] | None = None,
    summary: str = "",
    title: str = "需求契约审查",
) -> dict[str, Any]:
    """Review an optimisation contract before running a baseline experiment.

    The tool normalises measurement requirements, separates hard constraints
    from soft objectives and preferences, and detects obvious contradictory
    bounds for the same signal.  It never creates a circuit, writes files, or
    starts a simulation; a clean result only means the declared contract is
    internally coherent.
    """
    return build_requirement_review(
        hard_constraints,
        soft_objectives=soft_objectives,
        preferences=preferences,
        assumptions=assumptions,
        summary=summary,
        title=title,
    )


@mcp.tool(com_serialized=False)
def bind_requirement_review_to_design(
    design: dict[str, Any],
    requirement_review: dict[str, Any],
    signal_aliases: dict[str, str] | None = None,
    snapshot_evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Bind reviewed requirements to an existing design snapshot without edits.

    Voltage and current signals are matched against design nets and component
    references. Unrecognised signal text is reported for explicit aliasing;
    no .ms14 file, source netlist, or simulation state is modified.
    """
    normalized_design = CircuitDesign.from_dict(design)
    return build_requirement_binding(
        normalized_design,
        requirement_review,
        signal_aliases=signal_aliases,
        snapshot_evidence=snapshot_evidence,
    )


@mcp.tool(com_serialized=False)
def select_design_option(
    plan: dict[str, Any],
    option_id: str,
) -> dict[str, Any]:
    """Lock one planning option without generating or executing a circuit.

    The input plan digest is checked before selection.  The returned envelope
    binds the source and selected digests so a later generator can require an
    explicit, untampered handoff.
    """
    return select_planned_design_option(plan, option_id)


@mcp.tool(com_serialized=False)
def prepare_design_specification(
    plan: dict[str, Any],
    parameter_values: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Prepare a reviewable electrical specification from a selected plan.

    This read-only step lists required electrical parameters, planned modules,
    analyses, and validation gates.  It requires a valid selection digest and
    never creates a CircuitDesign, netlist, schematic, file, or simulation.
    """
    return build_design_specification(plan, parameter_values)


@mcp.tool(com_serialized=False)
def prepare_netlist_draft(
    plan: dict[str, Any],
    specification: dict[str, Any],
    approval: dict[str, Any],
) -> dict[str, Any]:
    """Prepare a logical netlist draft after explicit specification approval.

    The result contains block-level nets, connections, unresolved component
    requirements, and derived constraints.  It is not executable SPICE and
    never creates a CircuitDesign, schematic, file, or simulation.
    """
    return build_netlist_draft(plan, specification, approval)


@mcp.tool(com_serialized=False)
def resolve_component_requirements(
    draft: dict[str, Any],
    selections: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve logical roles into reviewable component candidates and rating gates.

    This remains a read-only planning step.  It does not choose a silent part
    number, create a CircuitDesign, generate SPICE, write a file, or start a
    simulation.  A later stage must provide model provenance and explicit
    human approval before compiling an executable netlist.
    """
    return build_component_resolution(draft, selections)


@mcp.tool(com_serialized=False)
def approve_component_resolution(
    draft: dict[str, Any],
    resolution: dict[str, Any],
    approval: dict[str, Any],
) -> dict[str, Any]:
    """Record explicit human approval for a complete component resolution.

    This is still a review artifact.  It does not generate SPICE, create a
    CircuitDesign, write a file, render a schematic, or start a simulation;
    those actions require a later compiler and separate approval gates.
    """
    return build_component_resolution_approval(draft, resolution, approval)


@mcp.tool(com_serialized=False)
def compile_executable_netlist(
    draft: dict[str, Any],
    component_approval: dict[str, Any],
    experiment_fixture: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compile an approved logical draft into a bounded pin-level preview.

    Only options in the compiler support matrix are accepted.  External model
    bytes, when present, are re-hashed beneath ``MULTISIM_MCP_MODEL_ROOT``.
    Optional experiment_fixture composes an explicit DC/AC source and source
    impedance before review, currently signal-active/14.3 only. It requires
    schema_version, target_version, dc_voltage_v, source_impedance_ohm and
    included_load_ohm; optional ac_amplitude_v/ac_phase_deg are small-signal AC.
    The resulting netlist review requires confirm_fixture and fixture_sha256.
    The result stays in memory and does not write files, create a schematic,
    start Multisim, or run a simulation.
    """
    configured_root = os.environ.get(MODEL_ROOT_ENV) or None
    return build_executable_netlist(
        draft,
        component_approval,
        model_root=configured_root,
        experiment_fixture=experiment_fixture,
    )


@mcp.tool(com_serialized=False)
def approve_executable_netlist(
    executable_netlist: dict[str, Any],
    approval: dict[str, Any],
) -> dict[str, Any]:
    """Record explicit human approval for one immutable netlist preview.

    The approval binds the compiled CircuitDesign and SPICE digest.  It does
    not write a schematic, create a project file, add stimuli, or start a
    simulation; those remain separate downstream gates.
    """
    return build_executable_netlist_approval(executable_netlist, approval)


@mcp.tool(com_serialized=False)
def approve_simulation_plan(
    executable_netlist: dict[str, Any],
    netlist_approval: dict[str, Any],
    experiment_spec: dict[str, Any],
    approval: dict[str, Any],
) -> dict[str, Any]:
    """Record explicit approval for one safe simulation plan.

    The artifact binds the approved executable-netlist preview to the exact
    analysis commands, measurement requirements, and theoretical values in an
    ``ExperimentSpec``. It does not create a schematic, write files, or start
    a simulation; ``run_verified_circuit_experiment`` must validate it again.
    """
    return build_simulation_plan_approval(
        executable_netlist,
        netlist_approval,
        experiment_spec,
        approval,
    )


@mcp.tool(com_serialized=False)
def build_course_waveform_demo(
    netlist: str = "",
    commands: str = "",
    component_evidence: dict[str, Any] | None = None,
    experiment_evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the bilingual five-waveform course-design contract.

    With no arguments this returns the safe behavioral reference model.  A
    caller may provide a native Multisim-compatible netlist and analysis
    commands to keep the same explicit requirement gates while changing the
    implementation.  This tool only builds/validates the contract; use
    ``run_verified_circuit_experiment`` for measured evidence.
    """

    chosen_netlist = netlist if netlist.strip() else None
    chosen_commands = commands if commands.strip() else None
    spec = build_course_demo_spec(chosen_netlist, chosen_commands)
    manifest = build_course_demo_manifest(
        netlist_kind=("native-multisim" if chosen_netlist else "behavioral-reference"),
        backend_note=(
            "Caller-supplied netlist; component-level claim requires native "
            "Multisim evidence."
            if chosen_netlist
            else "Behavioral reference only; requires a real local simulator for measured evidence."
        ),
        component_evidence=component_evidence,
        experiment_evidence=experiment_evidence,
    )
    return {
        "schema_version": 1,
        "demo_id": manifest["demo_id"],
        "manifest": manifest,
        "spec": spec,
    }


@mcp.tool(com_serialized=False)
def submit_circuit_experiment(
    netlist: str,
    commands: str,
    output_dir: str,
    title: str = "Multisim experiment",
    timeout: float = 120.0,
    max_points: int = 2000,
    overwrite: bool = False,
    job_timeout: float = 600.0,
    heartbeat_timeout: float = 180.0,
    requirements: list[DesignRequirement] | None = None,
    theoretical_values: dict[str, float] | None = None,
    executable_netlist: dict[str, Any] | None = None,
    netlist_approval: dict[str, Any] | None = None,
    simulation_plan_approval: dict[str, Any] | None = None,
) -> JobSubmission:
    """Queue a durable, cancellable experiment in an isolated worker process.

    Prefer this tool for long experiments. Poll ``multisim://jobs/{job_id}`` or
    call ``get_experiment_job``. Completed jobs return the same experiment
    result and resource handles as ``run_circuit_experiment``. When approval
    artifacts are supplied, all three are persisted with the job and verified
    again inside the isolated worker before execution.
    """
    if not output_dir.strip():
        raise ValueError("output_dir must not be empty")
    output_path = Path(output_dir).expanduser().resolve()
    if output_path == Path(output_path.anchor):
        raise ValueError("output_dir must not be a filesystem root")
    validate_spice_netlist(netlist)
    accepted = validate_analysis_commands(commands)
    if not math.isfinite(timeout) or timeout <= 0 or timeout > 3600:
        raise ValueError("timeout must be between 0 and 3600 seconds")
    if max_points <= 0 or max_points > 100_000:
        raise ValueError("max_points must be between 1 and 100000")
    if not math.isfinite(job_timeout) or job_timeout < 1 or job_timeout > 7200:
        raise ValueError("job_timeout must be between 1 and 7200 seconds")
    if (
        not math.isfinite(heartbeat_timeout)
        or heartbeat_timeout < 10
        or heartbeat_timeout > 900
    ):
        raise ValueError("heartbeat_timeout must be between 10 and 900 seconds")
    if job_timeout <= timeout:
        raise ValueError("job_timeout must be greater than the simulation timeout")
    verification: dict[str, Any] | None = None
    if requirements is not None:
        verification = validate_experiment_spec(
            {
                "schema_version": 1,
                "title": title,
                "netlist": netlist,
                "commands": "\n".join(accepted),
                "requirements": requirements,
                "theoretical_values": theoretical_values or {},
            }
        )
    elif theoretical_values:
        raise ValueError("theoretical_values requires requirements")
    approved_handoff = (
        executable_netlist is not None
        or netlist_approval is not None
        or simulation_plan_approval is not None
    )
    if approved_handoff:
        if (
            executable_netlist is None
            or netlist_approval is None
            or simulation_plan_approval is None
        ):
            raise ValueError(
                "executable_netlist, netlist_approval, and "
                "simulation_plan_approval must be provided together"
            )
        if verification is None:
            raise ValueError(
                "approved simulation-plan submission requires requirements"
            )
        validate_approved_simulation_plan(
            executable_netlist,
            netlist_approval,
            verification,
            simulation_plan_approval,
        )
    return _job_manager().submit(
        {
            "job_kind": "experiment",
            "netlist": netlist,
            "commands": "\n".join(accepted),
            "output_dir": str(output_path),
            "title": title,
            "timeout": timeout,
            "max_points": max_points,
            "overwrite": overwrite,
            "job_timeout": job_timeout,
            "heartbeat_timeout": heartbeat_timeout,
            **(
                {
                    "requirements": verification["requirements"],
                    "theoretical_values": verification["theoretical_values"],
                }
                if verification is not None
                else {}
            ),
            **(
                {
                    "executable_netlist": executable_netlist,
                    "netlist_approval": netlist_approval,
                    "simulation_plan_approval": simulation_plan_approval,
                }
                if approved_handoff
                else {}
            ),
        }
    )


@mcp.tool(com_serialized=False)
def get_experiment_job(job_id: str) -> dict[str, Any]:
    """Return durable progress, failure diagnostics, or the completed result."""
    return _job_manager().get(job_id)


@mcp.tool(com_serialized=False)
def list_experiment_jobs(state: str = "", limit: int = 50) -> dict[str, Any]:
    """List recent durable jobs without returning their potentially large results."""
    return _job_manager().list(state, limit)


@mcp.tool(com_serialized=False)
def cancel_experiment_job(job_id: str) -> dict[str, Any]:
    """Cancel a queued job or safely stop its isolated worker process."""
    return _job_manager().cancel(job_id)


@mcp.tool(com_serialized=False)
def retry_experiment_job(job_id: str) -> JobSubmission:
    """Queue a fresh attempt using a failed, cancelled, or timed-out job spec."""
    return _job_manager().retry(job_id)


@mcp.tool(com_serialized=False)
def lookup_component_mapping(part_number: str = "", backend: str = "", target_version: str = "",
                             sourcing: dict[str, Any] | None = None) -> dict:
    """Look up a versioned part or screen a sourcing BOM (items with ref, mpn, limits and alternates)."""
    if sourcing is not None:
        if part_number or backend or target_version:
            raise ValueError("请单独使用 sourcing。")
        from .part_sourcing import review_bom
        return review_bom(sourcing)
    if _PLATFORM and backend.strip().casefold() != _PLATFORM_ID:
        raise ValueError(f"This connection uses {_PLATFORM_ID}.")
    return _lookup_component_mapping(part_number, backend, target_version)


@mcp.tool(com_serialized=False)
def export_kicad_schematic(
    design: dict[str, Any], output_dir: str, project_name: str = "circuit",
    verify: bool = True, engine_version: str | None = None, render_pdf: bool | None = None,
) -> dict[str, Any]:
    """Export a structured CircuitDesign v1/v2 into a new editable KiCad project directory.

    By default KiCad CLI verifies every pin and sheet, runs ERC and exports a BOM and PDF.
    Set verify=false for generation only. Use engine_version to require an exact installed release.
    """
    request = SchematicRequest(CircuitDesign.from_dict(design), output_dir, file_stem=project_name,
                               verify=verify, render_image=verify if render_pdf is None else render_pdf)
    return _eda_application_service(kicad_version=engine_version).create_schematic("kicad", request).to_dict()


@mcp.tool()
def schematic_component_catalog(target_version: str | None = None) -> dict:
    """List native component families available to the schematic generator."""
    mappings = component_mapping_capabilities(target_version)
    mapping_status_by_kind = {}
    for item in mappings["components"]:
        kind = item["native_name"]
        if mapping_status_by_kind.get(kind) != "recorded-native-verified":
            mapping_status_by_kind[kind] = item["status"]
    default_mapping_status = (
        "not-selected" if mappings["target_version"] is None else
        "manifest-unavailable" if mappings["status"] == "manifest-unavailable" else "not-listed"
    )
    experimental_carriers = {
        "E", "F", "G", "H", "BV", "BI", "T",
        "XSUB2", "XSUB3", "XSUB4", "XSUB5", "XSUBN",
        "S", "JN", "JP", "ZN", "ZP",
        "W", "K", "O", "U", "DNOT4", "DAND5", "DOR5",
        "DNAND5", "DNOR5", "DXOR5", "DXNOR5", "DJK7",
    }
    completeness = template_completeness()
    search_paths = completeness["search_paths"]
    missing_by_kind = completeness["missing_by_kind"]
    unavailable = set(completeness["unavailable_kinds"])
    templates_ready = completeness["complete"]
    return {
        "versioned_components": mappings,
        "maturity_scope": "legacy-template-carrier-label; not version-specific native verification",
        "template_search_paths": [str(path) for path in search_paths],
        "template_maintenance": completeness.get("maintenance", {}),
        "schematic_templates_ready": templates_ready,
        "schematic_templates_status": (
            "fail" if completeness["core_missing_kinds"] or completeness.get("maintenance", {}).get("state") == "fallback"
            else "warn" if completeness["extended_missing_kinds"]
            else "pass"
        ),
        "template_setup_hint": (
            None
            if templates_ready
            else "First native build or doctor --connect will initialize local templates."
            if completeness.get("maintenance", {}).get("state") == "pending"
            else "Generate a local pack and set MULTISIM_MCP_TEMPLATE_DIR."
        ),
        "unavailable_kinds": completeness["unavailable_kinds"],
        "core_missing_kinds": completeness["core_missing_kinds"],
        "extended_missing_kinds": completeness["extended_missing_kinds"],
        "missing_templates_by_kind": missing_by_kind,
        "native": [
            {
                "kind": definition.kind,
                "ports": (
                    "6-16"
                    if definition.kind == "XSUBN"
                    else len(definition.port_templates)
                ),
                "value_unit": definition.value_unit,
                "ready": definition.kind not in unavailable,
                "versioned_mapping_status": mapping_status_by_kind.get(
                    definition.kind, default_mapping_status,
                ),
                "missing_templates": missing_by_kind.get(definition.kind, []),
                "maturity": (
                    "experimental-carrier"
                    if definition.kind in experimental_carriers
                    else (
                        "local-native-verified"
                        if definition.kind in {"TIMER8", "DFF8", "CD4017"}
                        else "native-verified"
                    )
                ),
            }
            for definition in COMPONENT_DEFINITIONS.values()
        ],
        "experimental": [
            "generated voltage probes",
            "E/F/G/H controlled-source carrier symbols",
            "generic carrier artwork for K/O/U/X and derived logic gates",
        ],
        "portable_adapters": adapter_catalog()["adapters"],
        "planned_families": [
            "dedicated symbols for generic carriers",
            "generic subcircuits with more than sixteen terminals",
        ],
    }


@mcp.tool()
def disconnect() -> dict:
    """Disconnect from Multisim and release the open circuit."""
    return client.disconnect()


@mcp.tool()
def open_circuit(path: str) -> dict:
    """Open a Multisim design file and return circuit info."""
    return client.open_circuit(path)


@mcp.tool()
def new_circuit() -> dict:
    """Create a new empty Multisim design."""
    return client.new_circuit()


@mcp.tool()
def circuit_info() -> dict:
    """Return name, file, simulation state, and last error for the open circuit."""
    return client.circuit_info()


@mcp.tool()
def enum_components(component_type: int = 0) -> dict:
    """List component reference designators. 0 returns all."""
    return {"components": client.enum_components(component_type)}


@mcp.tool()
def enum_inputs(input_type: int = 0) -> dict:
    """List simulation inputs. 0 returns all."""
    return {"inputs": client.enum_inputs(input_type)}


@mcp.tool()
def enum_outputs(output_type: int = 0) -> dict:
    """List simulation outputs. 0 returns all."""
    return {"outputs": client.enum_outputs(output_type)}


@mcp.tool()
def set_output_request(
    output_name: str,
    method: int = 0,
    sample_rate: float = 1_000_000.0,
    num_samples: int = 1_000,
    repeat_flag: bool = False,
) -> dict:
    """Configure an output request before RunSimulation."""
    return client.set_output_request(
        output_name, method, sample_rate, num_samples, repeat_flag
    )


@mcp.tool()
def get_output_data(output_name: str, max_points: int = 2000) -> dict:
    """Fetch data for an output that is ready; shape depends on analysis type."""
    return client.get_output_data(output_name, max_points)


@mcp.tool()
def run_transient(
    output_name: str = "",
    sample_rate: float = 1_000_000.0,
    num_samples: int = 1_000,
    duration: float = 0.001,
    repeat_flag: bool = False,
    timeout: float = 30.0,
    max_points: int = 2000,
    compact: bool | None = None,
    project_path: str | None = None,
    netlist: str | None = None,
    probe_net: str | None = None,
    output_dir: str | None = None,
    large_signal: dict | None = None,
    batch: dict | None = None,
) -> dict:
    """Simulate the bound circuit once. Or verify a project_path copy or netlist + probe_net
    in a new output_dir with isolated PNG, transient, CSV and metrics. compact=false returns rows.
    With project_path + output_dir, large_signal tests sine limits and bipolar steps on a copy:
    {"source":"V1","probes":["V(in)","V(out)","V(plus)","V(minus)"],"gain":3,"frequency_hz":1000,
    "amplitudes_vpk":[1,4,5],"required_vpk":4,"step_peak_v":1,"refine":2}. Optional load + loads_ohm.
    """
    if batch is not None:
        from .transient_batch import request

        if not {"connect", "open_circuit", "circuit_info", "run_transient"}.issubset(_WINDOW.allowed):
            raise ValueError("当前配置不允许批量打开工程。")
        if (repeat_flag or compact is False or any(x is not None for x in
                                                  (large_signal, project_path, netlist, probe_net))):
            raise ValueError("批任务只处理独立工程副本，波形保存在本地。")
        return request(_job_manager(), batch, output_dir, output_name, sample_rate, num_samples,
                       duration, timeout, max_points)
    if large_signal is not None:
        from .native_large_signal import characterize

        required = {"run_transient", "connect", "open_circuit", "circuit_info", "enum_inputs",
                    "enum_outputs", "enum_components", "report_netlist", "get_rlc_value",
                    "run_dc_operating_point", "set_output_request", "get_output_data"}
        # Only built-in, bounded stimuli on private copies. No client-supplied raw arrays.
        if large_signal.get("load") is not None:
            required.add("set_rlc_value")
        if not required.issubset(_WINDOW.allowed):
            raise ValueError("大信号验收需要完整的原生仿真权限，请选择 core 或 full。")
        if (repeat_flag or netlist is not None or probe_net is not None or output_name
                or compact is False or (sample_rate, num_samples, duration, max_points) !=
                (1_000_000.0, 1_000, 0.001, 2000)):
            raise ValueError("大信号任务由 large_signal 管理激励和采样，请勿混用普通瞬态参数。")
        return characterize(project_path=project_path, output_dir=output_dir,
                            options=large_signal, timeout=timeout)
    if any(item is not None for item in (project_path, netlist, probe_net, output_dir)):
        from .circuit_task import run_task

        required = {"open_circuit", "get_circuit_image", "connect", "circuit_info"}
        if netlist is not None:
            required.add("create_schematic_from_netlist")
        if not required.issubset(_WINDOW.allowed) or repeat_flag:
            raise ValueError("该任务需要对应工程工具权限且只能运行一次。")
        return run_task(project_path=project_path, netlist=netlist, probe_net=probe_net,
                        output_dir=output_dir, output_name=output_name, sample_rate=sample_rate,
                        num_samples=num_samples, duration=duration, timeout=timeout,
                        max_points=max_points, compact=compact, build=_create_schematic_impl)
    experiment = _TOOL_PROFILE == "experiment"
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("仿真超时必须是正有限数。Invalid timeout.")
    if experiment and repeat_flag:
        raise ValueError("实验配置仅运行一次，禁止后台重复触发。")
    default_summary = experiment or os.environ.get("MULTISIM_MCP_COMPACT_TRANSIENT") == "1"
    summary = default_summary if compact is None else compact
    result = client.run_transient(
        output_name, sample_rate, num_samples, duration, repeat_flag,
        min(timeout, 80.0) if experiment else timeout, max_points,
    )
    if not summary:
        return result
    if not result.get("ready"):
        return {key: result[key] for key in (
            "ready", "state", "timed_out", "stop_succeeded", "request_cleared", "diagnostic"
        ) if key in result}
    axis, values = result["rows"][:2]
    return {
        "ready": True, "state": result.get("state"), "output": result["output"],
        "n_points": result.get("n_points", len(values)), "sampled_points": len(values),
        "time_s": [axis[0], axis[-1]],
        "sampled_min": min(values), "sampled_max": max(values), "last": values[-1],
    }


@mcp.tool()
def run_dc_operating_point(
    output_names: list[str], timeout: float = 30.0, max_points: int = 200
) -> dict:
    """Run DC operating point analysis for the given outputs."""
    return client.run_dc_operating_point(output_names, timeout, max_points)


def _require_ac_access(tool):
    required = {tool, "open_circuit", "save_circuit", "get_rlc_value", "set_rlc_value",
                "connect", "circuit_info", "enum_outputs", "enum_components", "report_netlist"}
    if not required.issubset(_WINDOW.allowed):
        raise ValueError("增益验收需要完整工程读写与分析工具，请选择 core 或 full。")


@mcp.tool()
def run_ac_sweep(
    output_names: list[str],
    sweep_type: int = 0,
    num_points: int = 10,
    start_frequency: float = 100.0,
    stop_frequency: float = 1_000_000.0,
    timeout: float = 60.0,
    max_points: int = 2000,
    project_path: str | None = None,
    output_dir: str | None = None,
    acceptance: dict | None = None,
    adjust_component: str | None = None,
    candidate_values: list[float] | None = None,
    corners: dict | None = None,
    loop_stability: dict | None = None,
    active_filter: dict | None = None,
) -> dict:
    """AC rows, or test/tune a project_path copy in a new output_dir with [Vin,Vout].
    Log sweep (type 0). acceptance example: {"points":[{"hz":100,"gain":3,"tolerance_pct":2,
    "phase_deg":0,"phase_tolerance_deg":5}],"response":"lowpass","reference_hz":100,
    "cutoff_hz":1000,"tolerance_pct":5}. For bandpass use bandwidth_hz. Optional
    adjust_component and candidate_values (SI) limit one-part trials. Optional corners:
    {"tolerances_pct":{"R1":1},"passive_tempco_ppm_c":{"R1":100},"passive_temperatures_c":[0,70],
    "supplies":{"VCC":{"probe":"V(rail)","values_v":[12]}}}. With corners, provide both trial
    arguments to tune, or neither for verification only. No global temperature control.
    Alternatively loop_stability={"loads_f":[1e-9,4.7e-9],"gain":3} uses [sense,drive,in,out,fb],
    series AC injection, 10 Hz to 10 MHz recommended. Optional adjust_component = isolation R.
    Or set loop_stability.compensation="auto" to tune an existing feedback C or series RC.
    Design with output_names=[] and active_filter={"topology":"sallen_key","cutoff_hz":1000,"q":0.707}.
    For cascades use active_filter={"order":6,"family":"butterworth","cutoff_hz":1000,"gain":2}.
    Optional active_filter.selection screens LM324AJ and LF356BN for cost, idle power and sampled yield.
    Optional active_filter.robustness={} compares passive corners, estimated noise, steps and saturation.
    For inverting mfb use negative gain. Omit output_dir for preview, supply a new one to build/test.
    """
    if active_filter is not None:
        from .native_filter import design_filter

        _require_ac_access("run_ac_sweep")
        if output_dir is not None and "create_schematic_from_netlist" not in _WINDOW.allowed:
            raise ValueError("生成滤波器需要 full 配置，预览选件请省略 output_dir。")
        if (output_names or any(v is not None for v in (project_path, acceptance, adjust_component,
                                                        candidate_values, corners, loop_stability))
                or (sweep_type, num_points, start_frequency, stop_frequency, max_points) != (0, 10, 100., 1e6, 2000)):
            raise ValueError("有源低通自动绑定探针与扫频范围，请用空 output_names，勿混用其他模式。")
        if "order" in active_filter:
            from .native_cascade import design_cascade

            return design_cascade(active_filter, output_dir, timeout, _create_schematic_impl)
        return design_filter(active_filter, output_dir, timeout, _create_schematic_impl)
    if any(v is not None for v in (project_path, output_dir, acceptance, adjust_component, candidate_values, corners, loop_stability)):
        from .native_gain_task import accept_gain
        from .sweep_acceptance import SweepGoal

        _require_ac_access("run_ac_sweep")
        if sweep_type != 0 or type(num_points) is not int or num_points < 1:
            raise ValueError("验收使用十倍频程对数扫描，num_points 必须为正整数。")
        if loop_stability is not None:
            from .native_loop import accept_loop

            if acceptance is not None or corners is not None:
                raise ValueError("环路注入与闭环增益验收应分别运行。")
            if not {"run_dc_operating_point", "run_transient", "enum_inputs",
                    "set_output_request", "get_output_data"}.issubset(_WINDOW.allowed):
                raise ValueError("环路验收需要直流、交流与瞬态权限。")
            return accept_loop(project_path=project_path, output_dir=output_dir, options=loop_stability,
                               names=output_names, start=start_frequency, stop=stop_frequency,
                               density=max(60, num_points), limit=max_points, timeout=timeout,
                               part=adjust_component, candidates=candidate_values)
        goal = SweepGoal(output_names, start_frequency, stop_frequency,
                         max(100, num_points), max_points, acceptance)
        if corners is not None:
            from .native_corners import accept_corners

            if "run_ac_single_frequency" not in _WINDOW.allowed:
                raise ValueError("工况验收需要单频边界复核权限。")
            if corners.get("supplies") and "run_dc_operating_point" not in _WINDOW.allowed:
                raise ValueError("电源工况需要直流工作点分析。")
            return accept_corners(project_path=project_path, output_dir=output_dir, goal=goal,
                                  timeout=timeout, corners=corners, adjust_component=adjust_component,
                                  candidate_values=candidate_values)
        return accept_gain(project_path=project_path, output_dir=output_dir, goal=goal,
                           timeout=timeout, adjust_component=adjust_component, candidate_values=candidate_values)
    return client.run_ac_sweep(
        output_names,
        sweep_type,
        num_points,
        start_frequency,
        stop_frequency,
        timeout,
        max_points,
    )


@mcp.tool()
def run_ac_single_frequency(
    output_names: list[str],
    frequency: float = 1000.0,
    timeout: float = 30.0,
    max_points: int = 200,
    project_path: str | None = None,
    output_dir: str | None = None,
    target_gain: float | None = None,
    tolerance_pct: float | None = None,
    adjust_component: str | None = None,
    candidate_values: list[float] | None = None,
) -> dict:
    """Run AC at frequency (Hz). With project_path, new output_dir, target_gain (V/V)
    and tolerance_pct, use [Vin,Vout] probes to test, tune one R/L/C on a copy and reopen.
    Optional adjust_component and candidate_values (SI) constrain the search.
    """
    if any(v is not None for v in (project_path, output_dir, target_gain, tolerance_pct,
                                   adjust_component, candidate_values)):
        from .gain_acceptance import GainGoal
        from .native_gain_task import accept_gain

        _require_ac_access("run_ac_single_frequency")
        if len(output_names) != 2 or target_gain is None or tolerance_pct is None:
            raise ValueError("请按 [输入, 输出] 指定电压探针、target_gain 和 tolerance_pct。")
        goal = GainGoal(frequency, target_gain, tolerance_pct, *output_names)
        return accept_gain(project_path=project_path, output_dir=output_dir, goal=goal,
                           timeout=timeout, adjust_component=adjust_component, candidate_values=candidate_values)
    return client.run_ac_single_frequency(output_names, frequency, timeout, max_points)


@mcp.tool()
def set_input_data_sampled(
    input_name: str,
    sample_rate: float,
    values: list[float],
    repeat_flag: bool = False,
) -> dict:
    """Inject a sampled waveform into a simulation input."""
    return client.set_input_data_sampled(input_name, sample_rate, values, repeat_flag)


@mcp.tool()
def set_input_data_raw(
    input_name: str,
    times: list[float],
    values: list[float],
    repeat_flag: bool = False,
) -> dict:
    """Inject a raw (time, value) waveform into a simulation input."""
    return client.set_input_data_raw(input_name, times, values, repeat_flag)


@mcp.tool()
def clear_input_data(input_name: str) -> dict:
    """Clear injected data from a simulation input."""
    return client.clear_input_data(input_name)


@mcp.tool()
def stop_simulation() -> dict:
    """Stop the currently running simulation."""
    return client.stop_simulation()


@mcp.tool()
def save_circuit(path: str | None = None) -> dict:
    """Save the circuit, optionally to a new path."""
    return {"path": client.save_circuit(path)}


@mcp.tool()
def get_circuit_image(path: str, image_format: int = 0) -> dict:
    """Export the circuit schematic as an image."""
    return {"path": client.get_circuit_image(path, image_format)}


@mcp.tool()
def report_netlist(path: str, probes_flag: bool = False, fmt: int = 0) -> dict:
    """Export the SPICE netlist to a text file."""
    return {"path": client.report_netlist(path, probes_flag, fmt)}


@mcp.tool(com_serialized=False)
def snapshot_open_circuit(
    output_dir: str,
    probes_flag: bool = False,
    fmt: int = 0,
    allow_unsupported: bool = False,
) -> dict[str, Any]:
    """Export the open Multisim circuit into a validated design snapshot.

    The source ``.ms14`` remains untouched. The exported netlist and snapshot
    are written only below ``output_dir``; COM enumeration is retained as
    evidence alongside the parsed ``CircuitDesign``.
    """
    if not isinstance(output_dir, str) or not output_dir.strip():
        raise ValueError("output_dir must not be empty")
    if not isinstance(probes_flag, bool) or not isinstance(allow_unsupported, bool):
        raise ValueError("probes_flag and allow_unsupported must be booleans")
    if isinstance(fmt, bool) or not isinstance(fmt, int) or not 0 <= fmt <= 32:
        raise ValueError("fmt must be an integer between 0 and 32")
    unresolved = Path(output_dir).expanduser()
    if unresolved.is_symlink():
        raise ValueError("output_dir must not be a symbolic link")
    root = unresolved.resolve()
    if root == Path(root.anchor):
        raise ValueError("output_dir must not be a filesystem root")
    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        raise FileExistsError("snapshot output directory must be empty")
    with tempfile.TemporaryDirectory(dir=root, prefix=".ms-snapshot-") as folder:
        staged = Path(folder)
        snapshot = _export_snapshot(staged, probes_flag, fmt, allow_unsupported)
        netlist = staged / "multisim-exported.cir"
        metadata = staged / "design-snapshot.json"
        snapshot["netlist_path"] = str(root / netlist.name)
        snapshot["snapshot_path"] = str(root / metadata.name)
        if snapshot["export_result"] == str(netlist):
            snapshot["export_result"] = snapshot["netlist_path"]
        metadata.write_text(
            json.dumps(snapshot, ensure_ascii=False, allow_nan=False, indent=2) + "\n",
            encoding="utf-8",
        )
        if any(entry != staged for entry in root.iterdir()):
            raise FileExistsError("snapshot output directory changed during export")
        # Publish without replacing concurrent writers. Only undo files we created.
        created: list[tuple[Path, os.stat_result]] = []
        try:
            for source in (netlist, metadata):
                target = root / source.name
                with source.open("rb") as src, target.open("xb") as dest:
                    created.append((target, os.fstat(dest.fileno())))
                    shutil.copyfileobj(src, dest)
        except Exception:
            for target, identity in created:
                if target.is_file() and os.path.samestat(identity, target.lstat()):
                    target.unlink()
            raise
        return snapshot


def _export_snapshot(root: Path, probes_flag: bool, fmt: int, allow_unsupported: bool) -> dict[str, Any]:
    netlist_path = root / "multisim-exported.cir"
    exported = client.report_netlist(str(netlist_path), probes_flag, fmt)
    try:
        snapshot = _snapshot_from_export(
            netlist_path,
            snapshot_path,
            probes_flag,
            fmt,
            allow_unsupported,
            exported,
        )
    except BaseException:
        # The tool requires an empty output_dir, so a rejected half-export
        # would make every retry in the same directory fail forever.
        for created in (netlist_path, snapshot_path):
            with contextlib.suppress(OSError):
                created.unlink()
        raise
    return snapshot


def _snapshot_from_export(
    netlist_path: Path,
    snapshot_path: Path,
    probes_flag: bool,
    fmt: int,
    allow_unsupported: bool,
    exported: dict[str, Any],
) -> dict[str, Any]:
    if not netlist_path.is_file():
        raise RuntimeError("Multisim did not produce the requested netlist export")
    netlist = netlist_path.read_text(encoding="utf-8")
    snapshot = build_existing_design_snapshot(
        netlist,
        circuit_info=client.circuit_info(),
        components=client.enum_components(0),
        inputs=client.enum_inputs(0),
        outputs=client.enum_outputs(0),
        allow_unsupported=allow_unsupported,
    )
    parameter_evidence: list[dict[str, Any]] = []
    for component in snapshot["design"].get("components", []):
        refdes = component.get("refdes") if isinstance(component, Mapping) else None
        kind = str(component.get("kind") or "").upper() if isinstance(component, Mapping) else ""
        if not isinstance(refdes, str) or kind not in {"R", "C", "L"}:
            continue
        try:
            parameter_evidence.append({"component": refdes, **client.get_rlc_value(refdes)})
        except Exception as exc:
            parameter_evidence.append(
                {
                    "component": refdes,
                    "state": "unavailable",
                    "error": str(exc),
                }
            )
    snapshot = enrich_snapshot_with_com_parameters(snapshot, parameter_evidence)
    source_file = Path(str(snapshot.get("source_file") or ""))
    expected_refdes = {
        str(component.get("refdes"))
        for component in snapshot["design"].get("components", [])
        if isinstance(component, Mapping) and component.get("refdes")
    }
    native_evidence: dict[str, Any]
    try:
        if source_file.is_symlink() or not source_file.is_file():
            raise FileNotFoundError("open circuit source file is unavailable")
        if source_file.suffix.casefold() != ".ms14":
            raise ValueError("open circuit source is not an .ms14 file")
        with tempfile.TemporaryDirectory(prefix="multisim-mcp-native-metadata-") as temp:
            local_source = Path(temp) / "source.ms14"
            local_xml = Path(temp) / "source.ms14.xml"
            shutil.copy2(source_file, local_source)
            codec.decode(str(local_source), str(local_xml))
            native_evidence = extract_native_component_metadata(
                str(local_xml), expected_refdes=expected_refdes
            )
    except Exception as exc:
        native_evidence = {
            "schema_version": 1,
            "kind": "multisim-mcp-native-component-metadata",
            "state": "unavailable",
            "component_count": 0,
            "components": [],
            "error": str(exc)[:512],
            "raw_model_material_included": False,
        }
    snapshot = enrich_snapshot_with_native_metadata(snapshot, native_evidence)
    snapshot["export_result"] = exported
    return snapshot


@mcp.tool(com_serialized=False)
def run_native_parameter_sweep(
    readiness: Mapping[str, Any],
    candidates: list[Any],
    output_name: str,
    approval: Mapping[str, Any],
    analysis: str = "dc",
    timeout: float = 30.0,
    max_points: int = 500,
    num_samples: int = 500,
    sample_rate: float = 100_000.0,
    duration: float = 0.001,
    num_frequency_points: int = 20,
    start_frequency: float = 100.0,
    stop_frequency: float = 1_000_000.0,
) -> dict[str, Any]:
    """Run an approved, bounded COM sweep and restore every original R/L/C value."""
    if not isinstance(output_name, str) or not output_name.strip() or "\x00" in output_name:
        raise ValueError("output_name must be a non-empty signal name")
    analysis = str(analysis).strip().lower()
    if analysis not in {"dc", "transient", "ac"}:
        raise ValueError("analysis must be one of: dc, transient, ac")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < float(timeout) <= 600:
        raise ValueError("timeout must be between 0 and 600 seconds")
    if isinstance(max_points, bool) or not isinstance(max_points, int) or not 1 <= max_points <= 10_000:
        raise ValueError("max_points must be between 1 and 10000")
    if isinstance(num_samples, bool) or not isinstance(num_samples, int) or not 1 <= num_samples <= 100_000:
        raise ValueError("num_samples must be between 1 and 100000")
    if isinstance(sample_rate, bool) or not isinstance(sample_rate, (int, float)) or not math.isfinite(float(sample_rate)) or not 1.0 <= float(sample_rate) <= 10_000_000.0:
        raise ValueError("sample_rate must be between 1 and 10000000 Hz")
    combinations, refdes_list = prepare_native_sweep(readiness, candidates, approval)
    circuit = client.circuit_info()
    available = {
        str(item).casefold()
        for item in (client.enum_components(0) or [])
        if isinstance(item, str) and item.strip()
    }
    missing = [refdes for refdes in refdes_list if refdes.casefold() not in available]
    if missing:
        raise ValueError(f"R/L/C components are not open in Multisim: {missing}")
    original_values: dict[str, float] = {}
    for refdes in refdes_list:
        original_values[refdes] = float(client.get_rlc_value(refdes)["value"])
    results: list[dict[str, Any]] = []
    execution_error: str | None = None
    restore_errors: list[dict[str, str]] = []
    try:
        for parameters in combinations:
            for refdes, value in parameters.items():
                client.set_rlc_value(refdes, value)
            try:
                if analysis == "dc":
                    outcome = client.run_dc_operating_point([output_name], float(timeout), max_points)
                elif analysis == "transient":
                    outcome = client.run_transient(output_name, float(sample_rate), num_samples, float(duration), False, float(timeout), max_points)
                else:
                    outcome = client.run_ac_sweep([output_name], 0, num_frequency_points, float(start_frequency), float(stop_frequency), float(timeout), max_points)
                outcome["execution_backend"] = "native-com"
            except Exception as native_exc:
                # ReportNetlist exports connectivity tables, not a SPICE deck.
                # Preserve the failure and restore values in the enclosing finally.
                raise RuntimeError(
                    "Native analysis failed; no executable-netlist fallback is available: "
                    + str(native_exc)[:512]
                ) from native_exc
            if outcome.get("timed_out") or outcome.get("ready") is not True:
                raise RuntimeError("Native analysis did not return ready outputs")
            results.append({"parameters": parameters, "analysis": outcome})
    except Exception as exc:
        execution_error = str(exc)[:1024]
    finally:
        for refdes, value in original_values.items():
            try:
                client.set_rlc_value(refdes, value)
            except Exception as exc:
                restore_errors.append({"component": refdes, "error": str(exc)[:512]})
    restored = not restore_errors
    return {
        "state": "completed" if execution_error is None and restored else "failed",
        "analysis": analysis,
        "circuit": circuit,
        "combination_count": len(combinations),
        "result_count": len(results),
        "results": results,
        "original_values": original_values,
        "restored_original_values": restored,
        "restore_errors": restore_errors,
        "error": execution_error,
        "source_mutated": False,
        "in_memory_mutated": True,
        "next_step": "review_sweep_results" if execution_error is None and restored else "repair_restore_failure",
    }


@mcp.tool(com_serialized=False)
def rank_native_sweep_results(
    sweep_result: Mapping[str, Any], objective: Mapping[str, Any]
) -> dict[str, Any]:
    """Rank completed native sweep records against an explicit scalar objective."""
    return rank_native_sweep_records(sweep_result, objective)


@mcp.tool(com_serialized=False)
def prepare_native_sweep_patch(
    readiness: Mapping[str, Any], ranking: Mapping[str, Any]
) -> dict[str, Any]:
    """Prepare a standard reversible DesignPatch from the best native sweep result."""
    return build_native_sweep_patch(readiness, ranking)


@mcp.tool(com_serialized=False)
def apply_native_sweep_patch_to_copy(
    draft: Mapping[str, Any], output_path: str, approval: Mapping[str, Any]
) -> dict[str, Any]:
    """Apply an approved native sweep patch to a new .ms14 copy and reopen the source."""
    verified = validate_native_sweep_patch_draft(draft)
    if not isinstance(approval, Mapping):
        raise ValueError("approval must be an object")
    allowed = {"approved", "write_copy", "reopen_source", "preserve_source", "source_saved", "draft_digest", "review_note"}
    unknown = set(approval) - allowed
    if unknown:
        raise ValueError(f"approval contains unknown fields: {sorted(unknown)}")
    for key in ("approved", "write_copy", "reopen_source", "preserve_source", "source_saved"):
        if approval.get(key) is not True:
            raise ValueError(f"approval.{key} must be true")
    if approval.get("draft_digest") != verified["draft_digest"]:
        raise ValueError("approval.draft_digest does not match the draft")
    if not isinstance(output_path, str) or not output_path.strip() or "\x00" in output_path:
        raise ValueError("output_path must be a non-empty path")
    source = Path(str(verified["circuit"]["file"])).expanduser().resolve()
    destination = Path(output_path).expanduser().resolve()
    if source == destination:
        raise ValueError("output_path must differ from the source circuit")
    if source.suffix.casefold() != ".ms14" or destination.suffix.casefold() != ".ms14":
        raise ValueError("source and output paths must end with .ms14")
    if source.is_symlink() or not source.is_file():
        raise ValueError("source circuit must be an existing regular file")
    if destination.exists():
        raise FileExistsError(f"refusing to overwrite existing output: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    current = client.circuit_info()
    current_file = Path(str(current.get("file", ""))).expanduser().resolve()
    if current_file != source:
        raise ValueError("the open Multisim circuit does not match the approved draft source")
    patch = verified["_patch"]
    originals: dict[str, float] = {}
    for operation in patch.operations:
        refdes = operation.target.removesuffix(".value")
        measured = client.get_rlc_value(refdes)
        value = measured.get("value") if isinstance(measured, Mapping) else None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            raise ValueError(f"unable to read a finite COM value for {refdes}")
        expected = float(parse_spice_scalar(str(operation.before)))
        if not math.isclose(float(value), expected, rel_tol=1e-9, abs_tol=1e-18):
            raise ValueError(f"current COM value for {refdes} does not match the approved before value")
        originals[refdes] = float(value)
    opened_copy = False
    saved_copy = False
    reopened_source = False
    execution_error: str | None = None
    try:
        shutil.copy2(source, destination)
        client.open_circuit(str(destination))
        opened_copy = True
        for operation in patch.operations:
            refdes = operation.target.removesuffix(".value")
            client.set_rlc_value(refdes, float(parse_spice_scalar(str(operation.after))))
        client.save_circuit()
        saved_copy = True
    except Exception as exc:
        execution_error = str(exc)[:1024]
    finally:
        if opened_copy and approval.get("reopen_source") is True:
            try:
                client.open_circuit(str(source))
                reopened_source = True
            except Exception as exc:
                execution_error = execution_error or str(exc)[:1024]
    return {
        "state": "completed" if saved_copy and reopened_source and execution_error is None else "failed",
        "source_path": str(source),
        "output_path": str(destination),
        "saved_copy": saved_copy,
        "reopened_source": reopened_source,
        "source_mutated": False,
        "unsaved_source_changes_preserved": False,
        "original_values": originals,
        "error": execution_error,
        "next_step": "verify_native_patch_copy" if saved_copy and reopened_source and execution_error is None else "inspect_failed_copy",
    }


@mcp.tool(com_serialized=False)
def compare_native_sweep_baseline(ranking: Mapping[str, Any]) -> dict[str, Any]:
    """Compare the best native sweep candidate against the original-value baseline."""
    return compare_native_sweep_records(ranking)


@mcp.tool(com_serialized=False)
def export_native_sweep_report(
    comparison: Mapping[str, Any],
    output_dir: str,
    optimized_copy_path: str | None = None,
    sweep_result: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Export a bilingual native sweep comparison report and integrity manifest."""
    return write_native_sweep_report(
        comparison, output_dir, optimized_copy_path, sweep_result
    )


@mcp.tool()
def report_bom(path: str, real_flag: bool = False, fmt: int = 0) -> dict:
    """Export the bill of materials to a text file."""
    return {"path": client.report_bom(path, real_flag, fmt)}


@mcp.tool()
def do_command_line(command_file: str, log_file: str) -> dict:
    """Run an unrestricted Multisim command file when explicitly enabled.

    This advanced tool is disabled by default because command files can access
    the filesystem and may expose engine-specific command execution features.
    """
    if not unsafe_commands_enabled():
        raise RuntimeError(
            "do_command_line is disabled by default. Set "
            f"{UNSAFE_COMMANDS_ENV}=1 only in a trusted local environment."
        )
    return {"path": client.do_command_line(command_file, log_file)}


def _copy_run_artifacts(work_dir: str, output_dir: str, overwrite: bool) -> list[str]:
    os.makedirs(output_dir, exist_ok=True)
    sources = [
        (name, os.path.join(work_dir, name))
        for name in ("data.csv", "result.raw", "run.log", "run.txt", "circuit.cir")
        if os.path.exists(os.path.join(work_dir, name))
    ]
    if not overwrite:
        collisions = [
            os.path.join(output_dir, name)
            for name, _ in sources
            if os.path.exists(os.path.join(output_dir, name))
        ]
        if collisions:
            raise FileExistsError(
                "Refusing to overwrite existing experiment artifacts: "
                + ", ".join(collisions)
            )
    copied: list[str] = []
    for name, source in sources:
        destination = os.path.join(output_dir, name)
        shutil.copy2(source, destination)
        copied.append(destination)
    return copied


def _run_spice_netlist_impl(
    netlist: str,
    commands: str,
    output_dir: str | None = None,
    timeout: float = 120.0,
    max_points: int = 2000,
    unsafe_commands: bool = False,
    overwrite: bool = False,
    cancel_requested: Callable[[], bool] | None = None,
    heartbeat: Callable[[], None] | None = None,
    *,
    experiment_worker: MultisimWorkerProcess | None = None,
) -> dict:
    session = client if experiment_worker is None else WorkerMultisimClient(experiment_worker)
    if not netlist.strip():
        raise ValueError("netlist must not be empty")
    if len(netlist.encode("utf-8")) > 2_000_000:
        raise ValueError("netlist exceeds the 2 MB safety limit")
    if not math.isfinite(timeout) or timeout <= 0 or timeout > 3600:
        raise ValueError("timeout must be between 0 and 3600 seconds")
    if max_points <= 0 or max_points > 100_000:
        raise ValueError("max_points must be between 1 and 100000")

    if unsafe_commands:
        if not unsafe_commands_enabled():
            raise RuntimeError(
                f"unsafe_commands requires the explicit {UNSAFE_COMMANDS_ENV}=1 opt-in"
            )
        accepted_commands = [
            line.strip() for line in commands.splitlines() if line.strip()
        ]
    else:
        validate_spice_netlist(netlist)
        accepted_commands = validate_analysis_commands(commands)
    simulation_netlist = prepare_simulation_netlist(netlist)
    validate_spice_netlist(simulation_netlist)

    run_id = f"msre_{uuid.uuid4().hex[:16]}"
    work_root = os.environ.get("MULTISIM_MCP_WORKDIR") or r"C:\msre_exp"
    if " " in work_root:
        raise ValueError(
            "MULTISIM_MCP_WORKDIR must not contain spaces because Multisim's "
            "command engine rejects spaced command-file paths"
        )
    work_dir = os.path.join(work_root, run_id)
    os.makedirs(work_dir, exist_ok=True)
    netlist_path = os.path.join(work_dir, "circuit.cir")
    command_path = os.path.join(work_dir, "run.txt")
    log_path = os.path.join(work_dir, "run.log")
    raw_path = os.path.join(work_dir, "result.raw")

    with open(netlist_path, "w", encoding="utf-8") as fh:
        fh.write(simulation_netlist)

    kept = [f"source {netlist_path}", *accepted_commands, f"write {raw_path}"]
    with open(command_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(kept) + "\n")

    try:
        session.circuit
    except RuntimeError as exc:
        if str(exc) != "No circuit is open":
            raise
        # Multisim exposes DoCommandLine on a circuit object even though the
        # command file immediately sources the authoritative SPICE netlist.
        # A blank document is therefore required for standalone simulations
        # and sweep workers that did not first build/open a schematic.
        session.new_circuit()
    result = session.run_command_file(
        command_path,
        log_path,
        timeout,
        cancel_requested=cancel_requested,
        heartbeat=heartbeat,
    )
    if result.get("cancelled"):
        raise InterruptedError("Experiment cancellation requested")
    parsed = None
    if os.path.exists(raw_path) and os.path.getsize(raw_path) > 0:
        parsed = parse_raw(raw_path)

    summary = {
        "run_id": run_id,
        "work_dir": work_dir,
        "netlist": netlist_path,
        "commands": command_path,
        "log": log_path,
        "raw": raw_path if parsed else None,
        "state": result.get("state"),
        "timed_out": result.get("timed_out", False),
        "last_error": result.get("last_error", ""),
        "log_tail": (result.get("log") or "")[-2000:],
        "safe_commands": not unsafe_commands,
    }
    if parsed:
        csv_path = write_csv(os.path.join(work_dir, "data.csv"), parsed)
        summary["csv"] = csv_path
        summary["plotname"] = parsed["header"].get("plotname", "")
        summary["columns"] = parsed["columns"]
        summary["n_points"] = parsed["n_points"]
        summary["measurements"] = summarize_columns(parsed)
        summary["digital_observation"] = build_digital_observation_evidence(
            netlist,
            parsed["columns"],
            backend_id="multisim",
        )
        step = max(1, math.ceil(parsed["n_points"] / max(1, int(max_points))))
        summary["rows"] = parsed["rows"][::step][:max_points]

    summary["success"] = (
        parsed is not None
        and not summary["timed_out"]
        and summary.get("state") == 0
    )
    if output_dir:
        output_dir = os.path.abspath(output_dir)
        summary["artifacts"] = _copy_run_artifacts(
            work_dir, output_dir, overwrite=overwrite
        )
        summary["output_dir"] = output_dir
    # Transient-convergence rescue hint.  The LM158/LM324 vendor macro used by
    # the LED practice boards aborts "Unable to converge" mid-ramp unless the
    # netlist carries rshunt + gear (see make_v6_netlists.py CONV_OPTIONS).
    # Surface the known fix next to the failure instead of a bare error.
    # NOTE: the engine reports success=True even for an aborted transient
    # (partial raw data still parses), so the log is scanned unconditionally.
    log_text = ""
    try:
        log_text = Path(str(summary["log"])).read_text(
            encoding="utf-8", errors="replace"
        )
    except OSError:
        log_text = str(summary.get("log_tail") or "")
    lowered = log_text.lower()
    if "unable to converge" in lowered or "error: matrix is singular" in lowered:
        summary["convergence_hint"] = (
            "Transient failed to converge. Known fix for op-amp macro "
            "circuits (LM158/LM324 etc.): add '.options rshunt=3e11 "
            "method=gear' to the netlist (rshunt gives every node a DC "
            "path, gear stabilises the integrator ramp; both together are "
            "required). See breathing_led_v7.cir for a working example."
        )
    return summary


@mcp.tool()
def run_spice_netlist(
    netlist: str | dict[str, Any],
    commands: str,
    output_dir: str | None = None,
    timeout: float = 120.0,
    max_points: int = 2000,
    unsafe_commands: bool = False,
    overwrite: bool = False,
    backend: str = _DEFAULT_SPICE_BACKEND,
    engine_version: str | None = None,
) -> dict:
    """Simulate SPICE or a CircuitDesign on Multisim/ngspice, or a structured linear design on GNUCAP (op) or LTspice (op, dc, ac).

    For dual-opamp-v1/v2 or rail-sar-v1/v2/v3/v4/v5/v6/v7/v8/v9/v10/v11/v12/v13/v14/v15/v16/v17 (v5/v6/v7/v8/v9/v10/v11/v12/v13/v14/v15/v16/v17 also run LTspice 26.1.1), use ngspice and commands="verify_substitution" in a new output_dir.
    The default path rejects scripting, shell escapes, file commands, and
    arbitrary command sourcing. Unrestricted engine commands require both the
    ``unsafe_commands`` argument and an explicit server-side environment flag.
    """
    backend_id = backend.strip().casefold()
    if _PLATFORM and backend_id != _PLATFORM_ID:
        raise ValueError(f"This connection uses {_PLATFORM_ID}.")
    if commands == "verify_substitution":
        if backend_id != "ngspice" or unsafe_commands or overwrite:
            raise ValueError("替代料复核仅支持 ngspice 安全模式和新目录。")
        from .opamp_substitution import verify

        return verify(netlist, output_dir, timeout=timeout, engine_version=engine_version)
    if isinstance(netlist, dict):
        design = CircuitDesign.from_dict(netlist)
        netlist = circuit_design_to_spice(design)
    else:
        design = circuit_design_from_spice(
            netlist, title="Standalone SPICE simulation", allow_unsupported=True
        )
    service = _eda_application_service()
    if engine_version is not None:
        required = BackendCompatibilityRequest(
            backend_id=backend_id, operation="simulate",
            design_schema_version=design.schema_version, engine_version=engine_version,
        )
        service.negotiate(required)
        if backend_id == "multisim":
            observed = str(client.connect().get("version", "")).removeprefix("Multisim ").strip()
            if observed != required.engine_version:
                raise ValueError(f"installed Multisim version {observed!r} differs from requested {required.engine_version!r}")
    execution = service.simulate(
        backend_id,
        SimulationRequest(
            design=design,
            commands=commands,
            output_directory=output_dir or None,
            timeout_seconds=timeout,
            max_points=max_points,
            unsafe_commands=unsafe_commands,
            overwrite=overwrite,
        ),
    )
    result = _eda_compatibility_result(execution)
    if backend_id == "ngspice":
        result = _enrich_ngspice_result(result, netlist)
    return result


def _require_schematic_prerequisites(parsed: Any) -> None:
    """Fail early with setup guidance before native schematic generation."""
    completeness = template_completeness()
    required = ("minimal.ms14.xml", "wire.xml")
    missing = [
        name
        for name in required
        if not any((path / name).is_file() for path in completeness["search_paths"])
    ]
    used_kinds = {
        item.kind
        for item in getattr(parsed, "components", ())
        if item.kind in COMPONENT_DEFINITIONS
    }
    missing_by_kind = completeness["missing_by_kind"]
    missing_used = sorted(kind for kind in used_kinds if missing_by_kind.get(kind))
    problems: list[str] = []
    if missing:
        problems.append("missing base templates: " + ", ".join(missing))
    if missing_used:
        problems.append(
            "missing templates for requested components: "
            + ", ".join(
                f"{kind} ({', '.join(missing_by_kind[kind])})"
                for kind in missing_used
            )
        )
    from .multisim_client import Ms14Codec
    for tool in ("ewd", "ewe"):
        try:
            Ms14Codec._base_cmd(tool)
        except (OSError, RuntimeError, ValueError) as exc:
            problems.append(f"{tool}/ewe codec unavailable: {exc}")
            break
    if problems:
        if completeness.get("maintenance", {}).get("state") == "pending":
            raise RuntimeError(
                "Schematic templates pending. Offline builds do not activate Multisim. "
                "Run python -m multisim_mcp doctor --connect to initialize on a private desktop."
            )
        raise RuntimeError(
            "Schematic prerequisites are not ready: "
            + "; ".join(problems)
            + ". Generate a local component pack with "
              "tools/bootstrap_local_component_pack.py, set "
              "MULTISIM_MCP_TEMPLATE_DIR, and install "
              "electronics-workbench-decoder@0.2.0 with real node.exe "
              "(or set MULTISIM_MCP_EWD and MULTISIM_MCP_EWE to dist/*.js)."
        )


def _create_schematic_impl(
    netlist: str,
    output_ms14: str,
    probe_nets: list[str] | None,
    include_experimental_probes: bool,
    open_after_build: bool,
    image_path: str | None,
    overwrite: bool,
    component_positions: dict[str, Any] | None = None,
    min_sheet_size: tuple[float, float] | None = None,
    verify: bool = True,
    require_layout_pass: bool = False,
    component_orientations: dict[str, str] | None = None,
    critical_nets: list[str] | None = None,
    *,
    experiment_worker: MultisimWorkerProcess | None = None,
) -> dict:
    session = client if experiment_worker is None else WorkerMultisimClient(experiment_worker)
    encoder = codec if experiment_worker is None else WorkerMs14Codec(experiment_worker)
    validate_spice_netlist(netlist)
    parsed = parse_netlist(netlist)
    if parsed.unsupported:
        preview = "; ".join(parsed.unsupported[:8])
        raise ValueError(
            "The schematic builder currently supports passive RLC, independent and "
            "behavioral/linear controlled sources, transmission lines, modeled "
            "diode/BJT/MOSFET/JFET/MESFET/switch devices, OPAMP5/TIMER8/DFF8, K/T/O/U, "
            "generic two-to-sixteen-terminal subcircuits, digital devices, and "
            "XFG/XSC virtual instruments "
            f"components only. Unsupported netlist lines: {preview}"
        )
    if not parsed.components:
        raise ValueError("The netlist contains no supported components")

    output_path = Path(output_ms14).expanduser().resolve()
    if output_path.suffix.lower() != ".ms14":
        raise ValueError("output_ms14 must end with .ms14")
    xml_path = Path(str(output_path) + ".xml")
    image = Path(image_path).expanduser().resolve() if image_path else None
    layout_report_path = output_path.with_name(output_path.stem + ".layout-validation.json")
    preflight_paths = [output_path, xml_path, layout_report_path]
    if image is not None:
        preflight_paths.append(image)
    for path in preflight_paths:
        if path.exists() and not overwrite:
            raise FileExistsError(f"Refusing to overwrite existing file: {path}")
    if verify and (open_after_build or image_path):
        from .first_run import ensure_for_build
        # A standalone build can fail before open_circuit. Do not leave the
        # long-lived server session holding the temporary blank design.
        ensure_for_build(experiment_worker)
    _require_schematic_prerequisites(parsed)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    selected_probes = probe_nets if include_experimental_probes else []
    build_result = build_schematic(
        netlist,
        xml_path,
        probe_nets=selected_probes,
        component_positions=component_positions,
        min_sheet_size=min_sheet_size,
        component_orientations=component_orientations,
        **({"critical_nets": critical_nets} if critical_nets else {}),
    )
    # Persist the deterministic geometry preflight next to the editable
    # schematic so later import/repair steps can inspect the exact build.
    if layout_report_path.exists() and not overwrite:
        raise FileExistsError(f"Refusing to overwrite existing file: {layout_report_path}")
    layout_report_path.write_text(
        json.dumps(build_result.get("layout_validation", {}), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    layout_validation = build_result.get("layout_validation", {})
    if require_layout_pass and layout_validation.get("status") != "pass":
        findings = layout_validation.get("findings", [])
        finding_count = len(findings) if isinstance(findings, list) else 0
        return {
            "success": False,
            "maturity": "experimental",
            "supported_schematic_components": list(COMPONENT_DEFINITIONS),
            "build": build_result,
            "layout_validation": layout_validation,
            "layout_validation_path": str(layout_report_path),
            "experimental_probes": include_experimental_probes,
            "delivery_status": "blocked-layout",
                "error": {
                    "type": "LayoutValidationError",
                    "message": (
                        "Schematic delivery blocked because layout validation "
                        "did not pass. The partial build already wrote the XML "
                        "and the layout report next to the target, so retry "
                        "with overwrite=True after fixing the findings."
                    ),
                    "finding_count": finding_count,
                },
        }
    encode_result = encoder.encode(str(xml_path), str(output_path))
    result: dict = {
        "success": True,
        "maturity": "experimental",
        "supported_schematic_components": list(COMPONENT_DEFINITIONS),
        "build": build_result,
        "encode": encode_result,
        "ms14": str(output_path),
        "xml": str(xml_path),
        "layout_validation": layout_validation,
        "layout_validation_path": str(layout_report_path),
        "experimental_probes": include_experimental_probes,
    }

    # verify=False is the fast path: pure XML build, no COM round-trip.
    # Multisim is not launched, nothing is enumerated; run
    # create_schematic_from_netlist(verify=True) (default) afterwards, or
    # open_circuit + snapshot_open_circuit, to validate against the live app.
    if not verify:
        result["verification"] = {"skipped": True, "reason": "verify=False"}
        result["fast_build"] = True
        # Without a live round-trip there is no fresh topology evidence, and a
        # report left by an earlier build would look authoritative.
        stale_diff = output_path.with_name(output_path.stem + ".topology-diff.json")
        if stale_diff.exists():
            stale_diff.unlink()
            result["removed_stale_topology_diff"] = str(stale_diff)
        return result

    if open_after_build or image_path:
        result["open"] = session.open_circuit(str(output_path))
        result["verification"] = {
            "components": session.enum_components(0),
            "inputs": session.enum_inputs(0),
            "outputs": session.enum_outputs(0),
        }
        verification_path = Path(str(output_path) + ".verification.netlist")
        # ReportNetlist is not usable on every supported Multisim build: 14.0
        # answers E_ACCESSDENIED (-2147024891) for this call on any document,
        # including NI's own sample circuits.  Treat that as a missing evidence
        # source rather than an unopenable design; the remaining checks below
        # then report their honest (partial) verdict instead of aborting the
        # whole experiment pipeline.
        netlist_export_error: str | None = None
        try:
            session.report_netlist(str(verification_path), False, 0)
            exported = (
                verification_path.read_text(encoding="utf-8", errors="replace")
                if verification_path.is_file()
                else ""
            )
        except Exception as exc:
            netlist_export_error = str(exc)[:512] or type(exc).__name__
            exported = ""
        finally:
            verification_path.unlink(missing_ok=True)
        if netlist_export_error is None:
            result["verification"]["netlist_export"] = {"available": True}
        else:
            result["verification"]["netlist_export"] = {
                "available": False,
                "error": netlist_export_error,
                "impact": (
                    "round-trip topology and pin-connection text checks are "
                    "reported as unverified; native component presence falls back "
                    "to EnumComponents enumeration"
                ),
            }
        # Virtual instruments (oscilloscope XSC*, function generator XFG*)
        # have no SPICE netlist body by nature, so ReportNetlist never shows
        # them; expecting their refdes in the exported text would flag every
        # build with an instrument as "missing".  They are verified against
        # the live EnumComponents list below instead.
        expected_specs = [
            item for item in parsed.components
            if item.kind != "GND" and item.kind not in {"OSC6", "XFG3"}
        ]
        # Multisim omits a net that terminates at one dangling model pin when
        # it reopens a schematic.  This is expected for unused macro outputs
        # (for example the final ~Q of a counter), and does not indicate that
        # a component or a connected wire was lost.  Keep every net with at
        # least two source pins as a strict round-trip requirement; retain the
        # omitted singleton names in the diagnostic for transparency.
        net_pin_counts: dict[str, int] = {}
        for spec in expected_specs:
            for node in spec.nodes:
                if node == "0":
                    continue
                net_pin_counts[node] = net_pin_counts.get(node, 0) + 1
        required_nets = sorted(
            node for node, count in net_pin_counts.items() if count >= 2
        )
        dangling_nets = sorted(
            node for node, count in net_pin_counts.items() if count == 1
        )
        if netlist_export_error is None:
            topology_diff = compare_roundtrip_topology(
                (spec.refdes for spec in expected_specs),
                required_nets,
                exported,
            )
        else:
            topology_diff = {
                "schema_version": 1,
                "status": "unverified",
                "expected_component_count": len(expected_specs),
                "expected_net_count": len(required_nets),
                "missing_components": [],
                "missing_nets": [],
                "extra_components": [],
                "extra_nets": [],
                "accepted_net_aliases": {},
                "evidence": (
                    "ReportNetlist is unavailable on this Multisim build; the "
                    "reopened design could not be compared against the source netlist"
                ),
            }
        topology_diff["dangling_source_nets"] = dangling_nets
        topology_diff["dangling_nets_policy"] = (
            "singleton source nets are informational; connected nets remain strict"
        )
        declared_ports: dict[str, list[str]] = {}
        native_port_nets: dict[str, dict[str, list[str]]] = {}
        try:
            native_inventory = extract_native_component_metadata(
                str(xml_path),
                expected_refdes={spec.refdes for spec in expected_specs},
            )
            declared_ports = {
                str(item["refdes"]): [str(port) for port in item.get("port_names", [])]
                for item in native_inventory.get("components", [])
                if isinstance(item, Mapping) and item.get("refdes")
            }
            native_port_nets = {
                str(item["refdes"]): {
                    str(port): [str(node) for node in nodes]
                    for port, nodes in (item.get("port_nodes") or {}).items()
                    if isinstance(nodes, list)
                }
                for item in native_inventory.get("components", [])
                if isinstance(item, Mapping) and item.get("refdes")
            }
            topology_diff["native_model_port_inventory"] = {
                "state": native_inventory.get("state"),
                "component_count": native_inventory.get("component_count", 0),
                "source_xml_sha256": native_inventory.get("source_xml_sha256"),
            }
        except Exception as exc:
            topology_diff["native_model_port_inventory"] = {
                "state": "unavailable",
                "error": str(exc)[:512],
            }
        if netlist_export_error is None:
            pin_diff = compare_pin_connections(
                {spec.refdes: list(spec.nodes) for spec in expected_specs},
                exported,
                declared_ports=declared_ports,
                expected_named_ports={
                    spec.refdes: source_port_net_map(spec.kind, spec.nodes)
                    for spec in expected_specs
                    if source_port_net_map(spec.kind, spec.nodes)
                },
                native_port_nets=native_port_nets,
            )
        else:
            pin_diff = {
                "schema_version": 1,
                "status": "unverified",
                "checked_components": 0,
                "unverified_components": [spec.refdes for spec in expected_specs],
                "mismatches": [],
                "evidence": "ReportNetlist is unavailable on this Multisim build",
            }
        topology_diff["pin_connections"] = pin_diff
        topology_diff_path = output_path.with_name(output_path.stem + ".topology-diff.json")
        topology_diff_path.write_text(
            json.dumps(topology_diff, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        result["topology_diff"] = topology_diff
        result["topology_diff_path"] = str(topology_diff_path)
        if netlist_export_error is None and (
            topology_diff["status"] != "pass" or pin_diff["status"] == "fail"
        ):
            missing = topology_diff["missing_components"] + topology_diff["missing_nets"]
            if pin_diff["status"] == "fail":
                missing.append("pin-connections")
            raise RuntimeError("Multisim round-trip topology mismatch: " + ", ".join(missing))
        native_components: dict[str, bool | None] = {}
        native_evidence: dict[str, str] = {}
        enumerated_components = set(result["verification"]["components"])
        # Instruments are placed from the netlist but are NOT listed by
        # EnumComponents; the authoritative presence proof is the exported
        # XML/render (the render shows the scope glyph with its wires).
        result["verification"]["virtual_instruments"] = [
            spec.refdes
            for spec in parsed.components
            if spec.kind in {"OSC6", "XFG3"}
        ]
        for spec in parsed.components:
            if spec.kind in {"OSC6", "XFG3"}:
                # EnumComponents does not list virtual instruments; their
                # survival is proven by the rendered schematic / decoded XML.
                native_components[spec.refdes] = True
                native_evidence[spec.refdes] = (
                    "virtual instrument; not enumerable via COM, verify in render"
                )
        for spec in expected_specs:
            # Multi-section digital parts are reported by Multisim as A1A/U1A
            # while EnumComponents returns their parent reference A1/U1.
            candidates = [spec.refdes]
            if spec.kind.startswith("D"):
                candidates.append(spec.refdes + "A")
            # Vendor-backed five-terminal macro-models and generic X
            # subcircuits can be emitted by Multisim with a section suffix
            # (for example XU1A), while EnumComponents reports the parent
            # reference XU1.
            if spec.kind in {"OPAMP5", "TIMER8", "DFF8", "CD4017", *NATIVE_OPAMP_MODELS} or spec.kind.startswith("XSUB"):
                candidates.append(spec.refdes + "A")
            if spec.kind in {"OSC6", "XFG3"}:
                native_components[spec.refdes] = (
                    spec.refdes.upper()
                    in {name.upper() for name in enumerated_components}
                )
                native_evidence[spec.refdes] = (
                    "virtual-instrument enumeration"
                    if native_components[spec.refdes]
                    else "NOT PRESENT after re-open (Multisim may have dropped it)"
                )
            elif spec.kind in {"TIMER8", "DFF8", "CD4017"}:
                # Multisim keeps vendor timer macro-models as native
                # components, but ReportNetlist may omit their internal
                # digital/macro body. EnumComponents is therefore the
                # authoritative native-presence check for these carriers.
                native_components[spec.refdes] = spec.refdes in enumerated_components
                native_evidence[spec.refdes] = (
                    "native component enumeration; vendor/digital body may be omitted by ReportNetlist"
                )
            elif spec.kind == "K":
                native_components[spec.refdes] = spec.refdes in enumerated_components
                native_evidence[spec.refdes] = "native component enumeration"
            elif netlist_export_error is not None:
                # No ReportNetlist text is available on this build, so presence
                # must be proven by enumeration.  This is the same authoritative
                # check the carriers above already rely on; it proves the
                # component survived the round trip but not its pin-level
                # wiring, which is why topology/pin diffs stay "unverified".
                enumerated_upper = {name.upper() for name in enumerated_components}
                native_components[spec.refdes] = any(
                    candidate.upper() in enumerated_upper for candidate in candidates
                )
                native_evidence[spec.refdes] = (
                    "native component enumeration (ReportNetlist unavailable on this build)"
                )
            else:
                native_components[spec.refdes] = any(
                    re.search(
                        rf"(?<![A-Za-z0-9_]){re.escape(candidate)}(?![A-Za-z0-9_])",
                        exported,
                    )
                    for candidate in candidates
                )
                native_evidence[spec.refdes] = "ReportNetlist text match"
        result["verification"]["native_netlist_components"] = native_components
        result["verification"]["native_component_evidence"] = native_evidence
        # None means "not verifiable on this build": it must not be confused
        # with a negative result, and it must not raise below.
        if netlist_export_error is None:
            native_complete: bool | None = all(native_components.values())
        else:
            native_complete = None
        result["verification"]["native_netlist_complete"] = native_complete
        if native_complete is False:
            missing = [name for name, present in native_components.items() if not present]
            raise RuntimeError(
                "Multisim opened the design but omitted native netlist components: "
                + ", ".join(missing)
            )
    if image_path:
        assert image is not None
        image.parent.mkdir(parents=True, exist_ok=True)
        session.get_circuit_image(str(image), 0)
        result["image"] = str(image)
    return result


def _eda_application_service(*, kicad_version: str | None = None) -> EdaApplicationService:
    """Build the compatibility service without retaining MCP/COM transport state."""
    adapters = (
        MultisimBackend(_create_schematic_impl, _run_spice_netlist_impl),
        NgspiceBackend(),
        KiCadBackend(kicad_version),
        LcedaReviewBackend(),
        GnucapBackend(),
        LtspiceBackend(),
    )
    return EdaApplicationService(
        (adapter for adapter in adapters if not _PLATFORM or adapter.backend_id == _PLATFORM_ID),
        fallback_backends=("gnucap", "ltspice", "lceda-pro"),
    )


def _eda_compatibility_result(execution: BackendExecution) -> dict:
    result = execution.to_dict()["payload"].get("compatibility_result")
    if not isinstance(result, dict):
        raise RuntimeError("EDA backend omitted the compatibility result")
    return result


def _enrich_ngspice_result(result: dict[str, Any], netlist: str) -> dict[str, Any]:
    """Add parsed waveform and digital-observation evidence to a direct run."""
    raw_path = result.get("raw")
    if result.get("success") is True and isinstance(raw_path, str):
        parsed = parse_raw(raw_path)
        result["columns"] = parsed["columns"]
        result["rows"] = parsed["rows"]
        result["n_points"] = parsed["n_points"]
        result["measurements"] = summarize_columns(parsed)
        result["digital_observation"] = build_digital_observation_evidence(
            netlist,
            parsed["columns"],
            backend_id="ngspice",
        )
    result["timed_out"] = bool(
        isinstance(result.get("error"), str)
        and "timeout" in str(result["error"]).casefold()
    )
    result["last_error"] = result.get("error") or ""
    return result


def _run_ngspice_netlist_impl(
    netlist: str,
    commands: str,
    output_dir: str | None = None,
    timeout: float = 120.0,
    max_points: int = 2000,
    unsafe_commands: bool = False,
    overwrite: bool = False,
    cancel_requested: Callable[[], bool] | None = None,
    heartbeat: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Compatibility runner used by the complete open-backend pipeline."""
    if cancel_requested is not None and cancel_requested():
        raise InterruptedError("Experiment cancellation requested")
    if heartbeat is not None:
        heartbeat()
    design = circuit_design_from_spice(
        netlist,
        title="Standalone ngspice simulation",
        allow_unsupported=True,
    )
    ngspice_service = EdaApplicationService(
        [
            NgspiceBackend(
                process_runner=cancellable_process_runner(
                    cancel_requested,
                    heartbeat,
                )
            )
        ]
    )
    execution = ngspice_service.simulate(
        "ngspice",
        SimulationRequest(
            design=design,
            commands=commands,
            output_directory=output_dir or None,
            timeout_seconds=timeout,
            max_points=max_points,
            unsafe_commands=unsafe_commands,
            overwrite=overwrite,
        ),
    )
    result = _enrich_ngspice_result(_eda_compatibility_result(execution), netlist)
    if cancel_requested is not None and cancel_requested():
        raise InterruptedError("Experiment cancellation requested")
    if heartbeat is not None:
        heartbeat()
    return result


@mcp.tool()
def plan_multiboard_engineering_request(
    request: dict[str, Any] | None = None,
    executable_netlist: dict[str, Any] | None = None,
    netlist_approval: dict[str, Any] | None = None,
    vendor_contract: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate a structured multi-board request and return a planning-only contract.

    This tool never opens Multisim, writes a project, or starts simulation.  A
    feasible candidate may include board-local logical artifacts, but native
    generation and acceptance remain a separate explicit step.
    """
    if vendor_contract is not None:
        if executable_netlist is not None or netlist_approval is not None or request is not None:
            raise ValueError("vendor_contract cannot be combined with request or executable netlist")
        from .vendor_multiboard import validate_lm324aj_multiboard_contract
        checked = validate_lm324aj_multiboard_contract(vendor_contract)
        return {
            "status": "planned",
            "verification_status": "unverified",
            "profile": checked["profile"],
            "target_multisim_version": checked["target_multisim_version"],
            "contract_digest": checked["contract_digest"],
            "partition": checked["partition"],
            "fixture_count": len(checked["fixtures"]),
            "limitations": checked["limitations"],
        }
    if executable_netlist is not None or netlist_approval is not None:
        from .signal_multiboard import bind_signal_multiboard_request
        request = bind_signal_multiboard_request(request, executable_netlist, netlist_approval)
    if not isinstance(request, dict):
        raise ValueError("request must be an object")
    return build_engineering_plan(request)


@mcp.tool(com_serialized=False)
def select_multiboard_engineering_candidate(
    plan: dict[str, Any], candidate_index: int | None = None,
) -> dict[str, Any]:
    """Lock a structurally ready multi-board candidate without native execution."""
    if not isinstance(plan, dict):
        raise ValueError("plan must be an object")
    return select_multiboard_candidate_plan(plan, candidate_index)


def _engineering_request_design(
    normalized_request: Mapping[str, Any], plan_digest: str,
) -> CircuitDesign:
    """Convert a validated structured request into the backend-neutral design object."""
    components: list[CircuitComponent] = []
    for index, item in enumerate(normalized_request.get("components", [])):
        if not isinstance(item, Mapping):
            raise ValueError(f"request.components[{index}] must be an object")
        kind = item.get("kind")
        if not isinstance(kind, str) or not kind.strip():
            raise ValueError(
                f"request.components[{index}] requires kind for native acceptance"
            )
        parameters = item.get("parameters", {})
        annotations = item.get("annotations", {})
        if not isinstance(parameters, Mapping) or not isinstance(annotations, Mapping):
            raise ValueError(
                f"request.components[{index}] parameters and annotations must be objects"
            )
        components.append(CircuitComponent(
            refdes=str(item["refdes"]),
            kind=kind.strip(),
            nodes=tuple(str(node) for node in item["nodes"]),
            value=item.get("value"),
            model=item.get("model"),
            parameters=parameters,
            annotations=annotations,
        ))
    if not components:
        raise ValueError("request.components must contain at least one component")
    nets = tuple(dict.fromkeys(
        node for component in components for node in component.nodes
    ))
    return CircuitDesign(
        design_id=f"engineering-{plan_digest[:16]}",
        title=str(normalized_request["title"]),
        components=tuple(components),
        nets=nets,
        annotations={"source": "validated engineering request", "plan_digest": plan_digest},
    )


@mcp.tool()
def run_native_multiboard_acceptance(
    request: dict[str, Any] | None,
    output_directory: str,
    candidate_index: int | None = None,
    execute: bool = False,
    target_multisim_version: str = "14.3",
    analysis: str = "dc",
    analysis_options: dict[str, Any] | None = None,
    executable_netlist: dict[str, Any] | None = None,
    netlist_approval: dict[str, Any] | None = None,
    vendor_contract: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run or preview native acceptance for a selected structured multi-board request.

    The request is re-planned and a structurally ready candidate is selected before
    any schematic or COM work.  Preview mode is side-effect free.  Execution opens,
    saves, reopens, reads back and simulates each board in the installed Multisim
    version, then compares explicit fixture observations and a full-design reference.
    ``analysis`` accepts ``dc`` (default), ``tran`` or ``ac``. Native results
    retain complete sampled axes; TRAN and AC compare every aligned sample
    (AC compares real and imaginary parts) without interpolation by default.
    Set ``analysis_options.series_alignment`` to ``"linear"`` only when
    independently simulated boards have different adaptive axes; the bounded
    resampling basis is recorded in the result. Scalar endpoint values remain
    a report summary only.
    """
    if vendor_contract is not None:
        if executable_netlist is not None or netlist_approval is not None or request is not None:
            raise ValueError("vendor_contract cannot be combined with request or executable netlist")
        from .vendor_multiboard import run_lm324aj_multiboard_acceptance
        return run_lm324aj_multiboard_acceptance(
            vendor_contract, output_directory, execute=execute,
            analysis=analysis, analysis_options=analysis_options,
        )
    if executable_netlist is not None or netlist_approval is not None:
        from .signal_multiboard import run_approved_signal_multiboard
        return run_approved_signal_multiboard(
            request, executable_netlist, netlist_approval, output_directory,
            candidate_index=candidate_index, execute=execute,
            target_multisim_version=target_multisim_version,
            analysis=analysis, analysis_options=analysis_options,
        )
    if not isinstance(request, dict):
        raise ValueError("request must be an object")
    plan = build_engineering_plan(request)
    selected = select_multiboard_candidate_plan(plan, candidate_index)
    normalized = plan["request"]
    design = _engineering_request_design(normalized, plan["plan_digest"])
    result = run_native_multiboard_acceptance_gate(
        design,
        selected["candidate"],
        normalized.get("fixtures", []),
        output_directory,
        execute=execute,
        target_multisim_version=target_multisim_version,
        analysis=analysis,
        analysis_options=analysis_options,
    )
    return {
        **result,
        "engineering_plan_digest": plan["plan_digest"],
        "candidate_index": selected["candidate_index"],
        "selection_digest": selected["selection_digest"],
    }


@mcp.tool()
def plan_model_engineering_request(
    text: str,
    provider_config_path: str | None = None,
    provider: str | None = None,
    fallback_providers: list[str] | None = None,
    allow_failover: bool = False,
    timeout: float = 60.0,
) -> dict:
    """Use a configured model to propose a requirement, then validate it locally.

    The model receives one narrow tool and cannot return a schematic, file path,
    shell command or executable SPICE. The resulting proposal is still only a
    plan until native execution is requested separately.
    """
    return model_plan_engineering_request(
        text, provider_config_path=provider_config_path, provider=provider,
        fallback_providers=tuple(fallback_providers or ()), allow_failover=allow_failover,
        timeout=timeout,
    )


@mcp.tool()
def run_model_engineering_request(
    text: str,
    output_dir: str,
    execute: bool = False,
    provider_config_path: str | None = None,
    provider: str | None = None,
    fallback_providers: list[str] | None = None,
    allow_failover: bool = False,
    timeout: float = 60.0,
) -> dict:
    """Model-propose, locally validate, then optionally run the native RC flow."""
    from multisim_mcp.model_engineering_run import run_model_engineering
    return run_model_engineering(
        text, output_dir, execute=execute, provider_config_path=provider_config_path, provider=provider,
        fallback_providers=tuple(fallback_providers or ()), allow_failover=allow_failover,
        timeout=timeout,
    )


@mcp.tool(com_serialized=False)
def submit_model_engineering_request(
    text: str,
    output_dir: str,
    provider_config_path: str | None = None,
    provider: str | None = None,
    fallback_providers: list[str] | None = None,
    allow_failover: bool = False,
    model_timeout: float = 60.0,
    job_timeout: float = 7200.0,
    heartbeat_timeout: float = 180.0,
) -> JobSubmission:
    """Queue an auditable model-to-Multisim engineering run.

    The worker persists the model plan before native execution and exposes the
    same durable status/SSE contract as other long-running experiment jobs.
    """
    if not isinstance(text, str) or not text.strip() or len(text) > 4000:
        raise ValueError("text must contain 1-4000 characters")
    if not isinstance(output_dir, str) or not output_dir.strip():
        raise ValueError("output_dir must not be empty")
    output_path = Path(output_dir).expanduser().resolve()
    if output_path == Path(output_path.anchor):
        raise ValueError("output_dir must not be a filesystem root")
    if output_path.exists():
        raise FileExistsError("output_dir must be a new directory")
    if isinstance(model_timeout, bool) or not math.isfinite(float(model_timeout)) or not 0 < float(model_timeout) <= 120:
        raise ValueError("model_timeout must be between 0 and 120 seconds")
    if isinstance(job_timeout, bool) or not math.isfinite(float(job_timeout)) or not 1 <= float(job_timeout) <= 86_400:
        raise ValueError("job_timeout must be between 1 and 86400 seconds")
    if float(job_timeout) <= float(model_timeout):
        raise ValueError("job_timeout must exceed model_timeout")
    if isinstance(heartbeat_timeout, bool) or not math.isfinite(float(heartbeat_timeout)) or not 10 <= float(heartbeat_timeout) <= 900:
        raise ValueError("heartbeat_timeout must be between 10 and 900 seconds")
    if float(heartbeat_timeout) <= float(model_timeout):
        raise ValueError("heartbeat_timeout must exceed model_timeout")
    fallbacks = tuple(fallback_providers or ())
    if any(not isinstance(item, str) or not item.strip() for item in fallbacks):
        raise ValueError("fallback_providers must contain non-empty provider ids")
    return _job_manager().submit(
        {
            "job_kind": "model_engineering",
            "text": text,
            "output_dir": str(output_path),
            "provider_config_path": provider_config_path,
            "provider": provider,
            "fallback_providers": list(fallbacks),
            "allow_failover": bool(allow_failover),
            "model_timeout": float(model_timeout),
            "job_timeout": float(job_timeout),
            "heartbeat_timeout": float(heartbeat_timeout),
        }
    )


@mcp.tool(com_serialized=False)
def submit_natural_engineering_job(
    kind: str, text: str, output_dir: str, job_timeout: float = 7200.0,
) -> JobSubmission:
    """Queue a native RC, RLC, or OPAMP engineering workflow."""
    if kind not in {"rc", "rlc", "opamp"}:
        raise ValueError("kind must be rc, rlc, or opamp")
    if not isinstance(text, str) or not text.strip() or len(text) > 4000:
        raise ValueError("text must contain 1-4000 characters")
    output_path = Path(output_dir).expanduser().resolve()
    if output_path == Path(output_path.anchor) or output_path.exists():
        raise ValueError("output_dir must be a new non-root directory")
    if isinstance(job_timeout, bool) or not math.isfinite(float(job_timeout)) or not 1 <= float(job_timeout) <= 86_400:
        raise ValueError("job_timeout must be between 1 and 86400 seconds")
    return _job_manager().submit({
        "job_kind": "natural_engineering", "natural_kind": kind,
        "text": text, "output_dir": str(output_path), "job_timeout": float(job_timeout),
    })


@mcp.tool()
def run_natural_engineering_request(text: str, output_dir: str, execute: bool = False) -> dict:
    """Preview or execute supported natural RC requirements in a new output directory.

    Explicit execution generates .ms14 files, runs native OP/AC/TRAN for bounded
    candidates and exports acceptance evidence. No external AI model or source-
    netlist simulation fallback is used. Review disclosed assumptions in preview.
    """
    from multisim_mcp.natural_engineering_run import run_natural_engineering
    return run_natural_engineering(text, output_dir, execute=execute)


@mcp.tool()
def plan_natural_engineering_request(text: str) -> dict:
    """Translate a bounded natural-language electrical request into a validated plan.

    The returned netlist is a proposal only. Callers must review it, create the
    native schematic, and run native measurements before accepting a design.
    Ambiguous requirements fail closed instead of selecting an unverified topology.
    """
    return parse_natural_request(text)


@mcp.tool()
def plan_natural_rlc_engineering_request(text: str) -> dict:
    """Build a bounded RLC contract and SPICE preview without native execution.

    Native RLC acceptance remains disabled until the corresponding Multisim
    measurement adapter has passed a real-version regression.
    """
    return parse_natural_rlc_request(text)


@mcp.tool()
def run_natural_rlc_engineering_request(text: str, output_dir: str, execute: bool = False) -> dict:
    """Preview or execute bounded RLC candidates with native Multisim acceptance."""
    from multisim_mcp.natural_rlc_run import run_natural_rlc_engineering
    return run_natural_rlc_engineering(text, output_dir, execute=execute)


@mcp.tool()
def plan_natural_opamp_engineering_request(text: str) -> dict:
    """Build a bounded non-inverting OPAMP5 contract and SPICE preview."""
    return parse_natural_opamp_request(text)


@mcp.tool()
def run_natural_opamp_engineering_request(text: str, output_dir: str, execute: bool = False) -> dict:
    """Preview or execute the bounded non-inverting OPAMP5 native workflow."""
    from multisim_mcp.natural_opamp_run import run_natural_opamp_engineering
    return run_natural_opamp_engineering(text, output_dir, execute=execute)


@mcp.tool()
def run_generated_analog_project(proposal: dict[str, Any], output_dir: str, execute: bool = False,
                                executable_netlist: dict[str, Any] | None = None,
                                netlist_approval: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build and verify a composed linear analog design in native Multisim 14.3.

    The host AI translates the user's request into proposal fields: title,
    application, netlist, probe_nets, experiments (op/ac with commands), checks.
    Accepts up to 64 R/C/L, DC/AC voltage sources and ideal OPAMP5 devices in any
    connected topology. Also accepts explicit LM324AJ from a licensed local
    template pack, with native model identity verification and OP/AC/TRAN
    sampled checks (no independent ideal-model equivalence). Other vendor
    models and semiconductors are rejected. Checks contain analysis, net, quantity,
    min/max, optional reference_net; AC requires frequency_min_hz/max_hz.
    Use quantity=value for OP, magnitude or phase_deg for AC. A reference_net
    checks the voltage ratio. Every sample in the specified band must pass.
    LM324AJ requires OP and AC and checks for every analysis. Its optional
    transient uses quantity=value with time_min_s/time_max_s, and a DC/AC
    voltage source may append PULSE(low high delay rise fall width period).
    Preview performs no writes/COM. Execute creates a new .ms14, verifies every
    native pin, runs native analyses, checks ideal-model phasors against
    independent nodal equations, exports schematic PNG, matrices, CSV and HTML.
    Missing checks yields reference-only acceptance, not requirements approval.
    Optional executable_netlist/netlist_approval must be supplied together and
    bind proposal.netlist exactly to a reviewed experiment_fixture preview.
    This path also checks passive values and the saved ideal VCVS model. The
    native proposal's experiments/checks and execute flag authorize the run;
    this path does not claim a separate simulation-plan approval artifact.
    """
    from multisim_mcp.generated_analog_run import run_generated_analog_project as run
    return run(proposal, output_dir, execute=execute,
               executable_netlist=executable_netlist, netlist_approval=netlist_approval)


@mcp.tool()
def plan_natural_analog_frontend(text: str) -> dict[str, Any]:
    """Translate a bounded sensor analog-front-end request into a native proposal."""
    from multisim_mcp.natural_analog_frontend import parse_natural_analog_frontend
    return parse_natural_analog_frontend(text)


@mcp.tool(com_serialized=False)
def generate_functional_board(
    description: str, output_dir: str | None = None, engine_version: str | None = None,
    opamp_model: str | None = None, digital_timing: bool = False,
    filter_measurements: dict[str, Any] | None = None,
    bench_manifest: str | None = None, simulation_dir: str | None = None, bench_report: str | None = None,
    compare_solvers: bool = False, include_aligned_frames: bool = False, bench_kit: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Plan a bridge, alternating or simultaneous two-channel SAR, or 8/16-bit shift-register board from Chinese or English.

    Supply a new output directory to generate the editable project and run native KiCad
    ERC and full DRC. For analog waveforms supply the TI OPAx192 model file; for
    shift-register timing enable digital_timing with Icarus Verilog on PATH. For a measured
    simultaneous board, supply board_id, resistance_error_pct, capacitance_error_pct,
    and channels A and B with base_ohm and cap_nf to populate the two trim resistors.
    Specify an onboard or J4 external reference for the protected design. Set compare_solvers
    to run common reference load steps, input settling and bidirectional crosstalk in ngspice and LTspice.
    To retest an existing simultaneous SAR board, supply its description, bench_manifest
    and simulation_dir. The manifest accepts four-probe AD7866 VCD and digital CSV
    and can request DC noise, sine SINAD/ENOB and reference traces.
    Bench schema 2 joins the differential C11 voltage to conversion times for a single source
    or a same-board onboard/J4 pair. include_aligned_frames returns codes and volts for every frame.
    Optional bench_report saves the measurement JSON to a new file.
    For a portable ten-capture station pass bench_kit with action="prepare", directory,
    onboard_simulation, j4_simulation and optionally board_id, adc_format and evidence_kind.
    After acquisition, action="import" and directory write the aligned CSVs and comparison.
    """
    if bench_kit is not None:
        from .dual_acquisition import requirements
        from .sar_bench_kit import create_bench_kit
        from .sar_bench_station import import_session

        if (any(v is not None for v in (output_dir, engine_version, opamp_model, filter_measurements,
                                        bench_manifest, simulation_dir, bench_report))
                or digital_timing or compare_solvers or include_aligned_frames):
            raise ValueError("Use bench_kit on its own for a field station")
        spec = requirements(description)
        if spec["family"] != "simultaneous-sar" or spec.get("reference_source"):
            raise ValueError("Use a generic dual-channel simultaneous sampling board description for both sources")
        options = dict(bench_kit)
        action = options.pop("action", None)
        directory = options.pop("directory", None)
        if not directory:
            raise ValueError("Supply a bench_kit directory")
        if action == "import" and not options:
            return import_session(directory)
        if (action == "prepare" and {"onboard_simulation", "j4_simulation"} <= options.keys()
                <= {"onboard_simulation", "j4_simulation", "board_id", "adc_format", "evidence_kind"}):
            return create_bench_kit(directory, **options)
        raise ValueError("Check the bench_kit action and its parameters")
    if include_aligned_frames or any(v is not None for v in (bench_manifest, simulation_dir, bench_report)):
        from .dual_acquisition import requirements
        from .sar_bench import analyze_sar_bench

        if not bench_manifest or not simulation_dir:
            raise ValueError("Retesting requires bench_manifest and simulation_dir")
        if digital_timing or compare_solvers or any(v is not None for v in (output_dir, engine_version, opamp_model, filter_measurements)):
            raise ValueError("Use an existing simulation directory for a bench retest")
        spec = requirements(description)
        if spec["family"] != "simultaneous-sar":
            raise ValueError("Bench retesting requires the dual-channel simultaneous sampling board")
        return analyze_sar_bench(bench_manifest, simulation_dir, bench_report, reference_source=spec.get("reference_source"),
                                 include_aligned_frames=include_aligned_frames)

    from .functional_board import generate_board

    return generate_board(description, output_dir, engine_version, opamp_model, digital_timing, filter_measurements, compare_solvers)


@mcp.tool(com_serialized=False)
def compare_board_revisions(
    baseline: str, candidate: str, output_dir: str, contract: dict[str, Any] | None = None,
    engine_version: str | None = None, review: dict[str, Any] | None = None,
    baseline_project_root: str | None = None, candidate_project_root: str | None = None,
) -> dict[str, Any]:
    """Diff board BOM values, footprints and named pad connections against optional expectations.

    Read EasyEDA Pro V3 (.epro or .epro2), KiCad, IPC-2581, EAGLE XML, Altium PcbDoc, PADS ASCII or EasyEDA Standard
    PCB JSON. The latter three require KiCad 10. Optional review compares ERC/DRC
    findings and a loaded resistive DC fixture or supplied simulation metrics.
    Use rules="kicad" for local native rules, or provide revision-bound evidence
    paths from one installed EDA. LCEDA Pro 4.1.105 accepts its native-rules.json
    pair, or rules="lceda-pro" plus baseline/candidate session IDs for live capture.
    For published strictPass/verbose checks, pass review={"scope":"erc","rules":{"baseline":MANIFEST_A,
    "candidate":MANIFEST_B}}. Both project inputs may be V3 archives or exported project references.
    Each lceda-pro-erc-source-v1 manifest binds the original report digest to its PCB, schematic and pages.
    Use scope="drc" with lceda-pro-drc-source-v1 manifests for located PCB reports, including non-connection
    checks. Full board review accepts lceda_waveforms with per-export solver, version, stimulus, load, probe
    and units on an identical time or frequency grid.
    For KiCad shared sheets or libraries above the PCB directory, supply each revision's project root.
    Read summary.unassessed for outstanding checks and summary.schematic_pcb_parity for located differences.
    For a single LCEDA board and its manufacturing ZIP, pass the project as baseline, the ZIP as candidate,
    and review={"scope":"fabrication","rails":[{"net":"GND","source":["J1","1"]}],"drc":REPORT}.
    The DRC path, drc_release index and pcb_id are optional. This mode writes fabrication.json with per-source connectivity.
    has_changes describes only the PCB BOM and numbered pad nets.
    review.geometry compares KiCad routing, holes and silkscreen objects. An optional cut_fixture
    checks two-layer fabrication copper between documented breakaway slots and records paths to physical pads.
    Write reports to a new directory.
    """
    if review and review.get("scope") == "fabrication":
        from .lceda_fabrication import review_fabrication

        if (set(review) - {"scope", "rails", "drc", "drc_release", "pcb_id"} or contract is not None
                or baseline_project_root is not None or candidate_project_root is not None):
            raise ValueError("Fabrication scope accepts rails, drc, drc_release and pcb_id for one project and its manufacturing ZIP")
        return review_fabrication(baseline, candidate, review.get("rails"), output_dir,
                                  drc=review.get("drc"), drc_release=review.get("drc_release"),
                                  pcb_id=review.get("pcb_id"), engine_version=engine_version)
    from .board_revisions import compare_boards

    return compare_boards(baseline, candidate, output_dir, contract, engine_version, review=review,
                          baseline_project_root=baseline_project_root, candidate_project_root=candidate_project_root)


@mcp.tool(com_serialized=False)
def design_bridge_preamplifier(
    design: dict[str, Any], positive_v: float, negative_v: float,
    positive_node: str = "adc_p", negative_node: str = "adc_n",
    gain: float = 101, reference_v: float = 1.65, input_offset_uv: float = 50,
    gain_resistor_percent: float = 0.1, subtractor_ratio_percent: float = 0.1,
    reference_mv: float = 2, corner: str = "nominal",
) -> dict[str, Any]:
    """Attach a three-op-amp instrumentation amplifier to a structured bridge.

    Supply both input DC voltages for the operating point to analyze. Gain is
    2–1001 V/V. The four nonnegative tolerances are independent ± bounds.
    The report covers finite DC gain, input buffer and 3.3 V ADC headroom,
    and an output error budget. Choose nominal, minimum or maximum to obtain
    an executable CircuitDesign for that output corner. Use run_spice_netlist
    for native measurements or export_kicad_schematic for schematic ERC.
    """
    from multisim_mcp.bridge_preamplifier import Errors, plan

    return plan(CircuitDesign.from_dict(design), positive_node, negative_node, positive_v,
                negative_v, gain, reference_v,
                Errors(input_offset_uv, gain_resistor_percent, subtractor_ratio_percent, reference_mv), corner)


@mcp.tool()
def run_natural_analog_frontend(text: str, output_dir: str, execute: bool = False) -> dict[str, Any]:
    """Generate and verify a sensor front end from Chinese/English requirements."""
    from multisim_mcp.natural_analog_frontend_run import run_natural_analog_frontend as run
    return run(text, output_dir, execute=execute)


@mcp.tool()
def plan_natural_dc_network(text: str) -> dict[str, Any]:
    """Translate a bounded DC divider request into a native proposal."""
    from multisim_mcp.natural_dc_network import parse_natural_dc_network
    return parse_natural_dc_network(text)


@mcp.tool()
def run_natural_dc_network(text: str, output_dir: str, execute: bool = False) -> dict[str, Any]:
    """Generate and verify a resistive DC divider from a natural-language request."""
    from multisim_mcp.natural_dc_network_run import run_natural_dc_network as run
    return run(text, output_dir, execute=execute)


@mcp.tool()
def plan_natural_common_emitter(text: str) -> dict[str, Any]:
    """Plan a bounded single-NPN common-emitter amplifier request."""
    from multisim_mcp.natural_common_emitter import parse_natural_common_emitter
    return parse_natural_common_emitter(text)


@mcp.tool()
def run_natural_common_emitter(text: str, output_dir: str, execute: bool = False) -> dict[str, Any]:
    """Build a bounded 2N3904 amplifier and verify native OP/AC/pulse measurements.

    Requires a licensed local pack with VDC and VPULSE carriers. Saves the
    editable schematic, PNG, raw measurements, model/pin checks and report.
    Success verifies declared sampled conditions; visual review is still needed.
    """
    from multisim_mcp.natural_common_emitter_run import run_natural_common_emitter as run
    return run(text, output_dir, execute=execute)


@mcp.tool()
def plan_natural_rectifier(text: str) -> dict[str, Any]:
    """Plan a 4–18 Vrms, 50/60 Hz 1N4001GP bridge with a 5–200 mA resistive load."""
    from multisim_mcp.natural_rectifier import parse_natural_rectifier
    return parse_natural_rectifier(text)


@mcp.tool()
def run_natural_rectifier(text: str, output_dir: str, execute: bool = False) -> dict[str, Any]:
    """Build a local native bridge, export its schematic/report and verify OP/transient evidence.

    Requires licensed AC_VOLTAGE and full 1N4001GP carriers. Checks saved values,
    diode models/pins, input RMS, DC mean, ripple, resistive load current and settling.
    Preview by default. This bounded simulation does not certify a physical power supply.
    """
    from multisim_mcp.natural_rectifier_run import run_natural_rectifier as run
    return run(text, output_dir, execute=execute)


@mcp.tool()
def optimize_natural_rectifier(text: str, output_dir: str, execute: bool = False) -> dict[str, Any]:
    """Minimize bridge capacitance by native experiments, tolerance cases and saved-file replay.

    Preview discloses nine discrete candidates and fixed input/load/capacitance cases.
    Execution may take several minutes. Keeps every failed candidate, checks startup,
    reopens the selected saved circuit and exports comparison reports. No physical certification.
    """
    from multisim_mcp.rectifier_optimization import optimize_natural_rectifier as run
    return run(text,output_dir,execute=execute)


@mcp.tool()
def create_schematic_from_netlist(
    netlist: str | dict[str, Any],
    output_ms14: str,
    probe_nets: list[str] | None = None,
    include_experimental_probes: bool = False,
    open_after_build: bool = True,
    image_path: str | None = None,
    overwrite: bool = False,
    executable_netlist: dict[str, Any] | None = None,
    netlist_approval: dict[str, Any] | None = None,
    component_positions: dict[str, Any] | None = None,
    sheet_size: list[float] | None = None,
    verify: bool = True,
    require_layout_pass: bool = False,
    component_orientations: dict[str, str] | None = None,
    critical_nets: list[str] | None = None,
) -> dict:
    """Create an editable Multisim schematic from a supported SPICE netlist.

    Supports RLC components, scalar/waveform voltage and current sources,
    B/E/F/G/H/T primitives, modeled semiconductors and switches, OPAMP5, and
    user-local verified TIMER8/LM555CN and DFF8/7474N native carriers,
    generic two-to-sixteen-terminal X subcircuits, digital devices, ground,
    named nets, wiring, and deterministic layout. Compatible inline subcircuits
    are recursively expanded into editable primitives; unsupported macro-model
    constructs remain explicit carrier-only evidence. Generated schematic probes
    remain experimental. The high-level experiment tool obtains authoritative
    data from the same source netlist through Multisim's command engine.

    ``component_positions`` optionally maps refdes -> [x, y] sheet coordinates
    (example: {"R1": [36, 117]}).  Listed components are placed exactly there
    before the wire router runs, so all wiring follows; unlisted components
    keep the deterministic auto-layout.

    ``component_orientations`` optionally maps refdes -> orientation
    (``"vertical"``, ``"vertical-flip"``, ``"horizontal-flip"``, or
    ``"native"``).  The symbol matrix and its pin geometry are rotated together,
    so the wire router and the layout validator follow automatically; this is
    what allows a resistor chain to be drawn vertically like a hand-drawn
    schematic instead of the horizontal-only default.  Orientations are applied
    after the topology-profile defaults, so they win.

    ``critical_nets`` names nets to measure in the layout report, even when
    schematic probes are disabled. The report includes crossings and wire lengths.

    When ``executable_netlist`` and ``netlist_approval`` are both supplied,
    the approval is revalidated against the immutable compiled preview before
    any schematic work begins. The supplied ``netlist`` must exactly match the
    approved preview's bound SPICE text. This path opens schematic generation
    only; it does not approve or start a simulation.

    When ``require_layout_pass`` is true, geometry findings are a delivery
    gate: the XML preflight and layout report are retained for repair, but no
    encoded ``.ms14`` file is produced until the layout passes.
    """
    structured = CircuitDesign.from_dict(netlist) if isinstance(netlist, dict) else None
    if structured is not None:
        netlist = circuit_design_to_spice(structured)
    approved_handoff = executable_netlist is not None or netlist_approval is not None
    if approved_handoff:
        if executable_netlist is None or netlist_approval is None:
            raise ValueError(
                "executable_netlist and netlist_approval must be provided together"
            )
        validate_approved_executable_netlist(executable_netlist, netlist_approval)
        approved_spice = executable_netlist.get("spice_netlist")
        if not isinstance(approved_spice, str) or netlist != approved_spice:
            raise ValueError(
                "netlist does not match the approved executable preview's bound SPICE"
            )

    output_path = Path(output_ms14).expanduser().resolve()
    if output_path.suffix.lower() != ".ms14":
        raise ValueError("output_ms14 must end with .ms14")
    imported = circuit_design_from_spice(netlist, title=output_path.stem)
    design = structured if structured is not None else imported
    execution = _eda_application_service().create_schematic(
        "multisim",
        SchematicRequest(
            design=design,
            output_directory=str(output_path.parent),
            file_stem=output_path.stem,
            render_image=image_path is not None,
            image_path=image_path,
            open_after_build=open_after_build,
            include_experimental_probes=include_experimental_probes,
            probe_nets=tuple(probe_nets or ()),
            overwrite=overwrite,
            component_positions=component_positions,
            min_sheet_size=tuple(sheet_size) if sheet_size else None,
            verify=verify,
            require_layout_pass=require_layout_pass,
            component_orientations=component_orientations,
            critical_nets=tuple(critical_nets or ()),
        ),
    )
    result = _eda_compatibility_result(execution)
    if approved_handoff:
        # Keep the generated artifact traceable without copying the complete
        # approval payload into a file-producing compatibility response.
        result["netlist_approval"] = {
            "approval_id": netlist_approval["approval_id"],
            "approval_digest": netlist_approval["approval_digest"],
            "compiled_id": netlist_approval["compiled_id"],
            "compiled_digest": netlist_approval["compiled_digest"],
            "state": netlist_approval["state"],
            "schematic_generation": "approved",
            "simulation_started": False,
        }
    return result


def _run_circuit_experiment_transaction(
    netlist: str,
    commands: str,
    output_dir: str,
    title: str = "Multisim experiment",
    timeout: float = 120.0,
    max_points: int = 2000,
    overwrite: bool = False,
    checkpoint: Callable[[str, int, str], None] | None = None,
    cancel_requested: Callable[[], bool] | None = None,
    owner: str | None = None,
    requirements: list[DesignRequirement] | None = None,
    theoretical_values: dict[str, float] | None = None,
    model_references: list[dict[str, Any]] | None = None,
    declared_dialect: str | None = None,
    approval_provenance: Mapping[str, Any] | None = None,
) -> ExperimentResult | VerifiedExperimentResult:
    """Assemble the selected local EDA dependencies for the experiment pipeline."""
    worker = None
    backend_id = selected_experiment_backend()
    if backend_id == "ngspice":
        pipeline = MultisimExperimentPipeline(
            render_portable_schematic,
            _run_ngspice_netlist_impl,
            backend_id="ngspice",
            backend_display_name="ngspice open-source simulator",
            schematic_artifact_names=(
                "schematic.svg",
                "schematic.png",
                "backend.json",
            ),
            design_filename="schematic.svg",
            editable_schematic=False,
        )
    else:
        # Keep a transaction's binding private and release its lease on every exit.
        # A later durable job must never inherit a foreground design or a stale lock.
        worker = MultisimWorkerProcess()
        pipeline = MultisimExperimentPipeline(
            functools.partial(_create_schematic_impl, experiment_worker=worker),
            functools.partial(_run_spice_netlist_impl, experiment_worker=worker),
        )
    try:
        result = pipeline.run(
            netlist=netlist,
            commands=commands,
            output_dir=output_dir,
            title=title,
            timeout=timeout,
            max_points=max_points,
            overwrite=overwrite,
            checkpoint=checkpoint,
            cancel_requested=cancel_requested,
            owner=owner,
            requirements=requirements,
            theoretical_values=theoretical_values,
            model_references=model_references,
            declared_dialect=declared_dialect,
            approval_provenance=approval_provenance,
        )
    finally:
        if worker is not None:
            worker.close()
    return result  # type: ignore[return-value]


def _experiment_application_service() -> ExperimentApplicationService:
    """Build the experiment service around the current transaction executor."""
    return ExperimentApplicationService(_run_circuit_experiment_transaction)


def _design_optimization_service() -> DesignOptimizationService:
    """Build the transport-neutral optimizer around the current experiment service."""
    return DesignOptimizationService(_experiment_application_service())


def _global_optimization_service() -> GlobalDesignOptimizationService:
    """Build mixed topology/value global optimization around real experiments."""
    return GlobalDesignOptimizationService(_experiment_application_service())


def _design_comparison_service() -> DesignVariantComparisonService:
    """Build complete-design comparison around the current experiment service."""
    return DesignVariantComparisonService(_experiment_application_service())


def _design_patch_evaluation_service() -> DesignPatchEvaluationService:
    """Build read-only patch retesting around the current experiment service."""
    return DesignPatchEvaluationService(_experiment_application_service())


def _design_patch_application_service() -> DesignPatchApplicationService:
    """Build the transport-neutral durable patch application service."""
    return DesignPatchApplicationService()


def _require_distinct_patch_paths(label: str, *paths: str | None) -> None:
    """Reject an approval-token destination that aliases a workflow input."""
    resolved = [
        Path(path).expanduser().resolve()
        for path in paths
        if path is not None
    ]
    if len(resolved) != len(set(resolved)):
        raise ValueError(f"{label} paths must be distinct")


def _write_mcp_approval_token(
    result: dict[str, Any], token_output: str
) -> dict[str, Any]:
    """Persist an approval secret and return a response that never exposes it."""
    token = result.pop("approval_token", None)
    if not isinstance(token, str):
        raise RuntimeError("approval service did not return a bearer token")
    token_file = write_approval_token(token_output, token)
    result.update(
        {
            "success": True,
            "token_output": token_file,
            "approval_token_exposed": False,
            "approval_only": True,
            "approval_consumed": False,
            "design_written": False,
            "simulation_performed": False,
            "commit_performed": False,
        }
    )
    return result


def _run_circuit_experiment_impl(
    netlist: str,
    commands: str,
    output_dir: str,
    title: str = "Multisim experiment",
    timeout: float = 120.0,
    max_points: int = 2000,
    overwrite: bool = False,
    checkpoint: Callable[[str, int, str], None] | None = None,
    cancel_requested: Callable[[], bool] | None = None,
    owner: str | None = None,
    requirements: list[DesignRequirement] | None = None,
    theoretical_values: dict[str, float] | None = None,
    approval_provenance: Mapping[str, Any] | None = None,
) -> ExperimentResult | VerifiedExperimentResult:
    """Route one complete experiment through the transport-neutral service."""
    design = circuit_design_from_spice(
        netlist,
        title=title.strip() or "Multisim experiment",
    )
    request = ExperimentRequest(
        design=design,
        commands=commands,
        output_directory=output_dir,
        title=title,
        timeout_seconds=timeout,
        max_points=max_points,
        overwrite=overwrite,
        owner=owner,
        requirements=(tuple(requirements) if requirements is not None else None),
        theoretical_values=(
            theoretical_values if theoretical_values is not None else {}
        ),
        approval_provenance=approval_provenance,
    )
    result = _experiment_application_service().run(
        request,
        checkpoint=checkpoint,
        cancel_requested=cancel_requested,
    )
    return result  # type: ignore[return-value]


@mcp.tool()
def run_circuit_experiment(
    netlist: str,
    commands: str,
    output_dir: str,
    title: str = "Multisim experiment",
    timeout: float = 120.0,
    max_points: int = 2000,
    overwrite: bool = False,
) -> ExperimentResult:
    """Create a schematic, run a safe Multisim analysis, and export a report.

    This synchronous compatibility tool blocks until completion. For queueing,
    progress, cancellation, persisted state, and worker recovery, prefer
    ``submit_circuit_experiment``.
    """
    return _run_circuit_experiment_impl(
        netlist,
        commands,
        output_dir,
        title,
        timeout,
        max_points,
        overwrite,
    )


@mcp.tool()
def run_verified_circuit_experiment(
    spec: ExperimentSpec,
    output_dir: str,
    timeout: float = 120.0,
    max_points: int = 2000,
    overwrite: bool = False,
    executable_netlist: dict[str, Any] | None = None,
    netlist_approval: dict[str, Any] | None = None,
    simulation_plan_approval: dict[str, Any] | None = None,
) -> VerifiedExperimentResult:
    """Run an ExperimentSpec and persist evidence-backed requirement verdicts.

    When the three approval inputs are supplied, the exact executable-netlist
    and simulation-plan handoff is revalidated before any schematic or
    simulation work begins. The legacy direct-spec path remains available for
    compatibility; it does not claim this additional approval provenance.
    """
    normalized = validate_experiment_spec(spec)
    approved_handoff = (
        executable_netlist is not None
        or netlist_approval is not None
        or simulation_plan_approval is not None
    )
    if approved_handoff:
        if (
            executable_netlist is None
            or netlist_approval is None
            or simulation_plan_approval is None
        ):
            raise ValueError(
                "executable_netlist, netlist_approval, and "
                "simulation_plan_approval must be provided together"
            )
        validated_approval = validate_approved_simulation_plan(
            executable_netlist,
            netlist_approval,
            normalized,
            simulation_plan_approval,
        )
    result = _run_circuit_experiment_impl(
        normalized["netlist"],
        normalized["commands"],
        output_dir,
        normalized["title"],
        timeout,
        max_points,
        overwrite,
        requirements=normalized["requirements"],
        theoretical_values=normalized["theoretical_values"],
        approval_provenance=(
            build_experiment_approval_provenance(validated_approval)
            if approved_handoff
            else None
        ),
    )
    if approved_handoff:
        result["simulation_plan_approval"] = {
            "approval_id": simulation_plan_approval["approval_id"],
            "approval_digest": simulation_plan_approval["approval_digest"],
            "netlist_approval_id": simulation_plan_approval["netlist_approval_id"],
            "netlist_approval_digest": simulation_plan_approval[
                "netlist_approval_digest"
            ],
            "state": simulation_plan_approval["state"],
            "simulation_started": bool(result.get("success")),
        }
    return result  # type: ignore[return-value]


@mcp.tool(com_serialized=False)
def diagnose_design(
    design: dict[str, Any],
    experiment_dir: str = "",
    simulation_failure: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Diagnose a circuit without modifying it or silently guessing repairs.

    Structural checks require only ``design``. When ``experiment_dir`` is
    supplied, its artifact integrity manifest and canonical netlist are verified
    before requirement, convergence, BJT, or op-amp evidence is used. An
    optional bounded ``simulation_failure`` object may contain code, type,
    stage, and message fields from a failed run.
    """
    normalized_design = CircuitDesign.from_dict(design)
    if not isinstance(experiment_dir, str):
        raise ValueError("experiment_dir must be a string")
    evidence = (
        load_experiment_diagnosis_evidence(normalized_design, experiment_dir)
        if experiment_dir.strip()
        else None
    )
    return DesignDiagnosisService().run(
        normalized_design,
        experiment_evidence=evidence,
        simulation_failure=simulation_failure,
    )


@mcp.tool()
def evaluate_design_patch(
    design: dict[str, Any],
    patch: dict[str, Any],
    spec: dict[str, Any],
    output_dir: str,
    regenerate_source_netlist: bool = False,
    timeout_per_experiment: float = 120.0,
    max_points: int = 2000,
) -> dict[str, Any]:
    """Retest one explicit reversible patch against its unchanged baseline.

    The service runs exactly two verified experiments under the same hard
    requirements, writes before/after deterministic diagnoses and an inverse
    patch, and never persists the candidate as the source design. A passing
    result remains subject to the separate local approval workflow.
    """
    normalized_design = CircuitDesign.from_dict(design)
    return _design_patch_evaluation_service().run(
        normalized_design,
        patch,
        spec,
        output_dir,
        regenerate_source_netlist=regenerate_source_netlist,
        timeout_per_experiment=timeout_per_experiment,
        max_points=max_points,
    )


@mcp.tool()
def approve_design_patch(
    design_path: str,
    token_output: str,
    receipt_path: str,
    patch_path: str | None = None,
    revert_transaction: str | None = None,
    output_path: str | None = None,
    in_place: bool = False,
    regenerate_source_netlist: bool = False,
    approval_store: str | None = None,
    ttl_seconds: int = DEFAULT_APPROVAL_TTL_SECONDS,
) -> dict[str, Any]:
    """Approve one exact patch apply or revert and write its bearer token locally.

    The one-time token is written to ``token_output`` and is intentionally
    omitted from the returned MCP payload.  Pass exactly one of ``patch_path``
    or ``revert_transaction``; this step never changes the design.
    """
    _require_distinct_patch_paths(
        "design-patch",
        design_path,
        patch_path,
        revert_transaction,
        output_path,
        receipt_path,
        token_output,
    )
    result = _design_patch_application_service().approve_basic(
        design_path,
        patch_path=patch_path,
        revert_transaction=revert_transaction,
        output_path=output_path,
        in_place=in_place,
        receipt_path=receipt_path,
        regenerate_source_netlist=regenerate_source_netlist,
        approval_store=approval_store,
        ttl_seconds=ttl_seconds,
    )
    result = _write_mcp_approval_token(result, token_output)
    result["receipt"] = str(Path(receipt_path).expanduser().resolve())
    return result


@mcp.tool()
def apply_design_patch(
    design_path: str,
    patch_path: str,
    approval_token_file: str,
    receipt_path: str,
    output_path: str | None = None,
    in_place: bool = False,
    regenerate_source_netlist: bool = False,
    approval_store: str | None = None,
) -> dict[str, Any]:
    """Consume a file-backed approval and durably apply one design patch."""
    token = read_approval_token(approval_token_file)
    result = _design_patch_application_service().execute_basic(
        design_path,
        patch_path=patch_path,
        transaction_path=None,
        output_path=output_path,
        in_place=in_place,
        receipt_path=receipt_path,
        regenerate_source_netlist=regenerate_source_netlist,
        approval_token=token,
        approval_store=approval_store,
    )
    result.update(
        {
            "approval_token_exposed": False,
            "design_written": bool(result.get("success")),
            "simulation_performed": False,
            "commit_performed": bool(result.get("success")),
        }
    )
    return result


@mcp.tool()
def revert_design_patch(
    design_path: str,
    transaction_path: str,
    approval_token_file: str,
    receipt_path: str,
    output_path: str | None = None,
    in_place: bool = False,
    regenerate_source_netlist: bool = False,
    approval_store: str | None = None,
) -> dict[str, Any]:
    """Consume a separate approval and durably revert one patch transaction."""
    token = read_approval_token(approval_token_file)
    result = _design_patch_application_service().execute_basic(
        design_path,
        patch_path=None,
        transaction_path=transaction_path,
        output_path=output_path,
        in_place=in_place,
        receipt_path=receipt_path,
        regenerate_source_netlist=regenerate_source_netlist,
        approval_token=token,
        approval_store=approval_store,
    )
    result.update(
        {
            "approval_token_exposed": False,
            "design_written": bool(result.get("success")),
            "simulation_performed": False,
            "commit_performed": bool(result.get("success")),
        }
    )
    return result


@mcp.tool()
def recover_design_patch(
    journal_path: str | None = None,
    target_path: str | None = None,
    action: str = "auto",
    approval_store: str | None = None,
) -> dict[str, Any]:
    """Recover one abandoned patch journal after its owner process has exited."""
    result = _design_patch_application_service().recover_basic(
        journal_path=journal_path,
        target_path=target_path,
        action=action,
        approval_store=approval_store,
    )
    result.update(
        {
            "approval_token_exposed": False,
            "design_written": bool(result.get("success"))
            and result.get("action") == "commit",
            "simulation_performed": False,
            "commit_performed": bool(result.get("success"))
            and result.get("action") == "commit",
        }
    )
    return result


@mcp.tool()
def approve_verified_design_patch(
    design_path: str,
    patch_path: str,
    token_output: str,
    receipt_path: str,
    verification_plan_path: str,
    experiment_output: str,
    workflow_manifest: str,
    output_path: str | None = None,
    in_place: bool = False,
    regenerate_source_netlist: bool = False,
    timeout_seconds: float = 120.0,
    max_points: int = 2000,
    approval_store: str | None = None,
    ttl_seconds: int = DEFAULT_APPROVAL_TTL_SECONDS,
) -> dict[str, Any]:
    """Approve a patch plus its exact verification and commit contract."""
    _require_distinct_patch_paths(
        "verified design-patch",
        design_path,
        patch_path,
        output_path,
        receipt_path,
        verification_plan_path,
        experiment_output,
        workflow_manifest,
        token_output,
    )
    result = _design_patch_application_service().approve_verified(
        design_path,
        patch_path,
        output_path=output_path,
        in_place=in_place,
        receipt_path=receipt_path,
        regenerate_source_netlist=regenerate_source_netlist,
        verification_plan_path=verification_plan_path,
        experiment_output=experiment_output,
        workflow_manifest=workflow_manifest,
        timeout_seconds=timeout_seconds,
        max_points=max_points,
        approval_store=approval_store,
        ttl_seconds=ttl_seconds,
    )
    result = _write_mcp_approval_token(result, token_output)
    result["receipt"] = str(Path(receipt_path).expanduser().resolve())
    result["workflow_manifest"] = str(
        Path(workflow_manifest).expanduser().resolve()
    )
    return result


@mcp.tool()
def apply_verified_design_patch(
    design_path: str,
    patch_path: str,
    approval_token_file: str,
    receipt_path: str,
    verification_plan_path: str,
    experiment_output: str,
    workflow_manifest: str,
    output_path: str | None = None,
    in_place: bool = False,
    regenerate_source_netlist: bool = False,
    timeout_seconds: float = 120.0,
    max_points: int = 2000,
    approval_store: str | None = None,
) -> dict[str, Any]:
    """Run the approved experiment and commit only when every requirement passes."""
    result = _design_patch_application_service().execute_verified(
        _experiment_application_service(),
        design_path,
        patch_path,
        output_path=output_path,
        in_place=in_place,
        receipt_path=receipt_path,
        regenerate_source_netlist=regenerate_source_netlist,
        verification_plan_path=verification_plan_path,
        experiment_output=experiment_output,
        workflow_manifest=workflow_manifest,
        approval_token=read_approval_token(approval_token_file),
        timeout_seconds=timeout_seconds,
        max_points=max_points,
        approval_store=approval_store,
    )
    result.update(
        {
            "approval_token_exposed": False,
            "design_written": bool(result.get("design_committed")),
            "simulation_performed": result.get("state")
            in {"verification_passed", "rejected", "committed", "commit_failed", "experiment_error"},
            "commit_performed": bool(result.get("design_committed")),
            "failure_candidate_preserved": result.get("design_committed") is False,
        }
    )
    return result


@mcp.tool()
def recover_verified_design_patch(workflow_manifest: str) -> dict[str, Any]:
    """Finalize or safely abort a crash-interrupted verified patch workflow."""
    result = _design_patch_application_service().recover_verified(workflow_manifest)
    result.update(
        {
            "approval_token_exposed": False,
            "design_written": result.get("action") == "finalized-committed",
            "simulation_performed": False,
            "commit_performed": result.get("action") == "finalized-committed",
        }
    )
    return result


@mcp.tool()
def optimize_design(
    design: dict[str, Any],
    spec: dict[str, Any],
    output_dir: str,
    timeout_per_experiment: float = 120.0,
    max_points: int = 2000,
    requirement_review: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate bounded component-value candidates without modifying the source design.

    The baseline consumes one experiment from ``spec.max_experiments``. When
    ``requirement_review`` is supplied, its verified hard constraints and a
    uniquely matched soft objective fill the spec before validation. Values
    may be explicit or generated from bounded E12/E24/E48/E96 ranges. Electrical,
    optional in-stock, and maximum variable-cost rules are hard constraints;
    failed/unverified candidates are never feasible, and the returned best patch
    still requires the separate local approval workflow before persistence.
    """
    normalized_design = CircuitDesign.from_dict(design)
    effective_spec = (
        apply_requirement_review_to_optimization_spec(spec, requirement_review)
        if requirement_review is not None
        else spec
    )
    return _design_optimization_service().run(
        normalized_design,
        effective_spec,
        output_dir,
        timeout_per_experiment=timeout_per_experiment,
        max_points=max_points,
    )


@mcp.tool()
def evaluate_optimization_layout(
    optimization_output_dir: str,
    base_positions: dict[str, Any],
    probe_nets: list[str] | None = None,
    step: float = 270.0,
    moves: int = 1,
    max_candidates: int = 32,
    fixed_refdes: list[str] | None = None,
    materialize: bool = False,
    materialize_directory: str | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Attach bounded single-board layout evidence to an optimization directory.

    The parameter optimization must already have produced its auditable
    directory.  Every persisted candidate patch is replayed, evaluated by the
    deterministic layout validator, and ranked together with its electrical
    objective.  ``materialize`` optionally emits candidate ``.ms14`` files;
    native Multisim save/reopen and simulation acceptance remain a separate
    explicit gate.
    """
    return evaluate_optimization_layout_directory(
        optimization_output_dir,
        base_positions,
        probe_nets=list(probe_nets or []),
        step=step,
        moves=moves,
        max_candidates=max_candidates,
        fixed_refdes=list(fixed_refdes or []),
        materialize=materialize,
        materialize_directory=materialize_directory,
        overwrite=overwrite,
    )


@mcp.tool()
def global_optimize_design(
    design: dict[str, Any],
    spec: dict[str, Any],
    output_dir: str,
    timeout_per_experiment: float = 120.0,
    max_points: int = 2000,
    requirement_review: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run auditable mixed topology/value multi-objective global optimization.

    When ``requirement_review`` is supplied, its verified hard constraints and
    matched soft objectives fill the multi-objective spec before validation.
    Small declared domains are exhaustive; larger domains use deterministic
    Halton space filling. Every candidate runs a real verified experiment,
    failed hard constraints are excluded, and the result contains an
    epsilon-aware Pareto front. No candidate is persisted automatically.
    """
    normalized_design = CircuitDesign.from_dict(design)
    effective_spec = (
        apply_requirement_review_to_optimization_spec(
            spec,
            requirement_review,
            global_mode=True,
        )
        if requirement_review is not None
        else spec
    )
    return _global_optimization_service().run(
        normalized_design,
        effective_spec,
        output_dir,
        timeout_per_experiment=timeout_per_experiment,
        max_points=max_points,
    )


@mcp.tool(com_serialized=False)
def submit_global_optimization(
    design: dict[str, Any],
    spec: dict[str, Any],
    output_dir: str,
    timeout_per_experiment: float = 120.0,
    max_points: int = 2000,
    job_timeout: float = 21600.0,
    heartbeat_timeout: float = 180.0,
    resume_existing: bool = False,
    requirement_review: dict[str, Any] | None = None,
) -> JobSubmission:
    """Queue durable mixed topology/value Pareto optimization.

    Completed candidates are integrity-checked and reused after restart. An
    interrupted candidate is rerun in a new attempt directory. No recommended
    patch is persisted into the source design automatically.
    """
    normalized_design = CircuitDesign.from_dict(design)
    effective_spec = (
        apply_requirement_review_to_optimization_spec(
            spec,
            requirement_review,
            global_mode=True,
        )
        if requirement_review is not None
        else spec
    )
    validate_global_optimization_spec(effective_spec, normalized_design)
    if not isinstance(output_dir, str) or not output_dir.strip():
        raise ValueError("output_dir must not be empty")
    unresolved = Path(output_dir).expanduser()
    if unresolved.is_symlink():
        raise ValueError("output_dir must not be a symbolic link")
    output_path = unresolved.resolve()
    if output_path == Path(output_path.anchor):
        raise ValueError("output_dir must not be a filesystem root")
    if not isinstance(resume_existing, bool):
        raise ValueError("resume_existing must be a boolean")
    if output_path.exists():
        if not output_path.is_dir():
            raise ValueError("output_dir exists and is not a directory")
        if any(output_path.iterdir()) and not resume_existing:
            raise FileExistsError(
                "output_dir is not empty; set resume_existing only for a matching "
                "interrupted global optimization"
            )
    if (
        isinstance(timeout_per_experiment, bool)
        or not isinstance(timeout_per_experiment, (int, float))
        or not math.isfinite(float(timeout_per_experiment))
        or not 0 < float(timeout_per_experiment) <= 3600
    ):
        raise ValueError("timeout_per_experiment must be between 0 and 3600")
    if (
        isinstance(max_points, bool)
        or not isinstance(max_points, int)
        or not 1 <= max_points <= 100_000
    ):
        raise ValueError("max_points must be between 1 and 100000")
    if (
        isinstance(job_timeout, bool)
        or not isinstance(job_timeout, (int, float))
        or not math.isfinite(float(job_timeout))
        or not 1 <= float(job_timeout) <= 86_400
    ):
        raise ValueError("job_timeout must be between 1 and 86400 seconds")
    if float(job_timeout) <= float(timeout_per_experiment):
        raise ValueError("job_timeout must exceed timeout_per_experiment")
    if (
        isinstance(heartbeat_timeout, bool)
        or not isinstance(heartbeat_timeout, (int, float))
        or not math.isfinite(float(heartbeat_timeout))
        or not 10 <= float(heartbeat_timeout) <= 900
    ):
        raise ValueError("heartbeat_timeout must be between 10 and 900 seconds")
    persisted_spec = json.loads(json.dumps(effective_spec, ensure_ascii=False, allow_nan=False))
    return _job_manager().submit(
        {
            "job_kind": "global_optimization",
            "design": normalized_design.to_dict(),
            "global_optimization_spec": persisted_spec,
            "output_dir": str(output_path),
            "timeout_per_experiment": float(timeout_per_experiment),
            "max_points": max_points,
            "job_timeout": float(job_timeout),
            "heartbeat_timeout": float(heartbeat_timeout),
            "resume_existing": resume_existing,
            "requirement_review_digest": (
                requirement_review.get("contract_digest")
                if requirement_review is not None
                else None
            ),
        }
    )


@mcp.tool()
def autonomous_correct_design(
    design: dict[str, Any],
    spec: dict[str, Any],
    output_dir: str,
    provider_config_path: str | None = None,
    provider: str | None = None,
    fallback_providers: list[str] | None = None,
    allow_failover: bool = False,
    model_timeout: float = 60.0,
    timeout_per_experiment: float = 120.0,
    max_points: int = 2000,
    requirement_review: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Autonomously diagnose, propose, simulate, and select a repair candidate.

    The configured model may propose bounded parameter or topology patches, but
    every candidate is revalidated and simulated locally. The final all-pass
    candidate is returned as one reversible patch against the original design;
    applying it remains a separate explicit approval operation.
    """
    normalized_design = CircuitDesign.from_dict(design)
    effective_spec = (
        apply_requirement_review_to_optimization_spec(
            spec,
            requirement_review,
            global_mode=True,
            require_objectives=False,
        )
        if requirement_review is not None
        else spec
    )
    config = read_provider_config(provider_config_path)
    registry = ModelProviderRegistry.from_config(config)
    planner = ModelRepairPlanner(
        registry,
        provider_id=provider,
        fallback_provider_ids=tuple(fallback_providers or ()),
        allow_failover=allow_failover,
        timeout=model_timeout,
    )
    service = AutonomousDesignCorrectionService(
        _experiment_application_service(), planner
    )
    return service.run(
        normalized_design,
        effective_spec,
        output_dir,
        timeout_per_experiment=timeout_per_experiment,
        max_points=max_points,
    )


@mcp.tool(com_serialized=False)
def submit_autonomous_correction(
    design: dict[str, Any],
    spec: dict[str, Any],
    output_dir: str,
    provider_config_path: str | None = None,
    provider: str | None = None,
    fallback_providers: list[str] | None = None,
    allow_failover: bool = False,
    model_timeout: float = 60.0,
    timeout_per_experiment: float = 120.0,
    max_points: int = 2000,
    job_timeout: float = 21600.0,
    heartbeat_timeout: float = 180.0,
    resume_existing: bool = False,
    requirement_review: dict[str, Any] | None = None,
) -> JobSubmission:
    """Queue durable model-planned correction with round-level recovery.

    The persisted provider configuration is validated and secret-free: it
    contains only endpoint/model metadata and environment-variable names. API
    keys are resolved by the isolated worker and are never written to job state.
    Completed rounds are evidence-revalidated; an incomplete planning round is
    replanned in a new attempt directory. No patch is applied automatically.
    """
    normalized_design = CircuitDesign.from_dict(design)
    effective_spec = (
        apply_requirement_review_to_optimization_spec(
            spec,
            requirement_review,
            global_mode=True,
            require_objectives=False,
        )
        if requirement_review is not None
        else spec
    )
    validate_autonomous_correction_spec(effective_spec, normalized_design)
    provider_config = read_provider_config(provider_config_path)
    registry = ModelProviderRegistry.from_config(provider_config)
    provider_ids = set(registry.provider_ids())
    if provider is not None and provider not in provider_ids:
        raise ValueError(f"unknown provider: {provider}")
    fallbacks = list(fallback_providers or [])
    if len(fallbacks) != len(set(fallbacks)):
        raise ValueError("fallback_providers must not contain duplicates")
    unknown_fallbacks = sorted(set(fallbacks) - provider_ids)
    if unknown_fallbacks:
        raise ValueError(f"unknown fallback providers: {unknown_fallbacks}")
    if fallbacks and not allow_failover:
        raise ValueError("fallback providers require allow_failover=true")
    if not isinstance(allow_failover, bool):
        raise ValueError("allow_failover must be a boolean")
    if (
        isinstance(model_timeout, bool)
        or not isinstance(model_timeout, (int, float))
        or not math.isfinite(float(model_timeout))
        or not 0 < float(model_timeout) <= 3600
    ):
        raise ValueError("model_timeout must be between 0 and 3600 seconds")
    if not isinstance(output_dir, str) or not output_dir.strip():
        raise ValueError("output_dir must not be empty")
    unresolved = Path(output_dir).expanduser()
    if unresolved.is_symlink():
        raise ValueError("output_dir must not be a symbolic link")
    output_path = unresolved.resolve()
    if output_path == Path(output_path.anchor):
        raise ValueError("output_dir must not be a filesystem root")
    if not isinstance(resume_existing, bool):
        raise ValueError("resume_existing must be a boolean")
    if output_path.exists():
        if not output_path.is_dir():
            raise ValueError("output_dir exists and is not a directory")
        if any(output_path.iterdir()) and not resume_existing:
            raise FileExistsError(
                "output_dir is not empty; set resume_existing only for a matching "
                "interrupted autonomous correction"
            )
    if (
        isinstance(timeout_per_experiment, bool)
        or not isinstance(timeout_per_experiment, (int, float))
        or not math.isfinite(float(timeout_per_experiment))
        or not 0 < float(timeout_per_experiment) <= 3600
    ):
        raise ValueError("timeout_per_experiment must be between 0 and 3600")
    if (
        isinstance(max_points, bool)
        or not isinstance(max_points, int)
        or not 1 <= max_points <= 100_000
    ):
        raise ValueError("max_points must be between 1 and 100000")
    if (
        isinstance(job_timeout, bool)
        or not isinstance(job_timeout, (int, float))
        or not math.isfinite(float(job_timeout))
        or not 1 <= float(job_timeout) <= 86_400
    ):
        raise ValueError("job_timeout must be between 1 and 86400 seconds")
    if float(job_timeout) <= max(
        float(timeout_per_experiment), float(model_timeout)
    ):
        raise ValueError("job_timeout must exceed model and experiment timeouts")
    if (
        isinstance(heartbeat_timeout, bool)
        or not isinstance(heartbeat_timeout, (int, float))
        or not math.isfinite(float(heartbeat_timeout))
        or not 10 <= float(heartbeat_timeout) <= 900
    ):
        raise ValueError("heartbeat_timeout must be between 10 and 900 seconds")
    if float(heartbeat_timeout) <= float(model_timeout):
        raise ValueError("heartbeat_timeout must exceed model_timeout")
    persisted_spec = json.loads(json.dumps(effective_spec, ensure_ascii=False, allow_nan=False))
    persisted_provider_config = json.loads(
        json.dumps(provider_config, ensure_ascii=False, allow_nan=False)
    )
    return _job_manager().submit(
        {
            "job_kind": "autonomous_correction",
            "design": normalized_design.to_dict(),
            "autonomous_correction_spec": persisted_spec,
            "provider_config": persisted_provider_config,
            "provider": provider,
            "fallback_providers": fallbacks,
            "allow_failover": allow_failover,
            "model_timeout": float(model_timeout),
            "output_dir": str(output_path),
            "timeout_per_experiment": float(timeout_per_experiment),
            "max_points": max_points,
            "job_timeout": float(job_timeout),
            "heartbeat_timeout": float(heartbeat_timeout),
            "resume_existing": resume_existing,
            "requirement_review_digest": (
                requirement_review.get("contract_digest")
                if requirement_review is not None
                else None
            ),
        }
    )


@mcp.tool(com_serialized=False)
def submit_design_optimization(
    design: dict[str, Any],
    spec: dict[str, Any],
    output_dir: str,
    timeout_per_experiment: float = 120.0,
    max_points: int = 2000,
    job_timeout: float = 7200.0,
    heartbeat_timeout: float = 180.0,
    resume_existing: bool = False,
    requirement_review: dict[str, Any] | None = None,
) -> JobSubmission:
    """Queue a durable optimization with candidate-level crash recovery.

    Completed candidates are evidence-verified and reused after a worker or MCP
    restart. An interrupted candidate is rerun in a new attempt directory. The
    result still returns only a proposed patch and never modifies the design.
    Set ``resume_existing`` only to adopt a matching interrupted output folder.
    """
    normalized_design = CircuitDesign.from_dict(design)
    effective_spec = (
        apply_requirement_review_to_optimization_spec(spec, requirement_review)
        if requirement_review is not None
        else spec
    )
    validate_optimization_spec(effective_spec, normalized_design)
    if not isinstance(output_dir, str) or not output_dir.strip():
        raise ValueError("output_dir must not be empty")
    unresolved = Path(output_dir).expanduser()
    if unresolved.is_symlink():
        raise ValueError("output_dir must not be a symbolic link")
    output_path = unresolved.resolve()
    if output_path == Path(output_path.anchor):
        raise ValueError("output_dir must not be a filesystem root")
    if not isinstance(resume_existing, bool):
        raise ValueError("resume_existing must be a boolean")
    if output_path.exists():
        if not output_path.is_dir():
            raise ValueError("output_dir exists and is not a directory")
        if any(output_path.iterdir()) and not resume_existing:
            raise FileExistsError(
                "output_dir is not empty; set resume_existing only for a matching "
                "interrupted optimization"
            )
    if (
        isinstance(timeout_per_experiment, bool)
        or not isinstance(timeout_per_experiment, (int, float))
        or not math.isfinite(float(timeout_per_experiment))
        or not 0 < float(timeout_per_experiment) <= 3600
    ):
        raise ValueError("timeout_per_experiment must be between 0 and 3600")
    if (
        isinstance(max_points, bool)
        or not isinstance(max_points, int)
        or not 1 <= max_points <= 100_000
    ):
        raise ValueError("max_points must be between 1 and 100000")
    if (
        isinstance(job_timeout, bool)
        or not isinstance(job_timeout, (int, float))
        or not math.isfinite(float(job_timeout))
        or not 1 <= float(job_timeout) <= 86_400
    ):
        raise ValueError("job_timeout must be between 1 and 86400 seconds")
    if float(job_timeout) <= float(timeout_per_experiment):
        raise ValueError("job_timeout must exceed timeout_per_experiment")
    if (
        isinstance(heartbeat_timeout, bool)
        or not isinstance(heartbeat_timeout, (int, float))
        or not math.isfinite(float(heartbeat_timeout))
        or not 10 <= float(heartbeat_timeout) <= 900
    ):
        raise ValueError("heartbeat_timeout must be between 10 and 900 seconds")
    persisted_spec = json.loads(
        json.dumps(effective_spec, ensure_ascii=False, allow_nan=False)
    )
    return _job_manager().submit(
        {
            "job_kind": "optimization",
            "design": normalized_design.to_dict(),
            "optimization_spec": persisted_spec,
            "output_dir": str(output_path),
            "timeout_per_experiment": float(timeout_per_experiment),
            "max_points": max_points,
            "job_timeout": float(job_timeout),
            "heartbeat_timeout": float(heartbeat_timeout),
            "resume_existing": resume_existing,
            "requirement_review_digest": (
                requirement_review.get("contract_digest")
                if requirement_review is not None
                else None
            ),
        }
    )


@mcp.tool()
def compare_design_variants(
    variants: list[dict[str, Any]],
    spec: dict[str, Any],
    output_dir: str,
    timeout_per_experiment: float = 120.0,
    max_points: int = 2000,
    base_design: dict[str, Any] | None = None,
    regenerate_source_netlist: bool = False,
) -> dict[str, Any]:
    """Rank complete designs or approved in-memory patches using one contract.

    A normal item contains exactly ``variant_id`` and ``design``. A patch item
    contains exactly ``variant_id`` and ``patch`` and requires ``base_design``;
    the patch is validated and applied in memory before the same experiment
    service evaluates it. Patch JSON is persisted beside the candidate design
    for review. All requirements remain hard constraints, only finite measured
    passes are ranked, and no source design is modified or automatically adopted.
    """
    if not isinstance(variants, list):
        raise ValueError("variants must be an array")
    if not isinstance(regenerate_source_netlist, bool):
        raise ValueError("regenerate_source_netlist must be a boolean")
    patch_items = [
        item for item in variants
        if isinstance(item, dict) and "patch" in item
    ]
    if patch_items and base_design is None:
        raise ValueError("base_design is required when variants contain patches")
    if base_design is not None and not patch_items:
        raise ValueError("base_design is only valid when variants contain patches")
    base = CircuitDesign.from_dict(base_design) if base_design is not None else None
    normalized: dict[str, CircuitDesign] = {}
    variant_metadata: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(variants):
        if not isinstance(item, dict):
            raise ValueError(
                f"variants[{index}] must contain exactly variant_id and design or patch"
            )
        fields = set(item)
        if fields not in ({"variant_id", "design"}, {"variant_id", "patch"}):
            raise ValueError(
                f"variants[{index}] must contain exactly variant_id and design or patch"
            )
        variant_id = item["variant_id"]
        if not isinstance(variant_id, str) or not variant_id.strip():
            raise ValueError(f"variants[{index}].variant_id must be non-empty")
        normalized_id = variant_id.strip()
        if normalized_id in normalized:
            raise ValueError(f"duplicate variant id: {normalized_id}")
        if "design" in item:
            normalized[normalized_id] = CircuitDesign.from_dict(item["design"])
            continue
        assert base is not None  # guarded by the patch_items/base_design check
        prepared = prepare_design_patch(
            base,
            item["patch"],
            regenerate_source_netlist=regenerate_source_netlist,
        )
        if prepared.source_netlist_update_required:
            raise ValueError(
                f"variants[{index}] patch would leave source_netlist stale; "
                "set regenerate_source_netlist=True"
            )
        normalized[normalized_id] = prepared.candidate
        variant_metadata[normalized_id] = {"patch": prepared.patch.to_dict()}
    return _design_comparison_service().run(
        normalized,
        spec,
        output_dir,
        variant_metadata=variant_metadata or None,
        timeout_per_experiment=timeout_per_experiment,
        max_points=max_points,
    )


def _run_experiment_sweep_impl(
    spec: dict[str, Any],
    output_dir: str,
    timeout_per_run: float = 120.0,
    max_points: int = 2000,
    overwrite: bool = False,
    checkpoint: Callable[[str, int, str], None] | None = None,
    cancel_requested: Callable[[], bool] | None = None,
    owner: str | None = None,
) -> dict[str, Any]:
    """Execute a validated sweep as one all-or-nothing artifact transaction."""

    def notify(stage_name: str, progress: int, message: str) -> None:
        if checkpoint is not None:
            checkpoint(stage_name, progress, message)
        if cancel_requested is not None and cancel_requested():
            raise InterruptedError("Sweep cancellation requested")

    if not output_dir.strip():
        raise ValueError("output_dir must not be empty")
    if not math.isfinite(timeout_per_run) or not 0 < timeout_per_run <= 3600:
        raise ValueError("timeout_per_run must be between 0 and 3600 seconds")
    if max_points < 1 or max_points > 100_000:
        raise ValueError("max_points must be between 1 and 100000")
    root = Path(output_dir).expanduser().resolve()
    if root == Path(root.anchor):
        raise ValueError("output_dir must not be a filesystem root")
    plan = expand_sweep(spec)
    lease_owner = owner or f"sweep-{uuid.uuid4().hex}"
    with output_lease(str(root), lease_owner):
        if root.exists() and not root.is_dir():
            raise ValueError(f"Sweep output path is not a directory: {root}")
        if root.exists() and any(root.iterdir()) and not overwrite:
            raise FileExistsError(f"Refusing to overwrite non-empty sweep directory: {root}")
        root.parent.mkdir(parents=True, exist_ok=True)
        stage = root.parent / f".{root.name}.multisim-sweep-{uuid.uuid4().hex}"
        stage.mkdir(parents=False, exist_ok=False)
        published = False
        try:
            notify("sweep_preflight", 3, f"Prepared {plan['run_count']} validated runs")
            run_results: list[dict[str, Any]] = []
            total = int(plan["run_count"])
            for position, run in enumerate(plan["runs"], start=1):
                progress = 5 + int((position - 1) / total * 78)
                notify(
                    "sweep_run",
                    progress,
                    f"Running {run['run_id']} ({position}/{total})",
                )
                run_dir = stage / "runs" / str(run["run_id"])
                simulation = _run_spice_netlist_impl(
                    str(run["netlist"]),
                    str(run["commands"]),
                    output_dir=str(run_dir),
                    timeout=timeout_per_run,
                    max_points=max_points,
                    unsafe_commands=False,
                    overwrite=False,
                    cancel_requested=cancel_requested,
                    heartbeat=lambda p=position: notify(
                        "sweep_run", progress, f"Waiting for run {p}/{total}"
                    ),
                )
                if not simulation.get("success"):
                    raise RuntimeError(f"Sweep run {run['run_id']} did not succeed")
                measured = measure_many(
                    parse_raw(str(simulation["raw"])), plan["measurements"]
                )
                run_results.append(
                    {
                        "run_id": run["run_id"],
                        "index": run["index"],
                        "status": (
                            "measured"
                            if all(item["status"] == "measured" for item in measured)
                            else "unverified"
                        ),
                        "variables": run["variables"],
                        "measurements": measured,
                        "artifacts_dir": f"runs/{run['run_id']}",
                    }
                )
            notify("sweep_summary", 86, "Writing sweep summary and flat data table")
            summary = {
                "schema_version": 1,
                "result_type": "sweep",
                "title": plan["title"],
                "mode": plan["mode"],
                "seed": plan["seed"],
                "run_count": total,
                "measurement_ids": [item["id"] for item in plan["measurements"]],
                "runs": run_results,
                "reproducibility": {
                    "spec": spec,
                    "timeout_per_run": timeout_per_run,
                    "max_points": max_points,
                },
            }
            (stage / "summary.json").write_text(
                json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            variable_names = sorted(
                {name for run in run_results for name in run["variables"]}
            )
            measurement_ids = [item["id"] for item in plan["measurements"]]
            with (stage / "data.csv").open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(["run_id", "status", *variable_names, *measurement_ids])
                for run in run_results:
                    values = {item["id"]: item.get("value") for item in run["measurements"]}
                    writer.writerow(
                        [
                            run["run_id"],
                            run["status"],
                            *(run["variables"].get(name, "") for name in variable_names),
                            *(values.get(name, "") for name in measurement_ids),
                        ]
                    )
            sweep_artifacts: dict[str, str] = {}
            for artifact_path in sorted(stage.rglob("*")):
                if artifact_path.is_symlink():
                    raise ValueError(
                        "Sweep artifacts must not contain symbolic links: "
                        f"{artifact_path.relative_to(stage).as_posix()}"
                    )
                if artifact_path.is_file():
                    relative = artifact_path.relative_to(stage).as_posix()
                    if relative == DIRECTORY_MANIFEST_NAME:
                        continue
                    sweep_artifacts[relative] = (
                        "sweep-summary"
                        if relative == "summary.json"
                        else "sweep-data"
                        if relative == "data.csv"
                        else "run-artifact"
                    )
            write_directory_manifest(
                stage,
                directory_kind="optimization",
                entity_id=sweep_id_for_output_dir(root),
                state="succeeded",
                artifacts=sweep_artifacts,
                metadata={
                    "operation": "experiment-sweep",
                    "title": plan["title"],
                    "mode": plan["mode"],
                    "run_count": total,
                    "seed": plan["seed"],
                },
            )
            notify("sweep_publish", 94, "Publishing the complete sweep transaction")
            backup = root.parent / f".{root.name}.backup-{uuid.uuid4().hex}"
            had_root = root.exists()
            if had_root:
                os.replace(root, backup)
            try:
                os.replace(stage, root)
                published = True
            except Exception:
                if had_root and backup.exists():
                    os.replace(backup, root)
                raise
            if backup.exists():
                shutil.rmtree(backup)
            registered = register_sweep(str(root))
            notify("complete", 100, "Sweep completed")
            return {
                "success": True,
                "result_type": "sweep",
                "sweep_id": registered["sweep_id"],
                "resources": registered["resources"],
                "summary": str(root / "summary.json"),
                "data": str(root / "data.csv"),
                "output_dir": str(root),
                "run_count": total,
            }
        finally:
            if not published:
                shutil.rmtree(stage, ignore_errors=True)


@mcp.tool()
def run_experiment_sweep(
    spec: dict[str, Any],
    output_dir: str,
    timeout_per_run: float = 120.0,
    max_points: int = 2000,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Run a transactional parameter, tolerance, temperature, or Monte Carlo sweep."""
    return _run_experiment_sweep_impl(
        spec, output_dir, timeout_per_run, max_points, overwrite
    )


@mcp.tool(com_serialized=False)
def submit_experiment_sweep(
    spec: dict[str, Any],
    output_dir: str,
    timeout_per_run: float = 120.0,
    max_points: int = 2000,
    overwrite: bool = False,
    job_timeout: float = 3600.0,
    heartbeat_timeout: float = 180.0,
) -> JobSubmission:
    """Queue a durable sweep in the same isolated, cancellable worker system."""
    plan = expand_sweep(spec)
    if not output_dir.strip():
        raise ValueError("output_dir must not be empty")
    output_path = Path(output_dir).expanduser().resolve()
    if output_path == Path(output_path.anchor):
        raise ValueError("output_dir must not be a filesystem root")
    if not math.isfinite(timeout_per_run) or not 0 < timeout_per_run <= 3600:
        raise ValueError("timeout_per_run must be between 0 and 3600 seconds")
    if max_points < 1 or max_points > 100_000:
        raise ValueError("max_points must be between 1 and 100000")
    if not math.isfinite(job_timeout) or not 1 <= job_timeout <= 86_400:
        raise ValueError("job_timeout must be between 1 and 86400 seconds")
    if job_timeout <= timeout_per_run:
        raise ValueError("job_timeout must exceed timeout_per_run")
    if not math.isfinite(heartbeat_timeout) or not 10 <= heartbeat_timeout <= 900:
        raise ValueError("heartbeat_timeout must be between 10 and 900 seconds")
    return _job_manager().submit(
        {
            "job_kind": "sweep",
            "sweep_spec": spec,
            "output_dir": str(output_path),
            "timeout_per_run": timeout_per_run,
            "max_points": max_points,
            "overwrite": overwrite,
            "job_timeout": job_timeout,
            "heartbeat_timeout": heartbeat_timeout,
            "run_count": plan["run_count"],
        }
    )


@mcp.tool()
def generate_report(
    output_path: str,
    title: str = "",
    analyses: list[dict] | None = None,
    include_netlist: bool = False,
    include_bom: bool = False,
    include_image: bool = False,
) -> dict:
    """Write a Markdown report for the open circuit and analysis results."""
    return client.generate_report(
        output_path,
        title,
        analyses,
        include_netlist,
        include_bom,
        include_image,
    )


@mcp.tool()
def get_rlc_value(component_name: str) -> dict:
    """Read the current value of an R/L/C component through RLCValue."""
    return client.get_rlc_value(component_name)


@mcp.tool()
def set_rlc_value(component_name: str, value: float) -> dict:
    """Set an R/L/C component value through SetRLCValue."""
    return client.set_rlc_value(component_name, value)


@mcp.tool()
def decode_ms14(path: str, output_xml: str | None = None) -> dict:
    """Decode a .ms14 file to editable XML using ewd."""
    return codec.decode(path, output_xml)


@mcp.tool()
def encode_ms14(source_xml: str, output_ms14: str | None = None) -> dict:
    """Encode an XML design back to .ms14 using ewe."""
    return codec.encode(source_xml, output_ms14)


@mcp.tool()
def list_component_positions(path: str, output_xml: str | None = None) -> dict:
    """List the sheet position (x, y) of every component in an .ms14 file.

    Decodes the design with the packaged ewd codec and reads each component
    symbol's translation pair (Transformer-M20/M21).  No Multisim session is
    required.  With ``output_xml`` the decoded XML is also written there for
    offline inspection.
    """
    return component_placement.list_component_positions(path, output_xml, codec=codec)


@mcp.tool()
def set_component_positions(
    path: str,
    positions: dict[str, Any],
    output_ms14: str | None = None,
    overwrite: bool = False,
    mode: str = "absolute",
    anchor: str = "origin",
    snap: float = 0,
) -> dict:
    """Move components inside an .ms14 file to new sheet coordinates.

    ``positions`` maps refdes -> [x, y] in sheet units (the builder's
    auto-layout grid step is 270 x 216; use ``list_component_positions`` to
    read current values).  ``mode="relative"`` treats the values as deltas;
    ``anchor="pin_center"`` matches the builder's component_positions anchor;
    ``snap`` rounds onto a grid (9 pt = the builder's normalization grid).
    Batch-safe: any number of components moves in ONE decode/edit/encode
    cycle.  Attached wires are re-routed with the same obstacle-aware router
    used at build time.  Per Multisim's wiring model, wire endpoints are
    FIXED references (component ports / joined segments) -- rerouting only
    changes the drawn path, never which endpoints a wire connects.  The
    result includes ``overlaps_after`` so you can confirm immediately whether
    the new arrangement still has overlapping bodies.  When ``output_ms14``
    is omitted the source file is updated in place after a one-time
    ``*.placement-backup.ms14`` copy is saved next to it.
    """
    return component_placement.set_component_positions(
        path, positions, output_ms14, overwrite, codec=codec,
        mode=mode, anchor=anchor, snap=snap,
    )


@mcp.tool()
def check_component_overlap(path: str, clearance: float = 12.0) -> dict:
    """Report components whose bodies overlap in an .ms14 file (no COM call).

    Uses each component's pin-hull box plus ``clearance`` (the same geometry
    the wire router treats as an obstacle), so it tells you exactly where a
    dense custom layout would force wires through symbol bodies.  Pure decode
    + geometry: runs in seconds and is the fast pre-check to run after
    ``set_component_positions`` or before rebuilding a board.
    """
    return component_placement.check_component_overlap(path, clearance, codec=codec)


@mcp.tool()
def validate_layout_positions(
    netlist: str,
    positions: dict[str, Any] | None = None,
    sheet_size: list[float] | None = None,
    probe_nets: list[str] | None = None,
    optimize: bool = False,
    step: float = 270.0,
    moves: int = 1,
    max_candidates: int = 32,
    fixed_refdes: list[str] | None = None,
    materialize: bool = False,
    output_ms14: str | None = None,
    include_experimental_probes: bool = False,
    overwrite: bool = False,
    component_orientations: dict[str, str] | None = None,
) -> dict:
    """Dry-run a custom layout and report geometry findings in seconds.

    By default this runs the real builder (obstacle-aware routing included)
    into a scratch directory -- no Multisim launch, no files kept -- and
    returns the geometry preflight: final placements, component-overlap pairs,
    wire-through-body points and the resulting sheet size.  With
    ``optimize=true, materialize=true`` and an explicit ``output_ms14``, the
    selected candidate is instead regenerated into a new file for the next
    native save/reopen and simulation gate.
    """
    if materialize and not optimize:
        raise ValueError("materialize=true requires optimize=true")
    if materialize and not output_ms14:
        raise ValueError("output_ms14 is required when materialize=true")
    if optimize:
        if not positions:
            raise ValueError("positions are required when optimize=true")
        result = component_placement.optimize_layout_positions(
            netlist,
            positions,
            probe_nets=probe_nets,
            step=step,
            moves=moves,
            max_candidates=max_candidates,
            fixed_refdes=fixed_refdes or (),
            component_orientations=component_orientations,
        )
        if materialize:
            result["materialized"] = component_placement.materialize_layout_positions(
                netlist,
                result,
                output_ms14,
                probe_nets=probe_nets,
                include_experimental_probes=include_experimental_probes,
                sheet_size=tuple(sheet_size) if sheet_size else None,
                overwrite=overwrite,
            )
        return result
    return component_placement.validate_layout_positions(
        netlist,
        positions=positions,
        sheet_size=tuple(sheet_size) if sheet_size else None,
        probe_nets=probe_nets,
        component_orientations=component_orientations,
    )


@mcp.tool()
def set_sheet_size(
    path: str,
    width_inch: float,
    height_inch: float,
    output_ms14: str | None = None,
    overwrite: bool = False,
) -> dict:
    """Enlarge (or shrink) an .ms14 design's page and GUI working area.

    Sizes are inches at 96 dpi.  Both page stores are kept in sync: the
    CircPrefs sheet dimensions that drive the image/export API and the
    DesignSheet WorkArea rectangle the GUI displays (a fixed A4 work area
    used to clip larger schematics on screen).  Components are not moved.
    When ``output_ms14`` is omitted the source file is updated in place
    after a one-time ``*.sheet-backup.ms14`` copy is saved next to it.
    """
    return component_placement.set_sheet_size(
        path, width_inch, height_inch, output_ms14, overwrite, codec=codec
    )


def main() -> None:
    if _PLATFORM_ID in (None, "multisim"):
        from .multisim_templates import start_template_maintenance
        start_template_maintenance()
    mcp.run()


if __name__ == "__main__":
    main()
