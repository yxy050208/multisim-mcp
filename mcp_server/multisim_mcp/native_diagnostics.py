"""Operation-local Multisim diagnostics. Never serialize arbitrary COM text here."""
from __future__ import annotations

from contextlib import contextmanager
import os
import re
from typing import Any, Iterator

PROG_ID = "MultisimInterface.MultisimApp"

_STAGES = {
    "worker", "Connect", "OpenFile", "NewFile", "Circuit", "GetCircuitImage",
    "EnumOutputs", "SetOutputRequest", "RunSimulation", "OutputReady", "GetOutputData",
    "DoDCOperatingPoint", "DoACSweep", "DoACSingleFrequency", "StopSimulation",
}
_REASONS = {
    "host_unconfirmed": "Could not verify Multisim process ownership. No COM activation.",
    "not_dispatched": "Worker deadline expired before dispatch. Nothing was submitted.",
    "host_busy": "Another session owns Multisim. No circuit was changed.",
    "running": "A simulation is already running. It was left untouched.",
    "ambiguous": "Multiple outputs available. Choose one with enum_outputs.",
    "worker_timeout": "Worker deadline exceeded. Binding cleared. Execution is unconfirmed.",
    "connection_failed": "Multisim did not confirm the connection.",
    "unconfirmed": "The worker did not return a boolean connection status.",
    "unbound": "No circuit is open. A successful open or new circuit is required.",
    "wrong_circuit": "Multisim returned a different circuit. No operation was performed on it.",
    "access_denied": "Access was denied for this operation. License status is unknown.",
    "busy": "Multisim is busy. The simulation was not restarted.",
    "timeout": "No result before the deadline. Check the running operation before retrying.",
    "missing_output": "Requested output not found. Use enum_outputs for this circuit.",
    "invalid_data": "No valid waveform was returned.",
    "invalid_image": "No valid new schematic image was produced. The destination is unchanged.",
    "not_found": "The requested circuit file was not found.",
    "worker_unavailable": "The 32-bit Multisim worker is unavailable.",
    "missing_pywin32": "The Multisim worker cannot load pywin32.",
    "wrong_architecture": "Multisim requires a 32-bit worker on Windows.",
    "license_rejected": "COM explicitly rejected licensing for this class. Check its NI entitlement.",
    "com_unregistered": "Repair the 32-bit Multisim Automation registration using the NI installer.",
    "com_unreadable": "Cannot read the 32-bit COM registration. License status is unknown.",
    "com_server_missing": "The registered Multisim Automation server is missing or invalid.",
    "com_launch_failed": "COM could not start the server. License status is unknown.",
    "com_disconnected": "The COM session was lost. Reopen the target before continuing.",
    "worker_protocol": "The worker handshake or response was invalid. No request was replayed.",
    "worker_lost": "The worker exited during a call. Execution is unconfirmed. No replay.",
    "worker_desktop": "The worker could not confirm a non-interactive desktop.",
    "failed": "Multisim could not complete this operation.",
}
_ZH = {
    "host_unconfirmed": "无法确认 Multisim 进程状态，未启动 COM。",
    "not_dispatched": "等待后台进程超时，本次请求未提交，未中断其他任务。",
    "host_busy": "Multisim 正由其他会话使用，未接管工程。",
    "running": "当前工程已有仿真在运行，已保留原任务。",
    "ambiguous": "存在多个输出，请先用 enum_outputs 确认探针。",
    "worker_timeout": "后台进程超时，绑定已失效。执行结果未知，未自动重跑。",
    "connection_failed": "Multisim 未确认连接，未运行仿真。",
    "unconfirmed": "后台进程未返回明确的连接状态。",
    "unbound": "当前没有已绑定的工程，请先成功打开目标工程。",
    "wrong_circuit": "返回的工程与请求不符，已取消绑定。",
    "access_denied": "当前操作被拒绝，无法据此判断许可状态。",
    "busy": "Multisim 暂忙，未重新启动仿真。",
    "timeout": "等待输出超时，请确认任务状态，避免重复运行。",
    "missing_output": "未找到指定探针，请用 enum_outputs 核对当前工程。",
    "invalid_data": "没有取得完整有效的波形。",
    "invalid_image": "未生成有效的新原理图图片，原文件已保留。",
    "not_found": "未找到目标工程文件。",
    "worker_unavailable": "32 位后台进程不可用。",
    "missing_pywin32": "32 位后台进程无法加载 pywin32。",
    "wrong_architecture": "Multisim 需要 Windows 32 位后台进程。",
    "license_rejected": "COM 明确拒绝此类的授权，请核对当前 NI 授权是否支持该功能。",
    "com_unregistered": "32 位 COM 注册不完整，请用 NI 安装器修复 Multisim 自动化组件。",
    "com_unreadable": "无法读取 32 位 COM 注册，不能据此判断许可状态。",
    "com_server_missing": "注册的 Multisim 自动化组件已移动或缺失，请用 NI 安装器修复。",
    "com_launch_failed": "COM 服务未能启动，无法据此判断许可状态。",
    "com_disconnected": "COM 会话已失效，未重放操作。请重新打开目标工程。",
    "worker_protocol": "后台通信异常，未重放请求。请核对前端和 worker 版本。",
    "worker_lost": "后台进程异常退出，执行结果未知，未重放操作。",
    "worker_desktop": "无法确认独立桌面，已取消原生操作。",
    "failed": "Multisim 未能完成此操作。",
}
_BUSY = {0x8001010A, 0x80010001}  # RPC_E_SERVERCALL_RETRYLATER / RPC_E_CALL_REJECTED
_DISCONNECTED = {0x80010108, 0x800401FD, 0x80010006, 0x80010007, 0x80010012, 0x800706BA, 0x800706BE}
_COM_STATES = {"registered", "curver", "wrong_view", "missing", "invalid_clsid",
               "missing_server", "missing_binary", "unknown", "skipped"}


def com_registration() -> dict[str, Any]:
    """Read only the 32-bit activation chain. Never call CLSIDFromProgID or edit HKCR."""
    if os.name != "nt":
        return {"registered": False, "status": "skipped", "clsid": None}
    try:
        import winreg
        return _inspect_registration(winreg)
    except (ImportError, OSError):
        return {"registered": False, "status": "unknown", "clsid": None}


def registration_failure(registration: dict[str, Any]) -> str:
    return {"missing_binary": "com_server_missing", "unknown": "com_unreadable"}.get(
        registration.get("status"), "com_unregistered"
    )


def _inspect_registration(registry: Any) -> dict[str, Any]:
    def read(key: str, view: int = registry.KEY_WOW64_32KEY) -> str:
        try:
            with registry.OpenKey(registry.HKEY_CLASSES_ROOT, key, 0, registry.KEY_READ | view) as handle:
                value = registry.QueryValue(handle, None)
                return value.strip() if isinstance(value, str) else ""
        except FileNotFoundError:
            return ""

    def inspect(prog_id: str) -> dict[str, Any]:
        value = read(prog_id + r"\CLSID")
        result = {"registered": False, "status": "missing", "clsid": None}
        if not value:
            return result
        if not re.fullmatch(r"\{[\da-fA-F]{8}(?:-[\da-fA-F]{4}){3}-[\da-fA-F]{12}\}", value):
            return {**result, "status": "invalid_clsid"}
        result["clsid"] = value
        server = read(rf"CLSID\{value}\InprocServer32")
        if not server:
            return {**result, "status": "missing_server"}
        binary = os.path.expandvars(server.strip('"'))
        if (not os.path.isabs(binary) or binary.startswith(("\\\\", "//"))
                or not os.path.isfile(binary)):
            return {**result, "status": "missing_binary"}
        if prog_id != PROG_ID:
            # Never guess a class or dispatch an arbitrary CurVer alias.
            if (read(rf"CLSID\{value}\ProgID").casefold() != prog_id.casefold()
                    or os.path.basename(binary).casefold() != "msinterface.dll"):
                return result
        return {"registered": True, "status": "registered", "clsid": value, "prog_id": prog_id}

    direct = inspect(PROG_ID)
    if direct["registered"]:
        return direct
    current = read(PROG_ID + r"\CurVer")
    if re.fullmatch(re.escape(PROG_ID) + r"\.[0-9]{1,4}", current, re.I):
        alternate = inspect(current)
        if alternate["registered"]:
            return {**alternate, "status": "curver"}
    if direct["status"] == "missing" and read(PROG_ID + r"\CLSID", registry.KEY_WOW64_64KEY):
        direct["status"] = "wrong_view"
    return direct


def _codes(exc: BaseException) -> list[int]:
    codes = []
    cause: BaseException | None = exc
    for _ in range(4):
        if cause is None:
            break
        info = getattr(cause, "excepinfo", None)
        nested = info[5] if isinstance(info, (tuple, list)) and len(info) >= 6 else None
        for value in (getattr(cause, "hresult", None), nested):
            if type(value) is int and value and value & 0xffffffff not in codes:
                codes.append(value & 0xffffffff)
        cause = cause.__cause__
    return codes


def diagnostic(stage: str, reason: str, exc: BaseException | None = None) -> dict[str, str]:
    codes = _codes(exc) if exc else []
    if 0x80040112 in codes:  # CLASS_E_NOTLICENSED, not an inference from a permissions error
        reason = "license_rejected"
    elif isinstance(exc, PermissionError) or 0x80070005 in codes:
        reason = "access_denied"
    elif any(code in _DISCONNECTED for code in codes):
        reason = "com_disconnected"
    elif any(code in (0x80040154, 0x800401F3, 0x8002801D) for code in codes):
        reason = "com_unregistered"
    elif any(code in (0x800401F8, 0x800401F5) for code in codes):
        reason = "com_server_missing"
    elif 0x80080005 in codes:
        reason = "com_launch_failed"
    elif codes and codes[-1] in _BUSY:
        reason = "busy"
    elif isinstance(exc, TimeoutError) and reason not in {"worker_timeout", "not_dispatched"}:
        reason = "timeout"
    elif isinstance(exc, FileNotFoundError) and stage == "OpenFile":
        reason = "not_found"
    result = {"stage": stage, "reason": reason}
    if codes:
        result["hresult"] = f"0x{codes[0]:08X}"
        if len(codes) > 1:
            result["inner_hresult"] = f"0x{codes[-1]:08X}"
    return result


def checked_diagnostic(value: Any) -> dict[str, str] | None:
    """Only these fields may be forwarded from a worker to a user."""
    if not isinstance(value, dict):
        return None
    stage, reason = value.get("stage"), value.get("reason")
    if not isinstance(stage, str) or stage not in _STAGES:
        return None
    if not isinstance(reason, str) or reason not in _REASONS:
        return None
    result = {"stage": stage, "reason": reason}
    if stage == "GetCircuitImage" and reason == "busy" and value.get("retry") == "exhausted":
        result["retry"] = "exhausted"
    for key in ("hresult", "inner_hresult"):
        code = value.get(key)
        if (isinstance(code, str) and len(code) == 10 and code.startswith("0x")
                and all(c in "0123456789ABCDEF" for c in code[2:])):
            result[key] = code
    return result


def error_diagnostic(exc: BaseException) -> dict[str, str] | None:
    return checked_diagnostic(getattr(exc, "native_diagnostic", None))


def describe(info: dict[str, str]) -> str:
    codes = " ".join(info[k] for k in ("hresult", "inner_hresult") if k in info)
    reason = info["reason"]
    return f"[Multisim {info['stage']} / {reason}] {_ZH[reason]} {_REASONS[reason]} {codes}".strip()


@contextmanager
def native_stage(stage: str, reason: str = "failed") -> Iterator[None]:
    """Keep the innermost failure on its exception, never on a shared server."""
    try:
        yield
    except Exception as exc:
        if not error_diagnostic(exc):
            setattr(exc, "native_diagnostic", diagnostic(stage, reason, exc))
        raise


def support_summary(runtime: dict[str, Any], connection: str = "not_run",
                    failure: dict[str, str] | None = None) -> dict[str, Any]:
    """Build a shareable subset without executable paths, host names or error text."""
    from . import __version__

    bits = runtime.get("python_bits")
    version = runtime.get("worker_version_check", {}).get("status")
    registration = runtime.get("com_registration", {}).get("status")
    failure = checked_diagnostic(failure)
    summary = {
        "frontend_version": __version__,
        "worker_version_status": version if version in ("older", "match", "newer") else "unknown",
        "worker_bits": bits if bits in (32, 64) else None,
        "worker_compatible": runtime.get("worker_compatible", runtime.get("runtime_compatible")) is True,
        "pywin32": runtime.get("pywin32_available") is True,
        "connection": connection,
        "image_export": "not_run",
        "simulation": "not_run",
        "license_status": "rejected" if failure and failure["reason"] == "license_rejected" else "unknown",
        "com_registration": registration if registration in _COM_STATES else "unknown",
    }
    worker_issue = checked_diagnostic(runtime.get("worker_diagnostic"))
    if worker_issue:
        summary["worker_diagnostic"] = worker_issue
    recovery = runtime.get("worker_recovery")
    if isinstance(recovery, dict) and recovery.get("reason") in ("worker_exit", "startup_exit", "worker_package"):
        summary["worker_recovery"] = recovery["reason"]
    return summary
