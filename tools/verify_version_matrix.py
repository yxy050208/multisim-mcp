"""Check shipped Multisim mappings under this Python and replay a local API capture offline."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "mcp_server"))

from multisim_mcp.component_compat import build_component_mapping_matrix
from multisim_mcp.engineering_capabilities import component_mapping_capabilities
from multisim_mcp.multisim_client import native_capability_flags
from multisim_mcp.multisim_compat import build_compatibility_matrix, parse_multisim_version


def read_capture(root: Path) -> tuple[dict, str]:
    """Validate the fixed files from run_compatibility_matrix, including pre-isolation captures."""
    raw = (root / "manifest.json").read_bytes()
    manifest = json.loads(raw)
    if manifest.get("kind") != "multisim-compatibility-matrix" or manifest.get("schema_version") != 1:
        raise ValueError("Unexpected evidence format")
    names = {"native-api.json", "runtime.json", "matrix.json"}
    entries = manifest["artifacts"]
    if len(entries) != len(names) or {record["path"] for record in entries} != names:
        raise ValueError("Incomplete or duplicate evidence")
    data = {}
    for record in entries:
        path = root / record["path"]
        if path.is_symlink() or not path.is_file():
            raise ValueError("Expected regular local evidence files")
        content = path.read_bytes()
        if len(content) != record["size"] or hashlib.sha256(content).hexdigest() != record["sha256"]:
            raise ValueError("Evidence integrity check failed")
        data[path.name] = json.loads(content)
    runtime, api, matrix = (data[name] for name in ("runtime.json", "native-api.json", "matrix.json"))
    if (runtime.get("python_bits") != 32 or runtime.get("windows") is not True
            or runtime.get("runtime_compatible") is not True or runtime.get("pywin32_available") is not True):
        raise ValueError("Expected a Windows 32-bit API capture")
    version = parse_multisim_version(api["version"])
    if (not version[0] or parse_multisim_version(matrix["detected_version"]) != version
            or matrix["runtime"]["python_bits"] != 32
            or parse_multisim_version(matrix["runtime"]["multisim_version"]) != version):
        raise ValueError("Captured versions disagree")
    if (api.get("blank_circuit_created") is not True
            or not all(isinstance(api.get(key), list) and api[key]
                       and all(isinstance(name, str) and name for name in api[key])
                       for key in ("app_members", "circuit_members"))
            or native_capability_flags(api["circuit_members"]) != api.get("capabilities")):
        raise ValueError("Observed API does not support the recorded capability flags")
    return api, hashlib.sha256(raw).hexdigest()


def verify(targets: list[str], evidence: Path | None = None) -> dict[str, Any]:
    """A recorded observation never certifies the Python currently replaying it."""
    probe, digest = read_capture(evidence) if evidence else (None, None)
    matrix = build_compatibility_matrix(
        targets, detected_version=probe["version"] if probe else "", native_probe=probe
    )
    mappings = build_component_mapping_matrix(ROOT / "mcp_server/multisim_mcp/compatibility", targets)
    rows = []
    for entry, catalog in zip(matrix["entries"], mappings["entries"], strict=True):
        version = entry["target_version"]
        if version != catalog["requested_version"]:
            raise ValueError("Version matrix and component catalog disagree")
        if entry["status"] != "unsupported":
            published = component_mapping_capabilities(version)
            keys = ("logical_family", "native_name", "pin_signature")
            if (published["status"] != catalog["status"]
                    or [[item[key] for key in keys] for item in published["components"]]
                    != [[item[key] for key in keys] for item in catalog["mappings"]]):
                raise ValueError("MCP component list disagrees with the versioned manifest")
        rows.append({
            "version": version,
            "recorded_api": entry["status"],
            "components": catalog["status"],
            "mapping_count": len(catalog["mappings"]),
            "recorded_verified_count": sum(item["verified"] for item in catalog["mappings"]),
        })
    return {
        "python": sys.version.split()[0], "bits": struct.calcsize("P") * 8,
        "native_run": False, "capture_manifest_sha256": digest, "targets": rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target-version", action="append", help="repeat for each target")
    parser.add_argument("--evidence", type=Path, help="trusted capture directory from run_compatibility_matrix.py")
    args = parser.parse_args()
    try:
        result = verify(args.target_version or ["14.0", "14.1", "14.2", "14.3", "14.3.1", "14.4"], args.evidence)
    except (KeyError, AttributeError, OSError, TypeError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
