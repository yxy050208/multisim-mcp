"""One private Multisim transaction. Never borrow a client's active circuit."""
from __future__ import annotations

import csv
import hashlib
import json
import math
from pathlib import Path
import shutil
import time
from typing import Any, Callable

from .com_worker_client import MultisimWorkerProcess, WorkerMultisimClient
from .native_diagnostics import describe, error_diagnostic, native_stage
from .safety import validate_spice_netlist


class _Budget:
    """Cap every RPC, including builder/codec calls, at the remaining deadline."""

    def __init__(self, worker: MultisimWorkerProcess, seconds: float):
        self.worker = worker
        # Subtract timestamps first. Adding the budget across a binary exponent
        # boundary can otherwise exceed a strict RPC limit on the very same tick.
        self.started = time.monotonic()
        self.seconds = seconds

    def call(self, *args, rpc_timeout=None, **kwargs):
        remaining = self.seconds - (time.monotonic() - self.started)
        if remaining <= 0:
            with native_stage("worker", "not_dispatched"):
                raise TimeoutError("Circuit task deadline exceeded")
        limit = min(remaining, rpc_timeout) if rpc_timeout is not None else remaining
        return self.worker.call(*args, rpc_timeout=limit, **kwargs)


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _binding(info: dict, design: Path, *, idle: bool = True) -> None:
    with native_stage("OpenFile", "wrong_circuit"):
        if not info.get("file") or not design.samefile(info["file"]):
            raise RuntimeError("Wrong project")
    if idle:
        with native_stage("RunSimulation", "running"):
            if info.get("state") != 0:
                raise RuntimeError("Not idle")


def _waveform(data: dict, duration: float, requested: str, directory: Path) -> dict:
    with native_stage("GetOutputData", "invalid_data"):
        axis, values = data["rows"][:2]
        count = len(values)
        if (count < 2 or len(axis) != count or data.get("n_points") != count
                or any(isinstance(x, bool) or not math.isfinite(x) for row in (axis, values) for x in row)
                or any(b <= a for a, b in zip(axis, axis[1:]))
                or abs(axis[0]) > 1e-12
                or not math.isclose(axis[-1], duration, rel_tol=1e-7, abs_tol=1e-12)
                or not data.get("output")
                or (requested and data["output"].casefold() != requested.strip().casefold())):
            raise ValueError("Incomplete or mismatched transient")
        # Integrate the square of the piecewise-linear waveform on adaptive time steps.
        integral = math.fsum((b - a) * (x*x + x*y + y*y) / 3
                             for a, b, x, y in zip(axis, axis[1:], values, values[1:]))
        rms = math.sqrt(integral / (axis[-1] - axis[0]))
        span = max(values) - min(values)
        if not math.isfinite(rms) or not math.isfinite(span):
            raise ValueError("Invalid metrics")
    with (directory / "waveform.csv").open("x", encoding="utf8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("time_s", "value"))
        writer.writerows(zip(axis, values))
    return {"output": data["output"], "points": count, "duration_s": axis[-1],
            "min": min(values), "max": max(values), "peak_to_peak": span, "rms": rms}


_HINTS = {
    "prepare": "请检查工程和输出目录。",
    "connect": "请检查独立 worker 及 Multisim 自动化连接。",
    "build": "请检查网表、探针网络、模板和布局。",
    "verify": "原理图回读未能确认元件及引脚连接，未仿真。",
    "open": "请检查工程副本和绑定状态。",
    "image": "没有取得有效的新原理图，未仿真。",
    "simulate": "未确认仿真完成，未自动重跑。",
    "analyze": "请核对通道、完整时间轴与采样点上限。",
    "source": "源工程在任务期间发生变化，结果不可作为当前版本依据。",
}


def run_task(*, project_path: str | None, netlist: str | None, probe_net: str | None,
             output_dir: str | None, output_name: str, sample_rate: float, num_samples: int,
             duration: float, timeout: float, max_points: int, compact: bool | None,
             build: Callable[..., dict]) -> dict[str, Any]:
    if (project_path is None) == (netlist is None) or not output_dir or not output_dir.strip():
        raise ValueError("提供 project_path 或 netlist 二选一，并指定新的 output_dir。")
    if not (0 < sample_rate <= 1e10 and 0 < duration <= 3600 and 0 < timeout <= 80
            and 2 <= num_samples <= 1_000_000 and 2 <= max_points <= 100_000):
        raise ValueError("检查采样参数。任务 timeout 上限 80 秒，max_points 上限 100000。")
    source = None
    if project_path is not None:
        if probe_net is not None:
            raise ValueError("已有工程请用 output_name 指定探针。")
        source = Path(project_path).expanduser().resolve(strict=True)
        if source.suffix.lower() != ".ms14" or not source.is_file() or not source.stat().st_size:
            raise ValueError("需要有效的 .ms14 工程文件。")
    else:
        if not netlist or not probe_net or not probe_net.strip() or output_name:
            raise ValueError("网表模式请提供 probe_net，由生成的电压探针确定输出。")
        validate_spice_netlist(netlist)
    folder = Path(output_dir).expanduser().resolve()
    folder.mkdir(parents=True, exist_ok=False)
    design = folder / "circuit.ms14"
    image = folder / "schematic.png"
    result = {"success": False, "ready": False, "output_dir": str(folder),
              "mode": "copy" if source else "netlist", "simulation": "not_started"}
    stage = "prepare"
    worker = MultisimWorkerProcess()
    budget = _Budget(worker, 95)
    client = WorkerMultisimClient(budget)
    try:
        if source:
            shutil.copyfile(source, design)
            result["source_sha256"] = _digest(design)
            if result["source_sha256"] != _digest(source):
                stage = "source"
                raise RuntimeError("Copy changed")
        else:
            result["source_sha256"] = hashlib.sha256(netlist.encode("utf8")).hexdigest()
        stage = "connect"
        client.connect()
        if source:
            stage = "open"
            _binding(client.open_circuit(str(design)), design)
        else:
            stage = "build"
            built = build(netlist=netlist, output_ms14=str(design), probe_nets=[probe_net],
                          include_experimental_probes=True, open_after_build=True, image_path=None,
                          overwrite=False, verify=True, require_layout_pass=True, experiment_worker=budget)
            if not built.get("success") or built["layout_validation"]["status"] != "pass":
                raise ValueError("Layout failed")
            stage = "verify"
            diff = built["topology_diff"]
            pins = diff["pin_connections"]
            result["checks"] = {"layout": "pass", "topology": diff["status"], "pins": pins["status"]}
            if (diff["status"] != "pass" or pins["status"] != "pass"
                    or pins.get("unverified_components") or not built["verification"]["native_netlist_complete"]):
                raise ValueError("Incomplete topology")
            _binding(built["open"], design)
            probes = built["build"]["probes"]
            if len(probes) != 1 or probes[0]["net"].casefold() != probe_net.casefold():
                raise ValueError("Probe not attached")
            output_name = probes[0]["voltage_output"]
        stage = "image"
        _binding(client.circuit_info(), design)
        try:
            client.get_circuit_image(str(image), 0)
        except RuntimeError as exc:
            # Only retry a rejected, read-only export. A lost RPC is never replayed.
            info = error_diagnostic(exc) or {}
            if (info.get("stage") != "GetCircuitImage" or info.get("reason") != "busy"
                    or info.get("retry") == "exhausted" or image.exists()):
                raise
            time.sleep(0.1)
            _binding(client.circuit_info(), design)
            result["image_retried"] = True
            client.get_circuit_image(str(image), 0)
        with image.open("rb") as stream:
            if stream.read(8) != b"\x89PNG\r\n\x1a\n":
                raise ValueError("Missing PNG")
        result["image"] = image.name
        _binding(client.circuit_info(), design)
        stage = "simulate"
        result["simulation"] = "unconfirmed"
        data = client.run_transient(output_name, sample_rate, num_samples, duration, False,
                                    timeout, max_points)
        if data.get("ready") is not True or data.get("timed_out"):
            if data.get("timed_out"):
                result.update(simulation="timeout", stop_succeeded=data.get("stop_succeeded") is True,
                              request_cleared=data.get("request_cleared") is True)
            raise RuntimeError("No waveform")
        stage = "analyze"
        _binding(client.circuit_info(), design, idle=False)
        if data.get("n_points", 0) > max_points:
            result.update(simulation="completed", required_points=data["n_points"])
            raise ValueError("Decimated output")
        result["metrics"] = _waveform(data, duration, output_name, folder)
        result.update(simulation="completed", waveform="waveform.csv")
        if source:
            stage = "source"
            if _digest(source) != result["source_sha256"]:
                raise RuntimeError("Source changed")
        result.update(success=True, ready=True)
    except Exception as exc:
        info = error_diagnostic(exc)
        result.update(stage=stage, message=describe(info) if info else _HINTS[stage])
        if info:
            result["diagnostic"] = info
            if stage == "simulate" and info["reason"] == "not_dispatched":
                result["simulation"] = "not_started"
            if info["reason"] in ("ambiguous", "missing_output"):
                result["simulation"] = "not_started"
                # The private binding disappears on exit. Return a short list now.
                try:
                    outputs = client.enum_outputs(0)
                except (RuntimeError, OSError, ValueError):
                    outputs = []
                result["choices"] = [name for name in (outputs or [])[:8]
                                     if isinstance(name, str) and 0 < len(name) <= 80]
                if not source:
                    result["message"] = "生成的探针与原生输出不匹配，请核对 probe_net。Check probe_net."
                elif result["choices"]:
                    result["message"] = "未仿真，请核对 choices 后指定 output_name。Select an output from choices."
                else:
                    result["message"] = "未找到可用输出，请核对源工程探针。Check the source probes."
        if "required_points" in result:
            result["message"] = ("仿真完成但波形已抽稀，未计算指标。请核对 required_points 和 max_points。"
                                 "Decimated waveform. No metrics.")
        if isinstance(exc, TimeoutError) or result["simulation"] == "timeout":
            result["timed_out"] = True
    finally:
        try:
            worker.close()
        except (RuntimeError, OSError):
            result.update(success=False, ready=False, stage="cleanup",
                          message="无法确认后台会话已释放，未自动重跑。")
    with (folder / "summary.json").open("x", encoding="utf8") as stream:
        json.dump(result, stream, ensure_ascii=False, allow_nan=False, indent=2)
    if result["success"] and compact is False:
        result["rows"] = data["rows"]
    return result
