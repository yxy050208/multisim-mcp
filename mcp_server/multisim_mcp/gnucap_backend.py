"""GNUCAP batch operating points for structured, linear hierarchical circuits."""

from __future__ import annotations

from dataclasses import replace
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from .eda_backend import BackendCapabilities, BackendDiagnostic, BackendExecution, SchematicRequest, SimulationRequest
from .eda_core import CircuitDesign, DESIGN_SCHEMA_VERSIONS
from .simulation_artifacts import simulation_artifact_set
from .spice_adapter import circuit_design_to_spice
from .spice_parser import parse_spice_value
from .spice_raw import summarize_columns, write_ascii_raw, write_csv


EXECUTABLE_ENV = "MULTISIM_MCP_GNUCAP"
_TITLE = "Multisim MCP GNUCAP DC operating point"
_NAME = re.compile(r"[A-Za-z0-9_]+", re.ASCII)
_NUMBER = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
_SCALAR = re.compile(_NUMBER + r"(?:meg|[tgkmunpf])?", re.I | re.ASCII)
_VERSION = re.compile(r"^main version:\s*(?:\S+ +)?([0-9]+(?:[.-][0-9]+)+)\s*$", re.M)
_SCALE = {"": 1, "f": 1e-15, "p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3,
          "K": 1e3, "k": 1e3, "Meg": 1e6, "G": 1e9, "T": 1e12}


def _number(token: str) -> float:
    match = re.fullmatch(f"({_NUMBER})([A-Za-z]*)", token)
    if not match or match[2] not in _SCALE:
        raise ValueError(f"Invalid GNUCAP numeric field {token!r}")
    value = float(match[1]) * _SCALE[match[2]]
    if not math.isfinite(value):
        raise ValueError(f"Non-finite GNUCAP value {token!r}")
    return value


def read_gnucap_op(path: Path) -> dict:
    """Read the unmodified native transcript, including the implicit temperature column."""
    lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if lines.count(_TITLE) != 1:
        raise ValueError("Missing or repeated GNUCAP operating-point title")
    title_index = lines.index(_TITLE)
    version = _VERSION.search("\n".join(lines[:title_index]))
    if not version:
        raise ValueError("Missing GNUCAP engine version in native output")
    table = lines[title_index + 1:]
    if len(table) != 2 or not table[0].startswith("#"):
        raise ValueError(f"Expected one GNUCAP operating point without diagnostics: {str(table)[:320]}")
    labels = table[0][1:].split()
    fields = table[1].split()
    if not labels or len(fields) != len(labels) + 1:
        raise ValueError("GNUCAP operating-point width differs from the voltage header")
    temperature = _number(fields[0])
    columns = [label.casefold() for label in labels]
    if len(set(columns)) != len(columns) or any(not re.fullmatch(r"v\([a-z0-9_]+\)", col) for col in columns):
        raise ValueError("Expected unique named GNUCAP voltage probes")
    return {"header": {"title": _TITLE, "flags": "real", "plotname": "DC Operating Point",
                       "engine_version": version[1], "temperature_c": temperature},
            "variables": [{"name": col, "type": "voltage", "plot": col} for col in columns],
            "columns": columns, "rows": [[_number(v) for v in fields[1:]]], "n_points": 1, "value_representation": "real"}


def _deck(design: CircuitDesign) -> str:
    if not isinstance(design, CircuitDesign):
        raise ValueError("GNUCAP requires a CircuitDesign")
    if design.source_netlist is not None or design.parameters or design.model_references:
        raise ValueError("GNUCAP OP requires structured components with fixed scalar values and local modules")
    modules = {m.name.casefold(): m.components for m in design.modules}
    for module in design.modules:
        if not all(_NAME.fullmatch(n) for n in (module.name, *module.ports)):
            raise ValueError(f"Unsupported GNUCAP module name or port in {module.name}")
    for scope in (design.components, *(m.components for m in design.modules)):
        for part in scope:
            kind = part.kind.upper()
            if (not all(_NAME.fullmatch(n) for n in (part.refdes, *part.nodes)) or part.parameters
                    or part.refdes[0].upper() != kind):
                raise ValueError(f"{part.refdes}: unsupported GNUCAP name, reference prefix or parameters")
            if kind == "X" and part.model and part.model.casefold() in modules and part.value is None:
                continue
            if (kind not in {"R", "C", "L", "V", "I", "E", "G"} or part.model
                    or not _SCALAR.fullmatch(part.value or "") or not math.isfinite(parse_spice_value(part.value)[0])):
                raise ValueError(f"{part.refdes}: GNUCAP OP requires a linear device with a fixed scalar value")
    pending = [design.components]
    while pending:
        parts = pending.pop()
        if any("0" in part.nodes for part in parts):
            break
        for part in parts:
            if part.kind.upper() == "X" and part.model.casefold() in modules:
                pending.append(modules.pop(part.model.casefold()))
    else:
        raise ValueError("GNUCAP OP requires a ground reference (node 0) in the instantiated circuit")
    netlist = circuit_design_to_spice(design).removesuffix(".end\n")
    return f"{_TITLE}\n{netlist}.options numdgt=12 gmin=1e-15\n.print op v(nodes)\n.op\n.end\n"


class GnucapBackend:
    backend_id = "gnucap"

    def _executable(self) -> str | None:
        found = shutil.which(os.environ.get(EXECUTABLE_ENV) or "gnucap")
        return str(Path(found).resolve()) if found else None

    def probe_version(self) -> str | None:
        executable = self._executable()
        if not executable:
            return None
        try:
            run = subprocess.run([executable, "-b", os.devnull], stdin=subprocess.DEVNULL, capture_output=True,
                                 timeout=5, check=False, text=True, encoding="utf-8", errors="replace")
        except (OSError, subprocess.TimeoutExpired):
            return None
        match = _VERSION.search(run.stdout)
        return match[1] if run.returncode == 0 and match else None

    def discover_capabilities(self) -> BackendCapabilities:
        return BackendCapabilities(
            backend_id=self.backend_id, display_name="GNUCAP linear DC operating point",
            operations=("validate", "simulate"), analyses=("op",), platforms=("linux",),
            requires_local_runtime=True, supports_editable_schematic=False, supports_vendor_models=False,
            supports_batch=True, design_schema_versions=DESIGN_SCHEMA_VERSIONS,
            features=("batch", "hierarchical-simulation"), metadata={"runtime_available": bool(self._executable())},
        )

    def capabilities_for_version(self, version: str) -> BackendCapabilities:
        observed = self.probe_version()
        return replace(self.discover_capabilities(), engine_versions=(observed,) if observed else ())

    def validate_design(self, design: CircuitDesign) -> tuple[BackendDiagnostic, ...]:
        try:
            _deck(design)
        except ValueError as exc:
            return (BackendDiagnostic("error", "gnucap-design-unsupported", str(exc)),)
        return ()

    def create_schematic(self, request: SchematicRequest) -> BackendExecution:
        raise ValueError("GNUCAP provides operating-point simulation")

    def simulate(self, request: SimulationRequest) -> BackendExecution:
        if request.unsafe_commands or request.commands.strip().casefold() != "op":
            raise ValueError("GNUCAP accepts only the single op analysis command")
        deck = _deck(request.design)
        executable = self._executable()
        if not executable:
            raise RuntimeError(f"GNUCAP was not found; install gnucap and its default plugins or set {EXECUTABLE_ENV}")
        parent = Path(request.output_directory).expanduser().resolve() if request.output_directory else None
        if parent:
            parent.mkdir(parents=True, exist_ok=True)
        root = Path(tempfile.mkdtemp(prefix="gnucap-op-", dir=parent))
        circuit, native, raw, csv = (root / n for n in ("circuit.cir", "operating-point.out", "result.raw", "data.csv"))
        circuit.write_text(deck, encoding="ascii", newline="\n")
        paths = [circuit]
        result = {"backend_id": self.backend_id, "output_dir": str(root), "netlist": str(circuit),
                  "accepted_commands": ["op"], "raw": None, "csv": None, "native_output": None}
        diagnostics = ()
        try:
            run = subprocess.run([executable, "-b", circuit.name], cwd=root, stdin=subprocess.DEVNULL,
                                 capture_output=True, timeout=request.timeout_seconds, check=False)
            native.write_bytes(run.stdout)
            paths.append(native)
            result.update(native_output=str(native), returncode=run.returncode)
            if run.returncode or run.stderr.strip():
                raise ValueError(f"GNUCAP batch exit {run.returncode}: {run.stderr.decode('utf-8', 'replace')[:1000]}")
            parsed = read_gnucap_op(native)
            expected = {f"v({n.casefold()})" for c in request.design.components for n in c.nodes if n != "0"}
            if set(parsed["columns"]) != expected:
                raise ValueError("Native GNUCAP voltages differ from the top-level design nodes")
            write_ascii_raw(str(raw), parsed)
            write_csv(str(csv), parsed)
            paths.extend((raw, csv))
            result.update(engine_version=parsed["header"]["engine_version"], raw=str(raw), csv=str(csv),
                          point_count=1, n_points=1, columns=parsed["columns"],
                          rows=parsed["rows"], measurements=summarize_columns(parsed))
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
            result["error"] = str(exc)
            diagnostics = (BackendDiagnostic("error", "gnucap-op-failed", str(exc)),)
        result["success"] = not diagnostics
        result["artifacts"] = [str(path) for path in paths]
        return BackendExecution(self.backend_id, "simulate", not diagnostics,
                                simulation_artifact_set(self.backend_id, request.design, root, paths),
                                diagnostics, {"compatibility_result": result})
