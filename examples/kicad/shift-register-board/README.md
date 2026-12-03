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

## 16-bit hierarchical board

Open the [16-bit KiCad project](project/registers16.kicad_pro). The root sheet connects the write and read banks with a native `DATA[0..15]` bus. J1 pins 1 through 9 use the assignments above. Pin 10 exposes the low-byte reader's complementary output. The [structured design](../shift-register-bus-16.json) uses a 4.5 V source. The physical fixture takes power and control signals from J1.

| Bank | Serial path | Parallel lanes |
| --- | --- | --- |
| Write | J1.3 → U1 SER, U1 QH′ → U2 SER | U1 QA…QH drive DATA0…7, U2 QA…QH drive DATA8…15 |
| Read | U2 QH′ → U3 SER, U3 QH → U4 SER, U4 QH and its complement → J1.8 and J1.9 | U3 A…H load DATA0…7, U4 A…H load DATA8…15 |

Send bit 15 first. The shared write clock shifts both 595s, and the latch edge publishes both bytes together. Pulse J1.6 low to load both 165s. Read bit 15 before the first rising read clock, then clock toward bit 0. Each IC has a local 100 nF bypass capacitor. On the 206 × 45 mm two-layer reference board, each byte's writer and reader are neighbors so their eight parallel data traces stay within that pair.

Run the board check first. It exports the intact netlist and a second native netlist from a copy of the read sheet with DATA7 and DATA8 exchanged.

```sh
python verify_board.py /tmp/register16-board --width 16
python simulate.py /tmp/register16-board/netlist.xml /tmp/register16-timing \
  --width 16 --swapped-netlist /tmp/register16-board/swapped.xml
```

KiCad 9.0.9 and 10.0.8 each verified 98 pads on 29 nets across the 17 footprints, with clean ERC, DRC and schematic parity. At both model delay settings, Icarus ran 40 writes including walking ones and zeros, alternating words and isolated bits 7 and 8. It checked 39 pre-latch and 40 post-latch serial reads per setting. The crossed lanes produced two pad-net conflicts and a serial mismatch on bit 8 of `0xAAAA`. A cut DATA8 track, a 0.12 mm trace and a 5 ns SER setup interval each failed the corresponding check. GitHub CI attaches the netlists, rule reports, logs and VCDs as `register16-kicad-9.0` and `register16-kicad-10.0`.
