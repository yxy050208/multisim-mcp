"""Native alternating-channel acquisition measurements for the OPA2192 / MCP3202 board."""
from bisect import bisect_left
import math
from pathlib import Path
import subprocess

from .board_revisions import save_json
from .bridge_acquisition import TI_MODEL_SHA256, interpolate, run, table
from .bridge_hardware import read_board_netlist, sha256
from .dual_acquisition import PINS, expected_parts
from .native_analog_acceptance import cutoff_frequency

VREF = 3.3
LSB = VREF / 4096
CLOCK = 2e-6
FRAME = 50e-6
CHANNELS = (0, 1, 0, 1)
LOW, HIGH = .25, 3.05
STOP = len(CHANNELS) * FRAME


def spi_schedule(channels=CHANNELS):
    """SPI mode 0. The MCP3202 tracks from the second rising edge after Start for 1.5 clocks."""
    signals = {name: [(0., int(name == "cs"))] for name in ("cs", "clk", "din", "track0", "track1")}
    frames = []

    def set_level(name, when, level):
        points = signals[name]
        if points[-1][1] != level:
            points.extend(((when - .5e-9, points[-1][1]), (when + .5e-9, level)))

    for i, channel in enumerate(channels):
        if channel not in (0, 1):
            raise ValueError("MCP3202 single-ended channel must be 0 or 1")
        base = i * FRAME + 1e-6
        command = bytes((1, 0xA0 | (channel << 6), 0))
        bits = [int(b) for octet in command for b in f"{octet:08b}"]
        set_level("cs", base, 0)
        for j, bit in enumerate(bits):
            edge = base + (j + .5) * CLOCK
            set_level("din", base + j * CLOCK + .1e-6, bit)
            set_level("clk", edge, 1)
            set_level("clk", edge + CLOCK / 2, 0)
        start = base + (bits.index(1) + 2.5) * CLOCK
        end = start + 1.5 * CLOCK
        set_level("track" + str(channel), start, 1)
        set_level("track" + str(channel), end, 0)
        set_level("cs", base + 24 * CLOCK + .2e-6, 1)
        frames.append((channel, base, start, end))
    return signals, frames


def circuit(parts, model, sources, driven=None, fault=False, coupling_pf=2):
    host = parts["J1"].nets
    adc = parts["U2"].nets
    lines = ["Dual SAR board acquisition", f'.include "{model.as_posix()}"', ".temp 25",
             ".options method=gear reltol=1e-4 vntol=1e-8",
             f"V5 {host[0]} {host[1]} 5", f"Vref {host[2]} {host[3]} {VREF}"]
    for i, src in enumerate(sources):
        lines.append(f"Vinput{i} {' '.join(parts[f'J{i+2}'].nets)} DC {src} AC {int(i == driven)}")
    for ref, part in parts.items():
        if ref[0] in "RC":
            value = "47k" if fault and ref in ("R3", "R4") else part.value
            lines.append(" ".join((ref, *part.nets, value)))
    opamp = parts["U1"].nets
    for label, pins in (("A", (3, 2, 8, 4, 1)), ("B", (5, 6, 8, 4, 7))):
        lines.append(" ".join(("X" + label, *(opamp[n-1] for n in pins), "OPAx192")))
    for i in (1, 2):
        lines.append(f"Cpin{i} {adc[i]} {adc[3]} 7p")
    lines.append(f"Ccouple {adc[1]} {adc[2]} {coupling_pf}p")
    return lines


def transient(out, parts, model, exe, name, levels, fault=False):
    adc = parts["U2"].nets
    signals, frames = spi_schedule()
    lines = circuit(parts, model, levels, fault=fault)
    mapping = {"cs": adc[0], "clk": adc[6], "din": adc[4], "track0": "track0", "track1": "track1"}
    for key, points in signals.items():
        pairs = [f"{t:.14g} {level * VREF:g}" for t, level in points]
        lines.append(f"V{key} {mapping[key]} 0 PWL(")
        lines.extend("+ " + " ".join(pairs[i:i+8]) for i in range(0, len(pairs), 8))
        lines.append("+ )")
    lines.extend([f"Chold hold {adc[3]} 20p", ".model adc_switch SW(Ron=1k Roff=1e13 Vt=1.65)",
                  f"S0 {adc[1]} hold track0 0 adc_switch", f"S1 {adc[2]} hold track1 0 adc_switch"])
    dest = out / name
    run(dest, lines, [f"tran 12n {STOP} 0 12n", "wrdata trace.tsv v(hold) "
                      + " ".join(f"v({n})" for n in (adc[0], adc[6], adc[4], "track0", "track1"))], exe)
    times, hold, cs, clk, din, gate0, gate1 = map(list, zip(*table(dest/"trace.tsv", 7)))
    if (times[0] > 12e-9 or times[-1] < STOP-1e-12
            or any(not 0 < b-a < 12.1e-9 for a, b in zip(times, times[1:]))):
        raise ValueError("Incomplete time axis for the MCP3202 frames")
    high = VREF/2
    if any(a > high and b > high for a, b in zip(gate0, gate1)):
        raise ValueError("Overlapping acquisition windows")
    rising = [i for i in range(1, len(times)) if clk[i-1] < high <= clk[i] and cs[i] < high]
    samples = []
    for i, (ch, base, start, end) in enumerate(frames):
        edges = [j for j in rising if base < times[j] < base + 24 * CLOCK]
        bits = "".join("1" if din[j] > high else "0" for j in edges)
        # Independently decode the protocol as observed in the saved analog waveform.
        if len(bits) != 24 or int(bits[:8], 2) != 1 or bits[8:11] != f"1{ch}1":
            raise ValueError(f"Malformed SPI mode-0 command in frame {i}: {bits}")
        gate = (gate0, gate1)[ch]
        if (abs(times[edges[9]]-start) > 12e-9 or interpolate(times, gate, start-2e-9) > high
                or interpolate(times, gate, start+2e-9) < high or interpolate(times, gate, end-2e-9) < high
                or interpolate(times, gate, end+2e-9) > high):
            raise ValueError(f"Wrong sampling aperture for frame {i}")
        measured = interpolate(times, hold, end)
        target = levels[ch]
        error = abs(measured-target)/LSB
        outside = [j for j in range(bisect_left(times, start), bisect_left(times, end)) if abs(hold[j]-target) > LSB/2]
        settled = min(end, times[outside[-1]+1])-start if outside else 0.
        samples.append({"frame": i, "channel": ch, "command_hex": f"{int(bits, 2):06x}", "target_v": target,
                        "sample_v": measured, "error_lsb": error, "settled_us": settled*1e6 if error <= .5 else None})
    return samples


def bandwidth(out, parts, model, exe, driven, coupling_pf=2):
    dest = out / (f"ac-ch{driven}" if coupling_pf == 2 else f"fault-coupling-ch{driven}")
    adc = parts["U2"].nets
    run(dest, circuit(parts, model, (1., 1.), driven, coupling_pf=coupling_pf),
        ["ac dec 40 10 1Meg", f"let direct = mag(v({adc[driven+1]}))",
         f"let coupled = mag(v({adc[2-driven]}))", "wrdata sweep.tsv direct coupled"], exe)
    f, gain, coupled = map(list, zip(*table(dest/"sweep.tsv", 3)))
    if len(f) != 201 or not math.isclose(f[0], 10) or not math.isclose(f[-1], 1e6):
        raise ValueError("Incomplete dual input frequency sweep")
    cutoff = cutoff_frequency(f, [v/gain[0] for v in gain])
    if abs(gain[0]-1) > .005 or abs(cutoff/1591.55-1) > .03:
        raise ValueError(f"Channel {driven} filter response outside target")
    coupling = {str(hz): 20*math.log10(interpolate(f, coupled, hz)/interpolate(f, gain, hz))
                for hz in (1000, 10000)}
    return {"bandwidth_hz": cutoff, "coupling_db": coupling}


def simulate(xml, output, model, exe):
    parts = read_board_netlist(xml, expected_parts(), PINS)
    model = Path(model).resolve()
    if sha256(model) != TI_MODEL_SHA256:
        raise ValueError("Use TI's unmodified OPAx192 Rev F model from SBOM862")
    output.mkdir(parents=True)
    cases = {name: transient(output, parts, model, exe, name, values)
             for name, values in (("low-high", (LOW, HIGH)), ("high-low", (HIGH, LOW)),
                                  ("low-low", (LOW, LOW)), ("high-high", (HIGH, HIGH)))}
    switched = [s for name in ("low-high", "high-low") for s in cases[name][1:]]
    carry = [abs(s["sample_v"]-cases["low-low" if s["target_v"] == LOW else "high-high"][s["frame"]]["sample_v"])/LSB
             for s in switched]
    if any(s["error_lsb"] > .5 for rows in cases.values() for s in rows) or max(carry) > .5:
        raise ValueError("First conversion or previous-channel dependence exceeds half an LSB")
    fault = transient(output, parts, model, exe, "fault-47k", (LOW, HIGH), fault=True)
    if any(s["error_lsb"] <= .5 for s in fault[1:]):
        raise ValueError("The 47k drive-resistor fault was not detected after each channel change")
    ac = [bandwidth(output, parts, model, exe, i) for i in (0, 1)]
    coupling_limit = 20 * math.log10(.5 / 4096)
    extra_coupling = bandwidth(output, parts, model, exe, 0, coupling_pf=2000)
    if (any(level > coupling_limit for path in ac for level in path["coupling_db"].values())
            or max(extra_coupling["coupling_db"].values()) <= coupling_limit):
        raise ValueError("Nominal coupling or 2 nF cross-channel fault did not meet its expected outcome")
    summary = {"window_us": 3., "worst_settled_us": max(s["settled_us"] for s in switched),
               "worst_first_sample_error_lsb": max(s["error_lsb"] for s in switched),
               "worst_previous_channel_effect_lsb": max(carry), "bandwidth_hz": [a["bandwidth_hz"] for a in ac]}
    version = subprocess.run([exe, "-v"], timeout=10, capture_output=True, text=True, errors="replace", check=True).stdout
    result = {"model_sha256": TI_MODEL_SHA256, "netlist_sha256": sha256(xml), "temperature_c": 25,
              "engine": next(s.strip("* ") for s in version.splitlines() if "ngspice-" in s.lower()),
              "stimulus_v": [LOW, HIGH], "switch_ohm": 1000, "hold_pf": 20, "pin_pf": 7,
              "assumed_interchannel_pf": 2, "coupling_limit_db": coupling_limit, "fault_2nf": extra_coupling, "cases": cases, "fault_47k": fault, "ac": ac, "summary": summary,
              "waveform_sha256": {f.relative_to(output).as_posix(): sha256(f) for f in sorted(output.glob("*/*.tsv"))}}
    save_json(output/"measurements.json", result)
    return result
