"""Thin COM wrapper around Multisim's Automation API.

The Multisim COM server is 32-bit, so this module must run inside a 32-bit
Python interpreter.
"""

from __future__ import annotations

from contextlib import suppress
import math
import os
import platform
import shutil
import struct
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, TypeVar

try:
    import pythoncom as _pythoncom
    from win32com import client as _win32_client
except ImportError:
    _pythoncom = None
    _win32_client = None

pythoncom: Any = _pythoncom
win32_client: Any = _win32_client

from multisim_mcp import __version__
from multisim_mcp.native_diagnostics import (
    PROG_ID, com_registration, diagnostic, error_diagnostic, native_stage, registration_failure,
)
from multisim_mcp.native_image import export_image
from multisim_mcp.native_session import NativeSession
from multisim_mcp.native_temperature import temperature_capability
from multisim_mcp.safety import NPX_DOWNLOAD_ENV, env_flag


CODEC_PACKAGE = "electronics-workbench-decoder@0.2.0"
_T = TypeVar("_T")


def _read_when_busy(read: Callable[[], _T]) -> _T:
    """Repeat one rejected COM read. Never replay an activation or a write."""
    try:
        return read()
    except Exception as exc:
        # A nested operation has already applied its own recovery policy.
        if error_diagnostic(exc) or diagnostic("Circuit", "failed", exc)["reason"] != "busy":
            raise
    time.sleep(0.05)
    return read()


def native_capability_flags(circuit_members: Iterable[str]) -> dict[str, Any]:
    """Summarize the version-specific COM surface without invoking it.

    The type library exposes a small amount of circuit-parameter *read*
    functionality, but that must not be confused with a setter. In
    particular, Multisim 14.3 has no documented COM method for changing the
    global simulation temperature or an individual vendor-model parameter.
    Keeping those flags separate lets callers fail closed instead of treating
    an enumerator or ``ReplaceComponent`` as a write API.
    """
    names = {str(member).casefold() for member in circuit_members}

    def has(*candidates: str) -> bool:
        return any(candidate.casefold() in names for candidate in candidates)

    temperature_writers = tuple(
        member for member in circuit_members
        if any(token in str(member).casefold() for token in (
            "settemperature", "temperature", "ambienttemperature",
            "circuittemperature",
        ))
        and any(token in str(member).casefold() for token in (
            "set", "put", "write", "update",
        ))
    )
    model_writers = tuple(
        member for member in circuit_members
        if any(token in str(member).casefold() for token in (
            "modelparameter", "modelvalue", "modeldefinition", "modelproperty",
        ))
        and any(token in str(member).casefold() for token in (
            "set", "put", "write", "update", "replace",
        ))
    )
    return {
        "circuit_parameter_enumeration": has("EnumCircuitParameters"),
        "circuit_parameter_readback": has("CircuitParameterValue"),
        "native_temperature_control": bool(temperature_writers),
        "temperature_write_members": list(temperature_writers),
        "native_model_parameter_write": bool(model_writers),
        "model_parameter_write_members": list(model_writers),
        "model_replacement": has("ReplaceComponent"),
        "analysis_api": has("DoACSweep") and has("DoDCOperatingPoint"),
    }


def runtime_diagnostics() -> dict:
    """Return actionable runtime details without starting Multisim."""
    bits = struct.calcsize("P") * 8
    windows = os.name == "nt"
    pywin32_available = pythoncom is not None and win32_client is not None
    runtime_compatible = windows and bits == 32 and pywin32_available
    return {
        "platform": platform.platform(),
        "windows": windows,
        "python": sys.version.split()[0],
        "multisim_mcp": __version__,
        "python_executable": sys.executable,
        "python_bits": bits,
        "required_python_bits": 32,
        "pywin32_available": pywin32_available,
        "prog_id": PROG_ID,
        "runtime_compatible": runtime_compatible,
        "runtime_mode": "automation" if runtime_compatible else "introspection-only",
        "runtime_message": (
            "Worker dependencies are available. COM activation and licensing are unverified."
            if runtime_compatible
            else "MCP introspection is available, but Multisim automation requires "
            "32-bit Python with pywin32 on Windows and a licensed Multisim installation."
        ),
    }


def require_compatible_runtime() -> None:
    """Fail before COM activation with a useful installation diagnostic."""
    info = runtime_diagnostics()
    with native_stage("worker", "wrong_architecture"):
        if not info["windows"]:
            raise RuntimeError("Multisim automation requires Windows")
        if info["python_bits"] != 32:
            raise RuntimeError(
                "Multisim automation requires a 32-bit Python interpreter; "
                f"current interpreter is {info['python_bits']}-bit: {info['python_executable']}"
            )
    if not info["pywin32_available"]:
        with native_stage("worker", "missing_pywin32"):
            raise RuntimeError("Multisim automation requires pywin32 in the 32-bit worker")


def clean_error(text: str) -> str:
    """Multisim returns UTF-8 bytes as BSTR code points; normalize them."""
    if not text:
        return text
    try:
        return text.encode("latin-1").decode("utf-8", errors="replace")
    except Exception:
        return text


def bstr_array(values: Iterable[str]) -> Any:
    require_compatible_runtime()
    return win32_client.VARIANT(
        pythoncom.VT_ARRAY | pythoncom.VT_BSTR, list(values)
    )


def r8_array(values: Iterable[float]) -> Any:
    require_compatible_runtime()
    return win32_client.VARIANT(
        pythoncom.VT_ARRAY | pythoncom.VT_R8, list(values)
    )


class MultisimClient:
    def __init__(self) -> None:
        self._session = NativeSession()
        self._app: Any = None
        self._circuit: Any = None
        self._bound_file: str | None = None
        self._connected_by_client = False
        self._prog_id = PROG_ID

    def _ensure_com(self) -> None:
        require_compatible_runtime()
        if self._app is None:
            registration = com_registration()
            if not registration["registered"]:
                with native_stage("Connect", registration_failure(registration)):
                    raise RuntimeError("Cannot confirm the 32-bit Multisim COM registration")
            self._prog_id = registration["prog_id"]
        pythoncom.CoInitialize()

    def _ensure_app(self) -> Any:
        require_compatible_runtime()
        self._ensure_com()
        if self._app is None:
            self._session.acquire()
            # Each supervised worker has a private cache. Never delete another
            # program's pywin32 wrappers when recovering from a corrupt cache.
            try:
                self._app = win32_client.gencache.EnsureDispatch(self._prog_id)
            except PermissionError:
                raise
            except (AttributeError, FileNotFoundError, OSError) as cache_exc:
                # A stale/corrupt pywin32 gen_py cache can make EnsureDispatch
                # fail before COM activation (for example, a generated module
                # missing CLSIDToClassMap, or a truncated wrapper left behind
                # by a crashed Multisim). Dynamic dispatch uses the same
                # registered local COM server without depending on that cache.
                try:
                    self._app = win32_client.dynamic.Dispatch(self._prog_id)
                except Exception as dynamic_exc:
                    raise RuntimeError(
                        "Could not activate the Multisim Automation API. Verify that "
                        "Multisim is installed, licensed, and registered for this user. "
                        f"COM ProgID: {PROG_ID}. Generated-wrapper error: {cache_exc}. "
                        f"Dynamic-dispatch error: {dynamic_exc}"
                    ) from dynamic_exc
            except Exception as exc:
                raise RuntimeError(
                    "Could not activate the Multisim Automation API. Verify that "
                    "Multisim is installed, licensed, and registered for this user. "
                    f"COM ProgID: {PROG_ID}. Original error: {exc}"
                ) from exc
        return self._app

    def _connect_app(self) -> Any:
        with native_stage("Connect", "connection_failed"):
            try:
                app = self._ensure_app()
                if not _read_when_busy(lambda: app.IsConnected):
                    self._circuit = None
                    self._connected_by_client = False
                    app.Connect()
                    if not _read_when_busy(lambda: app.IsConnected):
                        raise RuntimeError("Multisim did not confirm the connection")
                    self._connected_by_client = True
                return app
            except Exception as exc:
                self._circuit = None
                # Discard a dead COM proxy or a failed, unowned activation.
                # Never disconnect a session we did not establish or retry
                # the operation that failed. The next explicit request binds anew.
                if not self._connected_by_client or diagnostic("Connect", "failed", exc)["reason"] == "com_disconnected":
                    self._app = None
                    self._connected_by_client = False
                    self._session.release()
                raise

    @property
    def circuit(self) -> Any:
        if self._circuit is None:
            with native_stage("Circuit", "unbound"):
                raise RuntimeError("No circuit is open")
        if self._bound_file is not None:
            self._check_binding(self._circuit)
        return self._circuit

    @staticmethod
    def _filename(circuit: Any, *, expect_path: bool) -> str:
        name = _read_when_busy(lambda: circuit.FileName)
        if expect_path and not name:
            # OpenFile can return a valid proxy before FileName is populated.
            # Query that proxy again, never call OpenFile again.
            time.sleep(0.05)
            name = circuit.FileName
        if name is None and not expect_path:
            return ""  # New, unsaved circuits need not have a disk name yet.
        if not isinstance(name, str):
            raise RuntimeError("Cannot verify the active circuit file")
        return name

    def _check_binding(self, circuit: Any) -> None:
        if circuit is not self._circuit:
            with native_stage("Circuit", "wrong_circuit"):
                raise RuntimeError("Circuit binding changed during operation")
        if self._bound_file is None:
            return
        with native_stage("Circuit", "wrong_circuit"):
            try:
                active = self._filename(circuit, expect_path=bool(self._bound_file))
                if os.path.normcase(active) != os.path.normcase(self._bound_file):
                    raise RuntimeError("Multisim changed the active circuit")
            except Exception as exc:
                if diagnostic("Circuit", "failed", exc)["reason"] != "busy":
                    self._circuit = None
                raise

    def connect(self, *, require_owned: bool = False) -> dict:
        app = self._connect_app()
        # A competing activation can race the preflight process snapshot. A
        # disposable batch must never open a file in a pre-connected session.
        if require_owned and not self._connected_by_client:
            with native_stage("Connect", "host_busy"):
                raise RuntimeError("Cannot establish exclusive ownership of Multisim")
        with native_stage("Connect"):
            try:
                return {"connected": True, "version": str(_read_when_busy(lambda: app.VersionInfo)),
                        "path": str(_read_when_busy(lambda: app.Path))}
            except Exception:
                self._circuit = None
                raise

    def disconnect(self) -> dict:
        try:
            if self._app is not None:
                self._app.Disconnect()
        finally:
            self._app = None
            self._circuit = None
            self._connected_by_client = False
            self._session.release()
        return {"connected": False}

    def close(self) -> None:
        """Release this wrapper without disconnecting a pre-existing session."""
        try:
            if self._app is not None and self._connected_by_client:
                self._app.Disconnect()
        finally:
            self._app = None
            self._circuit = None
            self._connected_by_client = False
            self._session.release()

    def open_circuit(self, path: str) -> dict:
        self._circuit = None
        with native_stage("OpenFile"):
            absolute = os.path.abspath(path)
            # OpenFile can crash the COM server on a missing path.
            if not os.path.isfile(absolute):
                raise FileNotFoundError(f"circuit file not found: {absolute}")
            circuit = self._connect_app().OpenFile(absolute)
            info = self._circuit_info(circuit, expect_path=True)
            with native_stage("OpenFile", "wrong_circuit"):
                if not os.path.isabs(info["file"]) or not os.path.samefile(absolute, info["file"]):
                    raise RuntimeError("Multisim returned a different circuit")
            self._circuit = circuit
            self._bound_file = info["file"]
            return info

    def new_circuit(self) -> dict:
        self._circuit = None
        with native_stage("NewFile"):
            circuit = self._connect_app().NewFile()
            info = self._circuit_info(circuit)
            self._circuit = circuit
            self._bound_file = info["file"]
            return info

    def circuit_info(self) -> dict:
        with native_stage("Circuit"):
            return self._circuit_info(self.circuit, expect_path=bool(self._bound_file),
                                      filename=self._bound_file)

    @staticmethod
    def _circuit_info(circuit: Any, *, expect_path: bool = False, filename: str | None = None) -> dict:
        if circuit is None:
            raise RuntimeError("Multisim did not return a circuit")
        return {
            "file": filename if filename is not None else MultisimClient._filename(circuit, expect_path=expect_path),
            "name": str(_read_when_busy(lambda: circuit.CircuitName)),
            "state": int(_read_when_busy(lambda: circuit.SimulationState)),
            "last_error": clean_error(str(_read_when_busy(lambda: circuit.LastErrorMessage))),
        }

    @staticmethod
    def _typeinfo_members(obj: Any) -> list[str]:
        """Return registered COM members without invoking them.

        This is deliberately metadata-only: probing a type library must not
        edit the active design or start a simulation.
        """
        try:
            type_info = obj._oleobj_.GetTypeInfo()
            count = int(type_info.GetTypeAttr()[6])
            names: list[str] = []
            for index in range(count):
                memid = type_info.GetFuncDesc(index)[0]
                name = str(type_info.GetDocumentation(memid)[0])
                if name and name not in names:
                    names.append(name)
            return names
        except Exception:
            return []

    def native_capability_probe(self, create_blank: bool = False) -> dict:
        """Inspect the installed Multisim Automation API surface.

        The official 14.3 type library exposes analysis and replacement APIs,
        but this probe records whether it also exposes placement or wiring
        primitives.  A blank circuit is created only when explicitly asked;
        it is never saved by this operation.
        """
        app = self._connect_app()
        circuit = None
        if create_blank:
            self._circuit = None
            with native_stage("NewFile"):
                circuit = app.NewFile()
                self._bound_file = self._filename(circuit, expect_path=False)
                self._circuit = circuit
        app_members = self._typeinfo_members(app)
        circuit_members = self._typeinfo_members(circuit) if circuit is not None else []
        capabilities = native_capability_flags(circuit_members)
        placement = {
            name: any(name.lower() == member.lower() for member in circuit_members)
            for name in ("addcomponent", "createcomponent", "placecomponent", "newcomponent")
        }
        wiring = {
            name: any(name.lower() == member.lower() for member in circuit_members)
            for name in ("connect", "wire", "addwire", "createwire", "placewire")
        }
        return {
            "version": str(app.VersionInfo),
            "prog_id": PROG_ID,
            "app_members": app_members,
            "circuit_members": circuit_members,
            "placement_primitives": placement,
            "wiring_primitives": wiring,
            "supports_native_placement": any(placement.values()),
            "supports_native_wiring": any(wiring.values()),
            "replacement_api": "ReplaceComponent" in circuit_members,
            "analysis_api": all(name in circuit_members for name in ("DoACSweep", "DoDCOperatingPoint")),
            "capabilities": capabilities,
            "temperature_capability": temperature_capability(
                native_writer=capabilities["native_temperature_control"],
            ),
            "blank_circuit_created": bool(create_blank),
        }

    def enum_components(self, component_type: int = 0) -> list:
        return list(self.circuit.EnumComponents(component_type) or ())

    def enum_inputs(self, input_type: int = 0) -> list:
        return list(self.circuit.EnumInputs(input_type) or ())

    def enum_outputs(self, output_type: int = 0) -> list:
        with native_stage("EnumOutputs"):
            return list(_read_when_busy(lambda: self.circuit.EnumOutputs(output_type)) or ())

    def set_output_request(
        self,
        output_name: str,
        method: int = 0,
        sample_rate: float = 1_000_000.0,
        num_samples: int = 1_000,
        repeat_flag: bool = False,
    ) -> dict:
        self.circuit.SetOutputRequest(
            output_name, method, sample_rate, num_samples, bool(repeat_flag)
        )
        return {"requested": output_name}

    def clear_output_request(self, output_name: str) -> dict:
        try:
            self.circuit.ClearOutputRequest(output_name)
        except Exception as exc:
            return {
                "cleared": False,
                "output": output_name,
                "warning": clean_error(str(exc)),
            }
        return {"cleared": True, "output": output_name}

    def _rows_to_dict(self, rows: Any, max_points: int = 2000) -> dict:
        if not isinstance(rows, (tuple, list)) or not rows:
            return {"rows": [], "shape": [0, 0]}
        normalized = [list(row) for row in rows]
        n_cols = len(normalized[0]) if normalized else 0
        n_points = len(normalized[0]) if normalized and n_cols else 0
        step = max(1, math.ceil(n_points / max(max_points, 1)))
        sampled = [row[::step] for row in normalized]
        return {
            "rows": sampled,
            "shape": [len(normalized), n_cols],
            "n_points": n_points,
            "sampled_points": len(sampled[0]) if sampled else 0,
        }

    def get_output_data(self, output_name: str, max_points: int = 2000) -> dict:
        circuit = self.circuit
        value = circuit.GetOutputData(
            output_name, pythoncom.Missing, pythoncom.Missing
        )
        rows, method = value
        result = self._rows_to_dict(rows, max_points)
        result["method"] = int(method)
        result["output"] = output_name
        return result

    def _resolve_probe(self, requested: str) -> str:
        """Repair only unambiguous spelling differences. Never guess between channels."""
        with native_stage("EnumOutputs"):
            enum = getattr(self.circuit, "EnumOutputs", None)
            if enum is None and requested:
                return requested
            available = _read_when_busy(lambda: enum(0)) if enum else []
            if not isinstance(available, (tuple, list)):
                available = []
            if requested and requested in available:
                return requested
            candidates = [s for s in available if isinstance(s, str) and s.strip()
                          and (not requested or s.casefold() == requested.strip().casefold())]
            if not requested:
                probes = [s for s in candidates if "probe" in s.casefold()]
                if probes:
                    candidates = probes
            if len(candidates) == 1:
                return candidates[0]
            with native_stage("EnumOutputs", "ambiguous" if candidates else "missing_output"):
                raise ValueError("Choose an available output from enum_outputs")

    def _require_idle(self) -> None:
        with native_stage("RunSimulation", "running"):
            if int(_read_when_busy(lambda: self.circuit.SimulationState)) != 0:
                raise RuntimeError("A simulation is already running")

    def _check_probes(self, names: list[str]) -> None:
        circuit = self.circuit
        with native_stage("EnumOutputs"):
            enum = getattr(circuit, "EnumOutputs", None)
            if enum is None:
                return  # Older hosts may not implement discovery.
            available = _read_when_busy(lambda: enum(0))
            if available is not None and not isinstance(available, (tuple, list)):
                raise RuntimeError("Unexpected Multisim output list")
            if any(name not in (available or ()) for name in names):
                with native_stage("EnumOutputs", "missing_output"):
                    raise ValueError("Requested output not found; use enum_outputs")

    def _wait_outputs(self, names: list[str], seconds: float) -> tuple[list[str], list[str]]:
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError("timeout must be finite and greater than zero")
        deadline = time.monotonic() + seconds
        pending = list(dict.fromkeys(names))
        ready: list[str] = []
        with native_stage("OutputReady"):
            while pending and time.monotonic() < deadline:
                for name in pending[:]:
                    try:
                        if self.circuit.OutputReady(name):
                            pending.remove(name)
                            ready.append(name)
                    except Exception as exc:
                        if error_diagnostic(exc) or diagnostic("OutputReady", "failed", exc)["reason"] != "busy":
                            raise
                        if time.monotonic() + 0.05 >= deadline:
                            raise
                if pending:
                    time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
        return ready, pending

    def wait_ready(self, output_name: str, seconds: float = 30.0) -> bool:
        return not self._wait_outputs([output_name], seconds)[1]

    def _read_analysis(self, name: str, max_points: int, *, transient: bool) -> dict:
        circuit = self.circuit
        with native_stage("GetOutputData"):
            data = _read_when_busy(lambda: self.get_output_data(name, max_points))
            self._check_binding(circuit)
        with native_stage("GetOutputData", "invalid_data"):
            rows = data.get("rows")
            if (not rows or (transient and len(rows) < 2) or not rows[0]
                    or any(len(row) != len(rows[0]) for row in rows)
                    or any(isinstance(value, bool) or not isinstance(value, (float, int))
                           or not math.isfinite(value) for row in rows for value in row)):
                raise RuntimeError("Incomplete or non-finite Multisim output data")
            return data

    @staticmethod
    def _validate_collection(output_names: list[str], timeout: float, max_points: int) -> None:
        if not output_names:
            raise ValueError("output_names must contain at least one output")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be finite and greater than zero")
        if type(max_points) is not int or max_points <= 0:
            raise ValueError("max_points must be a positive integer")

    def _collect_analysis_outputs(
        self,
        analysis: str,
        output_names: list[str],
        timeout: float,
        max_points: int,
    ) -> dict:
        self._validate_collection(output_names, timeout, max_points)
        ready_names, pending = self._wait_outputs(output_names, timeout)

        result: dict[str, Any] = {
            "ready": not pending,
            "analysis": analysis,
            "requested_outputs": output_names,
            "ready_outputs": ready_names,
        }
        if pending:
            original_error = ""
            with suppress(Exception):
                original_error = clean_error(str(self.circuit.LastErrorMessage))
            stop_succeeded = False
            try:
                if int(self.circuit.SimulationState) != 0:
                    self.circuit.StopSimulation()
                stop_succeeded = int(self.circuit.SimulationState) == 0
            except Exception:
                pass
            result["diagnostic"] = diagnostic("OutputReady", "timeout")
            result["missing_outputs"] = pending
            result["timed_out"] = True
            result["stop_succeeded"] = stop_succeeded
            result["last_error"] = original_error
            return result

        output_results = {
            name: self._read_analysis(name, max_points, transient=analysis == "tran")
            for name in output_names
        }
        if len(output_names) == 1:
            result.update(output_results[output_names[0]])
        else:
            result["results"] = output_results
        return result

    def run_transient(
        self,
        output_name: str,
        sample_rate: float = 1_000_000.0,
        num_samples: int = 1_000,
        duration: float = 0.001,
        repeat_flag: bool = False,
        timeout: float = 30.0,
        max_points: int = 2000,
    ) -> dict:
        if not all(math.isfinite(v) and v > 0 for v in (sample_rate, duration, timeout)):
            raise ValueError("sample_rate, duration and timeout must be finite and positive")
        if num_samples <= 0 or max_points <= 0:
            raise ValueError("采样点数必须为正。sample counts must be positive")
        circuit = self.circuit
        self._require_idle()
        output_name = self._resolve_probe(output_name)
        self.clear_output_request(output_name)
        with native_stage("SetOutputRequest"):
            self._check_binding(circuit)
            circuit.SetOutputRequest(output_name, 0, sample_rate, num_samples, bool(repeat_flag))
        started = False
        try:
            with native_stage("RunSimulation"):
                self._check_binding(circuit)
                circuit.RunSimulation(duration, False)
                started = True
            ready = self.wait_ready(output_name, timeout)
            self._check_binding(circuit)
            result: dict[str, Any] = {"ready": ready, "state": None}
            if ready:
                with native_stage("RunSimulation"):
                    result["state"] = int(_read_when_busy(lambda: self.circuit.SimulationState))
                result.update(self._read_analysis(output_name, max_points, transient=True))
            else:
                with suppress(Exception):
                    result["state"] = int(_read_when_busy(lambda: self.circuit.SimulationState))
                result.update(timed_out=True, stop_succeeded=False, last_error="",
                              diagnostic=diagnostic("OutputReady", "timeout"))
                with suppress(Exception):
                    result["last_error"] = clean_error(str(circuit.LastErrorMessage))
                with suppress(Exception):
                    self._check_binding(circuit)
                    circuit.StopSimulation()
                    result["stop_succeeded"] = int(_read_when_busy(lambda: self.circuit.SimulationState)) == 0
                result["request_cleared"] = self.clear_output_request(output_name)["cleared"]
                result["diagnostic"]["message_zh"] = (
                    "仿真超时，已停止并清理本次请求，未自动重跑。"
                    if result["stop_succeeded"] and result["request_cleared"]
                    else "仿真超时，无法确认清理完成，未自动重跑。"
                )
            return result
        except Exception:
            if started:
                with suppress(Exception):
                    self._check_binding(circuit)
                    circuit.StopSimulation()
            self.clear_output_request(output_name)
            raise

    def run_transient_outputs(
        self, output_names: list[str], sample_rate: float, num_samples: int,
        duration: float, timeout: float = 30.0, max_points: int = 100000,
    ) -> dict:
        """Collect all requested channels from one transient run."""
        if not output_names or len(output_names) != len(set(output_names)):
            raise ValueError("unique output_names are required")
        if any(not math.isfinite(v) or v <= 0 for v in (sample_rate, duration, timeout)):
            raise ValueError("sample_rate, duration and timeout must be finite and positive")
        if not 1 <= num_samples <= 100000 or not 1 <= max_points <= 100000:
            raise ValueError("sample limits must be between 1 and 100000")
        circuit = self.circuit
        self._require_idle()
        self._check_probes(output_names)
        requested = []
        started = False
        result = None
        try:
            for name in output_names:
                self.clear_output_request(name)
                requested.append(name)
                with native_stage("SetOutputRequest"):
                    self._check_binding(circuit)
                    circuit.SetOutputRequest(name, 0, sample_rate, num_samples, False)
            with native_stage("RunSimulation"):
                self._check_binding(circuit)
                circuit.RunSimulation(duration, False)
                started = True
            result = self._collect_analysis_outputs("tran", output_names, timeout, max_points)
            return result
        finally:
            # The timeout path in _collect_analysis_outputs has already tried
            # to stop this run. A failed StopSimulation is never replayed.
            with suppress(Exception):
                if started and not (result and result.get("timed_out")) and int(self.circuit.SimulationState) != 0:
                    self._check_binding(circuit)
                    circuit.StopSimulation()
            cleared = True
            for name in requested:
                if not self.clear_output_request(name)["cleared"]:
                    cleared = False
            if result and result.get("timed_out"):
                result["request_cleared"] = cleared

    def run_dc_operating_point(
        self, output_names: list[str], timeout: float = 30.0, max_points: int = 200
    ) -> dict:
        self._validate_collection(output_names, timeout, max_points)
        self._require_idle()
        with native_stage("DoDCOperatingPoint"):
            self.circuit.DoDCOperatingPoint(bstr_array(output_names))
        return self._collect_analysis_outputs("dc", output_names, timeout, max_points)

    def run_ac_sweep(
        self,
        output_names: list[str],
        sweep_type: int = 0,
        num_points: int = 10,
        start_frequency: float = 100.0,
        stop_frequency: float = 1_000_000.0,
        timeout: float = 60.0,
        max_points: int = 2000,
    ) -> dict:
        self._validate_collection(output_names, timeout, max_points)
        self._require_idle()
        with native_stage("DoACSweep"):
            self.circuit.DoACSweep(
                sweep_type,
                num_points,
                start_frequency,
                stop_frequency,
                bstr_array(output_names),
            )
        return self._collect_analysis_outputs(
            "ac_sweep", output_names, timeout, max_points
        )

    def run_ac_single_frequency(
        self,
        output_names: list[str],
        frequency: float = 1000.0,
        timeout: float = 30.0,
        max_points: int = 200,
    ) -> dict:
        self._validate_collection(output_names, timeout, max_points)
        self._require_idle()
        with native_stage("DoACSingleFrequency"):
            self.circuit.DoACSingleFrequency(frequency, bstr_array(output_names))
        return self._collect_analysis_outputs(
            "ac_single", output_names, timeout, max_points
        )

    def set_input_data_sampled(
        self,
        input_name: str,
        sample_rate: float,
        values: list[float],
        repeat_flag: bool = False,
    ) -> dict:
        self.circuit.SetInputDataSampled(
            input_name, sample_rate, r8_array(values), bool(repeat_flag)
        )
        return {"input": input_name, "samples": len(values)}

    def set_input_data_raw(
        self,
        input_name: str,
        times: list[float],
        values: list[float],
        repeat_flag: bool = False,
    ) -> dict:
        if len(times) != len(values):
            raise ValueError("times and values must have the same length")
        if not times:
            raise ValueError("times and values must not be empty")
        self.circuit.SetInputDataRaw(
            input_name, r8_array([times, values]), bool(repeat_flag)
        )
        return {"input": input_name, "samples": len(values)}

    def clear_input_data(self, input_name: str) -> dict:
        try:
            self.circuit.ClearInputData(input_name)
        except Exception as exc:
            return {
                "cleared": False,
                "input": input_name,
                "warning": clean_error(str(exc)),
            }
        return {"cleared": True, "input": input_name}

    def stop_simulation(self) -> dict:
        try:
            self.circuit.StopSimulation()
        except Exception as exc:
            return {
                "stopped": False,
                "state": int(self.circuit.SimulationState),
                "warning": clean_error(str(exc)),
            }
        return {"stopped": True, "state": int(self.circuit.SimulationState)}

    def save_circuit(self, path: Optional[str] = None) -> str:
        if path:
            target = os.path.abspath(path)
            circuit = self.circuit
            original = self._bound_file
            fresh = not os.path.lexists(target)
            try:
                with native_stage("Circuit"):
                    result = circuit.SaveAs(target)
                    if result is False:
                        raise RuntimeError("Multisim did not confirm SaveAs")
                with native_stage("Circuit", "wrong_circuit"):
                    active = self._filename(circuit, expect_path=True)
                    if not os.path.isfile(target):
                        raise RuntimeError("SaveAs did not create the requested file")
                    if os.path.isabs(active) and os.path.samefile(target, active):
                        self._bound_file = active
                    elif (fresh and original and os.path.isabs(original)
                          and os.path.normcase(active) == os.path.normcase(original)
                          and isinstance(result, str) and os.path.isabs(result)
                          and os.path.normcase(os.path.abspath(result)) == os.path.normcase(target)
                          and target.lower().endswith(".ms14") and not os.path.islink(target)
                          and os.path.getsize(target) > 0):
                        # 14.3 can save a copy while the COM proxy stays on the
                        # source. Open only a fresh, distinct copy once, and let
                        # open_circuit verify the returned FileName as usual.
                        self._require_idle()
                        self.open_circuit(target)
                    else:
                        raise RuntimeError("SaveAs did not confirm the requested circuit")
            except Exception:
                self._circuit = None
                raise
            return str(result)
        return str(self.circuit.Save())

    def get_circuit_image(self, path: str, image_format: int = 0) -> str:
        """Export using CircuitImageFormat: PNG=0, JPG=1, BMP=2."""
        target = Path(os.path.abspath(path))
        circuit = self.circuit
        if (self._bound_file and os.path.isabs(self._bound_file)
                and (target == Path(self._bound_file) or (target.exists() and target.samefile(self._bound_file)))):
            raise ValueError("The image destination cannot be the active circuit")
        for attempt in (1, 2):
            try:
                with native_stage("GetCircuitImage", "invalid_image"):
                    return export_image(circuit.GetCircuitImage, target, image_format,
                                        check_binding=lambda: self._check_binding(circuit))
            except Exception as exc:
                info = error_diagnostic(exc) or {}
                if info.get("stage") != "GetCircuitImage" or info.get("reason") != "busy":
                    raise
                if attempt == 2:
                    setattr(exc, "native_diagnostic", {**info, "retry": "exhausted"})
                    raise
                time.sleep(0.05)
                self._check_binding(circuit)

    def report_netlist(self, path: str, probes_flag: bool = False, fmt: int = 0) -> str:
        return str(self.circuit.ReportNetlist(bool(probes_flag), fmt, os.path.abspath(path)))

    def report_bom(self, path: str, real_flag: bool = False, fmt: int = 0) -> str:
        return str(self.circuit.ReportBOM(bool(real_flag), fmt, os.path.abspath(path)))

    def generate_report(
        self,
        output_path: str,
        title: str = "",
        analyses: Optional[list[dict]] = None,
        include_netlist: bool = False,
        include_bom: bool = False,
        include_image: bool = False,
    ) -> dict:
        """Write a Markdown report with circuit, exports, and analysis summaries."""
        output_path = os.path.abspath(output_path)
        os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
        info = self.circuit_info()
        lines: list[str] = []
        lines.append(f"# {title or info['name']}")
        lines.append("")
        lines.append("## Circuit")
        lines.append("")
        lines.append(f"- Name: {info['name']}")
        lines.append(f"- File: {info['file']}")
        lines.append(f"- Simulation state: {info['state']}")
        lines.append("")

        components = self.enum_components(0)
        inputs = self.enum_inputs(0)
        outputs = self.enum_outputs(0)
        if components:
            lines.append("## Components")
            lines.append("")
            lines.append(", ".join(components))
            lines.append("")
        if inputs:
            lines.append("## Simulation Inputs")
            lines.append("")
            lines.append(", ".join(inputs))
            lines.append("")
        if outputs:
            lines.append("## Simulation Outputs")
            lines.append("")
            lines.append(", ".join(outputs))
            lines.append("")

        attached: list[str] = []
        if include_netlist:
            netlist_path = os.path.join(os.path.dirname(output_path), "circuit.netlist")
            self.report_netlist(netlist_path)
            attached.append(f"- Netlist: `{os.path.basename(netlist_path)}`")
        if include_bom:
            bom_path = os.path.join(os.path.dirname(output_path), "circuit.bom")
            self.report_bom(bom_path)
            attached.append(f"- BOM: `{os.path.basename(bom_path)}`")
        if include_image:
            image_path = os.path.join(os.path.dirname(output_path), "circuit.png")
            self.get_circuit_image(image_path, 0)
            attached.append(
                f"- Schematic: ![schematic]({os.path.basename(image_path)})"
            )
        if attached:
            lines.append("## Exports")
            lines.append("")
            lines.extend(attached)
            lines.append("")

        for analysis in analyses or []:
            name = analysis.get("name") or analysis.get("analysis") or "Analysis"
            lines.append(f"## {name}")
            lines.append("")
            ready = analysis.get("ready")
            lines.append(f"- Ready: {ready}")
            if "output" in analysis:
                lines.append(f"- Output: {analysis['output']}")
            if "shape" in analysis:
                lines.append(f"- Shape: {analysis['shape']}")
            lines.append("")
            rows = analysis.get("rows") or []
            if rows:
                max_points = 12
                max_signals = 4
                lines.append("| signal | points | first values |")
                lines.append("| --- | --- | --- |")
                for signal_idx, row in enumerate(rows[:max_signals]):
                    values = row[:max_points]
                    rendered = ", ".join(
                        f"{value:.6g}" if isinstance(value, (int, float)) else str(value)
                        for value in values
                    )
                    lines.append(f"| {signal_idx} | {len(row)} | {rendered} |")
                lines.append("")
            else:
                lines.append("No rows returned.")
                lines.append("")

        with open(output_path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines))
        return {
            "path": output_path,
            "size": os.path.getsize(output_path),
            "analyses": len(analyses or []),
        }

    def do_command_line(self, command_file: str, log_file: str) -> str:
        self._require_idle()
        return str(self.circuit.DoCommandLine(
            os.path.abspath(command_file), os.path.abspath(log_file)
        ))

    def run_command_file(
        self,
        command_file: str,
        log_file: str,
        timeout: float = 60.0,
        cancel_requested: Callable[[], bool] | None = None,
        heartbeat: Callable[[], None] | None = None,
    ) -> dict:
        """Run a Nutmeg command file and wait until the engine goes idle."""
        if timeout <= 0:
            raise ValueError("timeout must be greater than zero")
        command_file = os.path.abspath(command_file)
        log_file = os.path.abspath(log_file)
        started_at = time.monotonic()
        self._require_idle()
        self.circuit.DoCommandLine(command_file, log_file)
        state = int(_read_when_busy(lambda: self.circuit.SimulationState))
        deadline = time.monotonic() + timeout
        cancelled = False
        while time.monotonic() < deadline:
            time.sleep(0.25)
            if heartbeat is not None:
                try:
                    heartbeat()
                except InterruptedError:
                    cancelled = True
                    break
            if cancel_requested is not None and cancel_requested():
                cancelled = True
                break
            state = int(_read_when_busy(lambda: self.circuit.SimulationState))
            if state == 0:
                break
        timed_out = state != 0 and not cancelled
        if timed_out or cancelled:
            try:
                self.circuit.StopSimulation()
                state = int(self.circuit.SimulationState)
            except Exception:
                pass
        result = {
            "command_file": command_file,
            "log_file": log_file,
            "state": state,
            "timed_out": timed_out,
            "cancelled": cancelled,
            "elapsed_seconds": round(time.monotonic() - started_at, 3),
            "last_error": clean_error(str(self.circuit.LastErrorMessage)),
            "log_exists": os.path.exists(log_file),
        }
        if os.path.exists(log_file):
            with open(log_file, "r", encoding="utf-8", errors="replace") as fh:
                result["log"] = fh.read()
        return result

    def get_rlc_value(self, component_name: str) -> dict:
        """Read an R/L/C component value through the RLCValue property."""
        value = float(self.circuit.RLCValue(component_name))
        return {"component": component_name, "value": value}

    def set_rlc_value(self, component_name: str, value: float) -> dict:
        """Write an R/L/C component value through the SetRLCValue property."""
        self.circuit.SetRLCValue(component_name, float(value))
        return {"component": component_name, "value": float(value)}


class Ms14Codec:
    """Small wrapper around ewd/ewe for .ms14 XML round-trips."""

    @staticmethod
    def _node_script_command(script: str) -> list[str]:
        node = shutil.which("node")
        if not node or Path(node).suffix.lower() in {".cmd", ".bat"}:
            raise RuntimeError("A real node.exe executable is required to run the codec safely")
        return [node, os.path.abspath(script)]

    @classmethod
    def _command_from_path(cls, tool: str, path: str) -> list[str]:
        """Resolve npm shims to JavaScript and never pass user paths to cmd.exe."""
        path = os.path.abspath(path)
        suffix = Path(path).suffix.lower()
        if suffix in {".js", ".cjs", ".mjs"}:
            return cls._node_script_command(path)
        if suffix not in {".cmd", ".bat"}:
            return [path]

        shim_dir = Path(path).parent
        candidates = (
            shim_dir / "node_modules" / "electronics-workbench-decoder" / "dist" / f"{tool}.js",
            shim_dir.parent / "electronics-workbench-decoder" / "dist" / f"{tool}.js",
        )
        for candidate in candidates:
            if candidate.is_file():
                return cls._node_script_command(str(candidate))
        raise RuntimeError(
            f"Refusing to invoke the unsafe batch shim {path}. Set "
            f"MULTISIM_MCP_{tool.upper()} to the package's dist/{tool}.js file."
        )

    @classmethod
    def _base_cmd(cls, tool: str, *, local_only: bool = False) -> list[str]:
        override = os.environ.get(f"MULTISIM_MCP_{tool.upper()}")
        if override:
            override = os.path.abspath(os.path.expandvars(override))
            if not os.path.isfile(override):
                raise RuntimeError(f"Configured {tool} executable does not exist: {override}")
            return cls._command_from_path(tool, override)
        exe = shutil.which(tool)
        if exe:
            return cls._command_from_path(tool, exe)
        npx = shutil.which("npx")
        if not local_only and npx and env_flag(NPX_DOWNLOAD_ENV):
            if os.name == "nt":
                raise RuntimeError(
                    "The runtime npx fallback is disabled on Windows because npm batch "
                    "shims are not a safe boundary for caller-controlled paths. Install "
                    f"{CODEC_PACKAGE} once and set MULTISIM_MCP_{tool.upper()} to dist/{tool}.js."
                )
            return [npx, "--yes", "-p", CODEC_PACKAGE, tool]
        raise RuntimeError(
            f"{tool} was not found. Install {CODEC_PACKAGE} explicitly and put "
            f"{tool} on PATH, set MULTISIM_MCP_{tool.upper()}, or explicitly opt "
            f"in to the pinned npx fallback with {NPX_DOWNLOAD_ENV}=1"
        )

    def decode(self, source: str, output_xml: Optional[str] = None, *,
               local_only: bool = False, timeout: float = 120) -> dict:
        source = os.path.abspath(source)
        proc = subprocess.run(
            [*self._base_cmd("ewd", local_only=local_only), source],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr or proc.stdout or "ewd failed")
        generated = source + ".xml"
        target = os.path.abspath(output_xml) if output_xml else generated
        if os.path.abspath(target) != os.path.abspath(generated):
            os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
            shutil.copy2(generated, target)
        return {"xml": target, "size": os.path.getsize(target)}

    def encode(self, source_xml: str, output_ms14: Optional[str] = None) -> dict:
        source_xml = os.path.abspath(source_xml)
        output_ms14 = os.path.abspath(
            output_ms14 or source_xml.removesuffix(".xml")
        )
        os.makedirs(os.path.dirname(output_ms14) or ".", exist_ok=True)
        proc = subprocess.run(
            [
                *self._base_cmd("ewe"),
                "--format",
                "multisim",
                "--output",
                output_ms14,
                source_xml,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr or proc.stdout or "ewe failed")
        return {"ms14": output_ms14, "size": os.path.getsize(output_ms14)}
