"""C11 physical snubber and TLV73333P. Never hide the 65 C model exception."""
import hashlib
import json
from pathlib import Path

from . import rail_c10 as prior
from . import sar_gpio as replay

c, Unverified = prior.c, prior.Unverified
FIXED = dict(kind="rail-sar-v17", revision="C11")
GEOMETRY = "45780d13cb4b83b681d660ecee434c207b439d271085f2b840650e28235fce0b"
MAX_TIMEOUT = prior.MAX_TIMEOUT
PDN = prior.STRESS[2:4]
STRESS = ((PDN[1][0], 8, 35, "vendor65", "chain"),)
SUPPLY = prior.SUPPLY
ADC_JOB = PDN[0]
ADC_CONDITIONS = tuple((t, 0) for t in replay.adc.base.TEMPS)
WARNINGS = dict(
    pdn="高频铜损整链。65 °C 仅输出钳位按 27 °C 兼容处理，原模型另查 stress。建议按 index 分批。",
    stress="65 °C 原模型，不自动回退。求解失败属于未判定。",
    supply="持续等效负载，离散联合工况。65 °C 钳位兼容处理，非全温放行。",
    adc="27 °C 四帧均值，外部两路 GPIO，需独立相位标定。跨开关帧禁用。")
run_adc = replay.run
solve_options = prior.solve_options


def geometry():
    package = Path(__file__).parent/"plane_reference/c11.json"
    source = Path(__file__).resolve().parents[2]/"examples/plane-sar/c11/mesh.json"
    try:
        data = (package if package.exists() else source).read_bytes()
    except OSError as exc:
        raise Unverified("missing_c11_geometry") from exc
    if hashlib.sha256(data).hexdigest() != GEOMETRY:
        raise Unverified("c11_geometry_changed")
    return json.loads(data)


def libraries(models):
    return c.plane.libraries(baseline=True, models=models)


def compatible(job):
    return job[0][1] == 65 and job not in STRESS


def job_net(meshes, libs, model, job):
    key, pitch, _, loss, mode = job
    mesh = meshes[str(pitch)]
    if job not in PDN+STRESS+SUPPLY or mesh["revision"] != "C11":
        raise ValueError("Expected C11 layout and fixture")
    base = PDN[1] if job in STRESS else job
    net = prior.job_net({str(pitch): dict(mesh, revision="C10")}, libs, model, base)
    replace = c.drive.replace
    joint = loss == "joint"
    f = prior.factors(key)
    rs = 1+f["resistor_skew"] if joint else 1
    timing = f["timing_scale"] if joint else 1
    cap = f["capacitance_scale"]
    routing = mesh["supply"]["mohm_65"]/1000
    net = replace(net, f"Rdamp vbuck lin {.22+routing}", f"Rdamp vbuck lin {.51+routing}")
    net = replace(net, f"C1 vin 0 {1.5*cap}u", f"C1 vin 0 {1.8*cap}u")
    net = replace(net, "Rser="+str(2.8*rs)+"\nCin", "Rser="+str(3.3*rs)+"\nCin")
    net = replace(net, f"R23 refa refr {44.2*rs}", f"R23 refa refr {43*rs}")
    net = replace(net, f"C22 boostcap 0 {15*timing}n", f"C22 boostcap 0 {10*timing}n")
    if mode == "supply":
        vin, out = "vi", "vo"
        # Keep the C2 contribution explicit, matching the component sweep.
        net = replace(net, f"Cload rail 0 {3.47*cap}u", f"Cload rail 0 {(1.97+1.5)*cap}u")
        net = replace(net, "Ridle rail", f"R21 rail damp {.1*rs}\n"
                      f"C14 damp 0 {470*cap}n Rser=.012 Lser=.6n\nRidle rail")
    else:
        vin, out = "vin", "rail"
        pad = mesh["pins"]
        net = replace(net, f"R21 {pad['R21.1']['pad']} da 2", f"R21 {pad['R21.1']['pad']} da 0.1")
        link = f"C14 db {pad['C14.2']['pad']} "
        net = replace(net, link+f"{10*cap}n", link+f"{470*cap}n")
        net = replace(net, "method=gear", "method=gear trtol=5")
    ldo = c.board.m.clamp_compatibility(libs[4]) if compatible(job) else libs[4]
    net = replace(net, f"Xld {out} nca 0 {vin} ncb {vin} ADP121 K=1/4125\n.lib ADP121.sub",
                  f"Xld {vin} {vin} {out} 0 TLV73333P_TRANS\n"+ldo)
    return replace(net, "* C4 direct synchronous buck and ADP121", "* C11 synchronous buck and TLV73333P")


def net_evidence(job, net, libs):
    model = c.board.m.clamp_compatibility(libs[4]) if compatible(job) else libs[4]
    return dict(net_sha256=hashlib.sha256(net.encode("ascii")).hexdigest(),
                effective_ldo_sha256=hashlib.sha256(model.encode("ascii")).hexdigest())


def assess(job, rows):
    case = prior.assess(job, rows)
    case["clamp_compatibility"] = compatible(job)
    for field, limit in (("ready_us", 420), ("reference_ready_us", 420), ("inrush_ma", 290)):
        if (case[field] is None or case[field] >= limit) and field not in case["failed"]:
            case["failed"].append(field)
    if job[-1] == "chain":
        if len(case["edges"]) != 2:
            raise Unverified("c11_missing_edges")
        for edge, onset in zip(case["edges"], (622., 630.02), strict=True):
            pulse = [row for row in rows if onset <= row[0] <= onset+1]
            edge["load_mv"] = 1000*max(abs(x[7]-3.3) for x in pulse)
    return case


def summarize(jobs, cases):
    if any(x.get("clamp_compatibility") is not compatible(j) for x, j in zip(cases, jobs)):
        raise Unverified("c11_clamp_mismatch")
    result = prior.summarize_cases(jobs, cases, PDN, SUPPLY, STRESS, "c11")
    result.update(min_margin_ma=300-result["max_inrush_ma"],
                  clamp_compatibility=any(compatible(j) for j in jobs))
    return result


def metadata(check):
    data = prior.metadata(check)
    data.update(source=dict(FIXED, check=check), geometry_sha256=GEOMETRY)
    stamps = data["model_sha256"]
    del stamps["ADP121"]
    stamps["TLV73333PDBVR"] = c.board.m.solver.MODELS["TLV73333PDBVR"][2]
    return data


def verify(project, output_dir, *, timeout=600, engine_version=None, models=None):
    from . import rail_c11

    return prior.runner.verify_board(rail_c11, project, output_dir, timeout, engine_version, models)
