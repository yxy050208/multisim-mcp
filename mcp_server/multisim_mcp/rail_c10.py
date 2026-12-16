"""C10. Separate copper-only, local damping sensitivity and supply bounds."""
import hashlib
import json
from pathlib import Path

from . import rail_c7 as runner
from . import rail_c9 as prior
from . import sar_dither as replay

c = prior.c
Unverified = prior.Unverified
MAX_TIMEOUT = 1800
FIXED = dict(kind="rail-sar-v16", revision="C10")
GEOMETRY = "cbd164be23252c5f151753289d6ed45c18bbb71601528c2847bee224568c888d"
WARNINGS = dict(prior.WARNINGS,
                adc="四帧静态输入，外部可控抖动假设，未验证实物注入或动态信号。",
                stress="裸铜与附加损耗分列。附加阻尼为敏感性假设，不能替代裸铜结果。",
                supply="等效持续负载。含联合角点，非器件保证值或全容差证明。")
PDN = prior.PDN
STRESS = (prior.STRESS[2], (PDN[2][0], 8, 35, "bounded", "active"),
          (PDN[1][0], 8, 35, "skin", "chain"), (PDN[2][0], 8, 35, "skin", "chain"),
          (PDN[2][0], 8, 35, "bounded", "chain"))
SUPPLY = prior.SUPPLY + tuple((key, 8, 17.5, "joint", "supply")
                               for key in ((4.75, 65, -1), (5.25, 65, 1), (5.25, 0, -1), (5., 27, 1)))
solve_options = prior.solve_options
run_adc = replay.run


def geometry():
    package = Path(__file__).parent/"plane_reference/c10.json"
    source = Path(__file__).resolve().parents[2]/"examples/plane-sar/c10/mesh.json"
    try:
        data = (package if package.exists() else source).read_bytes()
    except OSError as exc:
        raise Unverified("missing_c10_geometry") from exc
    if hashlib.sha256(data).hexdigest() != GEOMETRY:
        raise Unverified("c10_geometry_changed")
    return json.loads(data)


def factors(key):
    _, temp, sign = key
    data = c.board.m.factors(temp, sign)
    # C22 is a timing capacitor, independent of the biased X7R banks.
    data.update(timing_scale=1-sign*(.05+abs(temp-27)*30e-6), inductance_scale=1-sign*.1,
                divider_scale=1+sign*(.001+abs(temp-27)*25e-6))
    return data


def job_net(meshes, libs, model, job):
    key, pitch, step, loss, mode = job
    mesh = meshes[str(pitch)]
    if mesh["revision"] != "C10" or job not in PDN+STRESS+SUPPLY:
        raise ValueError("Expected a C10 fixture")
    base = (key, pitch, step, "skin" if loss == "bounded" else loss, mode)
    net = prior.job_net({str(pitch): dict(mesh, revision="C9")}, libs, model, base)
    replace = c.drive.replace
    if loss == "bounded":
        # Sensitivity only. Retain all skin RL branches and damp the pad stubs.
        net = "\n".join(line+" Rpar=1.5" if line.startswith("Lpad") and line[4].isdigit()
                        else line for line in net.splitlines())
    net = replace(net, "R23 refa refr 47", "R23 refa refr 44.2")
    if mode in ("supply", "chain"):
        net = replace(net, "vbuck 0 vcc fb", "vbuck 0 rt fb")
        net = replace(net, "Rpg vcc", "Rrt rt 0 330k\nRpg vcc")
        net = replace(net, "Lf mid entry 10u Rser=2.2", "Lf mid entry 10u Rser=2.8")
        net = replace(net, "Cin entry 0 2.2u", "Cin entry 0 1.5u")
        net = replace(net, "L1 sw vbuck 2.2u Rser=0.06", "L1 sw vbuck 4.7u Rser=0.12")
        net = replace(net, "Cbulk vbuck 0 4.7u", "Cbulk vbuck 0 3.3u")
        net = replace(net, "C22 boostcap 0 10n", "C22 boostcap 0 15n")
    if loss == "joint":
        f = factors(key)
        r, div = 1+f["resistor_skew"], f["divider_scale"]
        cap, ind = f["capacitance_scale"], f["inductance_scale"]
        for old, new in (
            ("Rrt rt 0 330k", f"Rrt rt 0 {330*r}k"),
            ("R23 refa refr 44.2", f"R23 refa refr {44.2*r}"),
            ("Lf mid entry 10u Rser=2.8", f"Lf mid entry {10*ind}u Rser={2.8*r}"),
            ("L1 sw vbuck 4.7u", f"L1 sw vbuck {4.7*ind}u"),
            ("Cin entry 0 1.5u", f"Cin entry 0 {1.5*cap}u"),
            ("Cbulk vbuck 0 3.3u", f"Cbulk vbuck 0 {3.3*cap}u"),
            ("Ru vbuck fb 52300", f"Ru vbuck fb {52300*div}"),
            ("Rd fb 0 10000", f"Rd fb 0 {10000*(2-div)}"),
            ("R25 fb ramp 6800", f"R25 fb ramp {6800*r}"),
            ("C22 boostcap 0 15n", f"C22 boostcap 0 {15*f['timing_scale']}n"),
        ):
            net = replace(net, old, new)
    return net


def ringing(rows, edge, stop):
    samples = [x for x in rows if edge <= x[0] <= stop]
    if not samples or samples[0][0]-edge > .0351 or stop-samples[-1][0] > .0351:
        raise Unverified("c10_missing_edge")
    tail = [row[6] for row in samples if row[0] > edge+.12]
    if not tail:
        raise Unverified("c10_missing_tail")
    peak = max(samples, key=lambda x: abs(x[6]-3.3))
    indices = [i for i, x in enumerate(samples) if abs(x[6]-3.3) >= .01]
    clear = 0.
    if indices:
        i = indices[-1]+1
        clear = None if i == len(samples) else (samples[i][0]-edge)*1000
    return dict(peak_mv=1000*abs(peak[6]-3.3), peak_us=peak[0],
                tail_pp_mv=1000*(max(tail)-min(tail)), recovery_ns=clear)


def assess(job, rows):
    case = prior.assess(job, rows)
    key, _, _, loss, mode = job
    case["loss"] = loss
    failed = case["failed"]
    for field in ("ready_us", "reference_ready_us"):
        if field in case and (case[field] is None or case[field] >= 430) and field not in failed:
            failed.append(field)
    if "inrush_ma" in case:
        case["inrush_margin_ma"] = 300-case["inrush_ma"]
    if mode == "supply":
        if loss == "joint":
            case["factors"] = factors(key)
        if case["efficiency_pct"] <= 70:
            failed.append("efficiency_pct")
    else:
        edges = [(1., 1.3)] if mode == "active" else [(622., 623.), (630.02, 631.02)]
        case["edges"] = [ringing(rows, *pair) for pair in edges]
        if any(x["peak_mv"] >= 10 or x["tail_pp_mv"] >= 10 for x in case["edges"]):
            failed.append("u3_ringing")
    return case


def summarize(jobs, cases):
    return summarize_cases(jobs, cases, PDN, SUPPLY, STRESS, "c10")


def summarize_cases(jobs, cases, pdn, supply, stress, revision):
    if not jobs or len(jobs) != len(cases) or (len(jobs) > 1 and jobs not in (pdn, supply, stress)):
        raise Unverified(revision+"_incomplete")
    for job, x in zip(jobs, cases):
        (v, t, s), pitch, step, loss, mode = job
        if (job not in pdn+stress+supply or (t, s, loss, mode) != (
                x["temperature_c"], x["skew"], x["loss"], x["mode"])
                or x["step_ns"] != (5 if mode == "active" else step)
                or (mode != "active" and x["volts"] != v)
                or (mode != "supply" and x["pitch_mm"] != pitch)):
            raise Unverified(revision+"_case_mismatch")
    result = dict(failed=sorted({k for x in cases for k in x["failed"]}))
    powered = [x for x in cases if x["mode"] != "active"]
    if powered:
        for field in ("ready_us", "reference_ready_us", "inrush_ma"):
            values = [x[field] for x in powered]
            result["max_"+field] = None if None in values else max(values)
    if jobs[0][-1] == "supply":
        result["min_efficiency_pct"] = min(x["efficiency_pct"] for x in cases)
        result["max_junction_c"] = max(x["junction_bound_c"] for x in cases)
    else:
        result["max_u3_peak_mv"] = max(edge["peak_mv"] for x in cases for edge in x["edges"])
        result["max_load_mv"] = max(x["pulse_error_mv"] for x in cases)
        result["min_driver_v"] = min(x["min_driver_v"] for x in cases)
        if powered:
            result["max_energy_nj"] = max(x["extended_energy_nj"] for x in powered)
    return result


def metadata(check):
    report = prior.metadata(check)
    report.update(source=dict(FIXED, check=check), geometry_sha256=GEOMETRY)
    return report


def verify(project, output_dir, *, timeout=600, engine_version=None, models=None):
    from . import rail_c10

    return runner.verify_board(rail_c10, project, output_dir, timeout, engine_version, models)
