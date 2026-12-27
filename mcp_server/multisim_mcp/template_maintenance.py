"""Offline upgrade of known local packs. Never write to the configured pack."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from xml.etree.ElementTree import ParseError

from . import __version__
from .multisim_catalog import COMPONENT_DEFINITIONS, component_template_files
from .native_xml import parse_native_xml

MANIFEST = "local-pack-manifest.json"
AUTO_ENV = "MULTISIM_MCP_TEMPLATE_AUTO_REPAIR"
SAMPLES_ENV = "MULTISIM_MCP_SAMPLES_ROOT"


@dataclass(frozen=True)
class Maintenance:
    state: str
    overlay: Path | None = None
    reason: str = ""

    def report(self) -> dict[str, str]:
        return {"state": self.state, **({"reason": self.reason} if self.reason else {})}


def samples_root() -> Path:
    drive = os.environ.get("SystemDrive", "C:").rstrip("/\\")
    public = Path(os.environ.get("PUBLIC") or Path(drive + "/") / "Users" / "Public")
    default = public / "Documents/National Instruments/Circuit Design Suite 14.3/samples"
    return Path(os.environ.get(SAMPLES_ENV) or default).expanduser().resolve()


def _core_files(extensions: tuple[str, ...]) -> set[str]:
    # In addition to catalog entries, require the voltage-source variants,
    # structural fragments, probe, instruments and models shipped by the 1.3.2
    # generator. The source manifest alone cannot certify their presence.
    files = {name for kind, definition in COMPONENT_DEFINITIONS.items()
             if kind not in extensions for name in component_template_files(definition)}
    files.update("""minimal.ms14 wire wire_named extpin node_named node_v0 nodetext
                    junction_member junction_owner probe_element probe_symbol probe_instrument
                    osc6_instrument xfg3_instrument sym_xsub16""".split())
    files.update(f"xsub16_port{i}" for i in range(1, 17))
    files.update(f"{k}_model" for k in "d dand5 djk7 dnot4 dor5 lm324aj mnmos mpmos qnpn qpnp xfg3".split())
    for k in ("vdc", "vpulse"):
        files.update((f"sym_{k}", f"{k}_element", f"{k}_port1", f"{k}_port2"))
    return {name if name.endswith(".xml") else name + ".xml" for name in files}


def _regular(path: Path) -> None:
    mode = path.lstat()
    if not stat.S_ISREG(mode.st_mode) or getattr(mode, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("unsafe file")


def _validate_xml(path: Path) -> None:
    _regular(path)
    node = parse_native_xml(path).getroot()
    name = path.name
    if name == "minimal.ms14.xml":
        expected = "MSMElectronicsWorkbench"
    elif name.endswith("_instrument.xml"):
        expected = "CSourceSymbolCollectNode"
    else:
        expected = "Item"
    if node.tag != expected or not len(node):
        raise ValueError("invalid template")
    if name == "probe_element.xml":
        child = "CiProbeExtComp"
    elif name == "probe_symbol.xml":
        child = "CIITProbeExtComponent"
    elif name.startswith("sym_"):
        child = "CIITSymbolComp"
    elif name.endswith("_element.xml"):
        child = "CiComponent"
    elif "_port" in name:
        child = "CiPort"
    elif name.endswith("_model.xml"):
        child = "CiModel"
    else:
        return
    if node.find(child) is None:
        raise ValueError("wrong template type")


def _sha(path: Path) -> str:
    _regular(path)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _verified_cache(path: Path, missing: set[str], expected: dict[str, str]) -> bool:
    if path.resolve() != path or not path.is_dir():
        return False
    receipt = path / "repair.json"
    _regular(receipt)
    hashes = json.loads(receipt.read_bytes())
    if not isinstance(hashes, dict) or not missing.issubset(hashes):
        return False
    allowed = missing | ({"timer8_model.xml"} if "timer8_element.xml" in missing else set())
    if set(hashes) - allowed:
        return False
    if {p.name for p in path.iterdir()} != {*hashes, receipt.name}:
        return False
    for name, digest in hashes.items():
        if _sha(path / name) != digest or expected.get(name, digest) != digest:
            return False
        _validate_xml(path / name)
    return True


class _LocalDecoder:
    def decode(self, source: str) -> dict:
        from .multisim_client import Ms14Codec
        return Ms14Codec().decode(source, local_only=True, timeout=6)


_OverlayStamp = tuple[int, ...] | None
_UNREADABLE: tuple[int, ...] = ()


def _identity(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
            info.st_mode, getattr(info, "st_file_attributes", 0))


def _overlay_stamp(path: Path) -> _OverlayStamp:
    """Track declared local substitutes without opening or parsing their XML."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    except OSError:
        # A persistent I/O error can be cached, but retry when access returns.
        return _UNREADABLE
    return _identity(info)


def _overlays_match(files: tuple[tuple[Path, _OverlayStamp], ...]) -> bool:
    return all(_overlay_stamp(path) == stamp for path, stamp in files)


def _upgrade(root: Path, *, observed: dict[Path, _OverlayStamp] | None = None) -> Maintenance:
    from packaging.version import Version
    from .template_extensions import EXTENSIONS, extend, extension_files, timer_sources

    manifest = root / MANIFEST
    _regular(manifest)
    raw = manifest.read_bytes()
    meta = json.loads(raw)
    generator = meta["generator"]
    # The 1.3.2 and 1.3.3 extractors have identical base contracts. Do not
    # relabel unknown, foreign or newer templates as generated by this build.
    version = Version(generator["version"]).release
    if (meta["local_only"] is not True or meta["schema_version"] != 2
            or generator["name"] != "multisim-mcp"
            or not (1, 3, 2) <= version <= Version(__version__).release
            or version[:2] != (1, 3)
            or meta["structural_source"] != {"kind": "automation_blank", "multisim_version": "Multisim 14.3"}
            or not isinstance(meta["files"], list)):
        return Maintenance("fallback", reason="unsupported_pack")

    core = _core_files(EXTENSIONS)
    required = {name for kind in EXTENSIONS for name in extension_files(kind)}
    if not core.issubset(meta["files"]):
        return Maintenance("fallback", reason="incomplete_core")

    # Only catalog filenames are ever opened. Local overlays take precedence
    # over the earlier extension receipt, including user-supplied substitutes.
    expected = {}
    for record in meta.get("extensions", {}).values():
        expected.update(record.get("sha256", {}))
    substitutes = {entry["path"]: entry["sha256"] for overlay in meta.get("overlays", [])
                   for entry in overlay["files"]}
    expected.update(substitutes)
    if "timer8_model.xml" in expected:
        required.add("timer8_model.xml")
    # Only construct paths from catalog names. A missing file is also a snapshot
    # so restoring the user's own file invalidates a cached fallback immediately.
    custom = (core | required).intersection(substitutes)
    stamps = {root / name: _overlay_stamp(root / name) for name in sorted(custom)}
    if observed is not None:
        observed.update(stamps)
    if _UNREADABLE in stamps.values():
        return Maintenance("fallback", reason="local_io")
    if None in stamps.values():
        return Maintenance("fallback", reason="missing_user_overlay")

    existing = {name for name in required | {"timer8_model.xml"} if (root / name).exists()}
    missing = required - existing
    if custom & missing:
        return Maintenance("fallback", reason="missing_user_overlay")

    hashes = {}
    for name in sorted(core | existing):
        path = root / name
        hashes[name] = _sha(path)
        if expected.get(name, hashes[name]) != hashes[name]:
            return Maintenance("fallback", reason="modified_template")
        _validate_xml(path)
    if not missing:
        return Maintenance("ready")

    # A missing licensed LM555CN source is a supported, explicitly limited pack.
    # Reconsider it on the next launch if the local source manifest changes.
    timer = set(extension_files("TIMER8"))
    key = hashlib.sha256(raw + json.dumps(hashes, sort_keys=True).encode())
    key.update(__version__.encode())
    if timer & missing:
        for source in timer_sources():
            candidate = source / MANIFEST
            if candidate.is_file():
                key.update(candidate.read_bytes())
    cache_name = ".multisim-mcp-" + key.hexdigest()[:24]

    def accept(path: Path, state: str) -> Maintenance:
        need = missing
        if timer <= missing and not (path / "timer8_element.xml").exists():
            need = need - timer
        if not _verified_cache(path, need, expected):
            return Maintenance("fallback", reason="invalid_cache")
        return Maintenance(state, path, "timer_source_unavailable" if need != missing else "")

    # Never remove or overwrite a corrupt generation. A concurrent reader
    # may still use it, or the directory may contain unrelated user files.
    for suffix in ("", "-1", "-2"):
        cache = root.parent / (cache_name + suffix)
        if not cache.exists():
            break
        try:
            cached = accept(cache, "cached")
            if cached.overlay is not None:
                return cached
        except (OSError, ValueError, ParseError, RuntimeError):
            continue
    else:
        return Maintenance("fallback", reason="invalid_cache")

    with tempfile.TemporaryDirectory(prefix=".mcp-repair-", dir=root.parent) as tmp:
        stage = Path(tmp) / "pack"
        stage.mkdir()
        records = extend(stage, samples_root(), _LocalDecoder(), source=root)
        for kind, record in records.items():
            if "unavailable" in record and not (kind == "TIMER8" and timer <= missing):
                return Maintenance("fallback", reason="cannot_derive_" + kind)
        for name, digest in hashes.items():
            if _sha(root / name) != digest:
                return Maintenance("fallback", reason="source_changed")
        if manifest.read_bytes() != raw or any((root / name).exists() for name in missing):
            return Maintenance("fallback", reason="source_changed")
        added = {p.name: _sha(p) for p in stage.iterdir()}
        if not added and missing == timer:
            return Maintenance("limited", reason="timer_source_unavailable")
        (stage / "repair.json").write_text(json.dumps(added, sort_keys=True), encoding="utf8")
        staged = accept(stage, "staged")
        if staged.overlay is None:
            return Maintenance("fallback", reason="validation_failed")
        try:
            stage.rename(cache)
        except OSError:
            if not cache.is_dir():
                raise
            # A second MCP host may have published the same generation.
            return accept(cache, "cached")
        return Maintenance("repaired", cache, staged.reason)


_lock = threading.Lock()

@dataclass(frozen=True)
class _Check:
    key: tuple
    result: Maintenance
    expires: float
    overlay_stamp: int | None
    user_files: tuple[tuple[Path, _OverlayStamp], ...]

    def valid(self, key: tuple) -> bool:
        if self.key != key or time.monotonic() >= self.expires:
            return False
        try:
            # Directory mtimes alone can miss removals within one filesystem tick.
            if self.user_files and not _overlays_match(self.user_files):
                return False
            if not self.result.overlay:
                return True
            return self.result.overlay.stat().st_mtime_ns == self.overlay_stamp
        except OSError:
            return False


_last: _Check | None = None


def _enabled() -> bool:
    return (os.environ.get("MULTISIM_MCP_PLATFORM", "all").strip().lower() in ("", "all", "multisim")
            and os.environ.get(AUTO_ENV, "1").strip().lower() not in {"0", "off", "false", "no"})


def maintain(root: Path) -> Maintenance:
    """Coalesce concurrent requests and throttle checks between template reads."""
    global _last
    if not _enabled():
        return Maintenance("disabled")
    manifest = root / MANIFEST
    with _lock:
        try:
            if not manifest.is_file():
                return Maintenance("unmanaged")
            manifest_stamp = _identity(manifest.lstat())
            key = (root, manifest_stamp, root.stat().st_mtime_ns,
                   os.environ.get(SAMPLES_ENV), os.environ.get("MULTISIM_MCP_LICENSED_PACK"))
            if _last and _last.valid(key):
                return _last.result
            observed: dict[Path, _OverlayStamp] = {}
            try:
                result = _upgrade(root, observed=observed)
            except subprocess.TimeoutExpired:
                result = Maintenance("fallback", reason="decoder_timeout")
            except OSError:
                result = Maintenance("fallback", reason="local_io")
            except (ValueError, KeyError, TypeError, AttributeError, IndexError, ParseError, RuntimeError):
                result = Maintenance("fallback", reason="invalid_pack")
            # Never publish a successful check if the manifest or a declared
            # substitute changed while validation or generation was in progress.
            files = tuple(observed.items())
            if result.state != "fallback" and (
                    _identity(manifest.lstat()) != manifest_stamp or not _overlays_match(files)):
                result = Maintenance("fallback", reason="source_changed")
            # Limit retries on persistent errors; never retry once per XML file.
            stamp = result.overlay.stat().st_mtime_ns if result.overlay else None
            expires = 0.0 if result.reason == "source_changed" else time.monotonic() + 60
            _last = _Check(key, result, expires, stamp, files)
            return result
        except OSError:
            _last = None
            return Maintenance("fallback", reason="local_io")


def diagnostics(paths: list[Path]) -> dict[str, str]:
    """Describe the actual search, without starting a repair for arbitrary paths."""
    check = _last
    if not _enabled() or not paths or not check or check.key[0] != paths[0] or not (paths[0] / MANIFEST).is_file():
        return {}
    result = check.result
    if result.overlay and result.overlay not in paths:
        return {}
    return result.report()
