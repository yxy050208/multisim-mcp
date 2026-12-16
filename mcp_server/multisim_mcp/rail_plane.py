"""C3 electrothermal screening using checked local libraries only."""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
import time
import zipfile
import subprocess

from . import rail_robust as m

ADP121 = "235ca13b5068fc850cc1796baadd677cc80880b2a899766ce315afbdfa1deafd"
COLUMNS = ["time", "V(adc)", "V(bus)", "V(ds)", "V(entry)", "V(gate)", "V(rail)", "V(sink)",
           "V(term)", "V(vin)", "I(Vs)", "I(Vsen)"]


def network(board, temp, scale, fet, near=True):
    # Each square represents two opposed copper sheets. Split the differential
    # sheet inductance mu0*d evenly and place dielectric capacitance once.
    mesh = board["mesh"]
    factor = 1+.00393*(temp-20)
    nodes = {pin: x["pad"] for pin, x in board["pins"].items()}
    nodes["U3.2"] = "0"
    nodes["U3.5"] = "rail"
    refs = {board["pins"][pin]["pad"]: nodes[pin] for pin in ("U3.2", "U3.5")}
    lines = []
    for i, (a, b, squares) in enumerate(mesh["edges"]):
        lines.append(f"Lgrid{i} {a} {b} {.5*1.256637*.518333*squares}n Rser={.01724*factor*squares/35}")
    for i, (a, b) in enumerate(mesh["plates"]):
        lines.append(f"Cgrid{i} {a} {b} {.008854*4.2*mesh['pitch_mm']**2/.483333}p Rser=1.2")
    for i, (a, b, leg) in enumerate(board["stubs"]):
        lines.append(f"Lpad{i} {refs.get(a,a)} {refs.get(b,b)} {leg['nh']}n Rser={leg['mohm']*factor/1000}")
    caps = [("C2", 2.2 if board["revision"] == "C3" else 1.), ("C3", .1), ("C4", .1)]
    if board["revision"] == "C3" and near:
        caps.append(("C12", 1.))
    for name, uf in caps:
        lines.append(f"{name} {nodes[name+'.2']} {nodes[name+'.1']} {uf*scale}u Rser=.012 Lser=.6n")
    leg = board["drain"]
    lines.append(f"""Ridle {nodes['R6.1']} {nodes['R6.2']} 330
Rdriver {nodes['U1.8']} {nodes['U1.4']} 6600
Rsample {nodes['U2.8']} {nodes['U2.4']} 6600
Vgate cmd 0 PULSE(0 3.3 622u 20n 20n 8u 100u)
Rg cmd gate {1500 if board['revision'] == 'C3' else 47}
Rpd cmd 0 100k
Vsen {nodes['R7.1']} load 0
RL load dline 33
Ldrain dline drain {leg['nh']}n Rser={leg['mohm']*factor/1000}
Xq drain gate {nodes['Q1.2']} CSD13380F3
Eds ds 0 drain {nodes['Q1.2']} 1
Esink sink 0 load {nodes['Q1.2']} 1
Eadc adc 0 {nodes['U2.8']} {nodes['U2.4']} 1
{fet}""")
    return "\n".join(lines)


def circuit(p, board, bjt, fet, ldo, corner, step=35, near=True):
    volts, temp, sign = corner
    c3 = board["revision"] == "C3"
    scale = m.factors(temp, sign)["capacitance_scale"]
    upstream = m.circuit(p, ldo, bjt, m.rank()[0], corner, step, clamp_c=None if c3 else 27)
    if (upstream.count("Xld vin") != 1 or upstream.count("Rs src term .2") != 1
            or (c3 and (upstream.count("Xb 0") != 1 or upstream.count("Rtop bus adj 68.1k") != 1))):
        raise m.ti.Unverified("plane_source_changed")
    upstream = upstream[:upstream.index("Xld vin")]
    if c3:
        upstream = upstream[:upstream.index("Xb 0")].replace("Rtop bus adj 68.1k", "Rtop bus adj 56.2k")
        upstream = "* C3 LT3065 and ADP121-3.3 plus dynamic load\n"+upstream.split("\n", 1)[1]
        path = board["supply"]
        # ADP121-3.3 symbol has six model terminals, including two NC placeholders.
        upstream += f"""Lfeed bus vin {path['nh']}n Rser={.22+path['mohm_65']/1000}
C1 vin 0 {1.5*scale}u
Xld rail nca 0 vin ncb vin ADP121 K=1/4125
.lib ADP121.sub
"""
    else:
        upstream += "Xld vin vin rail 0 TLV73333P_TRANS\n"
        upstream += (m.clamp_compatibility(ldo) if temp == 65 else ldo)+"\n.lib LTC3601.sub\n"
    host = board["host"]
    upstream = re.sub(r"\bterm\b", "entry", upstream).replace("Rs src entry .2",
        f"Rs src term .2\nLhost term entry {host['nh']}n Rser={host['mohm_65']/1000}")
    return upstream+network(board, temp, scale, fet, near)+f"""
.save {' '.join(COLUMNS[1:])}
.options plotwinsize=0 threads=1 method=gear
.temp {temp}
.tran 0 650u 0 {step}n
.end"""


def libraries(baseline=False, models=None):
    exe = m.c1.lt.executable()
    if not exe:
        raise m.ti.Unverified("ltspice_missing")
    power = models or os.getenv("MULTISIM_MCP_POWER_MODELS") or os.getenv("MULTISIM_MCP_TI_MODELS")
    fet = m.solver.library("CSD13380F3", power)
    ldo = m.solver.library("TLV73333PDBVR", power) if baseline else ""
    limiter, bjt = m.c1.models_from(exe)
    try:
        with zipfile.ZipFile(Path(exe).parent/"lib.zip") as z, z.open("lib/sub/ADP121.sub") as f:
            model = f.read(65537)
    except (OSError, KeyError, zipfile.BadZipFile, RuntimeError) as exc:
        raise m.ti.Unverified("adp121_missing") from exc
    if hashlib.sha256(model).hexdigest() != ADP121:
        raise m.ti.Unverified("adp121_digest")
    return exe, limiter, bjt, fet, ldo, model


def solve(libs, net, deadline, baseline=False, *, buck=False, limit_s=140, reference=None):
    exe, limiter, _, _, _, model = libs
    try:
        with tempfile.TemporaryDirectory(prefix="plane-") as work:
            root = Path(work)
            (root/"LT3065.sub").write_bytes(limiter)
            if baseline or buck:
                (root/"LTC3601.sub").write_bytes(m.closed.library(exe))
            if not baseline:
                (root/"ADP121.sub").write_bytes(model)
            if reference is not None:
                (root/"ADR4533.sub").write_bytes(reference)
            path = root/"plane.cir"
            path.write_text(net, encoding="ascii")
            version, trace = m.c1.lt.run_native(exe, path, min(limit_s, m.ti.remaining(deadline)))
            log = m.c1.lt._text(path.with_suffix(".log")).lower()
            if (version != "26.1.1" or trace["columns"] != COLUMNS or trace["value_representation"] != "real"
                    or "total elapsed time:" not in log or "undefined symbol" in log
                    or "time step too small" in log or "error:" in log):
                raise m.ti.Unverified("plane_invalid_result")
            rows = trace["rows"]
            for row in rows:
                row[0] *= 1e6
            return rows
    except subprocess.TimeoutExpired as exc:
        raise m.ti.Unverified("timeout") from exc
    except (OSError, ValueError, OverflowError) as exc:
        raise m.ti.Unverified("plane_solver_error") from exc

GEOMETRY = "1b1bf82ece5a3afa4f2b4fc57a083d5071388db8689f92c49a90d178b214af53"
FIXED = dict(kind="rail-sar-v8", revision="C3", regulator="ADP121-AUJZ33R7",
             gate_ohm=1500, load_ohm=33, max_flat_mv=10, max_ready_us=500, max_inrush_ma=300)


def geometry():
    bundled = Path(__file__).parent/"plane_reference/c3.json"
    path = bundled if bundled.exists() else Path(__file__).resolve().parents[2]/"examples/plane-sar/c3.json"
    try:
        data = path.read_text(encoding="ascii")
    except OSError as exc:
        raise m.ti.Unverified("c3_geometry_missing") from exc
    if hashlib.sha256(data.encode()).hexdigest() != GEOMETRY:
        raise m.ti.Unverified("c3_geometry_changed")
    return json.loads(data)


def measure(rows, corner, step):
    from .rail_sar_metrics import Trace, energy
    volts, temp, sign = corner
    if (not rows or any(len(row) != len(COLUMNS) or not all(map(math.isfinite, row)) for row in rows)
            or rows[0][0] != 0 or abs(rows[-1][0]-650) > 1e-6
            or any(not 0 < y[0]-x[0] <= step*.00101 for x, y in zip(rows, rows[1:]))):
        raise m.ti.Unverified("plane_time_axis")
    if any(abs(row[8]-volts*min(1, max(0, (row[0]-1)/100))-.2*row[10]) > .0001 for row in rows):
        raise m.ti.Unverified("plane_wrong_host")
    rows[-1][0] = 650.
    tr = Trace(rows)
    flat = list(tr.window(623, 629))
    pulse = list(tr.window(622, 635))
    if (max(abs(rows[0][i]) for i in (1, 2, 6, 7, 9)) > .01
            or abs(tr.at(619)[11]) > .001 or abs(tr.at(640)[11]) > .001
            or tr.at(629)[5] < 3 or abs(tr.at(640)[5]) > .1
            or not .097 <= min(x[11] for x in flat) <= max(x[11] for x in flat) <= .103):
        raise m.ti.Unverified("plane_missing_load_or_precharge")
    last = max(i for i, x in enumerate(rows) if x[0] < 620 and abs(x[6]-3.3) > .010)
    ready = rows[last+1][0]-1 if rows[last+1][0] < 620 else None
    bias = 1000*max(abs(x[7]-3.3) for x in flat)
    charge = 500*sum((a[11]+b[11])*(b[0]-a[0]) for a, b in zip(pulse, pulse[1:]))
    if not 760 <= charge <= 850:
        raise m.ti.Unverified("pulse_charge_mismatch")
    stable = list(tr.window(645, 650))
    rail = [x[6] for x in stable]
    # Keep the historical 250 ns windows and also integrate the full slower transitions.
    wide = 0.
    for start in (622, 630.02):
        window = list(tr.window(start, start+1))
        wide += 500*sum((x[3]*x[11]+y[3]*y[11])*(y[0]-x[0]) for x, y in zip(window, window[1:]))
    record = dict(extended_energy_nj=wide, volts=volts, temperature_c=temp, skew=sign, step_ns=step, ready_us=ready,
                  inrush_ma=-1000*min(x[10] for x in rows),
                  rail_pp_mv=1000*(max(rail)-min(rail)), flat_error_mv=bias,
                  flat_min_ma=1000*min(x[11] for x in flat), charge_nc=charge,
                  edge_energy_nj=sum(energy(tr, t, 3, 11) for t in (622, 630.02)),
                  pulse_error_mv=1000*max(abs(x[7]-3.3) for x in pulse),
                  adc_flat_mv=1000*max(abs(x[1]-3.3) for x in flat),
                  min_headroom_mv=1000*(min(x[9] for x in pulse)-3.3-.30),
                  startup_overshoot_mv=1000*(max(x[6] for x in rows if x[0] < 620)-3.3))
    limits = dict(ready_us=500, inrush_ma=300, flat_error_mv=10, rail_pp_mv=.5,
                  edge_energy_nj=2, startup_overshoot_mv=50)
    record["failed"] = [k for k, value in limits.items() if record[k] is None or record[k] > value]
    if record["edge_energy_nj"] <= 0 or wide <= 0:
        raise m.ti.Unverified("plane_invalid_switch_energy")
    if record["min_headroom_mv"] < 100:
        record["failed"].append("headroom")
    return record


def evaluate(p, libs, board, corner, output, deadline, step=35, near=True):
    v, t, s = corner
    rev = board["revision"]
    net = circuit(p, board, libs[2], libs[3], libs[4], corner, step, near)
    rows = solve(libs, net, deadline, rev == "C2")
    pitch = board["mesh"]["pitch_mm"]
    name = f"{rev}-{pitch}-{v}-{t}-{s}-{step}-{int(near)}.json.gz"
    with gzip.open(output/name, "xt", compresslevel=1, encoding="ascii") as stream:
        json.dump(rows, stream, allow_nan=False, separators=(",", ":"))
    case = measure(rows, corner, step)
    case.update(revision=rev, pitch_mm=pitch, local_cap=near, trace=name)
    return case, rows


def source_project():
    bundled = Path(__file__).parent/"plane_reference/rail-sar-robust.json"
    path = bundled if bundled.exists() else Path(__file__).resolve().parents[2]/"examples/rail-sar-robust.json"
    p = json.loads(path.read_bytes())
    m.validate(p)
    return p


def thermal():
    # 120 mA continuous at 65 C, +/-3% bus, 3.2 V minimum load voltage,
    # 1.2x theta, no cooling credit from the board copper.
    hi, lo = 3.972*1.03, 3.972*.97
    first = 65+31*1.2*((5.25-lo)*.120+5.25*.002)
    last = 65+170*1.2*((hi-3.2)*.120+hi*.0001)
    return dict(lt3065_c=first, adp121_c=last, margin_c=110-max(first, last))


def summarize(report, result):
    cases = report["cases"]
    keys = [(c["volts"], c["temperature_c"], c["skew"]) for c in cases]
    if (keys != m.CORNERS or any(c["revision"] != "C3" or c["step_ns"] != 35
                                 or c["pitch_mm"] != 8 or not c["local_cap"]
                                 for c in cases)):
        raise m.ti.Unverified("c3_incomplete_cases")
    ref = [c for c in report["controls"] if c["local_cap"]]
    if ([(c["volts"], c["temperature_c"], c["skew"]) for c in ref] != list(CHECKS)
            or any(c["revision"] != "C3" or c["pitch_mm"] != 6 or c["step_ns"] != 17.5 for c in ref)):
        raise m.ti.Unverified("c3_incomplete_refinement")
    off = [c for c in report["controls"] if not c["local_cap"]]
    if (len(off) != 1 or off[0]["revision"] != "C3" or off[0]["pitch_mm"] != 8 or off[0]["step_ns"] != 35
            or (off[0]["volts"], off[0]["temperature_c"], off[0]["skew"]) != CHECKS[-1]):
        raise m.ti.Unverified("c3_missing_control")
    delta = max(abs(c[k]-cases[keys.index(key)][k]) for key, c in zip(CHECKS, ref)
                for k in ("flat_error_mv", "pulse_error_mv"))
    adc = [x for c in cases for point in c.get("sampling", []) for x in point["runs"].values()]
    if len(adc) != 40:
        raise m.ti.Unverified("c3_missing_adc")
    all_cases = cases+ref
    failed = sorted({name for case in all_cases for name in case["failed"]})
    if max(c["pulse_error_mv"] for c in all_cases) > 10:
        failed.append("pulse_error_mv")
    if max(x["residual_lsb"] for x in adc) > .5 and "absolute_error" not in failed:
        failed.append("absolute_error")
    if delta > .5:
        failed.append("mesh_disagreement")
    if report["thermal"]["margin_c"] < 10:
        failed.append("thermal_margin")
    ready = [c["ready_us"] for c in all_cases]
    result.update(verdict="rejected" if failed else "partial", failed=failed, cases=len(cases),
                  load_screen_passed=not {"mesh_disagreement", "flat_error_mv", "pulse_error_mv"}.intersection(failed),
                  no_c12_mv=round(off[0]["pulse_error_mv"], 5),
                  with_c12_mv=round(cases[keys.index(CHECKS[-1])]["pulse_error_mv"], 5),
                  hot_model_ran=True, mesh_delta_mv=round(delta, 5), margin_c=round(report["thermal"]["margin_c"], 4),
                  ready_us=None if None in ready else round(max(ready), 4),
                  min_flat_ma=round(min(c["flat_min_ma"] for c in all_cases), 4),
                  residual_lsb=round(max(x["residual_lsb"] for x in adc), 6),
                  **{k: round(max(c[k] for c in all_cases), 5) for k in (
                      "flat_error_mv", "pulse_error_mv", "inrush_ma", "edge_energy_nj", "extended_energy_nj", "rail_pp_mv")})


CHECKS = ((4.75, 65, 0), (4.75, 65, -1), (5.25, 65, 1))


def verify(project, output_dir, *, timeout=600, engine_version=None, models=None):
    if not isinstance(project, dict) or project != FIXED:
        raise ValueError("请使用固定 C3 电源与负载配置。")
    target = m._new_target(output_dir, timeout, maximum=600)
    deadline = time.monotonic()+timeout
    result = dict(success=False, purchase_approved=False, verdict="unverified", hot_model_ran=False,
                  output_dir=str(target), regulator=FIXED["regulator"],
                  warning="C3 两级线性稳压。负载偏差与开关能量分别判定。仅仿真，采样仅 27 °C。")
    report = dict(source=project, geometry_sha256=GEOMETRY, cases=[], controls=[], thermal=thermal(),
                  columns=["time_us", *COLUMNS[1:]], models=dict(ADP121=ADP121, LT3065=m.c1.LT3065,
                  BC817=m.c1.BC817, CSD13380F3=m.solver.MODELS["CSD13380F3"][2],
                  TLV9062=m.ti.MODELS["TLV9062IDR"][2]))
    try:
        boards = geometry()
        libs = libraries(models=models)
        p = source_project()
        ng, result["ngspice"] = m.ti.solver(deadline, engine_version)
        amps = libs[3]+"\n"+m.ti.load_model("TLV9062IDR", models or os.getenv("MULTISIM_MCP_TI_MODELS"))
        for corner in m.CORNERS:
            case, rows = evaluate(p, libs, boards["8"], corner, target, deadline)
            result["ltspice"] = "26.1.1"
            report["cases"].append(case)
            if corner[1] == 27:
                # Replay the ADC's local differential supply, not the LDO output.
                replay = [[x[0], 0., 0., x[1]] for x in rows]
                m.closed.replay(dict(p, kind="rail-sar-v8", cout_uf=2.2), replay, case, amps, ng, deadline)
            del rows
        for corner in CHECKS:
            case, rows = evaluate(p, libs, boards["6"], corner, target, deadline, step=17.5)
            report["controls"].append(case)
            del rows
        case, _ = evaluate(p, libs, boards["8"], CHECKS[-1], target, deadline, near=False)
        report["controls"].append(case)
        m.ti.remaining(deadline)
        summarize(report, result)
    except m.ti.Unverified as exc:
        result["reason"] = str(exc)
    (target/"evidence.json").write_text(json.dumps(dict(report, result=result), indent=2,
                                                   allow_nan=False), encoding="utf8")
    return result
