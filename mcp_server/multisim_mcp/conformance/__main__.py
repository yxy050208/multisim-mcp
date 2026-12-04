"""Run a native ladder adapter or check portable reports from different hosts."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
from xml.etree.ElementTree import ParseError

from . import ABS_TOL_V, VOLTAGES, design_sha256, load_ladder, verify_observation
from .native import read_kicad, read_op, run_native


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(backend: str, output: Path, engine_version: str | None) -> dict:
    design = load_ladder()
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    version, operation, artifact, observed, unsupported = run_native(backend, design, output / "native", engine_version)
    native_format = {"kicad": "kicad-xml", "gnucap": "gnucap-op"}.get(backend, "spice3-ascii")
    evidence = {"format": native_format, "path": artifact.relative_to(output).as_posix(), "sha256": _sha256(artifact)}
    report = {"schema_version": 1, "backend": backend, "engine_version": version,
              "design_sha256": design_sha256(design), "operation": operation, "observed": observed,
              "unsupported": unsupported, "artifact": evidence}
    summary = verify_observation(report)
    (output / "report.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return {"backend": backend, "engine_version": version, **summary, "report": str(output / "report.json")}


def check(paths: list[Path]) -> dict:
    summaries = []
    readings = []
    for path in paths:
        report = json.loads(path.read_text(encoding="utf-8"))
        summary = verify_observation(report)
        artifact = report["artifact"]
        relative = Path(artifact["path"])
        native = (path.parent / relative).resolve()
        if relative.is_absolute() or not native.is_relative_to(path.parent.resolve()):
            raise ValueError(f"{path}: native artifact must be inside the report bundle")
        if _sha256(native) != artifact["sha256"]:
            raise ValueError(f"{path}: native artifact path or SHA-256 differs")
        backend = report["backend"]
        if backend == "gnucap" and artifact["format"] != "gnucap-op":
            raise ValueError("GNUCAP acceptance requires its native operating-point transcript")
        if report["operation"] == "op" and artifact["format"] in {"spice3-ascii", "gnucap-op"}:
            version = report["engine_version"] if artifact["format"] == "gnucap-op" else None
            observed = read_op(native, gnucap_version=version)
            if observed != report["observed"]:
                raise ValueError(f"{path}: voltages differ from the native artifact")
        elif report["operation"] == "connectivity" and artifact["format"] == "kicad-xml":
            # Both native and reported graphs must match the reference regardless of order.
            verify_observation({**report, "observed": read_kicad(native, load_ladder())})
        else:
            raise ValueError(f"No native reader for {report['operation']!r} and {artifact['format']!r}")
        if report["operation"] == "op":
            readings.append(report["observed"]["voltages"])
        summaries.append({"backend": backend, "engine_version": report["engine_version"], **summary})
    result = {"design_sha256": design_sha256(load_ladder()), "reports": summaries}
    if len(readings) >= 2:
        deltas = {}
        for node in VOLTAGES:
            values = [reading[node]["value"] for reading in readings]
            deltas[node] = max(values) - min(values)
        worst = max(deltas, key=deltas.get)
        if deltas[worst] > ABS_TOL_V:
            raise ValueError(f"{worst}: solver spread {deltas[worst]} V exceeds {ABS_TOL_V} V")
        result["max_solver_spread_v"] = deltas[worst]
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    native = commands.add_parser("run", help="run one installed reference engine")
    native.add_argument("backend", choices=("multisim", "ngspice", "kicad", "gnucap", "ltspice"))
    native.add_argument("output", type=Path, help="new output directory")
    native.add_argument("--engine-version", help="require an exact installed version")
    verify = commands.add_parser("check", help="verify one or more portable report bundles")
    verify.add_argument("reports", type=Path, nargs="+")
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            result = run(args.backend, args.output, args.engine_version)
        else:
            result = check(args.reports)
    except (KeyError, TypeError, ValueError, OSError, RuntimeError, ParseError) as exc:
        print(f"Ladder verification failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
