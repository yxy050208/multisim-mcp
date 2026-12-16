"""Offline C4 evidence replay. Checks internal consistency, not file authenticity."""
from __future__ import annotations

import argparse
import gzip
import json
from pathlib import Path

from multisim_mcp import rail_drive as drive


def require(check, reason):
    if not check:
        raise ValueError(reason)


def read_trace(folder, name):
    path = folder/name
    require(path.name == name and name.endswith(".json.gz") and path.resolve().parent == folder.resolve(),
            "Unexpected trace path")
    with gzip.open(path, "rb") as f:
        return json.load(f)


def verify_adc(data):
    cal = drive.cal
    references = data["calibration"]["references"]
    for ref in references:
        codes = []
        for i, sample in enumerate(ref["samples"]):
            expected = ref["input_v"]+(2*i-15)/32*3.3/(4*4096)
            require(sample["input_v"] == expected and expected not in drive.HOLDOUT, "Calibration leakage")
            codes.append(cal.raw_code(sample))
            require(codes[-1] == sample["raw"], "Invalid calibration code")
        require(len(codes) == 16 and sum(codes)/16 == ref["mean_code"] and codes == sorted(codes)
                and codes[-1]-codes[0] <= 1, "Invalid calibration staircase")
    coeff = cal.fit(references)
    require(coeff == data["calibration"]["correction"], "Invalid Q20 correction")
    count = 0
    limits = drive.plane.source_project()["limits"]
    for case in data["cases"]:
        first = {}
        for pt in case.get("sampling", []):
            require(case["temperature_c"] == 27, "Unexpected ADC corner")
            replay = drive.m.closed.assess(dict(limits=limits, regulator="ADP121-AUJZ33R7",
                                                 delay_us=pt["delay_us"]), pt["runs"])
            if any(x["residual_lsb"] > .5 for x in pt["runs"].values()):
                replay["failed"].append("absolute_error")
            require(replay["failed"] == pt["failed"] and replay["worst"] == pt["worst"], "ADC gate discrepancy")
            for preload, x in pt["runs"].items():
                code = cal.raw_code(x)
                key = pt["input_v"], preload
                require(first.setdefault(key, code) == code == x["raw"], "ADC code disagreement")
                error = abs(cal.correct(code, coeff)-cal.ideal(pt["input_v"]))
                require(x["residual_lsb"] == error, "Invalid ADC residual")
                count += 1
    require(count == 40, "Incomplete ADC replay")
    return drive.adc_summary(data)


def review(folder):
    data = json.loads((folder/"evidence.json").read_bytes())
    require(data["source"] == drive.FIXED and data["geometry_sha256"] == drive.plane.GEOMETRY,
            "Unexpected project or geometry")
    require(data["result"]["verdict"] in ("partial", "rejected"), "No complete electrical study")
    for candidate in data["trials"]:
        hot = (candidate["volts"], candidate["temperature_c"], candidate["skew"], candidate["bank_nh"])
        guard = candidate["cold_guard"]
        cold = (guard["volts"], guard["temperature_c"], guard["skew"], guard["bank_nh"])
        require(hot == (5.25, 65, 1, .2) and cold == (5.25, 0, -1, .3)
                and guard["gate_ohm"] == candidate["gate_ohm"], "Gate screening corners differ")
    chosen = drive.choose_gate(data["trials"])
    require(chosen == data["result"]["gate_ohm"], "Gate disagreement")
    traces = set()
    for case in (data["trials"] + [x["cold_guard"] for x in data["trials"]]
                 + data["cases"] + data["refined"] + data["sensitivity"]):
        name = case["trace"]
        key = case["volts"], case["temperature_c"], case["skew"]
        expected = (f"pulse-{case['gate_ohm']}-{case['pitch_mm']}-{case['bank_nh']}-"
                    f"{key[0]}-{key[1]}-{key[2]}.json.gz")
        require(name == expected, "Wrong pulse trace")
        traces.add(name)
        measured = drive.plane.measure(read_trace(folder, name), key, case["step_ns"])
        if measured["pulse_error_mv"] > 10:
            measured["failed"].append("pulse_error_mv")
        if measured["extended_energy_nj"] > 2:
            measured["failed"].append("extended_energy_nj")
        for pt in case.get("sampling", []):
            measured["failed"].extend(pt["failed"])
        require(all(case[k] == v for k, v in measured.items()), "Pulse discrepancy in "+name)
    for case in data["power"]:
        name = case["trace"]
        buck = case["architecture"] == "buck_ldo"
        require(name == f"power-{int(buck)}-{case['volts']}-{case['temperature_c']}.json.gz",
                "Wrong power trace")
        traces.add(name)
        calculated = drive.operating_point(read_trace(folder, name), case["volts"], case["temperature_c"], buck)
        require(all(case[k] == v for k, v in calculated.items()), "Supply discrepancy in "+name)
    require(len(traces) == 28, "Missing operating points")
    holdout = verify_adc(data)
    summary = dict(gate_ohm=chosen)
    selection, delta = data["selection"], data["refinement_delta"]
    drive.summarize(data, summary)
    require(all(data["result"][k] == v for k, v in summary.items())
            and selection == data["selection"] and delta == data["refinement_delta"], "Summary disagreement")
    return dict(trace_count=len(traces), reference_codes=32, adc_codes=40, holdout_codes=24,
                worst_holdout_lsb=holdout, summary=summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    print(json.dumps(review(parser.parse_args().folder), indent=2))
