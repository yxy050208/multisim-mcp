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
| `D` with `model="1N4001GP"` | Anode, cathode | A is 2 and K is 1 in the project symbol. The band identifies the cathode. [Vishay datasheet](https://www.vishay.com/docs/88504/1n4001gp.pdf) |
| `QNPN` with `model="2N3904"` | Collector, base, emitter | C is 3, B is 2 and E is 1 for the documented onsemi package. [onsemi datasheet](https://www.onsemi.com/pdf/datasheet/2n3904-d.pdf) |

Primitive symbols use passive schematic pins. Their ERC result covers schematic connectivity. Footprints, vendor simulation models, pin electrical ratings, buses, arbitrary SPICE text and parameter expressions are outside this export. A device with an unsupported model or parameter produces a diagnostic before publication. `lookup_component_mapping` returns the ordered pin roles, KiCad pin numbers and source links for the two named parts on the recorded versions.

Neighboring terminals on a shared horizontal run use wires. Other connections use net labels. Module boundaries use sheet pins and hierarchical labels. Internal nets remain local to their instance. Ground `0` is global. The layout uses up to three items per row and selects A5 or A4 where the contents fit. Larger sheets can use a custom size up to 1200 mm per side. Projects are bounded at 1,000 sheet instances, 10,000 expanded parts and 32 hierarchy levels including the root. [KiCad schematic file format](https://dev-docs.kicad.org/en/file-formats/sexpr-schematic/)

## Native verification on Windows

The same input designs ran through KiCad 9.0.9 and 10.0.8. Counts below are per version and include ground. Each version returned zero ERC findings on both designs.

| Source fixture | Sheet files | Sheet instances | Parts | Nets | Pins verified |
| --- | ---: | ---: | ---: | ---: | ---: |
| Two banks of 17 two-resistor cells with an independent 10 V source | 3 | 37 | 69 | 69 | 138 |
| Mixed analog circuit with a diode and a transistor on distinguishable nets | 1 | 1 | 8 | 5 | 17 |

All 34 cell instances retained their own `middle` net. Each KiCad version also exported its own SPICE deck for the resistor ladder. Passing that text directly to `run_spice_netlist` with `backend="ngspice"` and `commands="op"` reproduced all 68 non-ground node voltages on ngspice 47. The largest absolute difference from the analytical divider was `4.0e-14 V`. The source current was `-147.058823529 µA`. This electrical check covers the resistor ladder.

Run `python -m unittest discover -s mcp_server/tests -t mcp_server -p test_kicad_backend.py -v` to reproduce the contracts and locally available native checks. The Linux CI matrix selects KiCad 9.0 and 10.0 independently and installs ngspice for the operating-point regression.
