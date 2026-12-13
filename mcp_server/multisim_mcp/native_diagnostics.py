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
    elif isinstance(exc, TimeoutError):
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
    return f"[Multisim {info['stage']} / {info['reason']}] {_REASONS[info['reason']]} {codes}".strip()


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
