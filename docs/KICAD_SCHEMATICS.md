# Editable KiCad schematics

The MCP tool `export_kicad_schematic` converts a structured `CircuitDesign` into a self-contained KiCad project. Schema 1 describes one sheet. Schema 2 adds reusable modules with ordered ports and a separate electrical scope for each instance. Open the `.kicad_pro` alongside its sheet files, project symbol library and `sym-lib-table`.

## Generate a project

Pass these arguments to `export_kicad_schematic` and choose a new output directory.

```json
{
  "output_dir": "kicad-projects/divider",
  "project_name": "divider",
  "design": {
    "schema_version": 1,
    "design_id": "divider",
    "title": "10 V resistor divider",
    "components": [
      {"refdes": "V1", "kind": "V", "nodes": ["vin", "0"], "value": "10"},
      {"refdes": "R1", "kind": "R", "nodes": ["vin", "out"], "value": "1k"},
      {"refdes": "R2", "kind": "R", "nodes": ["out", "0"], "value": "1k"}
    ]
  }
}
```

By default the tool opens the root schematic with `kicad-cli` and returns `payload.native_verified`. The XML export must match every source component, value, library symbol, sheet path, net and physical pin. ERC must cover every sheet instance and report zero findings. The directory contains the native XML netlist, ERC JSON, BOM CSV, PDF preview and `verification.json` with the source paths of all annotated parts. The MCP result includes file sizes and SHA-256 hashes. A completed check with electrical differences returns `success=false` and publishes its reports for diagnosis. A failed native command leaves the requested directory available for retry.

The native XML records the temporary directory where KiCad ran its checks. The editable project uses relative paths for its sheets and symbol library, so its directory can be moved as a unit.

Set `engine_version` to an exact installed release to pin execution. The executable can be selected with `MULTISIM_MCP_KICAD_CLI` or found on `PATH` and in common Windows and macOS installation directories. Set `verify=false` for generation on a machine without KiCad. In this mode `native_verified` is false. `render_pdf` defaults to the value of `verify`. An explicit version or a PDF request requires the executable. [KiCad command-line documentation](https://docs.kicad.org/10.0/en/cli/cli.html)

## Parts and wiring

| Source kind | Source node order | Project symbol and pin numbers |
| --- | --- | --- |
| `R`, `C`, `L` | First, second | R, C, L with pins 1, 2 |
| `V`, `I` | Positive, negative | Independent DC source with pins 1, 2 |
| `E` | Output+, output−, control+, control− | Linear voltage-controlled voltage source with pins 1–4 in SPICE order. KiCad excludes this simulation symbol from the BOM and board. |
| `D` with `model="1N4001GP"` | Anode, cathode | A is 2 and K is 1 in the project symbol. The band identifies the cathode. [Vishay datasheet](https://www.vishay.com/docs/88504/1n4001gp.pdf) |
| `QNPN` with `model="2N3904"` | Collector, base, emitter | C is 3, B is 2 and E is 1 for the documented onsemi package. [onsemi datasheet](https://www.onsemi.com/pdf/datasheet/2n3904-d.pdf) |

The analog primitives above use passive pins by default. `lookup_component_mapping` returns ordered pin roles, physical pin numbers and datasheet links for the named parts. The exporter rejects unsupported models and instance parameters before publication.

## Bridge amplifier and SPI ADC

For the physical bridge frontend, use `kind="IC"` with `model="OPA4192ID"` (14 nodes) or `model="MCP3201-CI/SN"` (8 nodes). Supply nodes in ascending package-pin order. The project-local SOIC packages are `MultisimMCP:D0014A` and `MultisimMCP:SOIC8_SN`. The ADC library identifier uses an underscore in place of the slash. Its schematic value and BOM retain the manufacturer's full ordering code. Both packages were checked against the top-view pin tables and native PCB fabrication export on KiCad 9 and 10. [Routed bridge board and acquisition tests](../examples/sensor-bridge/sar-board/README.md)

Additional order codes support native symbol, pin and footprint readback on KiCad 9.0.9 and 10.0.8.

| Order code | Footprint | Verified use |
| --- | --- | --- |
| OPA4192IDR, MCP3201-BI/SN | D0014A, SOIC8_SN | The routed bridge can select either order code and rerun the AC and acquisition checks. |
| OPA2192ID | D0008A | Dual amplifier, eight pins. The exported pad and signal order follow the TI top view. |
| AD7866BRUZ | RU20 | Dual simultaneous 12-bit SAR. A shared falling CS edge captures VA1 and VB1. Native readback verifies all twenty TSSOP pads. [Routed reference](../examples/simultaneous-acquisition/README.md) |
| MCP3202-CI/SN, MCP3202-BI/SN | SOIC8_SN | Two selectable analog inputs. Pin 5 is DIN and pin 8 is VDD/VREF. A dual-channel front end requires its own connections, ADC transaction and settling tests. |

The analog simulation uses the shared amplifier-family macromodel and an explicit ADC input network. Grade-specific ADC linearity and production spread require additional evidence. [TI OPAx192 datasheet](https://www.ti.com/lit/ds/symlink/opa2192.pdf) · [Microchip MCP3202 datasheet](https://www.microchip.com/content/dam/mchp/documents/APID/ProductDocuments/DataSheets/21034F.pdf) · [Generate a board](FUNCTIONAL_BOARDS.md)

## Shift registers, vector buses and PCB footprints

Pass the [parallel shift-register example](../examples/kicad/shift-register-bus.json) as the `design` argument. For `kind="IC"` the 16 entries in `nodes` follow physical package pins 1 through 16. The exact manufacturer ordering code selects the symbol and package.

| Model | Function | Project footprint | Pad pitch / row spacing | Copper pad |
| --- | --- | --- | --- | --- |
| `SN74HC595DWR` | Serial input, eight three-state parallel outputs | `MultisimMCP:DW0016A`, wide SOIC-16 | 1.27 / 9.30 mm | 2.00 × 0.60 mm [TI pin table and DW land pattern](https://www.ti.com/lit/ds/symlink/sn74hc595.pdf) |
| `SN74HC165DBR` | Eight parallel inputs, serial output | `MultisimMCP:DB0016A`, SSOP-16 | 0.65 / 7.00 mm | 1.85 × 0.45 mm [TI pin table and DB land pattern](https://www.ti.com/lit/ds/symlink/sn74hc165.pdf) |

Put `"kicad_buses": ["DATA[0..7]"]` in the design's `annotations`. Each member must be an existing, case-matched top-level net. Vector declarations support ascending ranges of 2–32 members. Scalar pins on the same side of a symbol or sheet instance can break out onto one vector. KiCad draws member wires, diagonal bus entries and blue bus segments. Facing groups on adjacent symbols are connected directly. An ordinary DC source can declare `"kicad_power_source": true` in its component annotations when it drives both supply rails. The chip symbols declare input, output, three-state and power-input pin types used by ERC.

The project includes `fp-lib-table` and a movable `circuit-footprints.pretty` library. On verified exports, KiCad reads the symbol-to-footprint assignment, resaves the footprint library in a temporary directory and checks pad numbers, coordinates, sizes and copper, paste and mask layers. The BOM includes footprint IDs. Both KiCad 9.0.9 and 10.0.8 verified the example's 52 connected pins, 18 nets and two 16-pad footprints. Replacing the vector name with a mismatched name produced a native ERC bus-membership finding. The [routed board and timing fixture](../examples/kicad/shift-register-board/README.md) replaces the ideal source with a host header and verifies the populated board, schematic parity and digital timing for the two ICs.

For a native vector connection between hierarchical sheets, declare the parent vector and list it under each participating module name. Keep the individual scalar ports in the structured design so connectivity can be checked by physical pin. Each child member must connect to the matching parent lane with the same spelling and range. Export rejects missing lanes, permuted bindings and unknown module names. [16-bit design input](../examples/kicad/shift-register-bus-16.json)

```json
{
  "kicad_buses": ["DATA[0..15]"],
  "kicad_sheet_buses": {
    "WriteBank": ["DATA[0..15]"],
    "ReadBank": ["DATA[0..15]"]
  }
}
```

The exporter writes one vector pin per sheet instance and a hierarchical bus label in each child. The two pairs of ICs break out all 16 data lanes on their respective sheets. The source design has 90 physical pins with its voltage source, and the board has 98 with its ten-pin host header. [Routed 16-bit board and native checks](../examples/kicad/shift-register-board/README.md#16-bit-hierarchical-board)

Neighboring terminals on a shared horizontal run use wires. Other connections use net labels. Module boundaries use sheet pins and hierarchical labels. Internal nets remain local to their instance. Ground `0` is global. The layout uses up to three items per row and selects A5 or A4 where the contents fit. Larger sheets can use a custom size up to 1200 mm per side. Projects are bounded at 1,000 sheet instances, 10,000 expanded parts and 32 hierarchy levels including the root. [KiCad schematic file format](https://dev-docs.kicad.org/en/file-formats/sexpr-schematic/)

## Native verification on Windows

The same input designs ran through KiCad 9.0.9 and 10.0.8. Counts below are per version and include ground. Each version returned zero ERC findings on both designs.

| Source fixture | Sheet files | Sheet instances | Parts | Nets | Pins verified |
| --- | ---: | ---: | ---: | ---: | ---: |
| Two banks of 17 two-resistor cells with an independent 10 V source | 3 | 37 | 69 | 69 | 138 |
| Mixed analog circuit with a diode and a transistor on distinguishable nets | 1 | 1 | 8 | 5 | 17 |

All 34 cell instances retained their own `middle` net. Each KiCad version also exported its own SPICE deck for the resistor ladder. Passing that text directly to `run_spice_netlist` with `backend="ngspice"` and `commands="op"` reproduced all 68 non-ground node voltages on ngspice 47. The largest absolute difference from the analytical divider was `4.0e-14 V`. The source current was `-147.058823529 µA`. This electrical check covers the resistor ladder.

Run `python -m unittest discover -s mcp_server/tests -t mcp_server -p test_kicad_backend.py -v` to reproduce the contracts and locally available native checks. The Linux CI matrix selects KiCad 9.0 and 10.0 independently and installs ngspice for the operating-point regression.
