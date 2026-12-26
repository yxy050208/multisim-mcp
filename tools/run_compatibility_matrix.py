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
from multisim_mcp.multisim_compat import (  # noqa: E402
    build_compatibility_matrix, complete_api_probe, parse_multisim_version,
)
from multisim_mcp.native_diagnostics import error_diagnostic, support_summary  # noqa: E402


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


def _can_probe(runtime: dict[str, Any]) -> bool:
    registration = runtime.get("com_registration")
    pid = runtime.get("worker_pid")
    return (
        all(runtime.get(key) is True for key in (
            "runtime_compatible", "windows", "pywin32_available", "private_desktop", "worker_isolated",
        ))
        and runtime.get("python_bits") == 32 and type(pid) is int and pid > 0
        and isinstance(registration, dict) and registration.get("registered") is True
        and bool(registration.get("clsid")) and bool(registration.get("prog_id"))
    )


def run(target_versions: list[str], output: Path) -> dict[str, Any]:
    output = output.expanduser().resolve()
    if output.exists():
        raise FileExistsError("output must be a new directory")
    output.mkdir(parents=True)
    worker = MultisimWorkerProcess()
    try:
        runtime = worker_runtime_diagnostics(worker)
        _write_json(output / "runtime.json", runtime)
        failure = None
        if not _can_probe(runtime):
            failure = "runtime_unavailable"
        else:
            try:
                probe = worker.call("client", "native_capability_probe", create_blank=True, rpc_timeout=30)
            except (RuntimeError, PermissionError) as exc:
                info = error_diagnostic(exc)
                if not info or info["reason"] not in ("license_rejected", "access_denied"):
                    raise
                failure = info["reason"]
                connection = "failed" if info["stage"] == "Connect" else "unconfirmed"
                runtime = {**support_summary(runtime, connection, info), "diagnostic": info}
            else:
                # Passive recheck only. A replacement worker or COM registration
                # cannot vouch for the probe made by a previous environment.
                current = worker_runtime_diagnostics(worker)
                if not _can_probe(current) or any(
                    runtime[key] != current[key] for key in ("worker_pid", "com_registration")
                ):
                    failure = "environment_changed"
                elif (not isinstance(probe, dict) or not isinstance(probe.get("version"), str)
                      or not parse_multisim_version(probe["version"])[0]):
                    failure = "unknown_version"
                elif not complete_api_probe(probe):
                    failure = "incomplete_probe"
                if failure:
                    runtime = support_summary(current, "unconfirmed")
    finally:
        worker.close()
    if failure:
        matrix = build_compatibility_matrix(
            target_versions or ["unknown-runtime"], detected_version=""
        )
        matrix["runtime_error"] = runtime
        matrix["capture_failure"] = failure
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
    return int("capture_failure" in result)


if __name__ == "__main__":
    raise SystemExit(main())
