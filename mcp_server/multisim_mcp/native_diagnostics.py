"""Operation-local Multisim diagnostics. Never serialize arbitrary COM text here."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator

_STAGES = {
    "worker", "Connect", "OpenFile", "NewFile", "Circuit", "GetCircuitImage",
    "EnumOutputs", "SetOutputRequest", "RunSimulation", "OutputReady", "GetOutputData",
    "DoDCOperatingPoint", "DoACSweep", "DoACSingleFrequency", "StopSimulation",
}
_REASONS = {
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
    "failed": "Multisim could not complete this operation.",
}
_ZH = {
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
    "failed": "Multisim 未能完成此操作。",
}
_BUSY = {0x8001010A, 0x80010001}  # RPC_E_SERVERCALL_RETRYLATER / RPC_E_CALL_REJECTED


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
    if isinstance(exc, PermissionError) or 0x80070005 in codes:
        reason = "access_denied"
    elif codes and codes[-1] in _BUSY:
        reason = "busy"
    elif isinstance(exc, TimeoutError) and reason != "worker_timeout":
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


def support_summary(runtime: dict[str, Any], connection: str = "not_run") -> dict[str, Any]:
    """Build a shareable subset without executable paths, host names or error text."""
    from . import __version__

    bits = runtime.get("python_bits")
    version = runtime.get("worker_version_check", {}).get("status")
    return {
        "frontend_version": __version__,
        "worker_version_status": version if version in ("older", "match", "newer") else "unknown",
        "worker_bits": bits if bits in (32, 64) else None,
        "worker_compatible": runtime.get("runtime_compatible") is True,
        "pywin32": runtime.get("pywin32_available") is True,
        "connection": connection,
        "image_export": "not_run",
        "simulation": "not_run",
    }
