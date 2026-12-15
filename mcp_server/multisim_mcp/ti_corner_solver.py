"""Fixed DC, AC, output-noise and pulse fixture for locally pinned TI models."""
from __future__ import annotations

import math
from pathlib import Path
import re
import subprocess
import tempfile

from . import ti_dual as ti
from .safety import validate_spice_netlist


def _fixture(c, name, temp, pf, cfg):
    local = dict(c)
    for key in ("rf", "rg"):
        local[key+"_ohm"] *= 1 + (temp-25)*cfg[key+"_ppm_c"]*1e-6
    lo, hi = c["vin_min_v"], c["vin_max_v"]
    net = ti.fixture(local, name).replace("AC 1", f"AC 1 PULSE({lo} {hi} 2u 50n 50n 18u 80u)")
    # Sense before the isolator. All measured voltages are at the load.
    if cfg["isolation_ohm"]:
        net = net.replace("RF out ", "RF drive ").replace("vp 0 out ", "vp 0 drive ")
        net += f"RISO drive out {cfg['isolation_ohm']}\n"
    if pf:
        net += f"CLOAD out 0 {pf}p\n"
    return net + f".temp {temp}\n"


def _driver(lo, hi):
    # All control lines are internal constants except validated numeric bounds.
    # The public general-purpose netlist command whitelist stays unchanged.
    return f"""TI corner
.control
set ngbehavior=psa
source probe.cir
set filetype=ascii
dc VIN {lo} {hi} {(hi-lo)/40}
write dc.raw v(out)
ac dec 24 10 10Meg
write ac.raw v(out)
noise v(out) VIN dec 20 10 100k
setplot noise1
write noise.raw onoise_spectrum
setplot noise2
print onoise_total
tran 20n 40u 0 20n
write tran.raw v(out)
quit
.endc
.end
"""


def _read(root, key, grid=None):
    path = root / (key+".raw")
    if path.stat().st_size > 2_000_000:
        raise ti.Unverified(key+"_trace_oversized")
    raw = ti.parse_raw(str(path))
    column = "onoise_spectrum" if key == "noise" else "v(out)"
    mode = "magnitude" if key == "ac" else "real"
    if raw["columns"][1:] != [column] or raw["value_representation"] != mode:
        raise ti.Unverified(key+"_wrong_trace")
    rows = raw["rows"]
    if not rows or any(not math.isfinite(v) for pair in rows for v in pair):
        raise ti.Unverified(key+"_invalid_trace")
    if grid is not None:
        if len(rows) != len(grid) or any(not math.isclose(pair[0], expected, rel_tol=1e-7, abs_tol=1e-11)
                                         for pair, expected in zip(rows, grid)):
            raise ti.Unverified(key+"_axis")
    elif (rows[0][0] != 0 or abs(rows[-1][0]-40e-6) > 1e-12
          or any(not 0 < b[0]-a[0] <= 20.01e-9 for a, b in zip(rows, rows[1:]))):
        raise ti.Unverified("transient_axis")
    return rows


def noise_rms(rows, total):
    """Check solver integration independently in the power domain."""
    if not math.isfinite(total) or total <= 0 or any(y < 0 for _, y in rows):
        raise ti.Unverified("noise_invalid")
    power = sum((x2-x1)*(a*a+b*b)/2 for (x1, a), (x2, b) in zip(rows, rows[1:]))
    if not math.isclose(math.sqrt(power), total, rel_tol=.01):
        raise ti.Unverified("noise_integral_disagrees")
    return total*1e6


def _collect(root, log, lo, hi, temp):
    if any(x in log for x in ("error", "aborted", "fatal", "timestep too small")):
        raise ti.Unverified("corner_solver_error")
    temps = re.findall(r"analysis at temp =\s*([-\d.]+)", log)
    if len(temps) != 4 or any(abs(float(t)-temp) > 1e-5 for t in temps):
        raise ti.Unverified("temperature_unconfirmed")
    pending = recovered = 0
    for line in log.splitlines():
        if "warning:" in line:
            if "stepping failed" not in line:
                raise ti.Unverified("corner_solver_warning")
            pending += 1
        if "transient op finished successfully" in line and pending:
            recovered += 1
            pending = 0
    if pending:
        raise ti.Unverified("corner_convergence")
    dc = _read(root, "dc", [lo+i*(hi-lo)/40 for i in range(41)])
    ac = _read(root, "ac", [10*10**(i/24) for i in range(145)])
    tran = _read(root, "tran")
    noise = _read(root, "noise", [10*10**(i/20) for i in range(81)])
    total = re.findall(r"(?m)^onoise_total\s*=\s*(\S+)", log)
    if len(total) != 1:
        raise ti.Unverified("noise_total_missing")
    return dict(dc=dc, ac=ac, tran=tran, noise=noise, noise_uv=noise_rms(noise, float(total[0])),
                recovered_operating_points=recovered)


def simulate(executable, deadline, mpn, model, c, temp, pf, cfg):
    net = _fixture(c, ti.MODELS[mpn][0], temp, pf, cfg) + model
    validate_spice_netlist(net)
    lo, hi = c["vin_min_v"], c["vin_max_v"]
    with tempfile.TemporaryDirectory(prefix="eda-ti-") as tmp:
        root = Path(tmp)
        (root/"probe.cir").write_text("* TI dual\n"+net+"\n.end\n", encoding="ascii")
        (root/"driver.cir").write_text(_driver(lo, hi), encoding="ascii")
        try:
            proc = ti._process([str(executable), "-n", "-b", "-o", "run.log", "driver.cir"],
                               root, min(20, ti.remaining(deadline)))
            if proc.returncode:
                raise ti.Unverified("corner_solver_exit")
            log = (root/"run.log").read_text(encoding="utf8", errors="replace").lower()
            data = _collect(root, log, lo, hi, temp)
        except subprocess.TimeoutExpired as exc:
            raise ti.Unverified("timeout") from exc
        except (OSError, ValueError, OverflowError) as exc:
            raise ti.Unverified("corner_trace_unreadable") from exc
        ti.remaining(deadline)
        return data
