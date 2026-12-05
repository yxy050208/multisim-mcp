"""Execute the review's generated R/V fixture on the user's selected batch simulator."""
from pathlib import Path

from .board_revisions import digest
from .eda_backend import SimulationRequest
from .eda_core import CircuitComponent, CircuitDesign
from .spice_raw import parse_raw


def batch_dc(engine, deck_path, node):
    if engine == "ngspice":
        from .ngspice_backend import NgspiceBackend, probe_ngspice
        backend = NgspiceBackend()
    elif engine == "ltspice":
        from .ltspice_backend import LtspiceBackend
        backend = LtspiceBackend()
    elif engine == "gnucap":
        from .gnucap_backend import GnucapBackend
        backend = GnucapBackend()
    else:
        raise ValueError(f"Unsupported review simulator {engine}")
    # The fixture generator emits fixed-value resistors and DC voltage sources only.
    parts = []
    for line in deck_path.read_text(encoding="ascii").splitlines():
        if line.startswith(("R", "V")):
            fields = line.split()
            parts.append(CircuitComponent(fields[0], fields[0][0], tuple(fields[1:3]), fields[-1]))
    design = CircuitDesign("board_dc", "Loaded board fixture", components=tuple(parts))
    directory = deck_path.parent/engine
    run = backend.simulate(SimulationRequest(design, "op", str(directory), timeout_seconds=45))
    if not run.success:
        raise ValueError(f"{engine} operating point failed: " + ", ".join(d.message for d in run.diagnostics))
    result = run.payload["compatibility_result"]
    parsed = parse_raw(result["raw"])
    if parsed["n_points"] != 1 or parsed["value_representation"] != "real":
        raise ValueError(f"{engine} returned an unexpected operating point")
    columns = [col.casefold() for col in parsed["columns"]]
    voltage = 0.0 if node == "0" else parsed["rows"][0][columns.index(f"v({node})")]
    version = probe_ngspice()["version"] if engine == "ngspice" else result["engine_version"]
    files = {Path(path).relative_to(deck_path.parent).as_posix(): digest(Path(path)) for path in result["artifacts"]}
    return {"engine":engine, "engine_version":version, "voltage_v":voltage, "files_sha256":files}
