"""Small, model-facing verdict from a single runtime status snapshot."""
from __future__ import annotations

from typing import Any

from .spice_provenance import parse_solver_version


def _pick(data: dict, *keys: str) -> dict:
    return {key: data[key] for key in keys if key in data}


def _probe(data: dict, platform: str) -> dict:
    result = _pick(data, "available", "version", "version_required", "bridge_connected",
                   "bridge_version", "file_review_available", "full_workflow_ready",
                   "activation_checked", "support_summary")
    if platform == "ngspice" and "version" in data:
        # The probe returns the entire subprocess banner, not just a version.
        result["version"] = parse_solver_version(platform, data["version"])[0]
    if "checks" in data:
        checks = []
        for check in data["checks"]:
            item = _pick(check, "id", "status", "unavailable_kinds", "diagnostic")
            if "local_pack" in check:
                item["local_pack"] = _pick(check["local_pack"], "compatible", "maintenance")
            checks.append(item)
        result["checks"] = checks
    return result


def compact_runtime_status(status: dict[str, Any]) -> dict[str, Any]:
    """Keep failures and observed prerequisites, without paths, logs or full catalogs."""
    out = _pick(
        status, "platform", "windows", "multisim_mcp", "frontend_python_bits", "python_bits",
        "pywin32_available", "worker_pid", "worker_isolated", "private_desktop",
        "runtime_compatible", "runtime_mode", "worker_installed_version", "support_summary",
        "template_maintenance",
        "schematic_templates_ready", "schematic_templates_status", "missing_schematic_templates",
        "unavailable_component_kinds",
    )
    out["compact"] = True
    out["tool_profile"] = _pick(status["tool_profile"], "name", "tool_count", "native_tools",
                                "on_demand", "visible_count", "visible_tools")
    if status.get("transient_session", {}).get("slow"):
        out["transient_session"] = _pick(status["transient_session"], "completed", "slow", "recent_ms")
    if "worker_version_check" in status:
        out["worker_version_check"] = _pick(status["worker_version_check"], "frontend_version",
                                            "worker_version", "status")
    if "worker_recovery" in status.get("support_summary", {}):
        out["worker_recovery"] = _pick(status["worker_recovery"], "reason", "action", "attempts")
    if "api_contract" in status:
        contract = status["api_contract"]
        api = _pick(contract, "api_name", "api_version", "server_version")
        mappings = contract.get("engineering", {}).get("component_mappings", {})
        if mappings.get("target_version") is not None:
            api["engineering"] = {"component_mappings": _pick(
                mappings, "target_version", "status", "current_machine_verified",
            )}
        out["api_contract"] = api
        out["engineering_runtime"] = _pick(status["engineering_runtime"], "status", "blocked_by",
                                           "activation_checked", "current_machine_native_verified")
        out["experiment_backend"] = _pick(status["experiment_backend"], "selected")
        out["ngspice_runtime"] = _probe(status["ngspice_runtime"], "ngspice")
    if "native_runtime" in status:
        out["native_runtime"] = _probe(status["native_runtime"], status["platform"])

    # A registered backend is not evidence that its runtime is available.
    out["eda_backends"] = [_pick(backend, "backend_id") for backend in status["eda_backends"]]
    if "backend_selection" in status:
        selection = status["backend_selection"]
        selected = selection["selected"]
        out["backend_selection"] = {
            "selected": _pick(selected, "backend_id") if selected else None,
            "diagnostics": {
                name: [_pick(item, "severity", "code") for item in items]
                for name, items in selection["diagnostics"].items()
            },
        }
    return out
