"""Measure a loaded quarter bridge and its differential low-pass filter."""

from __future__ import annotations

import argparse
from dataclasses import replace
import hashlib
import json
import math
from pathlib import Path

from multisim_mcp.conformance import design_sha256
from multisim_mcp.conformance.native import probe_solver_version, read_kicad
from multisim_mcp.eda_core import CircuitDesign
from multisim_mcp.gnucap_backend import read_gnucap_op
from multisim_mcp.native_analog_acceptance import cutoff_frequency
from multisim_mcp.spice_raw import parse_raw


HERE = Path(__file__).resolve().parent
# Case names also identify the physical change when reviewing generated decks.
CASES = ("balanced", "positive", "negative", "swapped-sense", "low-input-resistance", "large-capacitor")
NOMINAL_PINS = {
    "/exc": {("/V1", "1"), ("/XREF/R1", "1"), ("/XGAUGE/R1", "1")},
    "0": {("/V1", "2"), ("/XREF/R2", "2"), ("/XGAUGE/R2", "2")},
    "/ref_mid": {("/XREF/R1", "2"), ("/XREF/R2", "1"), ("/XREAD/R1", "1")},
    "/sense_mid": {("/XGAUGE/R1", "2"), ("/XGAUGE/R2", "1"), ("/XREAD/R2", "1")},
    "/adc_p": {("/XREAD/R1", "2"), ("/XREAD/R3", "1"), ("/XREAD/C1", "1")},
    "/adc_n": {("/XREAD/R2", "2"), ("/XREAD/R3", "2"), ("/XREAD/C1", "2")},
}


def load_case(case):
    design = CircuitDesign.from_dict(json.loads((HERE / "design.json").read_text(encoding="utf-8")))
    ref, gauge, readout = design.modules
    sensor, lower = gauge.components
    plus, minus, load, cap = readout.components
    sensor = replace(sensor, value={"balanced": "350", "negative": "346.5"}.get(case, sensor.value))
    if case == "low-input-resistance":
        load = replace(load, value="10k")
    if case == "large-capacitor":
        cap = replace(cap, value="1u")
    excitation, fixed, variable, inputs = design.components
    if case == "swapped-sense":
        p, n, *outs = inputs.nodes
        inputs = replace(inputs, nodes=(n, p, *outs))
    return replace(design, components=(excitation, fixed, variable, inputs),
                   modules=(ref, replace(gauge, components=(sensor, lower)),
                            replace(readout, components=(plus, minus, load, cap))))


def reference(case):
    # Two Thevenin equivalents at the midpoints, followed by two 1 kΩ sense leads.
    sensor = {"balanced": 350.0, "negative": 346.5}.get(case, 353.5)
    load = 10_000 if case == "low-input-resistance" else 100_000
    capacitance = 1e-6 if case == "large-capacitor" else 100e-9
    e_ref, e_sense = 2.5, 5 * 350 / (sensor + 350)
    r_ref, r_sense = 175, sensor * 350 / (sensor + 350)
    source_r = r_ref + r_sense + 2000
    sense_i = (e_ref - e_sense) / (source_r + load)
    ref_mid, sense_mid = e_ref - sense_i * r_ref, e_sense + sense_i * r_sense
    adc_p, adc_n = ref_mid - sense_i * 1000, sense_mid + sense_i * 1000
    if case == "swapped-sense":
        adc_p, adc_n = adc_n, adc_p
    expected = {"exc": 5, "ref_mid": ref_mid, "sense_mid": sense_mid, "adc_p": adc_p, "adc_n": adc_n}
    equivalent_r = source_r * load / (source_r + load)
    return expected, sensor, e_ref - e_sense, 1 / (2 * math.pi * capacitance * equivalent_r)


def artifact(path, root):
    return {"path": path.relative_to(root).as_posix(), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def simulate(design, analysis, backend, version, directory):
    from multisim_mcp import server
    result = server.run_spice_netlist(design.to_dict(), analysis, str(directory), backend=backend,
                                      engine_version=version)
    if not result["success"]:
        raise ValueError(f"{backend} failed {analysis}: {result.get('error') or result.get('log_tail')}")
    if backend == "gnucap":
        path = Path(result["native_output"])
        return read_gnucap_op(path), path
    path = directory / "result.raw"
    return parse_raw(str(path)), path


def dc_result(raw, case):
    expected, sensor, open_v, _ = reference(case)
    if raw["n_points"] != 1 or raw["value_representation"] != "real":
        raise ValueError("Expected one real DC operating point")
    volts = {var["plot"].casefold(): value for var, value in zip(raw["variables"], raw["rows"][0])
             if var["type"].casefold() == "voltage"}
    if (set(volts) != {f"v({n})" for n in expected}
            or len(volts) != sum(v["type"].casefold() == "voltage" for v in raw["variables"])):
        raise ValueError(f"{case}: expected one voltage for each bridge node")
    readings = {n: volts[f"v({n})"] for n in expected}
    for node, want in expected.items():
        if not math.isclose(readings[node], want, rel_tol=0, abs_tol=5e-6):
            raise ValueError(f"{case}: {node} measured {readings[node]} V, expected {want} V")
    diff = readings["adc_p"] - readings["adc_n"]
    common = (readings["adc_p"] + readings["adc_n"]) / 2
    power = (readings["exc"] - readings["sense_mid"]) ** 2 / sensor
    transfer = abs(diff / open_v) if open_v else None
    issues = []
    if open_v and diff * open_v <= 0:
        issues.append("polarity")
    if transfer is not None and transfer < 0.97:
        issues.append("input-loading")
    if not (2.45 <= common <= 2.55 and power <= 0.020):
        issues.append("bias-or-dissipation")
    if issues != {"swapped-sense": ["polarity"], "low-input-resistance": ["input-loading"]}.get(case, []):
        raise ValueError(f"{case}: unexpected bridge findings {issues}")
    return {"differential_v": diff, "common_mode_v": common, "sensor_power_w": power,
            "loaded_fraction": transfer, "findings": issues}


def ac_result(raw, case):
    # Subtract complex terminal voltages before computing the differential gain.
    expected, _, _, pole = reference(case)
    gain_dc = (expected["adc_p"] - expected["adc_n"]) / expected["exc"]
    names = [v["plot"].casefold() for v in raw["variables"]]
    freq, = (i for i, v in enumerate(raw["variables"]) if v["type"].casefold() == "frequency")
    p, n, exc = (names.index(f"v({node})") for node in ("adc_p", "adc_n", "exc"))
    if (any(raw["variables"][i]["type"].casefold() != "voltage" for i in (p, n, exc))
            or raw["header"]["plotname"].casefold() != "ac analysis"):
        raise ValueError(f"{case}: expected AC terminal voltage measurements")
    frequencies, gains = [], []
    for real, imag in zip(raw["real_rows"], raw["imaginary_rows"]):
        f = real[freq]
        samples = [complex(real[i], imag[i]) for i in (p, n, exc)]
        gain = (samples[0] - samples[1]) / samples[2]
        target = gain_dc / (1 + 1j * f / pole)
        if not abs(gain - target) <= abs(target) * 0.002:
            raise ValueError(f"{case}: complex gain differs from the RC reference at {f:g} Hz")
        frequencies.append(f)
        gains.append(abs(gain / gain_dc))
    measured = cutoff_frequency(frequencies, gains)
    if (len(frequencies) != 81 or not math.isclose(frequencies[0], 10)
            or not math.isclose(frequencies[-1], 100_000)):
        raise ValueError(f"{case}: expected 81 AC samples spanning 10 Hz to 100 kHz")
    if not math.isclose(measured, pole, rel_tol=0.005):
        raise ValueError(f"{case}: measured pole {measured:g} Hz, expected {pole:g} Hz")
    issues = [] if 650 <= measured <= 750 else ["bandwidth"]
    if issues != (["bandwidth"] if case == "large-capacitor" else []):
        raise ValueError(f"{case}: unexpected bandwidth findings {issues}")
    return {"cutoff_hz": measured, "reference_hz": pole, "points": len(gains), "findings": issues}


def check_schematic(design, case, native):
    observed = read_kicad(native, design)
    expected = {net: set(pins) for net, pins in NOMINAL_PINS.items()}
    actual = {net: {tuple(pin) for pin in pins} for net, pins in observed["nets"].items()}
    mismatched = sorted(n for n in expected.keys() | actual.keys() if expected.get(n) != actual.get(n))
    if case == "swapped-sense":
        expected["/ref_mid"].remove(("/XREAD/R1", "1"))
        expected["/ref_mid"].add(("/XREAD/R2", "1"))
        expected["/sense_mid"].remove(("/XREAD/R2", "1"))
        expected["/sense_mid"].add(("/XREAD/R1", "1"))
    sheets = {"/", "/XREF/", "/XGAUGE/", "/XREAD/"}
    components = {path for pins in expected.values() for path, _ in pins}
    if (actual != expected or sorted(observed["sheets"]) != sorted(sheets)
            or sorted(observed["components"]) != sorted(components)
            or sum(map(len, observed["nets"].values())) != 18):
        raise ValueError(f"{case}: KiCad exported unexpected sheet paths, components or physical pins")
    return {"nets_changed_from_nominal": mismatched, "sheets": len(sheets), "components": len(components),
            "nets": len(actual), "pins": sum(map(len, actual.values()))}


def ac_design(design):
    source, *parts = design.components
    return replace(design, components=(replace(source, value=None, model="DC 5 AC 1"), *parts))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backend", choices=("multisim", "ngspice", "gnucap", "kicad"))
    parser.add_argument("output", type=Path, help="new output directory")
    parser.add_argument("--engine-version")
    args = parser.parse_args()
    root = args.output.resolve()
    root.mkdir(parents=True, exist_ok=False)
    version = args.engine_version
    cases = ("positive", "swapped-sense") if args.backend == "kicad" else CASES
    if args.backend != "kicad":
        observed = probe_solver_version(args.backend)
        if not observed or (version and observed != version):
            raise ValueError(f"{args.backend} version {observed!r} does not satisfy {version!r}")
        version = observed
    results = {}
    for case in cases:
        design = load_case(case)
        record = {"design_sha256": design_sha256(design)}
        if args.backend == "kicad":
            from multisim_mcp import server
            result = server.export_kicad_schematic(design.to_dict(), str(root / case), "bridge", engine_version=version)
            if not result["success"] or not result["payload"]["native_verified"]:
                raise ValueError(f"{case}: KiCad native checks failed")
            native = root / case / "netlist.xml"
            record["schematic"] = check_schematic(design, case, native)
            version = result["payload"]["engine_version"]
            record["native"] = artifact(native, root)
        else:
            raw, native = simulate(design, "op", args.backend, version, root / case / "op")
            record["dc"] = dc_result(raw, case)
            record["native"] = artifact(native, root)
            if args.backend in {"multisim", "ngspice"} and case in {"positive", "large-capacitor"}:
                ac = ac_design(design)
                raw, native = simulate(ac, "ac dec 20 10 100k", args.backend, version, root / case / "ac")
                record["ac"] = {**ac_result(raw, case), "design_sha256": design_sha256(ac),
                                "native": artifact(native, root)}
        results[case] = record
    report = {"backend": args.backend, "engine_version": version, "cases": results}
    (root / "bridge.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(f"{args.backend} {version}: verified {len(results)} bridge cases; see {root / 'bridge.json'}")


if __name__ == "__main__":
    main()
