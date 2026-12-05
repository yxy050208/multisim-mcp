# Component coverage

"All Multisim components" is not a finite SPICE checklist: the master database
contains many vendor part numbers, multi-section devices, electromechanical and
power models, interactive controls, digital models, MCU peripherals, and virtual
instruments. The project therefore defines coverage by capability tier.

## Look up a part by backend and version

The installed CLI and MCP tool `lookup_component_mapping` read the same records. The query returns the match type, evidence scope and exact target version. A missing suffix or an unlisted version can change the result. For KiCad, a matching schematic symbol may also supply a footprint and physical pin numbers.

```sh
multisim-mcp capabilities --part-number SN74HC595DWR --backend kicad --target-version 9.0.9 --json
multisim-mcp capabilities --part-number 2N3904 --backend multisim --target-version 14.3 --json
multisim-mcp capabilities --part-number 7474N --backend ngspice --target-version 47 --json
```

The Multisim 14.3 manifest contains 18 mappings, of which 16 have recorded native verification. A query for `74LS74D` returns an unverified functional substitute. The KiCad 9.0.9 and 10.0.8 index includes 12 datasheet-linked part numbers. For example, `SN74HC595DWR` resolves to the DW0016A package while `SN74HC165DBR` resolves to DB0016A. The ngspice entry for `7474N` describes a behavioral reference. New purchasing variants require their own pin and package checks, and model-dependent claims require simulation evidence.

## Current native topology coverage

| Family | Input form | Native topology | Value/model fidelity |
| --- | --- | --- | --- |
| Resistor | `R...` | Verified | Value mapped |
| Capacitor | `C...` | Verified | Value mapped |
| Inductor | `L...` | Verified | Value mapped |
| Three-terminal potentiometer | `POT R5 top tap bottom 50k 25` | Multisim 14.3 native schematic, save/reopen and three physical terminals verified | Resistance and wiper percentage mapped. Two DC operating points verified with a loaded wiper. [Local template](NATIVE_COMPONENT_PROBING.md#三脚电位器) |
| DC voltage source | `V...` | Verified | DC value mapped |
| DC current source | `I...` | Verified | DC value mapped |
| Waveform sources | `V... SIN/PULSE/...`, `I...` | Verified | Source specification retained |
| VCVS/VCCS | `E...` / `G...` | Verified experimental carrier | Linear gain mapped |
| CCCS/CCVS | `F...` / `H...` | Open/export carrier verified; native behavior pending | Control source and linear gain mapped; H output is unverified after reopen |
| Diode | `D...` | Verified | Native 1N4001 family |
| NPN/PNP BJT | `Q...` | Verified | Native 2N3904/2N3906 families |
| Four-terminal NMOS/PMOS | `M...` | Verified | Explicit `.model` and instance parameters embedded; native-alias parameters pending |
| Behavioral source | `B... V=...` / `B... I=...` | Verified experimental carrier | Expression retained |
| Lossless transmission line | `T...` | Verified experimental carrier | Line parameters retained |
| Lossy / uniform RC lines | `O...` / `U...` | Verified experimental carrier | Per-instance LTRA/URC `.model` embedded |
| Coupled inductors | `K... L1 L2 k` | Verified experimental carrier | Coupling and referenced inductors retained |
| Voltage switch | `S...` | Verified experimental carrier | Per-instance `.model` embedded |
| Current-controlled switch | `W...` | Verified experimental carrier | Control source and per-instance `.model` embedded |
| N/P JFET and MESFET | `J...` / `Z...` | Verified experimental carrier | Per-instance `.model` embedded |
| Five-terminal op-amp | `X... OPAMP5` | Verified | Native virtual op-amp |
| Eight-terminal timer macro | `X... TIMER8/LM555CN` | Local-native verified | Licensed user-local LM555CN carrier; ReportNetlist may omit macro body |
| D flip-flop section | `X... DFF8/7474N` | Local-native open/enum substitute | Licensed user-local 7474N A section; functional 74LS74 substitute, not exact 74LS74 evidence; current raw export omits Q/~Q |
| Generic subcircuit | two-to-sixteen-terminal `X...` | Verified experimental carrier | Invocation retained; body remains in experiment netlist |
| NOT / AND / OR / NAND / NOR / XOR / XNOR | `A...` digital aliases | Native preview verified | Open/export and real truth-table transient regression verified |
| JK flip-flop | `A... J K CLK SET RESET Q QBAR JKFF` | Native preview verified | Open/export and real toggle-timing regression verified |
| Four-channel oscilloscope | `XSC... A B C D EXT+ EXT- OSCILLOSCOPE` | Native instrument verified | Front-panel state survives native save; experiment CSV/SVG remains authoritative |
| Function generator | `XFG... + COM - FGEN NAME=VALUE...` | Native instrument verified | Sine/square/triangle settings and command-engine equivalent supported |
| Transformer / potentiometer / relay / crystal | `X... @KIND` | Portable derived topology, 14.3 open/export verified | Standard SPICE RLC/K/S; representative transient/OP/AC regressions |
| Power diode / NMOS / PMOS | `X... @POWER_*` | Portable derived topology, 14.3 open/export verified | Diode/NMOS OP regression; select parameters for the real part |
| D/T flip-flop, four-bit counter/register | `X... @DFF/@TFF/@COUNTER4/@SHIFT_REGISTER4` | Portable digital topology, 14.3 open/export verified | Synthesized from NOT/JK; DFF transient regression; 5 V bridge |
| One-bit ADC/DAC bridge | `X... @ADC1/@DAC1` | Portable mixed-signal topology | Thresholded behavioral model |
| Four-bit ADC/DAC bridge | `X... @ADC4/@DAC4` | Portable model, Multisim 14.3 bridge verified | Four-bit thresholded/binary-weighted behavioral model; higher-resolution device fidelity pending |
| Multimeter / Bode / logic analyzer | completed experiment data | Data-backed instrument | Structured values/edges; missing Bode phase stays unavailable |
| Ground/named nets | `0`, node names | Verified | Complete |
| Multi-board physical connector | explicit `connectors` contract | `HDR1X4` is native-verified on Multisim 14.3; other parts remain mapping-pending | part, board instances, pin signature, direction and ratings are retained; no generic `XSUB2` fallback |

Every opened generated design is exported back through Multisim's native netlist
report. Missing ordinary components make generation fail instead of being reported
as a successful schematic; the local vendor/digital macro carriers additionally
require native component enumeration because Multisim may omit their internal body
from the text report.

## Coverage tiers

1. **Native primitive:** editable Multisim symbol, pins, value/model mapping,
   reverse-netlist verification, and simulation regression.
2. **Native family:** one template plus an explicit model alias/parameter mapper
   covers a vendor/model family.
3. **Generic SPICE/subcircuit:** arbitrary safe netlists simulate correctly and
   receive a generated block symbol when no native database mapping exists.
4. **Interactive/digital/instrument:** event behavior and instrument state require
   dedicated adapters in addition to schematic pins.

The practical release target is complete SPICE primitive coverage plus a generic
subcircuit fallback, followed by high-value Multisim database families. Mirroring
every database SKU in the repository would be brittle and may violate NI/vendor
redistribution terms; templates must remain provenance-tracked.

The four controlled-source types pass native open/export regression. E/G also pass
the current native behavior gate. F/H retain standard E/F/G/H SPICE semantics in
the command engine, but H currently produces an all-zero native COM output after
the saved schematic is reopened, even with a closed control branch; it therefore
remains outside the passing mixed-signal matrix. The generated editor symbols are
temporary carrier shapes rather than the final controlled-source diamonds.

## Next families

- Dedicated artwork for controlled, behavioral, switch, line, and generic symbols.
- Dedicated artwork for the portable transformer, relay, potentiometer, and crystal models.
- Zener/Schottky/LED/SCR/triac and three-terminal MOS variants.
- Multi-bit ADC/DAC models and parameterized-width sequential digital macros.
- Native front-panel multimeter, Bode plotter, probes, and logic analyzer state.
- Generic symbols above sixteen pins and embedded subcircuit bodies.
