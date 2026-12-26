"""Initialize a private, version-bound Multisim pack on first native use."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from xml.etree.ElementTree import ParseError

from . import template_maintenance as maintenance

PACK_HOME = "MULTISIM_MCP_PACK_HOME"


def managed_pack() -> Path | None:
    """Only look up our own directory. Explicit local paths are never targets."""
    if os.name != "nt" or os.environ.get("MULTISIM_MCP_TEMPLATE_DIR"):
        return None
    if os.environ.get("MULTISIM_MCP_PLATFORM", "all").strip().lower() not in ("", "all", "multisim"):
        return None
    location = os.environ.get(PACK_HOME)
    if location:
        home = Path(location).expanduser()
    elif os.environ.get("LOCALAPPDATA"):
        home = Path(os.environ["LOCALAPPDATA"]) / "multisim-mcp" / "packs"
    else:
        return None
    if not home.is_absolute():
        return None
    return home / "multisim-14.3"


def pending() -> bool:
    target = managed_pack()
    return bool(target and maintenance._enabled() and not target.exists() and not target.is_symlink())


@contextmanager
def _reservation(target: Path):
    """Serialize first use across hosts. Windows releases the mutex on exit."""
    import win32event

    key = hashlib.sha256(os.path.normcase(str(target)).encode("utf8")).hexdigest()
    mutex = win32event.CreateMutex(None, False, "Local\\EdaMcpPack-" + key)
    try:
        result = win32event.WaitForSingleObject(mutex, 15000)
        if result not in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED):
            raise TimeoutError("另一客户端正在初始化模板，本次未重复启动。")
        try:
            yield
        finally:
            win32event.ReleaseMutex(mutex)
    finally:
        mutex.Close()


class _OfflineDecoder:
    def __init__(self):
        from .multisim_client import Ms14Codec
        self.codec = Ms14Codec()
        for tool in ("ewd", "ewe"):
            self.codec._base_cmd(tool, local_only=True)
        self.deadline = time.monotonic() + 75

    def decode(self, source: str) -> dict:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("模板生成超时。")
        return self.codec.decode(source, local_only=True, timeout=min(8.0, remaining))


def _verify(stage: Path) -> int:
    from .template_extensions import EXTENSIONS, TIMER_SOURCE_UNAVAILABLE, extension_files

    meta = json.loads((stage / maintenance.MANIFEST).read_bytes())
    files = set(meta["files"])
    if (meta["schema_version"] != 2 or meta["local_only"] is not True
            or meta["structural_source"] != {"kind": "automation_blank", "multisim_version": "Multisim 14.3"}
            or not maintenance._core_files(EXTENSIONS).issubset(files)
            or {p.name for p in stage.iterdir()} != files | {maintenance.MANIFEST}):
        raise ValueError("Incomplete native template pack")
    for name in files:
        maintenance._validate_xml(stage / name)
    for kind in EXTENSIONS:
        record = meta["extensions"].get(kind, {})
        if record.get("unavailable"):
            if (kind != "TIMER8" or record["unavailable"] != TIMER_SOURCE_UNAVAILABLE
                    or (set(extension_files(kind)) | {"timer8_model.xml"}).intersection(files)):
                raise ValueError("Missing or partially written extension")
            continue
        hashes = record.get("sha256", {})
        required = set(extension_files(kind))
        model = kind.lower() + "_model.xml"
        if model in files:
            required.add(model)
        if (set(hashes) != required or not required <= files
                or any(maintenance._sha(stage / name) != digest for name, digest in hashes.items())):
            raise ValueError("Extension failed validation")
    return len(files)


def _failure(reason: str, message: str) -> dict:
    return {"state": "deferred", "reason": reason, "message_zh": message}


def initialize(worker=None) -> dict:
    """Called only by an explicit native operation or Multisim source install."""
    target = managed_pack()
    if target is None or not maintenance._enabled():
        return {"state": "skipped"}
    try:
        if target.exists() or target.is_symlink():
            if (target / maintenance.MANIFEST).is_file():
                return {"state": "existing"}
            return _failure("occupied", "模板目录已有其他内容，未覆盖。")
        from .local_pack import build_pack
        from .native_diagnostics import describe, error_diagnostic

        samples = maintenance.samples_root()
        if not samples.is_dir():
            return _failure("samples", "未找到本机 Multisim 14.3 授权样例，已跳过初始化。")
        try:
            decoder = _OfflineDecoder()
        except (RuntimeError, OSError):
            return _failure("codec", "缺少可用的本机 ewd/ewe 编解码器，未启动 Multisim。")
        with _reservation(target):
            if target.exists() or target.is_symlink():
                return {"state": "existing"} if (target / maintenance.MANIFEST).is_file() else _failure(
                    "occupied", "模板目录已被占用，未覆盖。")
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=".mcp-repair-", dir=target.parent) as tmp:
                stage = Path(tmp) / "pack"
                try:
                    result = build_pack(samples, stage, False, worker=worker, decoder=decoder)
                except (RuntimeError, OSError, ValueError) as exc:
                    info = error_diagnostic(exc)
                    if info:
                        return {**_failure(info["reason"], describe(info)), "diagnostic": info}
                    if not isinstance(exc, RuntimeError):
                        raise
                    return _failure("native_setup", "模板提取或独立 worker 检查失败，未改动当前工程。")
                count = _verify(stage)
                # Rename on Windows refuses existing destinations, even empty ones.
                stage.rename(target)
                return {"state": "initialized", "files": count,
                        "missing": sorted(k for k in result["extensions"]
                                          if not (target / (k.lower() + "_element.xml")).is_file())}
    except (TimeoutError, subprocess.TimeoutExpired):
        return _failure("timeout", "初始化等待超时，未发布不完整模板。")
    except FileNotFoundError:
        return _failure("samples", "本机 14.3 授权样例或解码结果不完整，未发布模板。")
    except (OSError, ImportError):
        return _failure("local_io", "无法创建隔离环境或写入模板目录，未替换已有文件。")
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, ParseError):
        return _failure("validation", "模板结构或哈希校验失败，未发布模板。")


def ensure_for_build(worker=None) -> None:
    status = initialize(worker)
    if status["state"] == "deferred":
        exc = RuntimeError(status["message_zh"])
        if status.get("diagnostic"):
            setattr(exc, "native_diagnostic", status["diagnostic"])
        raise exc


if __name__ == "__main__":
    print(json.dumps(initialize(), ensure_ascii=True, separators=(",", ":")))
