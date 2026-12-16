"""Save and reopen a Multisim 14.3 project and check its native 1 kHz waveform."""
import argparse
from bisect import bisect_right
import cmath
import hashlib
import json
import math
from pathlib import Path
from time import perf_counter

from multisim_mcp.com_worker_client import MultisimWorkerProcess, WorkerMultisimClient
from multisim_mcp.multisim_client import Ms14Codec
from multisim_mcp.multisim_compat import parse_multisim_version
from multisim_mcp.native_analog_acceptance import VIN, VOUT
from multisim_mcp.native_project_analysis import analyze_current_project
from multisim_mcp.schematic_builder import build_schematic

FREQUENCY_HZ = 1000.0
RESISTANCE_OHM = 1600.0
CAPACITANCE_F = 100e-9


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sample_at(t, axis, values):
    i = bisect_right(axis, t) - 1
    if i < 0 or i + 1 >= len(axis):
        raise ValueError("Steady-state evaluation window outside the native samples")
    return values[i] + (values[i + 1] - values[i]) * (t - axis[i]) / (axis[i + 1] - axis[i])


def check_waveform(samples):
    # Compare equal-time samples over three complete periods. Multisim may return a nonuniform axis.
    reference = 1 / (1 + 2j * math.pi * FREQUENCY_HZ * RESISTANCE_OHM * CAPACITANCE_F)
    axis = samples["axis"]["values"]
    vin, vout = (samples["signals"][key] for key in (VIN, VOUT))
    count = 600
    vin_phasor = vout_phasor = 0j
    error_squared = 0.0
    for i in range(count):
        t = (3 + 3 * i / count) / FREQUENCY_HZ
        phase = cmath.exp(2j * math.pi * FREQUENCY_HZ * t)
        x, y = sample_at(t, axis, vin), sample_at(t, axis, vout)
        vin_phasor += x * phase.conjugate() * (2j / count)
        vout_phasor += y * phase.conjugate() * (2j / count)
        error_squared += (y - (phase * reference).imag) ** 2
    if abs(vin_phasor) < 0.5:
        raise ValueError("Missing 1 kHz input")
    gain = vout_phasor / vin_phasor
    phase_error = abs(math.degrees(cmath.phase(gain / reference)))
    rms_error = math.sqrt(error_squared / count)
    return {
        "frequency_hz": FREQUENCY_HZ, "native_points": len(axis), "window_s": [0.003, 0.006],
        "input_peak_v": abs(vin_phasor), "output_peak_v": abs(vout_phasor),
        "theory_gain": abs(reference), "gain": abs(gain), "theory_phase_deg": math.degrees(cmath.phase(reference)),
        "phase_deg": math.degrees(cmath.phase(gain)), "gain_relative_error": abs(abs(gain) / abs(reference) - 1),
        "phase_error_deg": phase_error, "output_waveform_rms_error_v": rms_error,
        "limits": {"input_peak_error_v": 0.01, "gain_relative_error": 0.01, "phase_error_deg": 1.0,
                   "output_waveform_rms_error_v": 0.01},
        "pass": abs(abs(vin_phasor) - 1) <= 0.01 and abs(abs(gain) / abs(reference) - 1) <= 0.01
                and phase_error <= 1.0 and rms_error <= 0.01,
    }


def check_pins(report):
    # ReportNetlist prints localized column headings. Physical terminal names are in the last column.
    nets = {}
    for line in report.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.split()
        if len(parts) == 4 and parts[2] in {"V1", "R1", "C1"}:
            pin = (parts[2], parts[3])
            if pin in nets:
                raise ValueError(f"Duplicate terminal {pin}")
            nets[pin] = parts[0]
    expected = {("R1", "1"): "in", ("R1", "2"): "out", ("C1", "1"): "out", ("C1", "2"): "0"}
    if any(nets.get(pin) != net for pin, net in expected.items()):
        raise ValueError(f"Passive pin or ground mismatch in native netlist: {nets}")
    source = {pin[1]: net for pin, net in nets.items() if pin[0] == "V1"}
    if source not in ({"+": "in", "-": "0"}, {"1": "in", "2": "0"}):
        raise ValueError(f"Source polarity mismatch in native netlist: {source}")
    return {f"{ref}.{pin}": net for (ref, pin), net in sorted(nets.items())}


def run(destination):
    start = perf_counter()
    destination.mkdir(parents=True, exist_ok=False)
    source = Path(__file__).with_name("rc-1khz.cir")
    xml = destination / "generated.xml"
    build = build_schematic(source.read_text(encoding="utf-8"), xml, probe_nets=["in", "out"])
    if build["unsupported"] or build["layout_validation"]["status"] != "pass" or len(build["probes"]) != 2:
        raise ValueError("RC components, layout or probes failed schematic preflight")
    generated, saved = destination / "generated.ms14", destination / "rc-1khz.ms14"
    Ms14Codec().encode(str(xml), str(generated))
    worker = MultisimWorkerProcess()
    client = WorkerMultisimClient(worker)
    try:
        runtime = client.connect()
        if parse_multisim_version(str(runtime["version"])) != (14, 3, 0):
            raise RuntimeError(f"This reference was qualified on Multisim 14.3, found {runtime['version']}")
        client.open_circuit(str(generated))
        client.save_circuit(str(saved))
    finally:
        worker.close()
    saved_hash = sha256(saved)
    saved_at = perf_counter()
    worker = MultisimWorkerProcess()
    client = WorkerMultisimClient(worker)
    try:
        reopened = client.open_circuit(str(saved))
        if not Path(reopened["file"]).samefile(saved):
            raise ValueError(f"Wrong reopened project: {reopened['file']}")
        client.get_circuit_image(str(destination / "schematic.png"))
        data = analyze_current_project(client, {"analysis": "tran", "commands": "tran 2u 6m",
                                               "outputs": [VIN, VOUT], "timeout": 60}, destination / "transient")
    finally:
        worker.close()
    pins = check_pins(destination / "transient/native-connectivity.txt")
    metrics = check_waveform(data)
    if sha256(saved) != saved_hash:
        raise RuntimeError("Saved project bytes changed during readback")
    report = {"passed": metrics["pass"], "runtime": runtime, "native_solver": data["execution_backend"],
              "source_sha256": sha256(source), "saved_project": saved.name, "saved_sha256": saved_hash,
              "reopened": reopened, "pins": pins, "waveform_csv": "transient/data.csv",
              "waveform_sha256": sha256(destination / "transient/data.csv"), "measurements": metrics,
              "native_save_seconds": round(saved_at - start, 3), "engineering_seconds": round(perf_counter() - start, 3)}
    (destination / "result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="a new output directory")
    raise SystemExit(run(parser.parse_args().output.resolve()))
