"""C9 fixed board. Independent gates for startup, load, driver and SAR accuracy."""
import hashlib
import json
from pathlib import Path

from . import rail_c8 as prior
from . import sar_linearized as replay

c = prior.c
Unverified = prior.Unverified
FIXED = dict(kind="rail-sar-v15", revision="C9")
GEOMETRY = "218b9a08d57060d2964881f53eccd345d1a49c8969575487a79924e648a177fd"
WARNINGS = dict(prior.WARNINGS, adc="仿真码边界校准。无实物标定，不能证明实板精度。")
PDN, STRESS = prior.PDN, prior.STRESS
SUPPLY = tuple((job[0], 8, step, "lumped", "supply")
               for job, step in zip(PDN[:3], (17.5, 17.5, 35)))
solve_options = prior.solve_options
run_adc = replay.run


def geometry():
    package = Path(__file__).parent/"plane_reference/c9.json"
    source = Path(__file__).resolve().parents[2]/"examples/plane-sar/c9/mesh.json"
    try:
        data = (package if package.exists() else source).read_bytes()
    except OSError as exc:
        raise Unverified("missing_c9_geometry") from exc
    if hashlib.sha256(data).hexdigest() != GEOMETRY:
        raise Unverified("c9_geometry_changed")
    return json.loads(data)


def job_net(meshes, libs, model, job):
    key, pitch, _, loss, mode = job
    mesh = meshes[str(pitch)]
    if mesh["revision"] != "C9":
        raise ValueError("Expected C9 copper")
    net = prior.job_net({str(pitch): dict(mesh, revision="C8")}, libs, model, job)
    scale = c.board.m.factors(*key[1:])["capacitance_scale"]
    replace = c.drive.replace
    factor = (1+.00393*(key[1]-20))/1000
    net = replace(net, "R23 refa refr 56", "R23 refa refr 47")
    if mode in ("chain", "supply"):
        net = replace(net, "Cbulk vbuck 0 10u", "Cbulk vbuck 0 4.7u")
        ramp = mesh["ramp"]
        net = replace(net, "Ru vbuck fb 59500", "\n".join((
            "Ru vbuck fb 52300", "R25 fb ramp 6800",
            f"Lramp ramp boostcap {ramp['nh']}n Rser={ramp['mohm']*factor}",
            "C22 boostcap 0 10n Rser=.012 Lser=.6n")))
    if mode == "supply":
        # Keep the large remote C13 behind the routed feed and return.
        loop, stub = mesh["pulse"], mesh["bank"]
        resistance = (loop["mohm_65"]+stub["mohm_65"])*factor/(1+.00393*45)
        return replace(net, f"Cload rail 0 {4.64*scale}u", "\n".join((
            f"Lbank rail local {loop['nh']+stub['nh']}n Rser={resistance}",
            f"C13 local 0 {4.7*scale}u Rser=.007 Lser=.6n",
            f"Cload rail 0 {3.47*scale}u")))
    pads = {k: v["pad"] for k, v in mesh["pins"].items()}
    cap = f"C2 {pads['C2.2']} {pads['C2.1']} "
    net = replace(net, cap+f"{2.2*scale}u", cap+f"{1.5*scale}u")
    cap = f"C13 {pads['C13.1']} {pads['C13.2']} "
    net = replace(net, cap+f"{.47*scale}u", cap+f"{4.7*scale}u")
    # Use the redundant bus channel to watch VCC relative to the local U6 return.
    leg = mesh["drive_feed"]
    supply = f"R24 {pads['R24.1']} rfeed 46.4\nLfeed rfeed drvcc {leg['nh']}n Rser={leg['mohm']*factor}"
    if loss == "skin":
        supply = c.copper(supply.replace("Lfeed ", "Lpadfeed "), key[1]).replace("skin0", "drive_skin")
    else:
        supply += " Rpar="+("1.5" if loss == "weak" else ".75")
    monitor = f"Ebus bus 0 drvcc {pads['U6.3']} 1"
    return replace(net, "Ebus bus 0 entry 0 1" if mode == "chain" else "Vbus bus 0 4",
                   monitor+"\n"+supply)


def assess(job, rows):
    case = prior.assess(job, rows)
    for field in ("ready_us", "reference_ready_us"):
        if field in case and case[field] is not None and case[field] >= 450 and field not in case["failed"]:
            case["failed"].append(field)
    if job[-1] != "supply":
        samples = [x[2] for x in rows if x[0] >= (620 if job[-1] == "chain" else .5)]
        case.update(min_driver_v=min(samples), max_driver_v=max(samples))
        if min(samples) < 1.65 or max(samples) > 5.5:
            case["failed"].append("driver_supply")
    return case


def summarize(jobs, cases):
    if jobs == SUPPLY:
        # C8 validates the same supply corners with different solver steps.
        if [x["step_ns"] for x in cases] != [job[2] for job in jobs]:
            raise Unverified("c9_supply_grid")
        result = prior.summarize(prior.SUPPLY, cases)
    else:
        result = prior.summarize(jobs, cases)
    if jobs[0][-1] != "supply":
        result["min_driver_v"] = min(row["min_driver_v"] for row in cases)
    return result


def metadata(check):
    report = prior.metadata(check)
    report.update(source=dict(FIXED, check=check), geometry_sha256=GEOMETRY)
    if check != "supply":
        report["columns"][2] = "driver_supply_v"
    return report


def verify(project, output_dir, *, timeout=600, engine_version=None, models=None):
    from . import rail_c9

    return prior.prior.verify_board(rail_c9, project, output_dir, timeout, engine_version, models)
