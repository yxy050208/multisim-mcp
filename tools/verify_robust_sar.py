"""Generate a C2 copy, rebuild the manufacturing proof and check the hot supply."""
from __future__ import annotations

import argparse
import gzip
import itertools
import json
from pathlib import Path
import re
import shutil
import tempfile
import time

from multisim_mcp import rail_robust as design
from multisim_mcp.bridge_hardware import Part
from rail_copper import extract_board
from verify_inrush_sar import EXAMPLES, PARTS, prepare


def revision(source, dest, chosen):
    if tuple(chosen) not in design.rank():
        raise ValueError("Unknown C2 selection")
    shutil.copytree(source, dest)
    updated = PARTS.copy()
    for ref, value in zip(("R12", "R19", "C6"),
                          (f"{chosen[0]/1000:g}k", f"{chosen[1]/1000:g}k", f"{chosen[2]:g}u")):
        old = PARTS[ref]
        updated[ref] = Part(value, old.nets, old.footprint)
        # Match only this instance's first value property. Never replace shared library symbols.
        for ext in ("kicad_sch", "kicad_pcb"):
            path = dest/f"rail.{ext}"
            text = path.read_bytes().decode("utf8")
            refkey = f'(property "Reference" "{ref}"'
            if text.count(refkey) != 1:
                raise ValueError(f"Ambiguous reference {ref}")
            start = text.index(refkey)
            match = re.search(r'\(property "([^"]+)" "([^"]*)"', text[start+len(refkey):])
            if not match or match.groups() != ("Value", old.value):
                raise ValueError(f"Unexpected value at {ref}")
            i = start+len(refkey)+match.start(2)
            path.write_bytes((text[:i]+value+text[i+len(old.value):]).encode("utf8"))
    return updated


def point_of_load(rows, columns, limits):
    # The imposed 20 ns current ramps can exaggerate L*di/dt without package parasitics.
    # Gate the flat portion separately and report edge excursions as sensitivity only.
    index = columns.index("V(sink)")
    flat = [x[index] for x in rows if 623 <= x[0] <= 629]
    edge = [x[index] for x in rows if 622 <= x[0] <= 630.05]
    if not flat or not edge:
        raise design.ti.Unverified("missing_load_window")
    deviation = 1000*max(abs(min(flat)-3.3), abs(max(flat)-3.3))
    return dict(flat_min_v=min(flat), flat_max_v=max(flat), pulse_min_v=min(edge), pulse_max_v=max(edge),
                flat_error_mv=deviation, flat_limit_mv=limits["max_static_mv"],
                load_screen_passed=deviation <= limits["max_static_mv"])


def board_verdict(cases):
    if len(cases) != 3 or {case["skew"] for case in cases} != {-1, 0, 1}:
        return "unverified"
    if any(case["failed"] or not case["point_of_load"]["load_screen_passed"] for case in cases):
        return "rejected"
    return "partial"


def loaded(p, parts, paths, target, timeout):
    """Single lumped host impedance and separate pulsed-load loop. No double counting."""
    libs = design.inputs(p)
    host, pulse = paths["host"], paths["pulse"]
    deadline = time.monotonic()+timeout
    out = []
    for sign in (0, -1, 1):
        v = 5.25 if sign == 1 else 4.75
        net = design.circuit(p, libs[-1], libs[-2], parts, (v, 65, sign))
        # 'term' measures the original 0.2 ohm host port, 'entry' follows the board.
        net = re.sub(r"\bterm\b", "entry", net)
        net = net.replace("Rs src entry .2", f"""Rs src term .2
Rhost term hwire {host['mohm_65']/1000}
Lhost hwire entry {host['nh']}n""")
        net = net.replace("Ipulse rail 0", f"""Rbranch rail branch {pulse['mohm_65']/1000}
Lbranch branch sink {pulse['nh']}n
Ipulse sink 0""")
        net = net.replace("V(entry) V(base)", "V(term) V(base) V(entry) V(sink)")
        columns = sorted(design.c1.COLUMNS[1:-1]+["V(entry)", "V(sink)"], key=str.lower)
        columns = ["time", *columns, "I(Vs)"]
        raw = design.closed.run_lt(libs[0], libs[1], net, deadline, limiter=libs[2], columns=columns)
        order = [columns.index(x) for x in design.c1.COLUMNS]
        for row in raw:
            row[0] *= 1e6
        case, _ = design.c1.analyze(dict(p, kind="rail-sar-v6"), [[x[k] for k in order] for x in raw], v, 35, 65)
        case.update(point_of_load=point_of_load(raw, columns, p["limits"]),
                    skew=sign, trace=f"loaded-{sign}.json.gz", columns=["time_us", *columns[1:]],
                    peak_host_drop_mv=max((x[columns.index("V(term)")]-x[columns.index("V(entry)")])*1000
                                          for x in raw),
                    pulse_flat_drop_mv=max((x[columns.index("V(rail)")]-x[columns.index("V(sink)")])*1000
                                           for x in raw if 623 <= x[0] <= 629))
        with gzip.open(target/case["trace"], "xt", compresslevel=1, encoding="ascii") as f:
            json.dump(raw, f, separators=(",", ":"), allow_nan=False)
        out.append(case)
        del raw, _
    return out


def independent(p, parts, target, timeout):
    """Cold early-window factorial at both host endpoints, fixed high IMAX and large C6."""
    libs = design.inputs(p)
    deadline = time.monotonic()+timeout
    cases = []
    for v in (4.75, 5.25):
        for directions in itertools.product((-1, 1), repeat=5):
            sign = tuple(directions)
            net = design.circuit(p, libs[-1], libs[-2], parts, (v, 0, -1), 8.75, 175,
                                 resistor_signs=sign)
            rows = design.closed.run_lt(libs[0], libs[1], net, deadline,
                                        limiter=libs[2], columns=design.c1.COLUMNS)
            for row in rows:
                row[0] *= 1e6
            design.c1.check_source(rows, v, 8.75, 175)
            peak = min(rows, key=lambda x: x[-1])
            if peak[-1] > -.1 or not 0 < peak[0] < 175:
                raise design.ti.Unverified("c2_missing_peak")
            cases.append(dict(volts=v, signs=sign, ma=-1000*peak[-1], us=peak[0]-1))
    report = dict(order=["R12", "R17", "R18", "R19", "R20"], temp_c=0, imax_scale=1.10,
                  factors=design.factors(0, -1), parts=parts, step_ns=8.75, stop_us=175, cases=cases)
    report["factors"].update(imax_scale=1.10, tolerance_pct=1, resistor_skew=.0127, resistor_drift_pct=.27)
    (target/"independent.json").write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf8")
    return max(c["ma"] for c in cases)


def review(output, majors, *, simulate=False, corners=False, timeout=600):
    project = json.loads((EXAMPLES/"rail-sar-robust.json").read_bytes())
    design.validate(project)
    output.mkdir(parents=True, exist_ok=False)
    chosen = design.rank()[0]
    result = dict(purchase_approved=False, verdict="layout_only")
    if simulate:
        electrical = design.verify(project, str(output/"electrical"), timeout=timeout, engine_version="47")
        result["electrical"] = electrical
        if not electrical.get("modeled_limits_met"):
            return dict(result, verdict=electrical["verdict"])
        chosen = tuple(electrical["change"][x] for x in ("R12_ohm", "R19_ohm", "C6_uf"))
    after = output/"C2"
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        source = Path(tmp)/"revision"
        parts = revision(EXAMPLES/"inrush-sar/project", source, chosen)
        board = prepare(after, majors, source, parts=parts, tolerance="1%")
    loop = board["loop"]
    if project["loop"] != dict(nh=round(loop["loop_nh"], 6), mohm=round(loop["loop_mohm"], 6)):
        raise ValueError("Layout does not match electrical source")
    before_pi = None
    for major in sorted(set(majors)):
        stage = after/f"kicad{major}"
        pi = extract_board(stage/"fabrication.xml")
        (stage/"paths.json").write_text(json.dumps(pi, indent=2, allow_nan=False), encoding="utf8")
        if before_pi is not None and before_pi != pi:
            raise ValueError("Copper extraction differs between KiCad versions")
        before_pi = pi
    result.update(kicad=board["kicad"], ports=len(pi["paths"]), unverified=pi["unverified"],
                  values=dict(zip(("R12", "R19", "C6"), (parts[k].value for k in ("R12", "R19", "C6")))))
    if pi["unverified"]:
        result["verdict"] = "unverified"
    elif simulate:
        try:
            cases = loaded(project, chosen, pi["paths"], after, timeout)
            result.update(loaded=cases, verdict=board_verdict(cases),
                          load_screen_passed=all(c["point_of_load"]["load_screen_passed"] for c in cases),
                          max_load_error_mv=max(c["point_of_load"]["flat_error_mv"] for c in cases))
        except design.ti.Unverified as exc:
            result.update(verdict="unverified", reason=str(exc))
    if corners and not pi["unverified"]:
        try:
            peak = independent(project, chosen, after, timeout)
            result["independent_ma"] = peak
            if peak > project["power"]["max_inrush_ma"]:
                result["verdict"] = "rejected"
        except design.ti.Unverified as exc:
            result.update(verdict="unverified", reason=str(exc))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--major", type=int, choices=(9, 10), nargs="+", required=True)
    parser.add_argument("--corners", action="store_true")
    parser.add_argument("--simulate", action="store_true")
    parser.add_argument("--timeout", type=int, choices=range(1, 601), metavar="SECONDS", default=600)
    args = parser.parse_args()
    report = review(args.output.resolve(), args.major, simulate=args.simulate, corners=args.corners, timeout=args.timeout)
    (args.output/"review.json").write_text(json.dumps(report, indent=2), encoding="utf8")
    print(json.dumps({k: v for k, v in report.items() if k != "loaded"}, ensure_ascii=False))
    if report["verdict"] not in ("layout_only", "partial"):
        raise SystemExit(1)
