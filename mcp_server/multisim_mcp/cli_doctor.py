"""CLI arguments, host diagnostics and output for ``multisim-mcp doctor``."""

from __future__ import annotations

import argparse
import json
import locale
import os
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .native_diagnostics import describe, diagnostic, error_diagnostic, support_summary
from .cli_common import SCHEMA_VERSION, _load_module


LOCAL_PACK_SCHEMA_VERSION = 2
REQUIRED_TEMPLATES = ("minimal.ms14.xml", "wire.xml", "r_element.xml")


def register_parser(subparsers: argparse._SubParsersAction) -> None:
    doctor = subparsers.add_parser("doctor", help="diagnose local Multisim MCP setup")
    doctor.add_argument(
        "--json", dest="json_command", action="store_true", help="emit stable JSON"
    )
    doctor.add_argument("--lang", choices=("auto", "zh", "en"), default="auto")
    from .connections import CLIENTS
    mode = doctor.add_mutually_exclusive_group()
    mode.add_argument("--client", type=str.lower, choices=CLIENTS, default=argparse.SUPPRESS,
                      help="check a host config and local MCP only")
    doctor.add_argument("--config", type=Path, default=argparse.SUPPRESS,
                        help="client fragment to read without executing it")
    doctor.add_argument("--name", default=argparse.SUPPRESS,
                        help="select a single MCP server entry in --client mode")
    mode.add_argument(
        "--connect",
        action="store_true",
        help="explicitly activate and connect to Multisim in a disposable worker",
    )
    doctor.add_argument(
        "--strict",
        action="store_true",
        help="exit non-zero unless the complete Multisim workflow is ready",
    )


def _preferred_language(requested: str) -> str:
    if requested in {"zh", "en"}:
        return requested
    language = locale.getlocale()[0] or ""
    return "zh" if language.lower().startswith("zh") else "en"


def _message(language: str, zh: str, en: str) -> str:
    return zh if language == "zh" else en


def _check(
    check_id: str,
    status: str,
    message: str,
    repair: str | None = None,
    **details: Any,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "id": check_id,
        "status": status,
        "message": message,
    }
    if repair:
        result["repair"] = repair
    result.update(details)
    return result


def _release_tuple(version: object) -> tuple[int, ...] | None:
    """Return the numeric release part of a PEP 440 version, or ``None``.

    ``1.3.0rc1`` and ``1.3.0`` both normalize to ``(1, 3, 0)``, so a release
    candidate accepts a pack produced by the final release of that series.
    Local segments (``+local``) and non-numeric parts are ignored.
    """
    if not isinstance(version, str):
        return None
    head = version.strip().split("+", 1)[0]
    if not head:
        return None
    parts: list[int] = []
    for chunk in head.split("."):
        digits = ""
        for char in chunk:
            if char.isdigit():
                digits += char
            else:
                break
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts) if parts else None


def _pack_generator_status(generator: object) -> str:
    """Classify the pack generator against the running release.

    A pack built by an older release can silently miss templates that this
    release expects (for example ``probe_element.xml`` in 1.3.0rc1), so the
    schema version alone is not enough to call it usable.
    """
    if not isinstance(generator, dict):
        return "unknown"
    current = _release_tuple(__version__)
    built = _release_tuple(generator.get("version"))
    if current is None or built is None:
        return "unknown"
    width = max(len(current), len(built))
    current += (0,) * (width - len(current))
    built += (0,) * (width - len(built))
    if built < current:
        return "stale"
    if built > current:
        return "newer"
    return "current"


def _local_pack_status(paths: list[Path]) -> dict[str, Any]:
    """Reject generated packs whose extraction contract predates this release."""
    for root in paths:
        manifest = root / "local-pack-manifest.json"
        if not manifest.is_file():
            continue
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("Invalid local pack manifest")
            schema_version = int(payload.get("schema_version", 0))
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            return {
                "managed": True,
                "compatible": False,
                "manifest": str(manifest),
                "schema_version": None,
                "generator_status": "unknown",
                "error": str(exc),
            }
        generator = payload.get("generator")
        generator_status = _pack_generator_status(generator)
        return {
            "managed": True,
            "compatible": (
                schema_version == LOCAL_PACK_SCHEMA_VERSION
                and generator_status != "stale"
            ),
            "manifest": str(manifest),
            "schema_version": schema_version,
            "required_schema_version": LOCAL_PACK_SCHEMA_VERSION,
            "generator": generator,
            "generator_status": generator_status,
            "required_generator_version": __version__,
        }
    return {
        "managed": False,
        "compatible": True,
        "manifest": None,
        "schema_version": None,
        "required_schema_version": LOCAL_PACK_SCHEMA_VERSION,
        "generator_status": "unknown",
    }


def _com_registration() -> dict[str, Any]:
    """Inspect the 32-bit COM registration without activating Multisim."""
    if os.name != "nt":
        return {"registered": False, "status": "skipped", "clsid": None}
    prog_id = _load_module("multisim_mcp.multisim_client").PROG_ID
    try:
        import winreg
    except ImportError:
        return {
            "registered": False,
            "status": "unknown",
            "clsid": None,
            "error": "winreg is unavailable",
        }

    access_modes = [winreg.KEY_READ]
    wow64_32 = getattr(winreg, "KEY_WOW64_32KEY", 0)
    if wow64_32:
        access_modes.insert(0, winreg.KEY_READ | wow64_32)
    errors: list[str] = []
    for access in access_modes:
        try:
            with winreg.OpenKey(
                winreg.HKEY_CLASSES_ROOT,
                rf"{prog_id}\CLSID",
                0,
                access,
            ) as key:
                clsid = str(winreg.QueryValue(key, None)).strip()
            return {
                "registered": bool(clsid),
                "status": "registered" if clsid else "missing",
                "clsid": clsid or None,
            }
        except OSError as exc:
            errors.append(str(exc))
    return {
        "registered": False,
        "status": "missing",
        "clsid": None,
        "error": errors[-1] if errors else "COM registration was not found",
    }


def _codec_diagnostics() -> dict[str, Any]:
    codec_class = _load_module("multisim_mcp.multisim_client").Ms14Codec
    tools: dict[str, Any] = {}
    for tool in ("ewd", "ewe"):
        try:
            command = codec_class._base_cmd(tool)
            tools[tool] = {"available": True, "command": command}
        except Exception as exc:
            tools[tool] = {"available": False, "error": str(exc)}
    return {
        "ready": all(item["available"] for item in tools.values()),
        "tools": tools,
    }


def _activation_diagnostics() -> dict[str, Any]:
    """Explicitly probe COM inside a disposable isolated worker."""
    worker_module = _load_module("multisim_mcp.com_worker_client")
    worker = worker_module.MultisimWorkerProcess()
    client = worker_module.WorkerMultisimClient(worker)
    try:
        details = client.connect()
        value = details.get("connected") if isinstance(details, dict) else None
        if value is True:
            return {"checked": True, "ready": True, "details": details}
        info = diagnostic("Connect", "connection_failed" if value is False else "unconfirmed")
        return {"checked": True, "ready": False if value is False else None,
                "diagnostic": info, "error": describe(info)}
    except Exception as exc:
        info = error_diagnostic(exc) or diagnostic("Connect", "connection_failed", exc)
        return {"checked": True, "ready": None if info["reason"] == "unconfirmed" else False,
                "diagnostic": info, "error": describe(info)}
    finally:
        worker.close()


def _worker_runtime_diagnostics() -> dict[str, Any]:
    worker_module = _load_module("multisim_mcp.com_worker_client")
    worker = worker_module.MultisimWorkerProcess()
    try:
        return worker_module.worker_runtime_diagnostics(worker)
    finally:
        worker.close()


def collect_doctor_report(
    language: str = "auto", connect: bool = False
) -> dict[str, Any]:
    """Inspect local prerequisites and optionally test the Multisim COM connection."""
    from .com_worker_client import WORKER_PYTHON_ENV

    language = _preferred_language(language)
    client_module = _load_module("multisim_mcp.multisim_client")
    runtime = _worker_runtime_diagnostics()
    prog_id = client_module.PROG_ID
    checks: list[dict[str, Any]] = []

    checks.append(
        _check(
            "python.version",
            "pass" if sys.version_info >= (3, 10) else "fail",
            _message(
                language,
                f"Worker Python {runtime['python']}（要求 3.10 或更高版本）",
                f"Worker Python {runtime['python']} (3.10 or newer required)",
            ),
            (
                None
                if sys.version_info >= (3, 10)
                else _message(language, "安装 Python 3.10+。", "Install Python 3.10+.")
            ),
        )
    )
    checks.append(
        _check(
            "platform.windows",
            "pass" if runtime["windows"] else "fail",
            _message(
                language,
                (
                    "当前系统是 Windows。"
                    if runtime["windows"]
                    else "当前系统不是 Windows。"
                ),
                (
                    "Windows detected."
                    if runtime["windows"]
                    else "Windows was not detected."
                ),
            ),
            (
                None
                if runtime["windows"]
                else _message(
                    language,
                    "真实 Multisim 自动化必须在 Windows 上运行；当前环境只能发现 MCP 工具。",
                    "Run real Multisim automation on Windows; this environment "
                    "supports MCP introspection only.",
                )
            ),
        )
    )
    bits_ok = runtime["python_bits"] == runtime["required_python_bits"]
    checks.append(
        _check(
            "python.architecture",
            "pass" if bits_ok else "fail",
            _message(
                language,
                f"Multisim worker 为 {runtime['python_bits']} 位；主进程可为 32/64 位。",
                f"The Multisim worker is {runtime['python_bits']}-bit; the "
                "frontend may be 32/64-bit.",
            ),
            (
                None
                if bits_ok
                else _message(
                    language,
                    f"安装 32 位 Python，或设置 {WORKER_PYTHON_ENV}。",
                    f"Install 32-bit Python or set {WORKER_PYTHON_ENV}.",
                )
            ),
            executable=runtime["python_executable"],
            frontend_bits=runtime.get("frontend_python_bits"),
            frontend_executable=runtime.get("frontend_python_executable"),
        )
    )
    versions = runtime.get("worker_version_check", {})
    if versions.get("status") in {"older", "newer"}:
        worker_version, frontend = versions["worker_version"], versions["frontend_version"]
        checks.append(_check(
            "worker.package_version", "warn",
            _message(language, f"Multisim worker 版本为 {worker_version}，前端版本为 {frontend}。",
                     f"Multisim worker version {worker_version} differs from frontend {frontend}."),
            _message(language,
                     f"将 {WORKER_PYTHON_ENV} 指向装有 {frontend} 的 32 位 Python，或用当前 worker "
                     f"解释器（{runtime['python_executable']}）安装同版 wheel。",
                     versions["hint"]),
        ))
    pywin32_ok = bool(runtime["pywin32_available"])
    checks.append(
        _check(
            "python.pywin32",
            "pass" if pywin32_ok else "fail",
            _message(
                language,
                (
                    "pywin32 已安装。"
                    if pywin32_ok
                    else "32 位 worker 中没有可用的 pywin32。"
                ),
                (
                    "pywin32 is available."
                    if pywin32_ok
                    else "pywin32 is unavailable in the 32-bit worker."
                ),
            ),
            (
                None
                if pywin32_ok
                else _message(
                    language,
                    "在 32 位 worker Python 中安装 multisim-mcp 与 pywin32。",
                    "Install multisim-mcp and pywin32 in the 32-bit worker Python.",
                )
            ),
        )
    )

    com = _com_registration()
    if com["status"] == "skipped":
        com_status = "skipped"
    elif com["registered"]:
        com_status = "pass"
    elif com["status"] == "unknown":
        com_status = "warn"
    else:
        com_status = "fail"
    checks.append(
        _check(
            "multisim.com_registration",
            com_status,
            _message(
                language,
                (
                    "已找到 Multisim COM 注册。"
                    if com["registered"]
                    else (
                        "非 Windows 环境，已跳过 Multisim COM 注册检查。"
                        if com_status == "skipped"
                        else "未找到 Multisim COM 注册。"
                    )
                ),
                (
                    "Multisim COM registration was found."
                    if com["registered"]
                    else (
                        "The Multisim COM registration check was skipped outside Windows."
                        if com_status == "skipped"
                        else "Multisim COM registration was not found."
                    )
                ),
            ),
            (
                None
                if com["registered"] or com_status == "skipped"
                else _message(
                    language,
                    "确认已安装并授权 Multisim 14+，然后从当前 Windows 用户启动一次 Multisim。",
                    "Verify that licensed Multisim 14+ is installed, then start "
                    "it once as the current Windows user.",
                )
            ),
            prog_id=prog_id,
            clsid=com.get("clsid"),
            registry_status=com["status"],
        )
    )

    automation_ready = bool(runtime["runtime_compatible"] and com["registered"])
    if connect and automation_ready:
        activation = _activation_diagnostics()
        activation_status = "pass" if activation["ready"] else "fail"
        activation_message = _message(
            language,
            (
                "Multisim COM 激活和连接成功。"
                if activation["ready"]
                else "Multisim COM 激活或连接失败。"
            ),
            (
                "Multisim COM activation and connection succeeded."
                if activation["ready"]
                else "Multisim COM activation or connection failed."
            ),
        )
        if activation["ready"] is None:
            activation_status = "warn"
            activation_message = _message(
                language, "无法确认 Multisim 连接状态。", "Multisim connection was not confirmed."
            )
        activation_repair = activation.get("error")
    else:
        activation = {"checked": False, "ready": None}
        activation_status = "skipped"
        activation_message = _message(
            language,
            (
                "未执行 Multisim 启动检查；传入 --connect 可显式验证。"
                if automation_ready
                else "运行时前置检查未通过，已跳过 Multisim 启动检查。"
            ),
            (
                "The Multisim launch check was not run; pass --connect to verify it."
                if automation_ready
                else "The Multisim launch check was skipped because runtime prerequisites failed."
            ),
        )
        activation_repair = None
    checks.append(
        _check(
            "multisim.activation",
            activation_status,
            activation_message,
            activation_repair,
            checked=activation["checked"],
            ready=activation["ready"],
            details=activation.get("details"),
            error=activation.get("error"),
            diagnostic=activation.get("diagnostic"),
        )
    )

    builder = _load_module("multisim_mcp.schematic_builder")
    paths = builder.template_search_paths()
    completeness = builder.template_completeness(paths)
    # The base requirements stay a hard gate; per-family completeness is graded
    # separately so an optional carrier cannot mask the real state of the pack.
    missing_templates = [
        name
        for name in REQUIRED_TEMPLATES
        if not any((path / name).is_file() for path in paths)
    ]
    local_pack = _local_pack_status(paths)
    maintenance = completeness.get("maintenance", {})
    if maintenance:
        local_pack["maintenance"] = maintenance
        if maintenance["state"] in {"ready", "cached", "repaired", "limited"}:
            local_pack["compatible"] = True
        elif maintenance["state"] == "fallback":
            local_pack["compatible"] = False
    incompatible_pack = not local_pack["compatible"]
    core_missing = list(completeness["core_missing_kinds"])
    extended_missing = list(completeness["extended_missing_kinds"])
    # Readiness means every documented family can be built, not just that the
    # three generic scaffolding files exist.
    templates_ready = (
        not missing_templates
        and not core_missing
        and not extended_missing
        and not incompatible_pack
    )
    if incompatible_pack:
        template_status = "fail"
        template_message = _message(
            language,
            "本地模板包版本过旧或 manifest 无效。",
            "The local template pack is outdated or has an invalid manifest.",
        )
    elif missing_templates or core_missing:
        template_status = "fail"
        template_message = _message(
            language,
            "原理图模板包不完整：核心器件模板缺失。",
            "The schematic template pack is incomplete: core component "
            "templates are missing.",
        )
    elif extended_missing:
        template_status = "warn"
        template_message = _message(
            language,
            (
                "原理图模板包可用，但部分扩展器件缺失，这些器件无法生成："
                + "、".join(extended_missing)
            ),
            (
                "The schematic template pack works, but these extended families "
                "cannot be generated: " + ", ".join(extended_missing)
            ),
        )
    else:
        template_status = "pass"
        template_message = _message(
            language,
            "原理图模板包可用，全部器件模板完整。",
            "The schematic template pack is ready with every component family complete.",
        )
    if maintenance.get("state") == "fallback":
        reason = maintenance["reason"]
        template_message = _message(
            language,
            f"模板自动检查未通过，已保留原包（{reason}）。",
            f"Template maintenance failed. Original pack retained ({reason}).",
        )
        template_repair = _message(
            language,
            "检查本机 14.3 授权样例、ewd 和目录权限，再运行 doctor。自定义文件不会被覆盖。",
            "Check local licensed 14.3 samples, ewd and folder permissions, then rerun doctor. Custom files are preserved.",
        )
    elif template_status == "pass":
        template_repair = None
    elif incompatible_pack or missing_templates or core_missing:
        template_repair = _message(
            language,
            f"使用 {__version__} 源码重新运行 "
            "tools/bootstrap_local_component_pack.py，并设置 "
            "MULTISIM_MCP_TEMPLATE_DIR。",
            f"Rebuild the pack with the {__version__} "
            "tools/bootstrap_local_component_pack.py and set "
            "MULTISIM_MCP_TEMPLATE_DIR.",
        )
    else:
        template_repair = _message(
            language,
            (
                "若要使用这些器件，请从本机已授权的 Multisim 设计导出载体，"
                "例如：tools/overlay_local_component_pack.py "
                "--pack <pack> --source <设计.ms14> --refdes <位号> "
                "--kind <类型> --identity-token <型号>"
            ),
            (
                "To enable them, derive a carrier from your own licensed Multisim "
                "design, for example: tools/overlay_local_component_pack.py "
                "--pack <pack> --source <design.ms14> --refdes <refdes> "
                "--kind <kind> --identity-token <part>"
            ),
        )
    checks.append(
        _check(
            "schematic.template_pack",
            template_status,
            template_message,
            template_repair,
            search_paths=[str(path) for path in paths],
            missing=missing_templates,
            # Keep the legacy scalar available, now carrying the full picture.
            missing_component_templates={
                kind: files for kind, files in completeness["missing_by_kind"].items()
            },
            unavailable_kinds=completeness["unavailable_kinds"],
            core_missing_kinds=core_missing,
            extended_missing_kinds=extended_missing,
            component_kinds_checked=completeness["component_kinds"],
            local_pack=local_pack,
        )
    )

    codec = _codec_diagnostics()
    checks.append(
        _check(
            "schematic.codec",
            "pass" if codec["ready"] else "fail",
            _message(
                language,
                ".ms14 编解码器可用。" if codec["ready"] else ".ms14 编解码器不完整。",
                (
                    "The .ms14 codecs are available."
                    if codec["ready"]
                    else "The .ms14 codecs are incomplete."
                ),
            ),
            (
                None
                if codec["ready"]
                else _message(
                    language,
                    "安装 electronics-workbench-decoder@0.2.0，并确保 ewd/ewe 与 node 可用。",
                    "Install electronics-workbench-decoder@0.2.0 and make "
                    "ewd/ewe plus node available.",
                )
            ),
            tools=codec["tools"],
        )
    )

    full_workflow_ready = bool(
        automation_ready
        and templates_ready
        and codec["ready"]
        and (not connect or activation["ready"] is True)
    )
    summary = _message(
        language,
        (
            (
                "Multisim 连接和静态检查通过。尚未验证导图和仿真。"
                if activation["ready"]
                else "静态前置检查已通过；运行 doctor --connect 可继续验证 Multisim 实际连接。"
            )
            if full_workflow_ready
            else "MCP 工具发现可用，但完整 Multisim 工作流仍有未通过的检查。"
        ),
        (
            (
                "Multisim connection and prerequisites verified. Image export and simulation untested."
                if activation["ready"]
                else "Static prerequisites passed; run doctor --connect to "
                "verify the real Multisim connection."
            )
            if full_workflow_ready
            else (
                "MCP introspection is available, but the complete Multisim "
                "workflow still has failing checks."
            )
        ),
    )
    connection = (
        "not_run" if not activation["checked"] else
        "confirmed" if activation["ready"] else
        "failed" if activation["ready"] is False else "unconfirmed"
    )
    support = support_summary(runtime, connection)
    support["diagnostic"] = activation.get("diagnostic")
    support["full_workflow_ready"] = full_workflow_ready
    support["warnings"] = [item["id"] for item in checks if item["status"] == "warn"]
    support["failed_checks"] = [item["id"] for item in checks if item["status"] == "fail"]
    if activation["ready"] is True and not full_workflow_ready:
        summary = _message(
            language,
            "Multisim 已连接。部分工作流前置检查未通过，导图和仿真尚未验证。",
            "Multisim connected. Some prerequisites are missing. Image export and simulation untested.",
        )
    return {
        "schema_version": SCHEMA_VERSION,
        "command": "doctor",
        "success": True,
        "language": language,
        "introspection_ready": True,
        "automation_ready": automation_ready,
        "connection_status": connection,
        "support_summary": support,
        "activation_checked": activation["checked"],
        "activation_ready": activation["ready"],
        "full_workflow_ready": full_workflow_ready,
        "summary": summary,
        "runtime": runtime,
        "checks": checks,
    }


def _print_doctor_human(report: dict[str, Any]) -> None:
    symbols = {"pass": "OK", "fail": "FAIL", "warn": "WARN", "skipped": "SKIP"}
    print(report["summary"])
    for check in report["checks"]:
        print(f"[{symbols[check['status']]}] {check['message']}")
        if check.get("repair"):
            print(f"       -> {check['repair']}")


def run(args: argparse.Namespace, json_output: bool) -> int:
    if getattr(args, "client", None) and args.strict:
        message = "--strict requires the Multisim workflow, not a client-only check"
        print(json.dumps({"success": False, "message": message}) if json_output else message)
        return 2
    if getattr(args, "client", None):
        from .client_doctor import diagnose
        report = diagnose(args.client, getattr(args, "config", None), getattr(args, "name", None),
                          _preferred_language(args.lang))
        print(json.dumps(report, ensure_ascii=False) if json_output else report["message"])
        return 0 if report["success"] else 1
    if getattr(args, "config", None) is not None or getattr(args, "name", None) is not None:
        message = "--config and --name require doctor --client"
        print(json.dumps({"success": False, "message": message}) if json_output else message)
        return 2
    report = collect_doctor_report(args.lang, connect=args.connect)
    if json_output:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _print_doctor_human(report)
    return 1 if args.strict and not report["full_workflow_ready"] else 0
