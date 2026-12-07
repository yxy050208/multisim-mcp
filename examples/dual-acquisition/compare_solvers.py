"""Run the two physical input filters as identical native LTspice and ngspice decks."""
import argparse
import math
from pathlib import Path
import shutil
import subprocess

from multisim_mcp.board_revisions import digest, save_json
from multisim_mcp.dual_acquisition import expected_parts
from multisim_mcp.eda_backend import SimulationRequest
from multisim_mcp.eda_core import CircuitComponent, CircuitDesign
from multisim_mcp.ltspice_backend import LtspiceBackend
from multisim_mcp.ngspice_backend import resolve_ngspice_executable
from multisim_mcp.spice_raw import parse_raw


def input_filters(driven):
    parts = expected_parts()
    passives = [CircuitComponent(ref, ref[0], parts[ref].nets, value=parts[ref].value)
                for ref in ("R1", "C1", "R2", "C2")]
    sources = [CircuitComponent(f"V{i}", "V", parts[f"J{i+2}"].nets,
                                model=f"DC 1.5 AC {int(i == driven)}") for i in range(2)]
    return CircuitDesign("dual-input-filters", "Dual acquisition input filters", tuple(passives + sources))


def compare(lt, ng, mode, driven):
    expected_count = 13 if mode == "dc" else 201
    errors = []
    differences = []
    native = []
    for raw in (lt, ng):
        cols = [name.casefold() for name in raw["columns"]]
        ix = [cols.index(name) for name in ("v(in0)", "v(in1)", "v(lp0)", "v(lp1)")]
        if raw["n_points"] != expected_count or (mode == "ac") != ("imaginary_rows" in raw):
            raise ValueError("Wrong point count or raw representation in solver comparison")
        observed = []
        for i, row in enumerate(raw["rows"]):
            axis = i*.25 if mode == "dc" else 10 * 10**(i/40)
            if not math.isclose(row[0], axis, rel_tol=1e-6, abs_tol=1e-12):
                raise ValueError("Solver sweep differs from the prescribed axis")
            if mode == "ac":
                measured = [complex(raw["real_rows"][i][j], raw["imaginary_rows"][i][j]) for j in ix]
                sources = [complex(k == driven) for k in (0, 1)]
                # Independent reference for the qualified 1 kOhm / 100 nF input networks.
                expected = sources + [v/(1 + 2j*math.pi*axis*1e-4) for v in sources]
            else:
                measured = [row[j] for j in ix]
                sources = [axis if k == driven else 1.5 for k in (0, 1)]
                expected = sources * 2
            errors.extend(abs(a-b) for a, b in zip(measured, expected, strict=True))
            observed.append(measured)
        native.append(observed)
    for a, b in zip(*native, strict=True):
        differences.extend(abs(x-y) for x, y in zip(a, b, strict=True))
    if max(errors) > 5e-6 or max(differences) > 5e-6:
        raise ValueError(f"Native {mode} comparison exceeded 5e-6: {max(errors)=}, {max(differences)=}")
    return {"points": expected_count, "max_analytic_error": max(errors), "max_solver_difference": max(differences)}


def benchmark(output):
    output.mkdir(parents=True, exist_ok=False)
    ng = str(resolve_ngspice_executable())
    banner = subprocess.run([ng, "-v"], capture_output=True, check=True, timeout=10, text=True, errors="replace").stdout
    report = {"ngspice_version": next(s.strip("* ") for s in banner.splitlines() if "ngspice-" in s.lower()),
              "scope": "unloaded passive input filters R1/C1 and R2/C2", "cases": {}}
    for ch in (0, 1):
        for mode, command in (("dc", f"dc V{ch} 0 3 .25"), ("ac", "ac dec 40 10 1Meg")):
            dest = output/f"{mode}-ch{ch}"
            execution = LtspiceBackend().simulate(SimulationRequest(input_filters(ch), command, str(dest)))
            result = execution.payload["compatibility_result"]
            if not execution.success:
                raise ValueError(result["error"])
            deck = dest/"input.cir"
            shutil.copyfile(result["netlist"], deck)
            sha = digest(deck)
            if digest(Path(result["netlist"])) != sha:
                raise ValueError("The two native deck files differ")
            raw, log = dest/"ngspice.raw", dest/"ngspice.log"
            subprocess.run([ng, "-b", "-D", "filetype=ascii", "-r", raw.name, "-o", log.name, deck.name],
                           cwd=dest, check=True, timeout=60, capture_output=True)
            stats = compare(parse_raw(result["raw"]), parse_raw(str(raw)), mode, ch)
            report["ltspice_version"] = result["engine_version"]
            report["cases"][dest.name] = {**stats, "deck_sha256": sha, "lt_raw_sha256": digest(Path(result["raw"])),
                                          "ng_raw_sha256": digest(raw)}
    save_json(output/"comparison.json", report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new destination for native waveforms and comparison.json")
    print(benchmark(parser.parse_args().output.resolve()))
