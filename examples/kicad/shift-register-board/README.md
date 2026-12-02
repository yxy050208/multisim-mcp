# Shift-register board and timing fixture

Open `project/registers.kicad_pro` in KiCad 9 or 10. The two-layer board carries an SN74HC595DWR (U1), an SN74HC165DBR (U2), seven 10 kΩ resistors, two 100 nF bypass capacitors and a nine-pin host header. The IC land patterns, header, passives and symbols travel with the project. The 133 × 41 mm layout uses 0.22 mm tracks, 0.65 mm vias with 0.30 mm drills, and breakout tracks on both copper layers. The project specifies 0.20 mm minimum trace width and clearance.

The header replaces the ideal voltage source in the [source bus example](../shift-register-bus.json). The native netlist check compares all 59 physical pin connections across 18 nets, including the two ICs' power and control straps.

| J1 pin | Signal | Function at the host |
| --- | --- | --- |
| 1, 2 | VCC, GND | Apply supply and common ground |
| 3 | serial | Drive U1 SER, most significant bit first |
| 4 | sclk | Shift U1 on the rising edge |
| 5 | latch | Copy U1 shift stages to DATA[7:0] on the rising edge |
| 6 | load | Drive low to parallel-load U2, then high to shift |
| 7 | rclk | Shift U2 on the rising edge |
| 8, 9 | q, qbar | Read U2 QH and its complement |

## Reproduce the checks

Use Python 3.10+, a KiCad 9.0 or 10.0 CLI, and Icarus Verilog (`iverilog` and `vvp`). Run these commands from this directory with two new output directories.

```sh
python verify_board.py /tmp/register-board
python simulate.py /tmp/register-board/netlist.xml /tmp/register-timing
```

On a headless Linux host use `xvfb-run -a python verify_board.py /tmp/register-board`. Select a particular KiCad installation with `--kicad-cli`. The verifier works on a temporary project copy and writes ERC, PCB DRC, schematic parity and fault-injection results to the output directory. It requires a clean native report including warnings. Cutting a DATA0 track must produce an open, and reducing it to 0.12 mm must trigger a width violation.

## Timing coverage

The simulator connects the models by package pin number from the native XML and drives J1. For each delay setting it writes every byte from 0x00 to 0xFF, checks the previous latch contents during shifting, samples all eight parallel lines, reads eight serial bits and their complements, and clocks the cascade input through U2. Burst clocks have a 100 ns period. Two additional chip instances expose the strapped controls for asynchronous clear, three-state output and clock-inhibit tests.

The behavioral models use the typical and 25 °C maximum propagation delays specified at 4.5 V and 50 pF. The bench measures eight model transitions, checks selected host setup, hold and pulse-width constraints, and emits a VCD per setting. Swapping U2 inputs A and B must fail readback. Reducing U1 SER setup to 5 ns must fail the 20 ns timing check. The supply and load select digital model parameters. The simulation excludes analog edge shape, PCB parasitics and temperature sweep. Fabrication and hardware measurements remain separate.

| Model path | Typical (ns) | Maximum at 25 °C (ns) |
| --- | ---: | ---: |
| 595 SRCLK → QH′ | 17 | 32 |
| 595 RCLK → parallel outputs | 17 | 30 |
| 595 SRCLR → QH′ | 18 | 35 |
| 595 OE → enable / disable | 15 / 23 | 30 / 40 |
| 165 SH/LD → QH | 20 | 30 |
| 165 H → QH, CLK → QH | 15 | 30 |

Delay and stimulus constraints follow TI's switching characteristics and timing requirements. [SN74HC595, sections 6.6–6.7](https://www.ti.com/lit/gpn/sn74hc595) · [SN74HC165, sections 6.8 and 6.11](https://www.ti.com/lit/ds/symlink/sn74hc165.pdf)
