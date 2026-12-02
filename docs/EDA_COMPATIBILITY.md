# EDA compatibility

Use the MCP tool `runtime_status` with optional `backend_requirements` to query the registered adapters. A request can select a backend, exact engine version, host platform, design schema, operation, analysis, and required features. For example:

```json
{"backend_requirements":{"operation":"simulate","analysis":"op","required_platform":"linux","design_schema_version":2,"required_features":["hierarchical-simulation"]}}
```

Read `backend_selection.selected` for the matching profile and its backend ID. Rejections include a diagnostic code and requested/supported values per candidate. The service orders matching profiles by backend ID. Capability matching describes adapter support. Runtime readiness is reported separately. Pass the chosen backend explicitly to `run_spice_netlist`. To pin execution, supply `engine_version` as well. The tool checks the installed solver before starting the analysis.

## Version profiles

| Backend | Evidence and scope |
| --- | --- |
| Multisim 14.3 | The Windows adapter supports the command engine and template-based editable schematics. Native symbol coverage depends on the local 14.3 pack. |
| Multisim 14.0 | The reviewed 14.0 profile admits v1 validation and command-engine simulation. ReportNetlist and ReportBOM were denied on the tested installation. Editable round-trip and hierarchical simulation are outside this profile. |
| ngspice | The installed executable supplies its version on explicit version queries. The batch adapter supports v1/v2 designs and OP/DC/AC/transient simulation. |
| Other engine versions | An explicit version requires a matching declaration or a successful version probe. |

See [the native compatibility matrix](COMPATIBILITY.md) for version-specific evidence. The discovery envelope stays at version 1. Extension data lives under `metadata.eda_compatibility`, which older decoders can preserve. Existing third-party backends default to design schema 1 and can optionally implement `capabilities_for_version(version)`.

## Hierarchical designs

`run_spice_netlist` and `create_schematic_from_netlist` accept SPICE text or a serialized `CircuitDesign`. The schematic tool applies its existing parser, component mapping, and verification gates to the compiled deck. Schema 1 retains its original JSON representation. Schema 2 describes a structured top level and a nonempty `modules` array. Each module contains a unique name, ordered ports, and scoped components. An instance has kind `X`, an X-prefixed reference, an ordered node list, and the module name in `model`. The compiler emits one SPICE definition per module and preserves internal nodes across repeated instances. Net `0` is global ground. Undefined modules, port-count mismatches, duplicate local names, and recursive dependencies produce errors before solver execution.

The public [hierarchical ladder fixture](../mcp_server/tests/test_hierarchical_design.py) creates a two-level design with two 18-pin banks and 34 two-resistor cells. For a 10 V input, node `n17` is 5 V and node `ni` is `10 * (34-i)/34` volts. The [solver regression](../mcp_server/tests/test_real_ngspice.py) checks all 33 internal junction voltages from the raw file on two Linux distributions. Hierarchical simulation and editable schematic generation have distinct acceptance criteria. Unsupported native symbols, vendor device models, and per-instance parameter overrides require separate adapters or extensions.

On the licensed Multisim 14.3 host, the same design produced a 5 V midpoint and a maximum absolute error of 4.0e-14 V across 33 junctions in the command engine. Opening the generated MS14 and exporting its connectivity verified 69 components and 68 non-ground nets. Pin comparison passed for all 69 components. These checks cover this ladder and the local 14.3 template pack.
