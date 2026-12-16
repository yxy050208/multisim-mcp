"""Fixed, local TI power/signal fixture plus the MCP3202 sample-and-hold equivalent."""
from __future__ import annotations

import hashlib
import math
import re
import subprocess
import tempfile
import zipfile
from pathlib import Path

from . import ti_dual as ti
from .safety import validate_spice_netlist

# Subcircuit terminals, not physical package pad numbers.
MODELS = {
    "TLV75533PDBVR": ("sbvm831", "TLV75533P_TRANS.lib",
                      "965b1877f574dab28e6e0a3ee9098a75325cf104ddf7cd103fc6307c2a918d34",
                      "TLV75533P_TRANS EN GND VIN VOUT NC"),
    "TLV73333PDBVR": ("sbvm471", "tlv73333p_trans.lib",
                      "b9d999b20db395a4f2c16a2a49bf7ee120f14fad3602f17af63a62a971221838",
                      "TLV73333P_TRANS EN IN OUT GND"),
    "CSD13380F3": ("slpm241a", "CSD13380F3.LIB",
                   "9b01ecfbf81da8d377b9a383935c1058f1b3bef01da8ccff407195b8ab01a7ae",
                   "CSD13380F3 1 2 3"),
}
REGULATORS = {
    "TLV75533PDBVR": "vin 0 vin rail nc TLV75533P_TRANS",
    "TLV73333PDBVR": "vin vin rail 0 TLV73333P_TRANS",
}
COLUMNS = ["time", "v(rail)", "v(pin)", "v(h)", "v(drain)", "i(vd)", "v(g)", "i(vg)"]


def library(part, root):
    doc, name, digest, header = MODELS[part]
    if not root:
        raise ti.Unverified("power_models_missing")
    archive = Path(root).expanduser() / (doc+".zip")
    try:
        if archive.stat().st_size > 1_000_000:
            raise ti.Unverified("model_archive_oversized")
        with zipfile.ZipFile(archive) as z, z.open(name) as stream:
            data = stream.read(65537)
    except (OSError, KeyError, RuntimeError, zipfile.BadZipFile) as exc:
        raise ti.Unverified(doc+"_unavailable") from exc
    if hashlib.sha256(data).hexdigest() != digest:
        raise ti.Unverified(doc+"_digest_mismatch")
    text = data.decode("cp1252")
    if not any(" ".join(line.split()) == ".SUBCKT "+header for line in text.splitlines()):
        raise ti.Unverified(doc+"_terminals")
    if part == "CSD13380F3":
        # PSpice accepts space-separated PARAM declarations. ngspice requires '='.
        text, count = re.subn(r"(?im)^(\.param[ \t]+\w+)[ \t]+(?=[{.0-9-])", r"\1=", text)
        if count != 8:
            raise ti.Unverified("fet_parameter_format")
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("*"))


def acquisition(project):
    # Track opens/closes at the midpoint of each 1 ns control edge.
    start = 2.0 + project["delay_us"]
    return start, start + 1500/project["clock_khz"]


POWER_COLUMNS = [*COLUMNS, "v(vin)", "i(vsen)", "i(vs)"]
START_COLUMNS = ["time", "v(vin)", "v(rail)", "i(vsen)", "i(vs)"]


def supply(project, *, startup=False):
    if "power" not in project:
        return f"Vin vin 0 5\nXld {REGULATORS[project['regulator']]}"
    power = project["power"]
    volts = project["source_v"]
    drive = f"PWL(0 0 1u 0 {1+power['ramp_us']}u {volts})" if startup else str(volts)
    return f"""Vs src 0 {drive}
Rsrc src vin {power['source_ohm']}
Cin vin 0 1u
Xld vin vin out 0 TLV73333P_TRANS
Vsen out rail 0"""


def fixture(project, preload):
    start, end = acquisition(project)
    track = ("0" if preload is None else
             f"PULSE(0 1 {start-.0005}u 1n 1n {end-start-.001}u 80u)")
    pre = "rail" if preload == "high" else "0"
    return f"""{supply(project)}
Cout rail 0 {project['cout_uf']}u
Rbase rail 0 330
Vcmd cmd 0 PULSE(0 3.3 2u 20n 20n 8u 100u)
Rgk cmd gs 47
Vg gs g 0
Rload rail load {project['load_ohm']}
Vd load drain 0
X1 drain g 0 CSD13380F3
Vsig pos 0 {project['input_v']}
Xamp pos inv rail 0 drive TLV9062
R1 drive inv 30000
R2 inv 0 10000
Riso drive pin {project['isolation_ohm']}
Rl pin 0 100000
Cpin pin 0 7p
Cext pin 0 {project['load_pf']}p
Vpre pre 0 PULSE(1 0 1.5u 1n 1n 60u 100u)
Spre h {pre} pre 0 SWp
.model SWp SW(Ron=10 Roff=1e13 Vt=.5)
Vtrack track 0 {track}
Strack pin h track 0 SWt
.model SWt SW(Ron=1000 Roff=1e13 Vt=.5)
Ch h 0 20p
.temp 27
.options reltol=1e-3
"""


def startup(exe, deadline, project, model, *, fine=False):
    # 300 ohms represents the 330-ohm base plus a 1 mA load at 3.3 V.
    net = f"""{supply(project, startup=True)}
Cout rail 0 {project['cout_uf']}u
Ridle rail 0 300
.temp 27
.options reltol=1e-3
{model}"""
    return _transient(exe, deadline, net, START_COLUMNS, .125 if fine else .25, 2000)


def simulate(exe, deadline, project, models, preload, *, fine=False):
    net = fixture(project, preload) + "\n".join(models)
    columns = POWER_COLUMNS if "power" in project else COLUMNS
    return _transient(exe, deadline, net, columns, .0025 if fine else .005, 30)


def _transient(exe, deadline, net, columns, step_us, stop_us, *, temperature=27):
    if temperature not in (-40, 0, 27, 65, 85):
        raise ValueError("Unsupported ADC temperature")
    validate_spice_netlist(net)
    step = f"{step_us*1000:g}n"
    driver = f"""Rail/SAR
.control
set num_threads=1
set ngbehavior=psa
source fixture.cir
set filetype=ascii
tran {step} {stop_us}u 0 {step}
write result.raw {" ".join(columns[1:])}
quit
.endc
.end
"""
    with tempfile.TemporaryDirectory(prefix="eda-rail-") as tmp:
        root = Path(tmp)
        (root/"fixture.cir").write_text("* rail/SAR\n"+net+"\n.end\n", encoding="ascii")
        (root/"driver.cir").write_text(driver, encoding="ascii")
        try:
            proc = ti._process([str(exe), "-n", "-b", "-o", "run.log", "driver.cir"], root,
                               min(40, ti.remaining(deadline)), single_thread=True)
            log = (root/"run.log").read_text(encoding="utf8", errors="replace").lower()
            if (proc.returncode or any(x in log for x in ("error", "fatal", "aborted", "warning:", "timestep too small"))
                    or f"analysis at temp = {temperature:.6f}" not in log):
                raise ti.Unverified("rail_solver_error")
            path = root/"result.raw"
            if path.stat().st_size > 8_000_000:
                raise ti.Unverified("trace_oversized")
            raw = ti.parse_raw(str(path))
        except subprocess.TimeoutExpired as exc:
            raise ti.Unverified("timeout") from exc
        except (ValueError, OSError, OverflowError) as exc:
            raise ti.Unverified("rail_trace_unreadable") from exc
    if raw["columns"] != columns or raw["value_representation"] != "real":
        raise ti.Unverified("wrong_trace")
    rows = raw["rows"]
    for row in rows:
        row[0] *= 1e6
    validate_trace(rows, step_us, columns, stop_us)
    ti.remaining(deadline)
    return rows


def validate_trace(rows, step, columns=COLUMNS, stop_us=30):
    if (not rows or any(len(row) != len(columns) or not all(map(math.isfinite, row)) for row in rows)
            or rows[0][0] != 0 or abs(rows[-1][0]-stop_us) > 1e-7
            or any(not 0 < b[0]-a[0] <= step*1.001 for a, b in zip(rows, rows[1:]))):
        raise ti.Unverified("rail_trace_axis_or_value")
    if columns != START_COLUMNS and any(not 2.7 <= row[1] <= 3.6 for row in rows):
        raise ti.Unverified("rail_outside_fixture_range")
