"""Run or replay the amplified sensor bridge on its native EDA backends."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, replace
import json
import math
from pathlib import Path

from multisim_mcp import server
from multisim_mcp.conformance import design_sha256
from multisim_mcp.conformance.native import probe_solver_version, read_kicad
from multisim_mcp.eda_core import CircuitDesign
from multisim_mcp.gnucap_backend import read_gnucap_op
from multisim_mcp.kicad_backend import verify_native_netlist
from multisim_mcp.kicad_schematic import KiCadProject
from multisim_mcp.native_analog_acceptance import cutoff_frequency
from multisim_mcp.spice_raw import parse_raw

from compare import checked_file
from verify import NOMINAL_PINS, ac_design, ac_result, artifact, load_case, reference, simulate


@dataclass(frozen=True)
class Case:
    bridge: str = "positive"
    corner: str = "nominal"
    gain: float = 101
    offset_uv: float = 50
    swapped: bool = False
    excitation_scale: int = 1


CASES = {
    "balanced": Case("balanced"), "positive": Case(), "negative": Case("negative"),
    "positive-min": Case(corner="minimum"), "positive-max": Case(corner="maximum"),
    "negative-min": Case("negative", "minimum"), "negative-max": Case("negative", "maximum"),
    "swapped-inputs": Case(swapped=True), "adc-high": Case(gain=201), "adc-low": Case("negative", gain=201),
    "buffer-overrange": Case("balanced", excitation_scale=2),
    "excess-offset": Case(corner="maximum", offset_uv=300), "large-capacitor": Case("large-capacitor"),
}
SCHEMATICS = ("positive", "swapped-inputs")
AC_CASES = ("positive", "large-capacitor")
DC_TOL_V = 5e-6


def prepare(case):
    base = load_case(case.bridge)
    volts, *_ = reference(case.bridge)
    if case.excitation_scale != 1:
        source, *parts = base.components
        base = replace(base, components=(replace(source, value=str(5 * case.excitation_scale)), *parts))
        volts = {name: value * case.excitation_scale for name, value in volts.items()}
    p, n = ("adc_n", "adc_p") if case.swapped else ("adc_p", "adc_n")
    plan = server.design_bridge_preamplifier(base.to_dict(), volts[p], volts[n], p, n,
                                            gain=case.gain, input_offset_uv=case.offset_uv, corner=case.corner)
    return CircuitDesign.from_dict(plan["design"]), plan, volts


def dc_readings(raw, name, plan, bridge_volts):
    if (raw["n_points"] != 1 or raw["value_representation"] != "real"
            or raw["header"]["plotname"].casefold() not in {"operating point", "dc operating point"}):
        raise ValueError(f"{name}: expected one real operating point")
    expected = {**bridge_volts, **plan["selected"]["nodes_v"]}
    readings = {}
    for variable, value in zip(raw["variables"], raw["rows"][0]):
        plot = variable["plot"].casefold()
        if plot.startswith("v(") and plot.endswith(")") and plot[2:-1] in expected:
            node = plot[2:-1]
            if variable["type"].casefold() != "voltage" or node in readings:
                raise ValueError(f"{name}: invalid or repeated probe {plot}")
            readings[node] = value
    if readings.keys() != expected.keys():
        raise ValueError(f"{name}: missing probes {expected.keys() - readings.keys()}")
    for node, target in expected.items():
        if not math.isclose(readings[node], target, abs_tol=DC_TOL_V, rel_tol=0):
            raise ValueError(f"{name}: measured {node}={readings[node]} V, expected {target} V")
    out = readings["afe_out"]
    budget = plan["error_budget"]
    faults = []
    if not 0.1 <= out <= 3.2:
        faults.append("adc-swing")
    if any(not 0.1 <= readings[node] <= 4.9 for node in ("afe_buf_p", "afe_buf_n")):
        faults.append("buffer-swing")
    differential = readings["adc_p"] - readings["adc_n"]
    if abs(differential) > DC_TOL_V and (out - readings["afe_ref"]) * differential < 0:
        faults.append("polarity")
    if abs(out - budget["ideal_output_v"]) > 0.012:
        faults.append("dc-error")
    expected_faults = {"adc-high": ["adc-swing"], "adc-low": ["adc-swing"],
                       "buffer-overrange": ["buffer-swing"], "swapped-inputs": ["polarity"],
                       "excess-offset": ["dc-error"]}.get(name, [])
    if faults != expected_faults:
        raise ValueError(f"{name}: expected {expected_faults}, measured {faults}")
    return {"output_v": out, "bridge_differential_v": differential, "buffer_p_v": readings["afe_buf_p"],
            "buffer_n_v": readings["afe_buf_n"], "error_from_ideal_v": out - budget["ideal_output_v"],
            "budget_range_v": budget["output_range_v"], "worst_margin_v": plan["swing"]["worst_margin_v"],
            "findings": faults}


def ac_readings(raw, case, plan):
    # Reuse the bridge's independent complex Thevenin/filter oracle. Check
    # the complete signal path as well as the closed-loop differential stage.
    bridge = ac_result(raw, case)
    names = [v["plot"].casefold() for v in raw["variables"]]
    exc, p, n, out = (names.index(f"v({node})") for node in ("exc", "adc_p", "adc_n", "afe_out"))
    freq, = (i for i, var in enumerate(raw["variables"]) if var["type"].casefold() == "frequency")
    target_gain = plan["nominal"]["differential_gain_v_per_v"]
    inputs = plan["inputs_v"]
    dc = target_gain * (inputs["adc_p"] - inputs["adc_n"]) / 5
    hz, response = [], []
    for real, imag in zip(raw["real_rows"], raw["imaginary_rows"]):
        excitation, pos, neg, output = (complex(real[i], imag[i]) for i in (exc, p, n, out))
        if abs(output / (pos - neg) - target_gain) > target_gain * 0.002:
            raise ValueError(f"{case}: differential stage gain or phase differs at {real[freq]} Hz")
        hz.append(real[freq])
        response.append(abs(output / excitation / dc))
    cutoff = cutoff_frequency(hz, response)
    if not math.isclose(cutoff, bridge["reference_hz"], rel_tol=0.005):
        raise ValueError(f"{case}: output cutoff {cutoff} Hz differs from the bridge pole")
    return {"output_cutoff_hz": cutoff, "points": len(hz), "findings": bridge["findings"]}


def schematic_readings(xml, erc_file, version, design, swapped):
    topology = verify_native_netlist(KiCadProject(design, "preamp"), xml)
    if not topology["matched"]:
        raise ValueError(f"KiCad netlist differs from the input: {topology['mismatches']}")
    native = read_kicad(xml, design)
    nets = {net: set(pins) for net, pins in NOMINAL_PINS.items()}
    p, n = ("/adc_n", "/adc_p") if swapped else ("/adc_p", "/adc_n")
    # Independent SPICE E pin contract: output+, output-, control+, control-.
    wires = {
        "E1": ("/afe_buf_p", "0", "/XAFE/shifted_p", "/XAFE/fb_p"),
        "E2": ("/afe_buf_n", "0", n, "/XAFE/fb_n"),
        "E3": ("/afe_out", "0", "/XAFE/noninv", "/XAFE/inv"),
        "VOS": ("/XAFE/shifted_p", p), "RG": ("/XAFE/fb_p", "/XAFE/fb_n"),
        "RF1": ("/afe_buf_p", "/XAFE/fb_p"), "RF2": ("/afe_buf_n", "/XAFE/fb_n"),
        "R1": ("/afe_buf_n", "/XAFE/inv"), "R2": ("/afe_out", "/XAFE/inv"),
        "R3": ("/afe_buf_p", "/XAFE/noninv"), "R4": ("/XAFE/noninv", "/afe_ref"),
        "RADC": ("/afe_out", "0"),
    }
    for ref, nodes in wires.items():
        for pin, node in enumerate(nodes, 1):
            nets.setdefault(node, set()).add(("/XAFE/" + ref, str(pin)))
    nets["/afe_ref"].add(("/VAFE", "1"))
    nets["0"].add(("/VAFE", "2"))
    if {net: sorted(map(tuple, pins)) for net, pins in native["nets"].items()} != {
            net: sorted(pins) for net, pins in nets.items()}:
        raise ValueError("KiCad amplifier or bridge pins differ from the wiring contract")
    erc = json.loads(erc_file.read_text(encoding="utf-8"))
    sheets = ["/", "/XAFE/", "/XGAUGE/", "/XREAD/", "/XREF/"]
    if (erc["kicad_version"] != version or not {"warning", "error"} <= set(erc["included_severities"])
            or sorted(s["path"] for s in erc["sheets"]) != sheets
            or any(s["violations"] for s in erc["sheets"])):
        raise ValueError("Incomplete or failing native ERC")
    return {"sheets": len(sheets), "components": len(native["components"]), "nets": len(nets),
            "pins": sum(map(len, nets.values())), "positive_input_net": p, "negative_input_net": n,
            "erc_violations": 0}


def generate(backend, root, version):
    root.mkdir(parents=True, exist_ok=False)
    if backend != "kicad":
        observed = probe_solver_version(backend)
        if not observed or (version and version != observed):
            raise ValueError(f"{backend} version {observed!r} does not satisfy {version!r}")
        version = observed
    records = {}
    for name in SCHEMATICS if backend == "kicad" else CASES:
        design, _, _ = prepare(CASES[name])
        target = root / name
        record = {"design_sha256": design_sha256(design)}
        if backend == "kicad":
            result = server.export_kicad_schematic(design.to_dict(), str(target), "preamp", engine_version=version)
            if not result["success"] or not result["payload"]["native_verified"]:
                raise ValueError(f"{name}: KiCad failed native verification: {result['diagnostics']}")
            version = result["payload"]["engine_version"]
            record.update(netlist=artifact(target / "netlist.xml", root), erc=artifact(target / "erc.json", root))
        else:
            _, path = simulate(design, "op", backend, version, target / "op")
            record["op"] = artifact(path, root)
            if name in AC_CASES and backend in {"ngspice", "multisim"}:
                ac = ac_design(design)
                _, path = simulate(ac, "ac dec 20 10 100k", backend, version, target / "ac")
                record.update(ac=artifact(path, root), ac_design_sha256=design_sha256(ac))
        records[name] = record
    report = {"backend": backend, "engine_version": version, "cases": records}
    report["measurements"] = replay(report, root)
    path = root / "preamplifier.json"
    path.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(f"{backend} {version}: {len(records)} cases passed; {path}")


def replay(report, root):
    backend, version = report["backend"], report["engine_version"]
    if backend not in {"multisim", "ngspice", "gnucap", "kicad"} or not version:
        raise ValueError("Unknown backend or missing engine version")
    required = SCHEMATICS if backend == "kicad" else CASES
    if set(report["cases"]) != set(required):
        raise ValueError("Incomplete preamplifier case matrix")
    readings = {}
    for name, record in report["cases"].items():
        design, plan, volts = prepare(CASES[name])
        if design_sha256(design) != record["design_sha256"]:
            raise ValueError(f"{name}: design hash mismatch")
        if backend == "kicad":
            readings[name] = schematic_readings(checked_file(root, record["netlist"]), checked_file(root, record["erc"]),
                                                version, design, CASES[name].swapped)
            continue
        op = checked_file(root, record["op"])
        raw = read_gnucap_op(op) if backend == "gnucap" else parse_raw(str(op))
        if backend == "gnucap" and raw["header"]["engine_version"] != version:
            raise ValueError("GNUCAP version differs from native evidence")
        readings[name] = dc_readings(raw, name, plan, volts)
        if name in {"positive", "negative"}:
            readings[name]["error_budget"] = plan["error_budget"]
        if name in AC_CASES and backend in {"ngspice", "multisim"}:
            if design_sha256(ac_design(design)) != record["ac_design_sha256"]:
                raise ValueError(f"{name}: AC design hash mismatch")
            readings[name]["ac"] = ac_readings(parse_raw(str(checked_file(root, record["ac"]))), name, plan)
    if backend == "kicad":
        return {"cases": readings}
    hi, lo = readings["positive"], readings["negative"]
    measured_gain = ((hi["output_v"] - lo["output_v"]) /
                     (hi["bridge_differential_v"] - lo["bridge_differential_v"]))
    if not math.isclose(measured_gain, 101, rel_tol=0.002):
        raise ValueError(f"Measured differential gain {measured_gain} V/V misses the 0.2% target")
    return {"cases": readings, "measured_gain_v_per_v": measured_gain}


def compare_reports(paths):
    outputs = {name: [] for name in CASES}
    profiles = []
    for path in paths:
        report = json.loads(path.read_text(encoding="utf-8"))
        measured = replay(report, path.parent)
        # Allow platform libm roundoff in interpolated AC cutoff values.
        recorded = report["measurements"]
        for name, entry in measured["cases"].items():
            if "ac" in entry:
                actual = recorded["cases"][name]["ac"]["output_cutoff_hz"]
                if not math.isclose(entry["ac"]["output_cutoff_hz"], actual, rel_tol=1e-12):
                    raise ValueError(f"{name}: reported cutoff differs from native data")
                entry["ac"]["output_cutoff_hz"] = actual
            if "output_v" in entry:
                outputs[name].append(entry["output_v"])
        if measured != recorded:
            raise ValueError(f"{path}: recorded measurements differ from native evidence")
        profiles.append(f"{report['backend']} {report['engine_version']}")
    spread = {n: max(v) - min(v) for n, v in outputs.items() if len(v) >= 2}
    if any(delta > DC_TOL_V for delta in spread.values()):
        raise ValueError(f"Cross-solver output differs by more than {DC_TOL_V} V: {spread}")
    return {"profiles": profiles, "output_spread_v": spread}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    run = sub.add_parser("run")
    run.add_argument("backend", choices=("ngspice", "gnucap", "multisim", "kicad"))
    run.add_argument("output", type=Path, help="new output directory")
    run.add_argument("--engine-version")
    sub.add_parser("check").add_argument("reports", type=Path, nargs="+")
    args = parser.parse_args()
    if args.action == "run":
        generate(args.backend, args.output.resolve(), args.engine_version)
    else:
        print(json.dumps(compare_reports(args.reports), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
