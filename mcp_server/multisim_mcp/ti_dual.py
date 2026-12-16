"""Local, digest-pinned TI dual op-amp fixtures for ngspice. No model redistribution."""
from __future__ import annotations

import hashlib
import math
import os
from pathlib import Path
import subprocess
import tempfile
import time
import zipfile

from .ngspice_backend import prepare_ngspice_deck, probe_ngspice, resolve_ngspice_executable
from .spice_provenance import parse_solver_version
from .spice_raw import parse_raw


# TI provides one section per macro: IN+, IN-, VCC, VEE, OUT.
MODELS = {
    "TLV9002IDR": ("TLV9002", "sbomal2d", "8d482d075395aa6d995354f6289f819120ba66126c88c23fb1113b8c14a81b18"),
    "TLV9062IDR": ("TLV9062", "sbomag1e", "94f6ec5479e928f03403c107df2b67c46a780cc541a2eac5c5e5e923230e2b90"),
}
PADS = (("3", "2", "8", "4", "1"), ("5", "6", "8", "4", "7"))
DC_POINTS = 41
AC_POINTS = 145


class Unverified(Exception):
    """Missing evidence. A solver failure is never a failed electrical measurement."""


def load_model(mpn, root):
    name, doc, expected = MODELS[mpn]
    if not root:
        raise Unverified("model_directory_missing")
    base = Path(root).expanduser()
    archive = base / (doc + ".zip")
    try:
        if archive.is_file():
            if archive.stat().st_size > 2_000_000:
                raise Unverified("model_archive_oversized")
            with zipfile.ZipFile(archive) as z:
                with z.open(name.lower() + ".lib") as stream:
                    data = stream.read(65537)
        else:
            with (base / (name.lower() + ".lib")).open("rb") as stream:
                data = stream.read(65537)
    except (OSError, KeyError, RuntimeError, zipfile.BadZipFile) as exc:
        raise Unverified("model_unavailable") from exc
    if hashlib.sha256(data).hexdigest() != expected:
        raise Unverified("model_digest_mismatch")
    text = data.decode("ascii")
    if f".subckt {name} IN+ IN- VCC VEE OUT" not in text.splitlines():
        raise Unverified("model_pin_order")
    # Rename the '+' in one private identifier, including all its references,
    # so the ordinary netlist validator remains unchanged.
    return text.replace("VCCS_LIM_CLAW+_0", "VCCS_LIM_CLAWPLUS_0")


def remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise Unverified("timeout")
    return left


def _process(argv, cwd, timeout, *, single_thread=False):
    # Some distributions set eight threads in spinit. Keep tiny transient
    # fixtures from spinning up a worker pool, without touching the host.
    env = (dict(os.environ, OMP_THREAD_LIMIT="1", OMP_NUM_THREADS="1",
                OMP_WAIT_POLICY="PASSIVE", KMP_BLOCKTIME="0") if single_thread else None)
    return subprocess.run(argv, cwd=cwd, timeout=timeout, check=False, shell=False, env=env,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, encoding="utf8", errors="replace",
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def solver(deadline, required):
    executable = resolve_ngspice_executable(required=False)
    if not executable:
        raise Unverified("missing_ngspice")
    probe = probe_ngspice(executable, timeout=min(5, remaining(deadline)), process_runner=_process)
    version, _ = parse_solver_version("ngspice", probe.get("version"))
    if not probe["available"] or not version or (required is not None and required != version):
        raise Unverified("ngspice_version")
    return executable, version


def fixture(c, name):
    bias = (c["vin_min_v"] + c["vin_max_v"]) / 2
    nets = {"1": "out", "2": "inv", "3": "inp", "4": "0",
            "5": "mid", "6": "spare", "7": "spare", "8": "vp"}
    a, b = (" ".join(nets[pad] for pad in pins) for pins in PADS)
    return (f"VDD vp 0 {c['vdd_v']}\nVIN inp 0 DC {bias} AC 1\n"
            f"RF out inv {c['rf_ohm']}\nRG inv 0 {c['rg_ohm']}\nRL out 0 {c['load_ohm']}\n"
            f"VMID mid 0 {c['vdd_v']/5}\nXU1A {a} {name}\nXU1B {b} {name}\n")


def _sweep(executable, deadline, net, command, kind):
    deck, _ = prepare_ngspice_deck(net, command)
    # Two fixed filenames inside a fresh directory. Never source caller paths,
    # model URLs or control scripts. PSA is selected before parsing the model.
    driver = "TI fixture\n.control\nset ngbehavior=psa\nsource probe.cir\nquit\n.endc\n.end\n"
    with tempfile.TemporaryDirectory(prefix="eda-dual-") as scratch:
        root = Path(scratch)
        (root / "driver.cir").write_text(driver, encoding="ascii")
        (root / "probe.cir").write_text(deck.replace("write result.raw all", "write result.raw v(out)"),
                                        encoding="ascii")
        try:
            proc = _process([str(executable), "-n", "-b", "-o", "run.log", "driver.cir"],
                            root, remaining(deadline))
            log = (root / "run.log").read_text(encoding="utf8", errors="replace").lower()
            if proc.returncode or any(token in log for token in ("error", "aborted", "fatal", "timestep too small")):
                raise Unverified(kind + "_solver_error")
            warnings = [line for line in log.splitlines() if "warning:" in line]
            if warnings and ("transient op finished successfully" not in log or
                             any("stepping failed" not in line for line in warnings)):
                raise Unverified(kind + "_solver_warning")
            raw = parse_raw(str(root / "result.raw"))
        except subprocess.TimeoutExpired as exc:
            raise Unverified("timeout") from exc
        except (ValueError, OSError) as exc:
            raise Unverified(kind + "_missing_waveform") from exc
    if raw["columns"][1:] != ["v(out)"] or raw["value_representation"] != ("real" if kind == "dc" else "magnitude"):
        raise Unverified(kind + "_unexpected_output")
    remaining(deadline)
    return raw["rows"], bool(warnings)


def measure(executable, deadline, mpn, model, circuit):
    net = fixture(circuit, MODELS[mpn][0]) + model
    lo, hi = circuit["vin_min_v"], circuit["vin_max_v"]
    step = (hi-lo)/(DC_POINTS-1)
    dc, dc_recovered = _sweep(executable, deadline, net, f"dc VIN {lo} {hi} {step}", "dc")
    ac, ac_recovered = _sweep(executable, deadline, net, "ac dec 24 10 10Meg", "ac")
    for points, axis in [(dc, [lo+i*step for i in range(DC_POINTS)]),
                         (ac, [10*10**(i/24) for i in range(AC_POINTS)])]:
        if len(points) != len(axis) or any(
            not math.isclose(x, expected, rel_tol=1e-7, abs_tol=1e-10) or not math.isfinite(y)
            for (x, y), expected in zip(points, axis)
        ):
            raise Unverified("waveform_axis_or_value")
    return dc, ac, [key for key, flag in (("dc", dc_recovered), ("ac", ac_recovered)) if flag]
