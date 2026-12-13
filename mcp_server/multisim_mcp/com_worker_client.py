"""Thread-safe frontend proxy for the isolated 32-bit Multisim worker."""

from __future__ import annotations

import atexit
import json
import math
import os
import queue
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, Final

from packaging.version import InvalidVersion, Version

from . import __version__
from .native_diagnostics import checked_diagnostic, describe, native_stage
from .worker_protocol import PROTOCOL_VERSION


WORKER_PYTHON_ENV: Final = "MULTISIM_MCP_WORKER_PYTHON"
WORKER_TIMEOUT_ENV: Final = "MULTISIM_MCP_WORKER_RPC_TIMEOUT"


class WorkerUnavailableError(RuntimeError):
    """Raised when a compatible 32-bit worker cannot be started."""


def _python_prefix() -> list[str]:
    configured = os.environ.get(WORKER_PYTHON_ENV, "").strip().strip('"')
    if configured:
        resolved = shutil.which(configured)
        path = Path(resolved or configured).expanduser()
        if not path.is_file():
            raise WorkerUnavailableError(
                f"{WORKER_PYTHON_ENV} does not identify a Python executable: {configured}"
            )
        return [str(path.resolve())]
    if os.name != "nt":
        raise WorkerUnavailableError("Multisim automation requires Windows")
    if struct.calcsize("P") * 8 == 32:
        return [sys.executable]
    launcher = shutil.which("py")
    if launcher:
        return [launcher, "-3-32"]
    raise WorkerUnavailableError(
        "No 32-bit Python worker was found. Install 32-bit Python or set "
        f"{WORKER_PYTHON_ENV}."
    )


def _bootstrap_command(prefix: list[str]) -> list[str]:
    package_root = Path(__file__).resolve().parents[1]
    roots = [] if package_root.name.lower() == "site-packages" else [str(package_root)]
    bootstrap = (
        "import sys;"
        f"sys.path[:0]={roots!r};"
        "from multisim_mcp.native_desktop import launch;sys.exit(launch())"
    )
    return [*prefix, "-c", bootstrap, "--parent-pid", str(os.getpid())]


def _timeout_default() -> float:
    raw = os.environ.get(WORKER_TIMEOUT_ENV, "").strip()
    if not raw:
        return 300.0
    try:
        value = float(raw)
    except ValueError as exc:
        raise WorkerUnavailableError(f"{WORKER_TIMEOUT_ENV} must be numeric") from exc
    if not math.isfinite(value) or value <= 0 or value > 3600:
        raise WorkerUnavailableError(
            f"{WORKER_TIMEOUT_ENV} must be greater than 0 and no more than 3600"
        )
    return value


def _remote_exception(error: object) -> BaseException:
    details = error if isinstance(error, dict) else {}
    kind = str(details.get("type", "RuntimeError"))
    message = str(details.get("message", "Multisim worker operation failed"))
    classes: dict[str, type[BaseException]] = {
        "FileExistsError": FileExistsError,
        "FileNotFoundError": FileNotFoundError,
        "InterruptedError": InterruptedError,
        "PermissionError": PermissionError,
        "TimeoutError": TimeoutError,
        "ValueError": ValueError,
    }
    info = checked_diagnostic(details.get("diagnostic"))
    exc = classes.get(kind, RuntimeError)(describe(info) if info else message)
    if info:
        setattr(exc, "native_diagnostic", info)
    return exc


class MultisimWorkerProcess:
    """Own one lazy worker process and serialize stateful Automation calls."""

    def __init__(
        self,
        worker_command: list[str] | None = None,
        *,
        require_32bit: bool = True,
        startup_timeout: float = 15.0,
    ) -> None:
        self._worker_command = list(worker_command) if worker_command else None
        self._require_32bit = require_32bit
        self._startup_timeout = startup_timeout
        self._call_lock = threading.RLock()
        self._process: subprocess.Popen[str] | None = None
        self._messages: queue.Queue[dict[str, Any]] = queue.Queue()
        self._ready: dict[str, Any] | None = None
        self._scratch: tempfile.TemporaryDirectory | None = None
        self._stderr_tail: list[str] = []

    def _command(self) -> list[str]:
        return self._worker_command or _bootstrap_command(_python_prefix())

    def _read_output(
        self,
        process: subprocess.Popen[str],
        messages: queue.Queue[dict[str, Any]],
    ) -> None:
        assert process.stdout is not None
        for line in process.stdout:
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                payload = {
                    "event": "protocol_error",
                    "message": line.rstrip()[:2000],
                }
            if not isinstance(payload, dict):
                payload = {"event": "protocol_error", "message": "Non-object response"}
            messages.put(payload)
        messages.put({"event": "eof", "returncode": process.poll()})

    def _read_error(self, process: subprocess.Popen[str]) -> None:
        assert process.stderr is not None
        for line in process.stderr:
            self._stderr_tail.append(line.rstrip())
            del self._stderr_tail[:-40]

    def _startup_detail(self) -> str:
        if not self._stderr_tail:
            return ""
        return ": " + " | ".join(self._stderr_tail[-8:])[-4000:]

    def _start_locked(self) -> dict[str, Any]:
        if self._process is not None and self._process.poll() is None:
            assert self._ready is not None
            return self._ready
        self._clear_locked()
        messages: queue.Queue[dict[str, Any]] = queue.Queue()
        self._stderr_tail = []
        creationflags = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        )
        # The JSON protocol crosses this pipe as UTF-8 (encoding="utf-8" above
        # only covers the client side). Without PYTHONUTF8 the worker decodes
        # its own stdin with the ANSI code page, so on CJK-locale Windows any
        # non-ASCII path arrives mangled and codec calls fail with ENOENT.
        worker_env = dict(os.environ)
        worker_env.setdefault("PYTHONUTF8", "1")
        command = self._command()
        self._scratch = tempfile.TemporaryDirectory(prefix="ms-worker-", ignore_cleanup_errors=True)
        for key in ("TMP", "TEMP", "TMPDIR"):
            worker_env[key] = self._scratch.name
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creationflags,
                env=worker_env,
            )
        except OSError as exc:
            self._clear_locked()
            raise WorkerUnavailableError(
                f"Could not start the Multisim worker: {exc}"
            ) from exc
        # Only live processes need an exit hook. Completed experiment workers
        # must not accumulate in a long-lived MCP server.
        atexit.register(self.close)
        self._process = process
        self._messages = messages
        threading.Thread(
            target=self._read_output,
            args=(process, messages),
            name="multisim-com-worker-output",
            daemon=True,
        ).start()
        threading.Thread(
            target=self._read_error,
            args=(process,),
            name="multisim-com-worker-error",
            daemon=True,
        ).start()
        try:
            ready = messages.get(timeout=self._startup_timeout)
        except queue.Empty as exc:
            self._terminate_locked()
            raise WorkerUnavailableError(
                "Multisim worker startup timed out" + self._startup_detail()
            ) from exc
        if ready.get("event") != "ready":
            self._terminate_locked()
            raise WorkerUnavailableError(
                "Multisim worker did not produce a valid ready message"
                + self._startup_detail()
            )
        if ready.get("protocol_version") != PROTOCOL_VERSION:
            self._terminate_locked()
            raise WorkerUnavailableError("Multisim worker protocol version mismatch")
        diagnostics = ready.get("diagnostics")
        if not isinstance(diagnostics, dict):
            self._terminate_locked()
            raise WorkerUnavailableError("Multisim worker omitted runtime diagnostics")
        bits = int(diagnostics.get("python_bits", 0))
        if self._require_32bit and bits != 32:
            self._terminate_locked()
            raise WorkerUnavailableError(
                f"Multisim worker must use 32-bit Python; selected runtime is {bits}-bit"
            )
        self._ready = ready
        return ready

    def diagnostics(self) -> dict[str, Any]:
        with self._call_lock:
            ready = self._start_locked()
            diagnostics = dict(ready["diagnostics"])
            diagnostics.update(
                worker_isolated=True,
                worker_pid=int(ready["pid"]),
                worker_protocol_version=PROTOCOL_VERSION,
                frontend_python_bits=struct.calcsize("P") * 8,
                frontend_python_executable=sys.executable,
            )
            return diagnostics

    def call(
        self,
        target: str,
        method: str,
        *args: object,
        rpc_timeout: float | None = None,
        cancel_requested: Callable[[], bool] | None = None,
        heartbeat: Callable[[], None] | None = None,
        **kwargs: object,
    ) -> Any:
        budget = _timeout_default() if rpc_timeout is None else rpc_timeout
        if not math.isfinite(budget) or budget <= 0:
            raise ValueError("Invalid RPC timeout")
        request_id = f"rpc-{uuid.uuid4().hex}"
        with self._call_lock:
            self._start_locked()
            assert self._process is not None and self._process.stdin is not None
            request = {
                "protocol_version": PROTOCOL_VERSION,
                "id": request_id,
                "target": target,
                "method": method,
                "args": list(args),
                "kwargs": kwargs,
            }
            try:
                self._process.stdin.write(
                    json.dumps(request, ensure_ascii=False, separators=(",", ":")) + "\n"
                )
                self._process.stdin.flush()
            except (BrokenPipeError, OSError) as exc:
                self._clear_locked()
                raise WorkerUnavailableError("Multisim worker pipe closed") from exc
            deadline = time.monotonic() + budget
            cancel_sent = False
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._send_cancel_locked(request_id)
                    self._terminate_locked()
                    with native_stage("worker", "worker_timeout"):
                        raise TimeoutError(f"Multisim worker call {target}.{method} timed out")
                try:
                    response = self._messages.get(timeout=min(0.25, remaining))
                except queue.Empty:
                    response = {}
                if cancel_requested is not None and cancel_requested() and not cancel_sent:
                    self._send_cancel_locked(request_id)
                    cancel_sent = True
                event = response.get("event")
                if event == "heartbeat" and response.get("id") == request_id:
                    if heartbeat is not None:
                        try:
                            heartbeat()
                        except InterruptedError:
                            if not cancel_sent:
                                self._send_cancel_locked(request_id)
                                cancel_sent = True
                    continue
                if event == "eof":
                    code = response.get("returncode")
                    self._clear_locked()
                    raise WorkerUnavailableError(
                        f"Multisim worker exited during {target}.{method} (code {code})"
                    )
                if event == "protocol_error":
                    self._terminate_locked()
                    raise WorkerUnavailableError(
                        "Multisim worker emitted invalid protocol output"
                    )
                if response.get("id") != request_id:
                    continue
                if response.get("protocol_version") != PROTOCOL_VERSION:
                    self._terminate_locked()
                    raise WorkerUnavailableError("Multisim worker response version mismatch")
                if response.get("ok") is True:
                    return response.get("result")
                raise _remote_exception(response.get("error"))

    def _send_cancel_locked(self, request_id: str) -> None:
        if self._process is None or self._process.stdin is None:
            return
        payload = {
            "protocol_version": PROTOCOL_VERSION,
            "id": request_id,
            "target": "control",
            "method": "cancel",
        }
        try:
            self._process.stdin.write(json.dumps(payload, separators=(",", ":")) + "\n")
            self._process.stdin.flush()
        except (BrokenPipeError, OSError):
            pass

    def _terminate_locked(self) -> None:
        process = self._process
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
        self._clear_locked()

    def _clear_locked(self) -> None:
        process = self._process
        if process is not None:
            atexit.unregister(self.close)
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
        self._process = None
        self._ready = None
        self._messages = queue.Queue()
        if self._scratch is not None:
            self._scratch.cleanup()
            self._scratch = None

    def close(self) -> None:
        with self._call_lock:
            process = self._process
            if process is None or process.poll() is not None:
                self._clear_locked()
                return
            try:
                assert process.stdin is not None
                request = {
                    "protocol_version": PROTOCOL_VERSION,
                    "id": f"shutdown-{uuid.uuid4().hex}",
                    "target": "control",
                    "method": "shutdown",
                }
                process.stdin.write(json.dumps(request, separators=(",", ":")) + "\n")
                process.stdin.flush()
                process.wait(timeout=3)
            except (BrokenPipeError, OSError, subprocess.TimeoutExpired):
                self._terminate_locked()
            finally:
                self._clear_locked()


class WorkerMultisimClient:
    """Signature-compatible proxy for :class:`MultisimClient`."""

    def __init__(self, worker: MultisimWorkerProcess) -> None:
        self._worker = worker

    @property
    def circuit(self) -> object:
        self.circuit_info()
        return self

    def __getattr__(self, name: str) -> Callable[..., Any]:
        if name.startswith("_"):
            raise AttributeError(name)

        def invoke(*args: object, **kwargs: object) -> Any:
            try:
                if name == "run_transient":
                    # Leave time for worker teardown before DSH's 120 s deadline.
                    seconds = float(args[5] if len(args) > 5 else kwargs.get("timeout", 30.0))
                    limit = min(_timeout_default(), max(5.0, seconds + 8.0))
                    if os.environ.get("MULTISIM_MCP_TOOL_PROFILE", "").strip().lower() == "experiment":
                        limit = min(limit, 92.0)
                    requested = kwargs.pop("rpc_timeout", None)
                    if requested is not None:
                        limit = min(float(requested), limit)
                    result = self._worker.call("client", name, *args, rpc_timeout=limit, **kwargs)
                else:
                    result = self._worker.call("client", name, *args, **kwargs)
            except (WorkerUnavailableError, TimeoutError):
                with native_stage("worker", "worker_unavailable"):
                    raise
            if name == "connect":
                connected = result.get("connected") if isinstance(result, dict) else None
                if connected is not True:
                    reason = "connection_failed" if connected is False else "unconfirmed"
                    with native_stage("Connect", reason):
                        raise RuntimeError("Worker did not confirm a Multisim connection")
            return result

        return invoke

    def call_controlled(
        self, name: str, *args: object, rpc_timeout: float | None = None,
        cancel_requested: Callable[[], bool] | None = None, **kwargs: object,
    ) -> Any:
        """Invoke an allowlisted client method with cancellation controls."""
        return self._worker.call(
            "client", name, *args, rpc_timeout=rpc_timeout,
            cancel_requested=cancel_requested, **kwargs,
        )

    def run_command_file(
        self,
        command_file: str,
        log_file: str,
        timeout: float = 60.0,
        cancel_requested: Callable[[], bool] | None = None,
        heartbeat: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        result = self._worker.call(
            "client",
            "run_command_file",
            command_file,
            log_file,
            timeout,
            rpc_timeout=max(timeout + 30.0, _timeout_default()),
            cancel_requested=cancel_requested,
            heartbeat=heartbeat,
        )
        if not isinstance(result, dict):
            raise RuntimeError("Multisim worker returned an invalid command result")
        return result


class WorkerMs14Codec:
    """Signature-compatible proxy for `.ms14` encode/decode operations."""

    def __init__(self, worker: MultisimWorkerProcess) -> None:
        self._worker = worker

    def decode(self, source: str, output_xml: str | None = None) -> dict[str, Any]:
        result = self._worker.call(
            "codec", "decode", source, output_xml, rpc_timeout=180.0
        )
        if not isinstance(result, dict):
            raise RuntimeError("Multisim worker returned an invalid decode result")
        return result

    def encode(self, source_xml: str, output_ms14: str | None = None) -> dict[str, Any]:
        result = self._worker.call(
            "codec", "encode", source_xml, output_ms14, rpc_timeout=180.0
        )
        if not isinstance(result, dict):
            raise RuntimeError("Multisim worker returned an invalid encode result")
        return result


def _worker_version_check(diagnostics: dict[str, Any]) -> dict[str, Any]:
    installed = diagnostics.get("multisim_mcp")
    result = {"frontend_version": __version__, "worker_version": installed, "status": "unknown"}
    if not isinstance(installed, str):
        return result
    try:
        actual, expected = Version(installed), Version(__version__)
    except InvalidVersion:
        return result
    result["status"] = "match" if actual == expected else "older" if actual < expected else "newer"
    if actual != expected:
        result["hint"] = (
            f"Select a 32-bit interpreter with multisim-mcp=={__version__} via {WORKER_PYTHON_ENV}, "
            f"or install the matching wheel in the reported worker interpreter ({diagnostics['python_executable']})."
        )
    return result


def worker_runtime_diagnostics(worker: MultisimWorkerProcess) -> dict[str, Any]:
    """Return worker compatibility without activating Multisim itself."""
    try:
        result = worker.diagnostics()
    except (OSError, RuntimeError, ValueError) as exc:
        result = {
            "platform": sys.platform,
            "windows": os.name == "nt",
            "python": sys.version.split()[0],
            "python_executable": sys.executable,
            "python_bits": 0,
            "required_python_bits": 32,
            "frontend_python_bits": struct.calcsize("P") * 8,
            "frontend_python_executable": sys.executable,
            "pywin32_available": False,
            "runtime_compatible": False,
            "runtime_mode": "introspection-only",
            "runtime_message": str(exc),
            "worker_isolated": True,
            "worker_error": str(exc),
            "worker_protocol_version": PROTOCOL_VERSION,
        }
    result["worker_version_check"] = _worker_version_check(result)
    return result


__all__ = [
    "MultisimWorkerProcess",
    "WORKER_PYTHON_ENV",
    "WORKER_TIMEOUT_ENV",
    "WorkerMs14Codec",
    "WorkerMultisimClient",
    "WorkerUnavailableError",
    "worker_runtime_diagnostics",
]
