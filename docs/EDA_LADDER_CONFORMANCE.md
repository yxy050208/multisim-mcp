# Shared EDA resistor-ladder benchmark

Use this benchmark when adding the first supported operation of an EDA backend. All reference adapters receive the same schema-2 `CircuitDesign`. It has a 10 V source and 68 series resistors of 1 kΩ each. The top level connects two 18-port banks, each with 17 instances of a two-resistor cell. Repeated local names exercise hierarchy, pin order and isolation. The input ships with the wheel and source distribution. [Circuit input](../mcp_server/multisim_mcp/conformance/resistor-ladder.json)

| Operation | Native evidence | Acceptance |
| --- | --- | --- |
| DC operating point | One real operating-point sample from the simulator, with original column names and quantity types | Every junction `n1` through `n33` measures `10 × (34 − i) / 34` volts. Each absolute error and each between-solver difference must be at most 5 µV. The midpoint `n17` is 5 V. |
| Schematic connectivity | A netlist exported by the schematic engine from the generated project | Exact membership of 37 sheet paths, 69 component paths, 69 named nets including ground, and 138 physical pin connections. Each cell has a distinct local middle net. |
| Unsupported request | The version-specific capability response from that backend | A request outside the backend profile returns an error code, the rejected requirement and the supported alternatives. |

## Run the reference engines

Install the package and the desired native runtime. Use a fresh output directory per run. Each command exits nonzero if the engine is unavailable or the checks fail. On headless Linux, run the KiCad command under `xvfb-run -a` as in CI. Use `--engine-version` to require an exact installed release.

```sh
python -m multisim_mcp.conformance run multisim ms --engine-version 14.3
python -m multisim_mcp.conformance run ngspice ng
python -m multisim_mcp.conformance run gnucap gc
python -m multisim_mcp.conformance run ltspice lt --engine-version 26.1.1
python -m multisim_mcp.conformance run kicad kc
python -m multisim_mcp.conformance check ms/report.json ng/report.json gc/report.json kc/report.json
```

Each successful run writes `report.json` beside a `native/` directory. To combine runs from different hosts, copy each report together with its referenced native file. The checker verifies the design fingerprint and file digest, re-reads the native artifact, and compares all available solver voltages by node. The JSON result includes the midpoint and maximum error per solver, the largest between-solver difference when comparing solvers, and the verified schematic counts.

The licensed Windows command engine supplies Multisim measurements. Linux CI runs ngspice and GNUCAP on Ubuntu 22.04 and 24.04 and KiCad on the 9 and 10 release lines. The comparison job downloads and rechecks all six native bundles. GNUCAP uses its versioned native text transcript (`gnucap-op`), including signed engineering prefixes. The normalized `result.raw` is also available to existing SPICE analysis tools. KiCad's export also runs ERC and emits a BOM and PDF. The existing KiCad-to-ngspice regression independently checks every non-ground voltage and the source current from the KiCad-exported SPICE deck. [CI workflow](../.github/workflows/ci.yml) · [KiCad tests](../mcp_server/tests/test_kicad_backend.py)

## Add another backend

1. Load the fixture with `multisim_mcp.conformance.load_ladder()`. Pass its `to_dict()` to the new adapter. Record the installed engine version and `design_sha256(design)`. The fingerprint is SHA-256 over the UTF-8 JSON of `design.to_dict()` with sorted keys, compact separators and unescaped Unicode.
2. Implement one operation. A simulator returns `observed.voltages` keyed by circuit node, with each reading shaped like `{"value": 5.0, "unit": "V"}`. Use the quantity type and node identity in the native output. A schematic adapter returns `observed.sheets`, `observed.components` and `observed.nets`. Each net maps to a list of `[absolute_component_path, physical_pin_number_string]` pairs. For example, `/XA/X0/middle` connects `/XA/X0/R1` pin `2` to `/XA/X0/R2` pin `1`. Sheet paths end in a slash, root nets start with a slash, and global ground is `0`.
3. Exercise a real negative request against the same version and schema. Save its `BackendCompatibilityRequest` and returned `BackendDiagnostic` as `unsupported.request` and `unsupported.diagnostic`. The checker recognizes `operation-unsupported`, `analysis-unsupported` and `platform-unsupported`. The reference runs exercise KiCad simulation, ngspice schematic generation, Multisim simulation on Linux and transient analysis on the GNUCAP and LTspice linear adapters.
4. Follow the format of a reference `report.json`. Include `schema_version: 1`, `backend`, `engine_version`, `design_sha256`, `operation` (`op` or `connectivity`), `observed`, `unsupported` and `artifact` with its relative `path`, `format` and `sha256`. A simulator producing SPICE3 ASCII raw files can use `check` immediately. For a different native format, add its parser alongside the reference readers and dispatch it in `check`. The mathematical and pin-level checks in `verify_observation(report)` are common to every adapter.
5. Run `check` on the new bundle alongside the reference bundles. Add a failing regression that perturbs a named voltage or swaps two physical endpoints while retaining the same counts. [Reference readers](../mcp_server/multisim_mcp/conformance/native.py) · [Shared checks](../mcp_server/multisim_mcp/conformance/__init__.py) · [Regression tests](../mcp_server/tests/test_eda_conformance.py)
