"""Re-read native bridge results from different machines and compare the measured terminals."""

import argparse
import hashlib
import json
import math
from pathlib import Path

from multisim_mcp.conformance import design_sha256
from multisim_mcp.gnucap_backend import read_gnucap_op
from multisim_mcp.spice_raw import parse_raw
from verify import CASES, ac_design, ac_result, check_schematic, dc_result, load_case


def checked_file(root, entry):
    relative = Path(entry["path"])
    native = (root / relative).resolve()
    if relative.is_absolute() or not native.is_relative_to(root.resolve()):
        raise ValueError(f"Native evidence must be inside {root}")
    if hashlib.sha256(native.read_bytes()).hexdigest() != entry["sha256"]:
        raise ValueError(f"Native evidence changed: {native}")
    return native


def compare(paths):
    diffs = {case: [] for case in CASES}
    profiles = []
    for path in paths:
        report = json.loads(path.read_text(encoding="utf-8"))
        backend, version = report["backend"], report["engine_version"]
        if backend not in {"gnucap", "ngspice", "multisim", "kicad"} or not version:
            raise ValueError(f"{path}: unknown backend or missing version")
        expected = {"positive", "swapped-sense"} if backend == "kicad" else set(CASES)
        if set(report["cases"]) != expected:
            raise ValueError(f"{path}: missing or unexpected bridge cases")
        for case, record in report["cases"].items():
            design = load_case(case)
            if record["design_sha256"] != design_sha256(design):
                raise ValueError(f"{path}: different circuit for {case}")
            native = checked_file(path.parent, record["native"])
            if backend == "kicad":
                if record["schematic"] != check_schematic(design, case, native):
                    raise ValueError(f"{case}: inconsistent native connectivity report")
                continue
            raw = read_gnucap_op(native) if backend == "gnucap" else parse_raw(str(native))
            if backend == "gnucap" and raw["header"]["engine_version"] != version:
                raise ValueError(f"{path}: GNUCAP native engine version differs")
            dc = dc_result(raw, case)
            if not matches_measurements(record["dc"], dc):
                raise ValueError(f"{case}: DC report differs from native measurements")
            diffs[case].append(dc["differential_v"])
            if backend in {"ngspice", "multisim"} and case in {"positive", "large-capacitor"}:
                ac = record["ac"]
                native_ac = checked_file(path.parent, ac["native"])
                measured = ac_result(parse_raw(str(native_ac)), case)
                if (ac["design_sha256"] != design_sha256(ac_design(design))
                        or not matches_measurements(ac, measured)):
                    raise ValueError(f"{case}: AC report differs from native measurements")
        profiles.append(f"{backend} {version}")
    spreads = {case: max(v) - min(v) for case, v in diffs.items() if len(v) >= 2}
    if any(value > 5e-6 for value in spreads.values()):
        raise ValueError(f"Cross-solver differential exceeds 5 µV: {spreads}")
    return {"profiles": profiles, "differential_spread_v": spreads}


def matches_measurements(reported, measured):
    # Different platforms' math libraries can round the interpolated pole a few ULPs apart.
    for key, value in measured.items():
        actual = reported[key]
        if isinstance(value, float):
            if type(actual) not in (int, float) or not math.isclose(actual, value, rel_tol=1e-12, abs_tol=1e-15):
                return False
        elif actual != value:
            return False
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", nargs="+", type=Path)
    print(json.dumps(compare(parser.parse_args().reports), indent=2, allow_nan=False))
