"""Windows LTspice batch adapter for structured linear DC and AC circuits."""
from dataclasses import replace
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from .eda_backend import BackendCapabilities, BackendDiagnostic, BackendExecution, SimulationRequest
from .eda_core import DESIGN_SCHEMA_VERSIONS
from .linear_spice import finite_scalar, linear_netlist
from .safety import validate_analysis_commands
from .simulation_artifacts import simulation_artifact_set
from .spice_raw import limit_points, parse_raw, summarize_columns, write_csv


EXECUTABLE_ENV = "MULTISIM_MCP_LTSPICE"
PLOTS = {"op": "operating point", "dc": "dc transfer characteristic", "ac": "ac analysis"}
_VERSION = re.compile(r"^LTspice(?:\s+Version)?\s+(\d+(?:\.\d+)+)\b", re.I | re.M)


def executable():
    if sys.platform != "win32":
        return None
    override = os.environ.get(EXECUTABLE_ENV)
    if override:
        found = shutil.which(override)
    else:
        candidates = [Path(os.environ.get("LOCALAPPDATA", ""))/"Programs/ADI/LTspice/LTspice.exe",
                      Path(os.environ.get("ProgramFiles", ""))/"ADI/LTspice/LTspice.exe"]
        found = shutil.which("LTspice.exe") or next((str(p) for p in candidates if p.is_file()), None)
    return str(Path(found).resolve()) if found else None


def analysis_command(design, text):
    accepted = validate_analysis_commands(text)
    tokens = accepted[0].split() if len(accepted) == 1 else []
    if not tokens or "\n" in text.strip() or "\r" in text.strip():
        raise ValueError("Specify one LTspice OP, DC or AC analysis")
    kind = tokens[0].lower()
    if kind == "op" and len(tokens) == 1:
        return "op"
    if kind == "dc" and len(tokens) == 5:
        if tokens[1].casefold() not in {c.refdes.casefold() for c in design.components if c.kind.upper() in ("V", "I")}:
            raise ValueError("DC sweep requires a top-level independent source")
        a, b, step = map(finite_scalar, tokens[2:])
        if step == 0 or not 0 < (b-a)/step <= 100_000:
            raise ValueError("DC sweep requires a signed step towards its endpoint and at most 100001 points")
    elif kind == "ac" and len(tokens) == 5 and tokens[1].lower() in ("lin", "oct", "dec"):
        if not re.fullmatch(r"[0-9]{1,6}", tokens[2]) or int(tokens[2]) < 1:
            raise ValueError("AC sweep requires a positive point count")
        a, b = map(finite_scalar, tokens[3:])
        if not 0 < a < b:
            raise ValueError("AC sweep requires increasing positive frequencies")
        space = tokens[1].lower()
        n = int(tokens[2])
        if space != "lin":
            n = 1 + math.ceil(n * (math.log(b)-math.log(a)) / math.log(10 if space == "dec" else 2))
        if not 2 <= n <= 100_001:
            raise ValueError("AC sweep must have between 2 and 100001 points")
    else:
        raise ValueError("LTspice supports op, dc SOURCE START STOP STEP, and ac lin/oct/dec N START STOP")
    return " ".join((kind, *tokens[1:]))


def check_sweep(command, data):
    tokens = command.split()
    kind = tokens[0]
    if data["header"]["plotname"].casefold() != PLOTS[kind]:
        raise ValueError("LTspice returned an unexpected analysis")
    if (kind == "ac") != (data["value_representation"] == "magnitude"):
        raise ValueError("LTspice returned an unexpected real/complex representation")
    if kind == "op":
        if data["n_points"] != 1:
            raise ValueError("Expected one LTspice operating point")
        return
    if kind == "dc":
        a, b, step = map(finite_scalar, tokens[2:])
        intervals = (b-a)/step
    else:
        n = int(tokens[2])
        a, b = map(finite_scalar, tokens[3:])
        mode = tokens[1].lower()
        intervals = n-1 if mode == "lin" else n*(math.log(b)-math.log(a))/math.log(10 if mode == "dec" else 2)
    nearest = round(intervals)
    count = 1 + (nearest if math.isclose(intervals, nearest, rel_tol=1e-12, abs_tol=1e-12) and nearest else math.ceil(intervals))
    axis = [row[0] for row in data["rows"]]
    atol = min(abs(b-a)*1e-9, 1e-12)
    if (len(axis) != count or not math.isclose(axis[0], a, rel_tol=1e-8, abs_tol=atol)
            or not math.isclose(axis[-1], b, rel_tol=1e-8, abs_tol=atol)
            or any((cur <= prev if b > a else cur >= prev) for prev,cur in zip(axis, axis[1:]))):
        raise ValueError("Incomplete or unordered LTspice sweep")


def _text(path):
    data = path.read_bytes()
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16")
    if data[1:2] == b"\0":
        return data.decode("utf-16le")
    return data.decode("utf-8-sig", errors="replace")


def run_native(exe, circuit, timeout):
    log, raw = circuit.with_suffix(".log"), circuit.with_suffix(".raw")
    # Keep first-run settings private to this batch, including the LTspice 26 analytics prompt.
    # LTspice consumes the circuit argument before the two-token -ini option.
    with tempfile.TemporaryDirectory(dir=circuit.parent, prefix=".settings-") as settings:
        ini = Path(settings)/"ltspice.ini"
        ini.write_text("[Options]\nCaptureAnalytics=0\n", encoding="ascii")
        proc = subprocess.run([exe, "-b", "-ascii", str(circuit), "-ini", str(ini)], cwd=circuit.parent,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    transcript = _text(log) if log.is_file() else proc.stderr.decode(errors="replace")
    version = _VERSION.search(transcript)
    if (proc.returncode or not version or not raw.is_file()
            or re.search(r"^(?:Fatal Error|Error:|Simulation failed|Singular matrix:)", transcript, re.I | re.M)):
        raise ValueError(f"LTspice batch exit {proc.returncode}. {transcript[-1400:]}")
    parsed = parse_raw(str(raw))
    if not all(math.isfinite(x) for row in parsed["rows"] for x in row):
        raise ValueError("Nonfinite LTspice waveform")
    return version[1], parsed


class LtspiceBackend:
    backend_id = "ltspice"

    def probe_version(self):
        exe = executable()
        if exe:
            with tempfile.TemporaryDirectory(prefix="ltspice-probe-") as tmp:
                path = Path(tmp)/"probe.cir"
                path.write_text("* MCP runtime probe\nV1 input 0 1\nR1 input 0 1k\n.op\n.end\n", encoding="ascii")
                try:
                    version, data = run_native(exe, path, 10)
                    if data["header"]["plotname"].casefold() == PLOTS["op"] and data["n_points"] == 1:
                        return version
                except (ValueError, OSError, subprocess.TimeoutExpired):
                    return None
        return None

    def discover_capabilities(self):
        return BackendCapabilities(backend_id=self.backend_id, display_name="LTspice linear batch simulation",
            operations=("validate", "simulate"), analyses=tuple(PLOTS), platforms=("windows",),
            requires_local_runtime=True, supports_editable_schematic=False, supports_vendor_models=False,
            supports_batch=True, design_schema_versions=DESIGN_SCHEMA_VERSIONS, features=("batch", "hierarchical-simulation"),
            metadata={"runtime_available": bool(executable())})

    def capabilities_for_version(self, version):
        observed = self.probe_version()
        return replace(self.discover_capabilities(), engine_versions=(observed,) if observed else ())

    def validate_design(self, design):
        try:
            linear_netlist(design, "LTspice", ac_sources=True)
        except ValueError as exc:
            return (BackendDiagnostic("error", "ltspice-design-unsupported", str(exc)),)
        return ()

    def create_schematic(self, request):
        raise ValueError("This LTspice adapter provides native batch simulation")

    def simulate(self, request: SimulationRequest):
        if request.unsafe_commands:
            raise ValueError("LTspice accepts a bounded OP, DC or AC analysis")
        command = analysis_command(request.design, request.commands)
        netlist = linear_netlist(request.design, "LTspice", ac_sources=True)
        exe = executable()
        if not exe:
            raise RuntimeError(f"LTspice for Windows was not found. Set {EXECUTABLE_ENV} to LTspice.exe.")
        parent = Path(request.output_directory).expanduser().resolve() if request.output_directory else None
        if parent:
            parent.mkdir(parents=True, exist_ok=True)
        root = Path(tempfile.mkdtemp(prefix="ltspice-", dir=parent))
        circuit, raw, log, csv = (root/n for n in ("circuit.cir", "circuit.raw", "circuit.log", "data.csv"))
        circuit.write_text("* EDA MCP portable linear circuit\n" + netlist.removesuffix(".end\n")
                           + "." + command + "\n.end\n", encoding="ascii", newline="\n")
        result = {"backend_id": self.backend_id, "output_dir": str(root), "netlist": str(circuit),
                  "accepted_commands": [command], "raw": None, "csv": None}
        diagnostics = ()
        try:
            version, data = run_native(exe, circuit, request.timeout_seconds)
            check_sweep(command, data)
            write_csv(str(csv), data)
            limited = limit_points(data, request.max_points)
            result.update({k: limited[k] for k in ("columns", "rows", "real_rows", "imaginary_rows",
                          "phase_rows", "value_representation", "n_points") if k in limited})
            result.update(engine_version=version, raw=str(raw), csv=str(csv), native_output=str(log),
                          point_count=data["n_points"], measurements=summarize_columns(data))
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
            result["error"] = str(exc)
            diagnostics = (BackendDiagnostic("error", "ltspice-simulation-failed", str(exc)),)
        paths = sorted(p for p in root.iterdir() if p.is_file())
        result.update(success=not diagnostics, artifacts=[str(p) for p in paths])
        return BackendExecution(self.backend_id, "simulate", not diagnostics,
            simulation_artifact_set(self.backend_id, request.design, root, paths),
            diagnostics, {"compatibility_result": result})
