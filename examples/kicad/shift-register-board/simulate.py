"""Simulate the 8- or 16-bit board wired by physical pin from KiCad's native XML."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import xml.etree.ElementTree as ET

HERE = Path(__file__).resolve().parent


def fixture(xml, swap_lanes=False, width=8):
    doc = ET.parse(xml)
    values = {c.get("ref"): c.findtext("value") for c in doc.findall("components/comp")}
    writers, readers = (("U1",), ("U2",)) if width == 8 else (("U1", "U2"), ("U3", "U4"))
    chips = {**dict.fromkeys(writers, "SN74HC595DWR"), **dict.fromkeys(readers, "SN74HC165DBR")}
    if {ref: value for ref, value in values.items() if ref.startswith("U")} != chips:
        raise ValueError(f"expected the {width}-bit 595/165 register population")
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
    for ref in chips:
        if pin(ref, 8) != pin("J1", 2) or pin(ref, 16) != pin("J1", 1):
            raise ValueError(f"{ref}: supply connection differs from connector")
    lines = ["module fixture #(parameter LIMIT=0)(input serial, sclk, latch, load_n, read_clk,",
             f"    output q, qbar, output [{width-1}:0] data, output low_qbar);",
             "wire " + ", ".join(nets.values()) + ";"]
    for n, driver in enumerate(("1'b1", "1'b0", "serial", "sclk", "latch", "load_n", "read_clk"), 1):
        lines.append(f"assign {pin('J1', n)} = {driver};")
    lines.append(f"assign q = {pin('J1', 8)}; assign qbar = {pin('J1', 9)};")
    low_qbar = pin("J1", 10) if width == 16 else "1'bz"
    lines.append(f"assign low_qbar = {low_qbar};")
    lines.append("assign data = " + bus(nets[f"/DATA{i}"] for i in reversed(range(width))) + ";")
    # Package pin numbers in H..A order. All cascades come from the native nets.
    for ref in writers:
        parallel = bus(pin(ref, n) for n in (7, 6, 5, 4, 3, 2, 1, 15))
        ports = [pin(ref, n) for n in (14, 11, 12, 10, 13)] + [parallel, pin(ref, 9)]
        lines.append(f"hc595 #(LIMIT) {ref}(" + ", ".join(ports) + ");")
    for ref in readers:
        parallel = bus(pin(ref, n) for n in (6, 5, 4, 3, 14, 13, 12, 11))
        ports = [parallel] + [pin(ref, n) for n in (10, 2, 15, 1, 9, 7)]
        lines.append(f"hc165 #(LIMIT) {ref}(" + ", ".join(ports) + ");")
    lines.append("endmodule")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("netlist", type=Path)
    parser.add_argument("output", type=Path, help="new directory for waveforms and reports")
    parser.add_argument("--width", type=int, choices=(8, 16), default=8)
    parser.add_argument("--swapped-netlist", type=Path,
                        help="native XML exported after swapping the two read-bank lanes on the 16-bit schematic")
    args = parser.parse_args()
    if (args.width == 16) != (args.swapped_netlist is not None):
        parser.error("use --width 16 and --swapped-netlist from verify_board.py together")
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    version = subprocess.check_output(["iverilog", "-V"], stderr=subprocess.DEVNULL, text=True, timeout=15)
    report = {"width": args.width, "simulator": version.splitlines()[0], "vcc_V": 4.5, "temperature_C": 25,
              "load_pF": 50, "netlist_sha256": hashlib.sha256(args.netlist.read_bytes()).hexdigest(),
              "corners": {}}
    words = 256 if args.width == 8 else 40
    for label, limit, swapped in (("typical", 0, False), ("maximum", 1, False), ("swapped", 0, True)):
        wiring = out / f"{label}.sv"
        netlist = args.swapped_netlist if swapped and args.width == 16 else args.netlist
        wiring.write_text(fixture(netlist, swap_lanes=swapped and args.width == 8, width=args.width),
                          encoding="utf-8")
        image = out / f"{label}.vvp"
        subprocess.run(["iverilog", "-g2012", "-s", "tb", f"-Ptb.LIMIT={limit}", f"-Ptb.WIDTH={args.width}", "-o", image,
                        HERE / "models.sv", wiring, HERE / "tb.sv"], check=True, timeout=30)
        waveform = [] if swapped else [f"+vcd={label}.vcd"]
        result = subprocess.run(["vvp", image, *waveform], cwd=out, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, timeout=60)
        (out / f"{label}.log").write_text(result.stdout, encoding="utf-8")
        if swapped:
            if result.returncode == 0 or "readback mismatch" not in result.stdout:
                raise ValueError(f"missed crossed data pins: {result.stdout}")
            if args.width == 16:
                fault = re.search(r"readback mismatch word=([0-9a-f]+) bit=(7|8)\b", result.stdout)
                if not fault:
                    raise ValueError(f"expected a byte-boundary serial readback failure: {result.stdout}")
                report["swapped_readback"] = {"word_hex": fault[1], "bit": int(fault[2]),
                                               "netlist_sha256": hashlib.sha256(netlist.read_bytes()).hexdigest()}
            report["swapped_pins_detected"] = True
        else:
            if result.returncode or f"PASS {words} board words, corner={limit}" not in result.stdout:
                raise RuntimeError(result.stdout)
            delays = {name: int(value) for name, value in re.findall(r"DELAY (\S+) (\d+) ns", result.stdout)}
            if len(delays) != 8 or not (out / f"{label}.vcd").stat().st_size:
                raise ValueError("missing path measurements or waveform")
            report["corners"][label] = {"board_words": words, "measured_delay_ns": delays}
            if args.width == 16:
                if f"READS before={words-1} after={words}" not in result.stdout:
                    raise ValueError("missing pre- or post-latch serial readbacks")
                report["corners"][label].update(reads_before_latch=words-1, reads_after_latch=words)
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
