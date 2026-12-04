# EDA compatibility

Use the MCP tool `runtime_status` with optional `backend_requirements` to query the registered adapters. A request can select a backend, exact engine version, host platform, design schema, operation, analysis, and required features. For example:

```json
{"backend_requirements":{"operation":"simulate","analysis":"op","required_platform":"linux","design_schema_version":2,"required_features":["hierarchical-simulation"]}}
```

Read `backend_selection.selected` for the matching profile and its backend ID. Rejections include a diagnostic code and requested/supported values per candidate. Automatic selection preserves the established adapters' priority, in backend ID order. The linear GNUCAP and LTspice adapters have fallback priority. Set `backend_id` to select either directly. Capability matching describes adapter support. Runtime readiness is reported separately. Pass the chosen backend explicitly to `run_spice_netlist`. To pin execution, supply `engine_version` as well. The tool checks the installed solver before starting the analysis.

## PCB revision inputs

`compare_board_revisions` reads board files for BOM, footprint-name and pin-to-net review. The file readers below use the existing installation and require no vendor plug-in. The five executable adapters continue to expose their own platform install and connection commands.

| Input | Execution path | Public example checked | Components / named pins / connected pins / nets |
| --- | --- | --- | --- |
| KiCad PCB, IPC-2581 XML | KiCad 9.0.9 or 10.0.8 native PCB reopen and IPC-D-356 export, or direct IPC-2581 XML | Generated bridge PCB against native IPC-2581 on both releases | 29 / 82 / 82 / 20 |
| Altium Designer PcbDoc | KiCad 10 PCB import, reopen and IPC-D-356 export | HiFive1.B01, U1.21 = GND | 116 / 436 / 367 / 78 |
| EasyEDA Standard PCB JSON | KiCad 10 PCB import, reopen and IPC-D-356 export | ESP32-PICO-D4 smart watch, C18.2 = GND | 70 / 381 / 231 / 55 |
| Siemens PADS ASCII | KiCad 10 PCB import, reopen and IPC-D-356 export | Importer.asc, U17.14 = DGND | 2 / 15 / 3 / 1 |
| Autodesk EAGLE XML board | Direct read of embedded packages, elements and contactrefs | Adafruit MCP4725 QT, injected R1 value change and SDA/SCL swap | 24 / 48 / 42 / 7 |

The three KiCad imports were compared with independently saved native conversions. Some footprints have unnamed mechanical pads. The named-pin count includes disconnected numbered pads. EAGLE validation reads source connectivity directly. Native KiCad reload of the converted Adafruit sample encountered undefined layers. Proprietary-editor save/reopen, physical rule equivalence across editors, EasyEDA Pro, and EAGLE binary input remain outside current coverage. [KiCad CLI](https://docs.kicad.org/10.0/en/cli/cli.html) · [KiCad QA sources, 10.0.8](https://github.com/KiCad/kicad-source-mirror/tree/10.0.8/qa/data/pcbnew/plugins) · [Adafruit board revision](https://github.com/adafruit/Adafruit-MCP4725-PCB/tree/0c89d205fcd7d0a1269a4f57c5cdfa0ce09e54dd) · [Commands and contract format](FUNCTIONAL_BOARDS.md)

To reproduce the public-board check, save the four sources below to one directory using the indicated names. With the project installed, run `python examples/kicad/verify_imports.py inputs output --engine-version 10.0.8`. The script checks the SHA-256 of each source, materializes independent KiCad conversions, verifies the expected nets and BOM fields, and injects the R1/SDA/SCL regression in a copy. [hifive.PcbDoc](https://raw.githubusercontent.com/KiCad/kicad-source-mirror/10.0.8/qa/data/pcbnew/plugins/altium/HiFive/HiFive1.B01.PcbDoc) · [watch.json](https://raw.githubusercontent.com/KiCad/kicad-source-mirror/10.0.8/qa/data/pcbnew/plugins/easyeda/PCB_PCB_ESP32-PICO-D4%20smart%20watch_2023-09-02.json) · [pads.asc](https://raw.githubusercontent.com/KiCad/kicad-source-mirror/10.0.8/qa/data/pcbnew/plugins/pads/Importer.asc) · [adafruit.brd](https://raw.githubusercontent.com/adafruit/Adafruit-MCP4725-PCB/0c89d205fcd7d0a1269a4f57c5cdfa0ce09e54dd/Adafruit%20MCP4725%20QT.brd)

## Version profiles

| Backend | Evidence and scope |
| --- | --- |
| Multisim 14.3 | The Windows adapter supports the command engine and template-based editable schematics. Native symbol coverage depends on the local 14.3 pack. |
| Multisim 14.0 | The reviewed 14.0 profile admits v1 validation and command-engine simulation. ReportNetlist and ReportBOM were denied on the tested installation. Editable round-trip and hierarchical simulation are outside this profile. |
| ngspice | The installed executable supplies its version on explicit version queries. The batch adapter supports v1/v2 designs and OP/DC/AC/transient simulation. |
| KiCad 9.0.9 and 10.0.8 | Editable flat and hierarchical projects, native XML pin readback, ERC, BOM and PDF. Coverage and a runnable MCP request are in [KiCad schematics](KICAD_SCHEMATICS.md). |
| GNUCAP 2017.10.03 | Linux batch OP for structured v1/v2 fixed-value R, L, C, V, I, E, G devices and nested local X instances. The native transcript records the engine version and top-level node voltages. |
| LTspice 24.0.12 and 26.1.1 | Windows batch OP, DC and AC for structured linear R/L/C/V/I/E/G circuits and nested local X instances. Independent sources accept fixed scalars or AC excitation. Native ASCII raw retains complex values and phase. Both versions passed the 33-node OP ladder and the input-filter DC and complex AC comparison with ngspice 47. [Reproduce the comparison](../examples/dual-acquisition/README.md#跨仿真器复算) |
| Other engine versions | An explicit version requires a matching declaration or a successful version probe. |

See [the native compatibility matrix](COMPATIBILITY.md) for version-specific evidence. The discovery envelope stays at version 1. Extension data lives under `metadata.eda_compatibility`, which older decoders can preserve. Existing third-party backends default to design schema 1 and can optionally implement `capabilities_for_version(version)`.

## Looking up a physical part

Call `lookup_component_mapping` with `part_number`, `backend` and `target_version`.
For example, `{"part_number":"74LS74N","backend":"multisim","target_version":"14.3"}`
returns the 7474N section A functional substitute with its ordered logical pins and recorded
open/enumerate evidence. Its native output timing remains unverified. A lookup for 7474N
on ngspice 36, 42 or 47 returns the opt-in behavioral reference, its input and reference pin
orders, and the regression record. On Windows with ngspice 47, the 7474N reference
transient recorded 512 samples over 100 µs. Q started low, its complement started high,
and each showed one rising and one falling edge. Versions 36 and 42 ran the same
fixture in [Linux CI](https://github.com/yxy050208/multisim-mcp/actions/runs/46793312618).
A match describes model identity separately from the
scope of its evidence. Unknown versions and unlisted parts return empty mappings.

## Reading a generated layout

`create_schematic_from_netlist` accepts optional `critical_nets`, for example
`["vin", "n17", "0"]`. The adjacent layout-validation JSON reports these nets even with
probes disabled. It measures polyline length in sheet coordinates and counts foreign-net
segment crossings and endpoint touches separately. Each interaction appears on both
involved nets. Rankings show up to ten nets. Group bounds are [left, top, right, bottom]
over component placement boxes. Expanded devices retain their top-level instance
membership and other devices belong to `(top)`. A cross-group net has routed wires and
pins in multiple groups. Reading these metrics has no effect on the geometry gate.

Automatic placement folds an unbranched string of nine or more resistors connected
between a single ground-referenced voltage source and ground. It follows circuit
connectivity across hierarchical expansion. Explicit placement or orientation requests
retain their existing layout behavior.

In the 68-resistor fixture below, the generic grid had 20 foreign-net crossings.
All 20 involved ground. On the folded drawing there were zero crossings and zero
fallback wires. The longest individual ground wire decreased from 2994 to 1155
sheet units. The two top-level instances each contain 34 resistors. On Multisim 14.3
the saved and reopened drawing passed all 69 component pin checks and the 68-net
topology comparison.

## Hierarchical designs

`run_spice_netlist` and `create_schematic_from_netlist` accept SPICE text or a serialized `CircuitDesign`. The schematic tool applies its existing parser, component mapping, and verification gates to the compiled deck. Schema 1 retains its original JSON representation. Schema 2 describes a structured top level and a nonempty `modules` array. Each module contains a unique name, ordered ports, and scoped components. An instance has kind `X`, an X-prefixed reference, an ordered node list, and the module name in `model`. The compiler emits one SPICE definition per module and preserves internal nodes across repeated instances. Net `0` is global ground. Undefined modules, port-count mismatches, duplicate local names, and recursive dependencies produce errors before solver execution.

The installed package includes one two-level resistor ladder for all four backends. Multisim, ngspice and GNUCAP check 33 DC junction voltages. KiCad reads back every sheet path, component and physical pin from its exported netlist. A loaded sensor bridge additionally measures differential output, input loading and bandwidth across component and wiring faults. [Circuit input](../mcp_server/multisim_mcp/conformance/resistor-ladder.json) · [Run the benchmark and add a backend](EDA_LADDER_CONFORMANCE.md) · [Sensor bridge](../examples/sensor-bridge/README.md)

On the licensed Multisim 14.3 host, the same design produced a 5 V midpoint and a maximum absolute error of 4.0e-14 V across 33 junctions in the command engine. Opening the generated MS14 and exporting its connectivity verified 69 components and 68 non-ground nets. Pin comparison passed for all 69 components. These checks cover this ladder and the local 14.3 template pack.

The amplified sensor bridge adds 13 DC cases on Multisim, ngspice and GNUCAP. Multisim and ngspice also measure the transfer to the ADC input in two AC sweeps. KiCad 9 and 10 check the normal and reversed-input projects against the same circuit, including the 12 terminals of the three voltage-controlled sources. [Amplifier and error-budget benchmark](../examples/sensor-bridge/README.md#三运放前置放大器)
