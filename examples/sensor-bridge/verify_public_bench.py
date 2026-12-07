"""Recompute published strain-gauge calibration errors and an oscilloscope RC bandwidth."""
import argparse
import csv
import io
import json
import math
from pathlib import Path
from statistics import fmean, median
from zipfile import ZipFile

from multisim_mcp.board_revisions import digest
from multisim_mcp.native_analog_acceptance import cutoff_frequency


OVIEDO = "a073f615331da13739872e610245cf054a3584831b7da3681f4593b30e686f46"
F540 = "4faae466ff4e4767662b71dd300d4b9b9967ac85ad3ec056f9d5ce9b4bd6f445"


def calibration(archive):
    methods = [(f"{i:02d}_Errors_XSL-{n}.txt", "05_RMSEs_XS.txt", f"XSL-{n}")
               for i, n in enumerate(("02", "10", "20", "40"), 1)]
    methods += [(f"0{i+5}_Errors_LS{i}.txt", "09_RMSEs_LS.txt", f"LS{i}") for i in range(1, 4)]
    axes = ["Fx", "Fy", "Mz"]
    results = {}
    residuals = []
    reference_loads = None
    with ZipFile(archive) as source:
        def read(name):
            return list(csv.DictReader(io.StringIO(source.read(name).decode("utf-8-sig"))))
        for name, published, method in methods:
            rows, summary = read(name), read(published)
            loads = [tuple(float(row[f"Applied {axis} [%]"]) for axis in axes) for row in rows]
            if len(rows) != 78 or len(summary) != 3 or (reference_loads is not None and loads != reference_loads):
                raise ValueError(f"{name}: mismatched calibration load cases or axes")
            reference_loads = loads
            errors = [math.sqrt(fmean(float(row[f"Error {axis} [%]"]) ** 2 for row in rows)) for axis in axes]
            for axis, value, item in zip(axes, errors, summary, strict=True):
                listed = float(item[method])
                if not math.isclose(listed, value, rel_tol=1e-12, abs_tol=1e-14):
                    raise ValueError(f"{method}/{axis}: recomputed RMS error disagrees with the published table")
                residuals.append(abs(listed-value))
            results[method] = dict(zip(axes, errors))
    return {"doi": "10.5281/zenodo.17941442", "license": "CC BY 4.0", "load_cases": len(reference_loads),
            "rmse_percent": results, "recomputed_values": len(residuals), "max_difference_percentage_points": max(residuals)}


def low_pass(archive):
    with ZipFile(archive) as source:
        rows = list(csv.DictReader(io.StringIO(source.read("passa-baixas/dados_sweep.csv").decode("utf-8-sig"))))
    freq = [float(r["frequencia (Hz)"]) for r in rows]
    pairs = [(float(r["Vpp1 (V)"]), float(r["Vpp2 (V)"])) for r in rows]
    if len(rows) != 30 or freq[0] != 10 or not math.isclose(freq[-1], 1e5) or any(
        not math.isfinite(v) or v <= 0 for pair in pairs for v in pair
    ):
        raise ValueError("Incomplete F540 two-channel oscilloscope sweep")
    gains = [out/drive for drive, out in pairs]
    passband = median(gains[:3])
    cutoff = cutoff_frequency(freq, [g/passband for g in gains])
    bracket = next((a, b) for a, b in zip(freq, freq[1:]) if a <= cutoff <= b)
    return {"source_commit": "75b9bc098eb15dc532f3b0f65d0593d95a44c63b",
            "points": len(rows), "frequency_range_hz": [freq[0], freq[-1]], "passband_gain": passband,
            "half_power_hz": cutoff, "bracketing_measured_hz": list(bracket),
            "estimated_rc_us": 1e6/(2*math.pi*cutoff)}


def analyze(oviedo, f540=None):
    if digest(oviedo) != OVIEDO:
        raise ValueError(f"{oviedo.name}: calibration archive SHA-256 differs from the pinned publication")
    result = {"evidence": "Independent third-party physical experiments", "project_board_measured": False,
              "oviedo_sha256": OVIEDO, "strain_gauge_calibration": calibration(oviedo)}
    if f540 is not None:
        if digest(f540) != F540:
            raise ValueError(f"{f540.name}: RC archive SHA-256 differs from the pinned publication")
        result.update(f540_sha256=F540, rc_frequency_response=low_pass(f540))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("oviedo", type=Path, help="Zenodo calibration ZIP")
    parser.add_argument("f540", nargs="?", type=Path, help="optional Unicamp passa-baixas.zip")
    parser.add_argument("--output", type=Path, help="new report file, defaults to stdout")
    args = parser.parse_args()
    content = json.dumps(analyze(args.oviedo, args.f540), indent=2, allow_nan=False)
    if args.output:
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(content + "\n")
    else:
        print(content)
