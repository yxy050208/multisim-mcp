"""Checked, routed C5 front end and distributed switched load."""
import hashlib
import json
from pathlib import Path
import re
import time

from . import rail_board as board

plane = board.plane
drive = board.drive
Unverified = board.Unverified


GEOMETRY = "90474fb5110ac39387ebc6a1384ebe4f664839c148dbd18a4c8d5ad2f6972ce8"
FIXED = dict(kind="rail-sar-v11", revision="C5")
CORNERS = ((4.75, 65, -1), (5., 27, 0), (5.25, 65, 1), (5.25, 0, -1))


STRESS = ((6, 17.5, .25, .75), (8, 35, .6, .75), (8, 35, .25, 1.5))


def geometry():
    packaged = Path(__file__).parent/"plane_reference/c5.json"
    path = packaged if packaged.exists() else Path(__file__).resolve().parents[2]/"examples/plane-sar/c5/mesh.json"
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise Unverified("missing_c5_geometry") from exc
    if hashlib.sha256(data).hexdigest() != GEOMETRY:
        raise Unverified("c5_changed_copper")
    return json.loads(data)


def circuit(mesh, libs, corner, step=35, *, gate=68, rise=70, fall=70, sustained=False):
    volts, temp, skew = corner
    p = plane.source_project()
    if mesh["revision"] != "C5":
        raise ValueError("C5 required")
    source = dict(mesh, revision="C4")
    buck = board.direct_buck(p, source, libs, volts, temp)
    feed = mesh["supply"]
    scale = board.m.factors(temp, skew)["capacitance_scale"]
    buck, count = re.subn(r"Rdamp vbuck lin .*\nLpath lin vin .*\n",
                  f"Rdamp vbuck lin {.22+feed['mohm_65']/1000}\nLpath lin vin {feed['nh']}n\n", buck)
    if count != 1:
        raise Unverified("changed_c5_feed")
    buck = drive.replace(buck, "C1 vin 0 1.5u", f"C1 vin 0 {1.5*scale}u Rser=.012")
    if sustained:
        return buck
    load = board.routed(p, source, libs, corner, step)
    net = buck[:buck.index("Vsense ")] + load[load.index("Xld rail "):]
    net = drive.replace(net, "R5 cmd gtrace 160", f"R5 cmd gtrace {gate}")
    net = drive.replace(net, "622u 20n 20n 8u", f"622u {rise}n {fall}n {8020-rise}n")
    pins = mesh["pins"]
    c15 = f"C15 {pins['C15.1']['pad']} {pins['C15.2']['pad']} {.47*scale}u Rser=.007 Lser=.6n"
    return drive.replace(net, "R21 ", c15+"\nR21 ")


def controlled(net, *, esl=.25, damping=.75, port=False):
    # Host reproduces the programmed gate voltage at CMD. Keep the original
    # command start and falling edge, and count both complete transitions.
    t = 1000 if port else 622000
    points = [(0, 0.), (30, 1.46), (41, 1.86), (55, 3.3), (8020, 3.3), (8085, 0.)]
    wave = " ".join(f"{t+dt}n {v}" for dt, v in points)
    net = drive.replace(net, "Vgate cmd 0 PULSE(0 3.3 "+("1u" if port else "622u")+" 70n 70n 7950n 100u)",
                        "Vgate cmd 0 PWL(0 0 "+wave+")")
    lines = []
    for line in net.splitlines():
        if line.startswith(("C13 ", "C15 ")):
            line = drive.replace(line, "Lser=.6n", f"Lser={esl}n")
        # Explicit high-frequency loss assumption, not a DC path to ground.
        if damping and line.startswith(("Lgrid", "Lpad", "Ldamp", "Ldrain", "Lgtrace")):
            line += f" Rpar={damping}"
        lines.append(line)
    return "\n".join(lines)


def assess(rows, corner, step=35):
    result = plane.measure(rows, corner, step)
    for key, threshold in (("extended_energy_nj", 2), ("pulse_error_mv", 10)):
        if result[key] > threshold:
            result["failed"].append(key)
    return result


def run_case(mesh, libs, corner, deadline, *, check, step=35, esl=.25, damping=.75):
    if check not in ("pdn", "supply", "port"):
        raise ValueError("Unknown C5 load")
    supply, port = check == "supply", check == "port"
    net = circuit(mesh, libs, corner, step, sustained=supply)
    if supply:
        if corner == (5.25, 65, 0):
            net = drive.replace(net, "method=gear", "method=gear bypass=0 reltol=.0005")
    else:
        net = controlled(board.port_net(net) if port else net, esl=esl, damping=damping, port=port)
    if "cshunt" in net.lower():
        raise Unverified("unexpected_c5_shunt")
    rows = plane.solve(libs, net, deadline, buck=not port, limit_s=540)
    if supply:
        result = drive.operating_point(rows, corner[0], corner[1], True)
    elif port:
        result = board.port_metrics(rows)
        result.update(temperature_c=corner[1], skew=corner[2],
                      failed=[k for k, lim in (("pulse_error_mv", 10), ("edge_energy_nj", 2),
                                                ("extended_energy_nj", 2)) if result[k] > lim])
    else:
        result = assess(rows, corner, step)
    return result, rows


def summarize(check, cases):
    if check == "supply":
        if [(x["volts"], x["temperature_c"]) for x in cases] != list(drive.SUPPLIES):
            raise Unverified("missing_c5_power_cases")
        summary = dict(min_efficiency_pct=min(x["efficiency_pct"] for x in cases),
                       min_margin_c=min(x["margin_c"] for x in cases))
    else:
        if [(x["volts"], x["temperature_c"], x["skew"]) for x in cases] != list(CORNERS):
            raise Unverified("missing_c5_load_cases")
        summary = {k: max(x[k] for x in cases) for k in (
            "pulse_error_mv", "flat_error_mv", "edge_energy_nj", "extended_energy_nj", "rail_pp_mv")}
    ready = [x["ready_us"] for x in cases]
    return dict(summary, failed=sorted({key for x in cases for key in x["failed"]}),
                max_ready_us=None if None in ready else max(ready),
                max_inrush_ma=max(x["inrush_ma"] for x in cases))


def stress_summary(cases):
    matrix = [(x["pitch_mm"], x["step_ns"], x["local_esl_nh"], x["copper_rpar_ohm"]) for x in cases]
    if matrix != list(STRESS):
        raise Unverified("missing_c5_stress_cases")
    return dict(failed=sorted({k for row in cases for k in row["failed"]}),
                pulse_error_mv=max(x["pulse_error_mv"] for x in cases),
                extended_energy_nj=max(x["extended_energy_nj"] for x in cases))


def verify(project, output_dir, *, timeout=600, engine_version=None, models=None):
    check = project.get("check") if isinstance(project, dict) else None
    if check not in ("pdn", "adc", "supply", "stress") or project != dict(FIXED, check=check):
        raise ValueError("请使用 C5 固定复验输入。")
    target = board.m._new_target(output_dir, timeout, maximum=600)
    deadline = time.monotonic()+timeout
    result = dict(check=check, success=False, verdict="unverified", purchase_approved=False,
                  output_dir=str(target), warning={
                      "adc": "电阻比温漂假设，外部温度输入。双次转换须另有可控偏移源。",
                      "supply": "稳态等效负载，热阻包络估算。未覆盖整板动态负载。",
                      "stress": "单独复核高温角的网格、封装电感和铜损敏感性。",
                      "pdn": "指定栅极波形、局部 ESL 和高频损耗假设，须另查 stress，非实测。"}[check])
    report = dict(source=project, cases=[])
    try:
        if check == "adc":
            import os
            from . import sar_compensation as adc
            ti = board.m.ti
            exe, report["ngspice"] = ti.solver(deadline, engine_version)
            amp = ti.load_model("TLV9062IDR", models or os.getenv("MULTISIM_MCP_TI_MODELS"))
            report["model"] = ti.MODELS["TLV9062IDR"][2]
            for t, ppm in adc.base.CONDITIONS:
                case = adc.run(exe, deadline, amp, t, ppm)
                case["pairs"] = list(adc.pair_samples(exe, deadline, amp, t, ppm))
                report["cases"].append(case)
            metrics = adc.evaluate(report["cases"])
            metrics["failed"] = [k for k in ("single_passed", "paired_passed") if not metrics[k]]
            if metrics["preload_disagreements"]:
                metrics["failed"].append("preload_disagreements")
        else:
            mesh, libs = geometry()["8"], plane.libraries(models=models)
            report.update(geometry_sha256=GEOMETRY, ltspice="26.1.1", pitch_mm=8,
                          model_sha256=dict(ADP121=plane.ADP121, LTC3601=board.m.closed.DIGEST,
                                            CSD13380F3=board.m.solver.MODELS["CSD13380F3"][2]))
            keys = CORNERS
            variants = []
            report["columns"] = ["time_us", *plane.COLUMNS[1:]]
            if check == "supply":
                keys = [(v, t, 0) for v, t in drive.SUPPLIES]
                report["columns"] = ["time_us", "out_v", "bus_v", "out_a", "entry_v", "ldo_in_a",
                                     "rail_v", "sink_v", "term_v", "vin_v", "source_a", "sense_a"]
            elif check == "stress":
                keys = [CORNERS[2]]*3
                variants = STRESS
                report.update(cshunt_pf=0, variants=variants)
                del report["pitch_mm"]
            else:
                report.update(local_esl_nh=.25, copper_rpar_ohm=.75, cshunt_pf=0)
            for i, key in enumerate(keys):
                if variants:
                    pitch, step, esl, loss = variants[i]
                    case, rows = run_case(geometry()[str(pitch)], libs, key, deadline, check="pdn",
                                          step=step, esl=esl, damping=loss)
                    case.update(pitch_mm=pitch, local_esl_nh=esl, copper_rpar_ohm=loss)
                else:
                    case, rows = run_case(mesh, libs, key, deadline, check=check)
                case["trace"] = drive.store_wave(target, f"{check}-{i}.json.gz", rows)
                report["cases"].append(case)
                del rows
            if variants:
                metrics = stress_summary(report["cases"])
            else:
                metrics = summarize(check, report["cases"])
        board.m.ti.remaining(deadline)
        result.update(metrics, verdict="rejected" if metrics["failed"] else "partial")
    except Unverified as exc:
        result.update(reason=str(exc), completed=len(report["cases"]))
        failed = sorted({k for case in report["cases"] for k in case.get("failed", ())})
        if failed:
            result.update(verdict="rejected", failed=failed, incomplete=True)
    (target/"evidence.json").write_text(json.dumps(dict(report, result=result), allow_nan=False,
                                                   ensure_ascii=False), encoding="utf8")
    return result
