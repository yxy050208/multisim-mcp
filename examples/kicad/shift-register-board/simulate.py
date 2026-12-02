"""Simulate the two ICs wired by physical pin number from KiCad's native XML."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import xml.etree.ElementTree as ET

HERE = Path(__file__).resolve().parent


def fixture(xml, swap_lanes=False):
    doc = ET.parse(xml)
    values = {c.get("ref"): c.findtext("value") for c in doc.findall("components/comp")}
    if (values.get("U1"), values.get("U2")) != ("SN74HC595DWR", "SN74HC165DBR"):
        raise ValueError("expected the 595/165 register pair")
    pins, nets = {}, {}
    for i, net in enumerate(doc.findall("nets/net")):
        wire = f"net_{i}"
        nets[net.get("name")] = wire
        for node in net.findall("node"):
            pins[node.get("ref"), int(node.get("pin"))] = wire

    def pin(ref, n):
        return pins[ref, n]

    def bus(wires):
        return "{" + ", ".join(wires) + "}"

    if swap_lanes:
        pins["U2", 11], pins["U2", 12] = pins["U2", 12], pins["U2", 11]
    for ref in ("U1", "U2"):
        if pin(ref, 8) != pin("J1", 2) or pin(ref, 16) != pin("J1", 1):
            raise ValueError(f"{ref}: supply connection differs from connector")
    lines = ["module fixture #(parameter LIMIT=0)(input serial, sclk, latch, load_n, read_clk,",
             "    output q, qbar, output [7:0] data);", "wire " + ", ".join(nets.values()) + ";"]
    for n, driver in enumerate(("1'b1", "1'b0", "serial", "sclk", "latch", "load_n", "read_clk"), 1):
        lines.append(f"assign {pin('J1', n)} = {driver};")
    lines.append(f"assign q = {pin('J1', 8)}; assign qbar = {pin('J1', 9)};")
    lines.append("assign data = " + bus(nets[f"/DATA{i}"] for i in reversed(range(8))) + ";")
    # Physical IC pinouts, in output H..A and input H..A order.
    parallel_out = bus(pin("U1", n) for n in (7, 6, 5, 4, 3, 2, 1, 15))
    parallel_in = bus(pin("U2", n) for n in (6, 5, 4, 3, 14, 13, 12, 11))
    shift = [pin("U1", n) for n in (14, 11, 12, 10, 13)] + [parallel_out, pin("U1", 9)]
    read = [parallel_in] + [pin("U2", n) for n in (10, 2, 15, 1, 9, 7)]
    lines.extend(["hc595 #(LIMIT) U1(" + ", ".join(shift) + ");",
                  "hc165 #(LIMIT) U2(" + ", ".join(read) + ");", "endmodule"])
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("netlist", type=Path)
    parser.add_argument("output", type=Path, help="new directory for waveforms and reports")
    args = parser.parse_args()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    version = subprocess.check_output(["iverilog", "-V"], stderr=subprocess.DEVNULL, text=True, timeout=15)
    report = {"simulator": version.splitlines()[0], "vcc_V": 4.5, "temperature_C": 25,
              "load_pF": 50, "netlist_sha256": hashlib.sha256(args.netlist.read_bytes()).hexdigest(),
              "corners": {}}
    for label, limit, swapped in (("typical", 0, False), ("maximum", 1, False), ("swapped", 0, True)):
        wiring = out / f"{label}.sv"
        wiring.write_text(fixture(args.netlist, swapped), encoding="utf-8")
        image = out / f"{label}.vvp"
        subprocess.run(["iverilog", "-g2012", "-s", "tb", f"-Ptb.LIMIT={limit}", "-o", image,
                        HERE / "models.sv", wiring, HERE / "tb.sv"], check=True, timeout=30)
        waveform = [] if swapped else [f"+vcd={label}.vcd"]
        result = subprocess.run(["vvp", image, *waveform], cwd=out, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, timeout=60)
        (out / f"{label}.log").write_text(result.stdout, encoding="utf-8")
        if swapped:
            if result.returncode == 0 or "readback mismatch" not in result.stdout:
                raise ValueError(f"missed crossed data pins: {result.stdout}")
            report["swapped_pins_detected"] = True
        else:
            if result.returncode or f"PASS 256 board words, corner={limit}" not in result.stdout:
                raise RuntimeError(result.stdout)
            delays = {name: int(value) for name, value in re.findall(r"DELAY (\S+) (\d+) ns", result.stdout)}
            if len(delays) != 8 or not (out / f"{label}.vcd").stat().st_size:
                raise ValueError("missing path measurements or waveform")
            report["corners"][label] = {"board_words": 256, "measured_delay_ns": delays}
    short = subprocess.run(["vvp", out / "typical.vvp", "+short_setup"], cwd=out,
                           capture_output=True, text=True, timeout=60)
    (out / "short-setup.log").write_text(short.stdout + short.stderr, encoding="utf-8")
    if short.returncode == 0 or "SER setup below 20 ns" not in short.stdout:
        raise ValueError("missed deliberate 5 ns serial setup interval")
    report["short_setup_detected"] = True
    (out / "timing-result.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
