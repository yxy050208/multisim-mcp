"""Capture a version-scoped Multisim Automation compatibility matrix.

The tool probes one installed Multisim instance through the 32-bit worker and
records requested versions that were not installed as ``unverified``.  It
does not save or modify a user circuit; the probe only creates an unsaved blank
design.  A native API result is evidence for the API surface, not a complete
component or circuit-family certification.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "mcp_server"))

from multisim_mcp.com_worker_client import (  # noqa: E402
    MultisimWorkerProcess,
    worker_runtime_diagnostics,
)
from multisim_mcp.multisim_compat import build_compatibility_matrix  # noqa: E402


def _write_json(path: Path, value: Any) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def _write_manifest(output: Path) -> None:
    artifacts = []
    for path in sorted(output.iterdir()):
        if path.is_file() and path.name != "manifest.json":
            artifacts.append({
                "path": path.name,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "size": path.stat().st_size,
            })
    _write_json(output / "manifest.json", {
        "schema_version": 1,
        "kind": "multisim-compatibility-matrix",
        "artifacts": artifacts,
    })


def run(target_versions: list[str], output: Path) -> dict[str, Any]:
    output = output.expanduser().resolve()
    if output.exists():
        raise FileExistsError("output must be a new directory")
    output.mkdir(parents=True)
    worker = MultisimWorkerProcess()
    try:
        runtime = worker_runtime_diagnostics(worker)
        _write_json(output / "runtime.json", runtime)
        safe = (
            runtime.get("runtime_compatible") is True and runtime.get("windows") is True
            and runtime.get("python_bits") == 32 and runtime.get("private_desktop") is True
            and runtime.get("worker_isolated") is True
        )
        if safe:
            probe = worker.call("client", "native_capability_probe", create_blank=True, rpc_timeout=30)
    finally:
        worker.close()
    if not safe:
        matrix = build_compatibility_matrix(
            target_versions or ["unknown-runtime"], detected_version=""
        )
        matrix["runtime_error"] = runtime
        _write_json(output / "matrix.json", matrix)
        _write_manifest(output)
        return matrix

    _write_json(output / "native-api.json", probe)
    detected = str(probe.get("version", ""))
    matrix = build_compatibility_matrix(
        target_versions or [detected],
        detected_version=detected,
        native_probe=probe,
        evidence_path="native-api.json",
    )
    matrix["runtime"] = {
        "python_bits": runtime.get("python_bits"),
        "multisim_version": detected,
    }
    _write_json(output / "matrix.json", matrix)
    _write_manifest(output)
    return matrix


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--target-version",
        action="append",
        default=[],
        help="requested version; repeat for more than one (default: installed version)",
    )
    args = parser.parse_args()
    result = run(args.target_version, args.output)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
