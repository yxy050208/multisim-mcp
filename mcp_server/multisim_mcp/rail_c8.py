"""C8 routed split supply fixture with guarded SAR sampling."""
import hashlib
import json
from pathlib import Path
import zipfile

from . import rail_c7 as prior
from . import sar_quiet as replay

c = prior.c
Unverified = prior.Unverified
FIXED = dict(kind="rail-sar-v14", revision="C8")
GEOMETRY = "bcd162ed46cc18459836e176ffeb9a51e17716e6ab16aedd06cd1d7a2281e3fc"
ADR4533 = "7a22723677f359dbef811c138ade922e7f8f6813dab879579f942899cea6beb4"
WARNINGS = {k: v for k, v in prior.WARNINGS.items() if k != "impedance"}
WARNINGS["supply"] = "持续负载使用等效电容和恒流负载，热余量为估算。"
PDN = prior.PDN
# Resolve the input-limited startup at half the usual timestep.
SUPPLY = tuple((job[0], 8, step, "lumped", "supply")
               for job, step in zip(PDN[:3], (17.5, 35, 35)))
STRESS = prior.STRESS + tuple((PDN[i][0], 6, 17.5, "weak", "chain") for i in (0, 3))


def geometry():
    package = Path(__file__).parent/"plane_reference/c8.json"
    source = Path(__file__).resolve().parents[2]/"examples/plane-sar/c8/mesh.json"
    try:
        data = (package if package.exists() else source).read_bytes()
    except OSError as exc:
        raise Unverified("missing_c8_geometry") from exc
    if hashlib.sha256(data).hexdigest() != GEOMETRY:
        raise Unverified("c8_geometry_changed")
    return json.loads(data)


def reference_model(exe):
    try:
        with zipfile.ZipFile(Path(exe).parent/"lib.zip") as archive:
            data = archive.read("lib/sub/ADR4533.sub")
    except (OSError, KeyError, zipfile.BadZipFile) as exc:
        raise Unverified("missing_adr4533") from exc
    if hashlib.sha256(data).hexdigest() != ADR4533:
        raise Unverified("adr4533_changed")
    return data


def job_net(meshes, libs, model, job):
    key, pitch, step, loss, mode = job
    mesh = meshes[str(pitch)]
    if mesh["revision"] != "C8":
        raise ValueError("Expected C8 copper")
    pads = {k: v["pad"] for k, v in mesh["pins"].items()}
    scale = c.board.m.factors(*key[1:])["capacitance_scale"]
    if mode == "supply":
        net = c.c5.circuit(dict(mesh, revision="C5"), libs, key, step, sustained=True)
        # C2, C3, C12, C13, C15, C16, C17, C18 and C21 in parallel.
        net = c.drive.replace(net, "Cload rail 0 3.87u", f"Cload rail 0 {4.64*scale}u")
        # Keep the dependent current monitor within 100 uA during startup.
        net = c.drive.replace(net, "method=gear", "method=gear reltol=.0005")
        net = c.drive.replace(net, "780u 0 35n", f"780u 0 {step}n")
        pads = dict.fromkeys(pads, "0")
    else:
        net = prior.circuit(dict(mesh, revision="C7"), libs, key, model, step,
                            fixture=mode != "chain", loss=loss)
    if mode in ("chain", "supply"):
        net = c.drive.replace(net, "Lf mid entry 10u Rser=1.5", "Lf mid entry 10u Rser=2.2")
    nodes = ("term", "refa", "refr", "refin", "refvin", "refout", "refb", "refcap", "refadc")
    lines = ["R23 refa refr 56"]
    for i, leg in zip((0, 2, 3, 5, 6, 7), mesh["reference"], strict=True):
        resistance = leg["mohm"]*(1+.00393*(key[1]-20))/1000
        lines.append(f"Lref{i} {nodes[i]} {nodes[i+1]} {leg['nh']}n Rser={resistance}")
    lines.extend([f"Xref refvin {pads['U7.4']} refout ADR4533", ".lib ADR4533.sub",
                  f"C19 refin {pads['C19.2']} {100*scale}n Rser=.012 Lser=.6n",
                  f"C20 refb {pads['C20.1']} {2.2*scale}u Rser=.012 Lser=.6n"])
    if mode == "supply":
        lines.extend([f"C4 refcap 0 {.1*scale}u Rser=.012 Lser=.6n", "Rsample refadc 0 6600"])
        net = c.drive.replace(net, "Eadc adc 0 rail 0 1", "\n".join(lines)+"\nEadc adc 0 refadc 0 1")
    else:
        lines.append(f"C21 {pads['C21.1']} {pads['C21.2']} {100*scale}n Rser=.012 Lser=.6n")
        net = c.drive.replace(net, "Rpd cmd", "\n".join(lines)+"\nRpd cmd")
    if "cshunt" in net.lower():
        raise Unverified("unexpected_c8_shunt")
    return prior.isolate(net) if mode == "active" else net


def solve_options(libs):
    return dict(reference=reference_model(libs[0]))


def assess(job, rows):
    if job[-1] == "supply":
        volts, temp, skew = job[0]
        case = dict(c.drive.operating_point(rows, volts, temp, True), mode="supply", skew=skew, step_ns=job[2])
        if any(b[0]-a[0] > job[2]*.00101 for a, b in zip(rows, rows[1:])):
            raise Unverified("supply_step")
    else:
        case = prior.assess(job, rows)
    if job[-1] in ("chain", "supply"):
        # ADC rail must independently settle. Use the same start and band as U3.
        if abs(rows[0][1]) > .010:
            raise Unverified("reference_precharged")
        last = max(i for i, x in enumerate(rows) if x[0] < 620 and abs(x[1]-3.3) > .010)
        ready = rows[last+1][0]-1 if rows[last+1][0] < 620 else None
        case["reference_ready_us"] = ready
        if ready is None or ready > 500:
            case["failed"].append("reference_ready_us")
    return case


def summarize(jobs, cases):
    if not jobs or len(jobs) != len(cases):
        raise Unverified("c8_incomplete")
    if jobs == SUPPLY:
        if [job[0] for job in jobs] != [(x["volts"], x["temperature_c"], x["skew"]) for x in cases]:
            raise Unverified("c8_supply_mismatch")
        result = c.c5.summarize("supply", cases)
    elif jobs[0][-1] == "supply":
        if len(cases) != 1 or (cases[0]["volts"], cases[0]["temperature_c"], cases[0]["skew"]) != jobs[0][0]:
            raise Unverified("c8_supply_mismatch")
        result = dict(cases[0])
    else:
        result = prior.summarize(jobs, cases)
    ready = [x["reference_ready_us"] for x in cases if x["mode"] in ("chain", "supply")]
    if ready:
        result["max_reference_ready_us"] = None if None in ready else max(ready)
    return result


def metadata(check):
    report = prior.metadata(check)
    report.update(source=dict(FIXED, check=check), geometry_sha256=GEOMETRY)
    if check == "supply":
        report.pop("ibis_sha256")
        report["model_sha256"].pop("CSD13380F3")
        report["columns"][3] = "ldo_output_a"
        report["columns"][5] = "ldo_input_a"
    report["model_sha256"]["ADR4533"] = ADR4533
    return report


run_adc = replay.run


def verify(project, output_dir, *, timeout=600, engine_version=None, models=None):
    from . import rail_c8

    return prior.verify_board(rail_c8, project, output_dir, timeout, engine_version, models)
