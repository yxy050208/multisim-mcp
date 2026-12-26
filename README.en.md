# EDA-mcp

[![Glama MCP server score](https://glama.ai/mcp/servers/yxy050208/multisim-mcp/badges/score.svg)](https://glama.ai/mcp/servers/yxy050208/multisim-mcp)
[![DeepSeek Harness npm bundle](https://img.shields.io/npm/v/multisim-mcp-dsh-plugin.svg?label=dsh%20plugin)](https://www.npmjs.com/package/multisim-mcp-dsh-plugin)

[中文](README.md) | [English (current)](README.en.md)

Multi-platform circuit design, simulation and board revision review. Generate editable Multisim circuits, verify KiCad boards or locate ERC findings in original EasyEDA Pro reports. The package and CLI use the established name `multisim-mcp`. [Platform capabilities](docs/EDA_INSTALL.md)

The development checkout supports [offline BOM screening](docs/PART_SOURCING.md) with a [five-family example](examples/sourcing-v1.json). [Verify dual op-amp substitutions with TI models](docs/DUAL_OPAMP_VERIFICATION.md). [Check load steps, switching energy and ADC acquisition](docs/RAIL_SAR.md). [Calibrate ADC codes and select an RC network and clock](docs/SAR_CALIBRATION.md).

[Check startup inrush, supply headroom and power dissipation](docs/POWER_RELIABILITY.md).

[Capacitive load, step response, noise and thermal checks](docs/TI_MULTI_CONDITION.md) · [LDO, MOSFET and ADC example](examples/part-operating.json)

[Connect Qwen Code, Claude Code, Grok, WorkBuddy, Hunyuan and CC Switch](docs/MULTI_CLIENT_INSTALL.md)

## Install for your EDA platform

From a source checkout, run `python install.py` for the universal connection. Use `python install.py lceda-pro` for EasyEDA Pro, or select `kicad`, `multisim`, `ngspice`, `gnucap` or `ltspice`. To set up two connections, run `python install.py kicad ngspice --client codex` and add the printed snippets to your MCP client. Each connection uses your existing EDA installation. [Platform setup](docs/EDA_INSTALL.md) · [First run with a 1 kHz Multisim circuit or an EasyEDA Pro board revision](examples/first-use/README.md)

EDA-mcp **1.3.3** adds Multisim session isolation, design binding, diagnostics and acceptance on project copies. After upgrading the frontend and 32-bit worker, regenerate the licensed template pack in a separate directory and keep the old pack for rollback. C11 is experimental. Existing client configurations carry forward. Install the Python core with `python -m pip install --upgrade "multisim-mcp==1.3.3"`. The GitHub release includes the DSH bundle and checksums. [Release](https://github.com/yxy050208/multisim-mcp/releases/tag/v1.3.3) · [PyPI](https://pypi.org/project/multisim-mcp/1.3.3/) · [MCP Registry](https://registry.modelcontextprotocol.io/v0.1/servers/io.github.yxy050208%2Fmultisim-mcp/versions/1.3.3) · [Release notes](docs/RELEASE_NOTES_v1.3.3.md#english)

The current source supports native Multisim 14.3 schematic round trips, hierarchical ngspice simulation, and editable schematics in KiCad 9.0.9 and 10.0.8. The SN74HC595/165 example includes a routed board, native DRC and digital timing checks. The full MCP profile exposes 128 tools. Generate and verify an editable bridge, dual-channel SAR acquisition or shift-register PCB with `multisim-mcp board design`, or review board BOM and pin-net changes across six file formats with `multisim-mcp board compare`. [Board workflows](docs/FUNCTIONAL_BOARDS.md). All five platform connections can add an instrumentation amplifier to a bridge and calculate gain, headroom and the DC error budget. [Amplified bridge](examples/sensor-bridge/README.md#三运放前置放大器) · [Documentation index](docs/README.md) · [Compatibility by operation](docs/EDA_COMPATIBILITY.md) · [Board and timing example](examples/kicad/shift-register-board/README.md) · [Development roadmap](docs/ROADMAP_TO_2.0.md)

Native Multisim operations require a licensed local installation. An isolated 32-bit Python worker owns COM. The MCP frontend can run on 32-bit or 64-bit Python. Generate the local component pack from your own installation before building a Multisim schematic. [Setup and asset policy](#public-release-asset-policy)

## End-to-end workflow

`run_circuit_experiment` uses one validated source netlist to:

1. validate the circuit and analysis commands;
2. generate an editable `.ms14` schematic;
3. open and reverse-verify it in real Multisim;
4. export the schematic as PNG;
5. run operating-point, DC, AC, or transient analysis;
6. export raw data, CSV, SVG plots, and command logs; and
7. generate Markdown, standalone bilingual HTML/PDF reports, and a SHA-256
   `manifest.json`.

For longer experiments, use the durable
`submit_circuit_experiment` workflow. It returns a `job_id` immediately;
`get_experiment_job`, `list_experiment_jobs`, `cancel_experiment_job`,
`retry_experiment_job`, and `multisim://jobs/{job_id}` expose progress,
cancellation, and safe retries. Each job runs in
an isolated job subprocess, while every Multisim COM/codec operation crosses a
stateful 32-bit worker boundary. A crash, RPC timeout, or heartbeat timeout does
not take down the MCP frontend; the COM worker restarts on a later call and
interrupted jobs are safely requeued after restart.

Version 1.0 adds computable design verification and batch experiments:

- `run_verified_circuit_experiment` accepts a versioned `ExperimentSpec`,
  measures time-domain frequency, THD, gain, bandwidth, cutoff, rise time,
  overshoot, ripple, and power,
  then persists per-requirement `pass`, `fail`, or `unverified` evidence in
  `verification.json` and the Markdown report.
- `measure_experiment` and `verify_experiment_requirements` recompute metrics
  for registered experiments. Missing signals or evidence remain `unverified`;
  the server does not infer a result.
- `plan_experiment_sweep`, `run_experiment_sweep`, and
  `submit_experiment_sweep` support parameter, tolerance, temperature, and
  seeded Monte Carlo sweeps. A hard limit of 100 runs applies, and durable
  sweeps reuse cancellation, timeouts, worker recovery, and output leases.
- Sweeps export `summary.json`, flat `data.csv`, and per-run raw artifacts via
  `multisim://sweeps/{sweep_id}/summary|data`.

Real Multisim 14.3 regressions cover resistor dividers, coupled inductors,
digital truth tables, JK timing, and a combined function-generator/oscilloscope
experiment.

The current main branch also includes a
[two-board complex-digital regression](docs/MULTIBOARD_DIGITAL_REGRESSION.md).
`split_logic_load` and `split_mixed_logic` divide the design across `logic` and
`io` boards and verify the cross-board `clk`/`data` interface, an accepted HDR1X4
connector, explicit boundary fixtures, a remote 1 kΩ load, and complete DC,
TRAN, and AC sampling. Six native runs on Windows 11 with Multisim 14.3 and a
locally licensed component pack were `accepted/native-verified`, including
generation, save/reopen, ReportNetlist, pin-by-pin connector checks, layout,
interface comparison, and report export. This evidence covers the stated
fixtures, component families, and Multisim 14.3 only; other connectors,
versions, or more complex multi-board topologies require separate manifests and
native acceptance.

Version 1.0 also adds portable models without redistributing NI database assets:

- transformer, potentiometer, relay, crystal, power-diode, and power-MOS macros;
- D/T flip-flops, four-bit counter/shift-register, and one-bit ADC/DAC macros;
- data-backed multimeter, Bode, and logic-analyzer tools; and
- standalone Chinese/English HTML/PDF reports plus a reproducibility manifest.

See the [adapter API](docs/COMPONENT_ADAPTERS.md) and
[compatibility matrix](docs/COMPATIBILITY.md) for syntax and evidence levels.
The 1.0 regressions additionally cover portable adapter open/export,
transformer transient, relay and power-device operating points, crystal AC,
DFF transient behavior, and the complete bilingual-report transaction.

## Capability

Stable:

- local MCP stdio lifecycle and 32-bit runtime diagnostics;
- circuit open/save/enumeration and image/netlist/BOM export;
- DC, AC, transient, waveform injection, and RLC read/write;
- safe SPICE subset execution and raw/CSV/SVG/report generation.
- durable experiment queueing, progress/cancellation/timeouts, output leases,
  and crash/hang worker recovery.
- versioned measurements, strict requirement verdicts, and four deterministic
  sweep modes.
- versioned project, experiment, and optimization directory manifests with
  revision tracking, lifecycle state, and SHA-256 integrity verification.

Experimental but verified:

- editable R/L/C, source, B/E/F/G/H, K/T/O/U, semiconductor, switch,
  five-terminal op-amp, and 2-16-terminal generic subcircuit schematics;
- recursive editable expansion for compatible inline vendor `.subckt` models,
  including nested dependencies, local nodes, and `PARAMS:` overrides, with
  machine-readable complete/partial/carrier-only coverage;
- NOT/AND/OR/NAND/NOR/XOR/XNOR and JK preview symbols with real timing data;
- native XFG function-generator and four-channel XSC oscilloscope state.

See [component coverage](docs/COMPONENT_COVERAGE.md) for precise boundaries.
See [vendor macro-model compatibility](docs/VENDOR_SPICE_MODELS.md) for the
editable-expansion and safe-file boundary.
See [workspace manifests](docs/WORKSPACE_MANIFESTS.md) for the persistent
directory schema and integrity contract.

## Public-release asset policy


Project-owned code is MIT licensed. XML templates derived from locally licensed
NI samples are not covered by that code license and must not be uploaded without
a separate redistribution review. The public repository should contain the
extractor, manifest, code, tests, and documentation—not extracted samples,
decoded designs, type-library dumps, experiment output, or development wheels.

The development build checks existing Multisim 14.3 packs from 1.3.2 and
1.3.3 in the background. Keep `MULTISIM_MCP_TEMPLATE_DIR` unchanged. Missing
extensions are derived from licensed local sources into a separate cache.
The original files stay first in the search order. Set
`MULTISIM_MCP_TEMPLATE_AUTO_REPAIR=0` to use the original directory alone.
The Windows source installer generates all client fragments in one Python
process, preserves existing files unless `-Force` is specified and rolls back
the batch on write errors.

In the 1.3.4 development build on Windows, `python install.py multisim` attempts
first-use setup with the licensed Multisim 14.3 samples, the 32-bit worker and
local ewd/ewe. For pip, DSH or universal installs, the first schematic build or
`python -m multisim_mcp doctor --connect` can initialize the same pack on a
private desktop. Ordinary diagnostics and MCP initialization never activate
Multisim. Set `MULTISIM_MCP_PACK_HOME` to choose an absolute parent directory.
An explicit template directory always takes precedence.

The development source installer verifies the active interpreter, dependencies,
launcher, installed files and board resources before skipping pip. A frontend
and worker that both need installation share one freshly built Python wheel.
Their binary dependencies stay separate. For an offline upgrade rehearsal,
see [the local wheel verifier](tools/verify_local_upgrade.py).

On Multisim 14.3 a successful SaveAs can leave the original circuit active.
When the new copy, original binding and idle state can all be confirmed, the
worker opens the new copy once and verifies its path. It also validates image
exports in a staging directory. An uncertain save or simulation is never replayed.

Experiment and on-demand profiles default to a compact `runtime_status`.
Pass `compact=false` for the full details. Recovery is process-local and
leaves system registration, license settings and client files untouched.

For released versions or a custom output location, manual generation remains available.

```powershell
$env:PYTHONPATH = (Resolve-Path .\mcp_server).Path
C:\path\to\python32\python.exe .\tools\bootstrap_local_component_pack.py `
  --output C:\MultisimMcp\component-pack
$env:MULTISIM_MCP_TEMPLATE_DIR = 'C:\MultisimMcp\component-pack'
```

The pack generator connects to licensed Multisim and creates one temporary
blank circuit so the structural template matches the installed version. Save
open work before running it. Schema-1 packs generated by alpha releases must be
rebuilt.

See the [publishing guide](docs/PUBLISHING.md) and
[third-party notices](THIRD_PARTY_NOTICES.md).

## Quick start

The simplest compatible deployment still installs into 32-bit Python:

```powershell
C:\path\to\python32\python.exe -m pip install "multisim-mcp==1.3.3"
C:\path\to\python32\Scripts\multisim-mcp.exe
```

Alternatively, install the MCP frontend in 64-bit Python and retain a separate
32-bit Python containing this package and `pywin32`. The Windows `py` launcher
is auto-detected, or configure the worker explicitly:

```powershell
$env:MULTISIM_MCP_WORKER_PYTHON = 'C:\path\to\python32\python.exe'
C:\path\to\python64\python.exe -m multisim_mcp.server
```

Linux and Docker provide MCP tool discovery and compatibility diagnostics only;
they cannot run Multisim simulations. `runtime_status` reports
`introspection-only` in the container, while every COM automation capability
continues to require the Windows environment described above. The root
`Dockerfile` exists for registries such as Glama to validate the protocol and
tool definitions.

To build a user-local component pack, install from source and run:

```powershell
cd mcp_server
.\setup.ps1 -Python C:\path\to\python32\python.exe
npm install --global electronics-workbench-decoder@0.2.0
.\run_server.ps1
```

**If drawing works but export or simulation fails**, ask your AI client to check the failed
Multisim call and `runtime_status` while preserving the current circuit. No terminal is
required. `get_circuit_image` exports a schematic. `snapshot_open_circuit` exports a netlist.
If `run_transient` is unavailable in the current profile, the client should report the limitation
before starting a different experiment. Share only a reviewed `support_summary` and failure
stage. Full diagnostics can contain local paths.

Use [`active_filter.selection`](examples/ac-feedback/selection-cost4.json) to screen
LM324AJ and LF356BN with paired passive Monte Carlo draws, a Wilson lower
bound and per-package cost and idle-current budgets. The [noise-first example](examples/ac-feedback/selection-noise4.json)
uses illustrative input assumptions. Native mode spot-checks eligible choices
and fully qualifies the winner. The licensed LF356BN sample uses an LF256 macro.
The simulated pass fraction does not predict factory yield without measured distributions.

Set [`active_filter.robustness`](examples/ac-feedback/robust-butterworth6.json) to
compare nominal and robust parts under passive tolerances, R/C temperature
coefficients and load changes. Native checks include stage headroom, bipolar
steps, injected multitone response and loop margins. The white-noise budget
uses an analytical model. No global device temperature sweep is implied.

For fourth- and sixth-order active low-pass filters, pass a [cascade request](examples/ac-feedback/cascade-butterworth6.json)
to `run_ac_sweep`. Specify the overall half-power cutoff, signed gain and family
(`butterworth`, `bessel`, `chebyshev1` or equal-Q `matched`). Preview stage gains,
cutoffs, Q and parts offline. With the full profile, set `output_dir` to a new
directory for native before/after sweeps, interstage loading and per-stage loop
margin estimates. Only passing designs produce `cascade.ms14`. For Chebyshev I,
`ripple_db` sets the prototype and `max_ripple_db` gates sampled passband ripple.
This mode tests nominal parts with resistive loads. It does not sweep tolerances.

The development build can design a second-order low-pass from a half-power cutoff,
signed gain and Q. Call `run_ac_sweep` with `output_names=[]` and an `active_filter`
request for [Sallen-Key](examples/ac-feedback/lowpass-sallen-key.json) or
[inverting MFB](examples/ac-feedback/lowpass-mfb.json). Omit `output_dir` for an
offline parts preview. With the full profile, a fresh directory triggers native
LM324AJ generation, reopen and AC verification of all requested R/C endpoints.

For single non-inverting amplifiers in the development build, use the
[series injection circuit](examples/ac-feedback/loop.cir) with voltage probes in
`sense, drive, in, out, fb` order and the [run_ac_sweep request](examples/ac-feedback/loop.json).
The optional `loop_stability` mode estimates gain and phase margins, checks both step
edges and gain error under capacitive loading, then reopens the selected isolation
resistor variant to repeat the tests. Missing or ambiguous crossovers yield
`unverified`. The verdict covers the supplied model and loads only.
With [an existing feedback branch](examples/ac-feedback/feedback-lead.cir), set
`loop_stability.compensation` to `"auto"` instead of choosing an isolation resistor.
The [example](examples/ac-feedback/feedback-lead.json) also limits both 10–90% edge
times. E12 estimates only shortlist parts. Native measurements decide acceptance.

For [large-signal checks](docs/MULTI_CLIENT_INSTALL.md#大信号和负载验证), the development build
accepts a [bounded sine and pulse test](examples/ac-feedback/large-signal.json) in
`run_transient`. It checks a private copy of a dual-supply amplifier, compares loads,
detects flat peaks and measures both step directions. Four-channel CSVs stay local.

The development build also accepts optional [corner scenarios](docs/MULTI_CLIENT_INSTALL.md#元件容差温漂和供电工况复验)
in `run_ac_sweep`. Test tolerance endpoints, passive linear temperature drift and
DC supplies with measured rail voltages. The verdict covers the listed cases only.
No global temperature or semiconductor temperature control is implied.

For [multi-frequency acceptance](docs/MULTI_CLIENT_INSTALL.md#多频点验收与反馈诊断), call
`run_ac_sweep` with a saved `project_path`, a new `output_dir`, input and output voltage
probes and an `acceptance` mask. Check gain, phase, cutoff or bandwidth in one call.
The development build identifies simple op-amp feedback branches from native pin names,
tests one passive at a time and reopens the saved candidate to compare the entire sweep.
Existing calls without these optional arguments still return the original raw sweep.

The development build supports [AC gain acceptance and retesting](docs/MULTI_CLIENT_INSTALL.md#交流增益验收与改版).
Call `run_ac_single_frequency` with `project_path`, a new `output_dir`, two voltage probes in
`output_names` (input first), `frequency` in Hz, `target_gain` in V/V and `tolerance_pct`.
The worker tests single R/L/C changes on a private copy and reopens the best improvement.
A saved candidate can still fail the target. Check `verdict` before using it.

The development build supports [single-call project verification](docs/MULTI_CLIENT_INSTALL.md#一次调用复核-multisim-工程).
Pass `project_path` or both `netlist` and `probe_net` to `run_transient` with a new `output_dir`.
A private worker exports a schematic, captures the full transient and returns summary metrics.
Omit the new arguments to retain the existing bound-circuit behavior.

Maintainers can use the following commands for installation diagnostics and client configuration.
By default, they do not start Multisim or modify an existing client
configuration:

```powershell
C:\path\to\python32\Scripts\multisim-mcp.exe doctor --lang en
C:\path\to\python32\Scripts\multisim-mcp.exe doctor --lang en --connect
C:\path\to\python32\Scripts\multisim-mcp.exe --json doctor

# Print a Claude Desktop JSON fragment.
C:\path\to\python32\Scripts\multisim-mcp.exe config `
  --client claude-desktop `
  --python C:\path\to\python32\python.exe `
  --template-dir C:\MultisimMcp\component-pack

# Print a Codex config.toml fragment.
C:\path\to\python32\Scripts\multisim-mcp.exe config `
  --client codex `
  --python C:\path\to\python64\python.exe `
  --worker-python C:\path\to\python32\python.exe `
  --template-dir C:\MultisimMcp\component-pack

# Print a DeepSeek Harness Cordis plugin fragment.
C:\path\to\python32\Scripts\multisim-mcp.exe config `
  --client deepseek-harness `
  --python C:\path\to\python32\python.exe `
  --template-dir C:\MultisimMcp\component-pack `
  --work-dir C:\msre_exp `
  --artifact-export-dir C:\MultisimMcp\exports `
  --tool-profile experiment

# Install the five bilingual experiment skills from a Harness project root.
C:\path\to\python32\Scripts\multisim-mcp.exe harness-skills --output .dsh/skills

# Discover and safely preview model-provider settings (no write, no network).
C:\path\to\python32\Scripts\multisim-mcp.exe configure --auto --json

# Persist environment-variable references after reviewing the preview.
C:\path\to\python32\Scripts\multisim-mcp.exe configure --auto --apply

# Make one explicit, tool-free request from a UTF-8 file.
C:\path\to\python32\Scripts\multisim-mcp.exe model `
  --input .\prompt.txt `
  --json

# Explicitly enable four read-only EDA tools over a safely parsed SPICE file.
C:\path\to\python32\Scripts\multisim-mcp.exe model-diagnose `
  --input .\diagnosis-prompt.txt `
  --netlist .\circuit.cir `
  --json
```

The generator prints a copy-pasteable fragment by default. `--output` writes a
new file and refuses to replace one unless `--force` is also present. It never
merges into a live Claude Desktop, Codex, or Harness configuration automatically.
See the [DeepSeek / Harness integration guide](docs/DEEPSEEK_HARNESS.md) for the
credential boundary and compatibility baseline.
`--tool-profile core|experiment|optimization|full` limits tool discovery;
omitting it preserves the 122-tool `full` compatibility mode. Artifact export is
disabled unless `--artifact-export-dir` explicitly approves a destination root.
The Harness skill installer preserves existing files unless `--force` is explicit.
Model-provider self-configuration supports DeepSeek, OpenAI, Ollama, and custom
OpenAI-compatible services. It previews by default, writes only with `--apply`,
and connects only with `--probe`; API key values are never stored. See the
[bilingual provider configuration guide](docs/MODEL_PROVIDER_CONFIGURATION.md).
The first provider runtime supports bounded non-streaming Chat Completions,
usage, cancellation, explicit failover, and an allowlisted tool loop. The
ordinary `model` command exposes no tools. The separate `model-diagnose`
command enables four fixed read-only EDA tools over strict CircuitDesign JSON
or safely parsed SPICE; it cannot simulate or mutate a design. See the
[runtime guide](docs/MODEL_PROVIDER_RUNTIME.md) and
[read-only diagnosis guide](docs/READ_ONLY_EDA_DIAGNOSIS.md).
Repository maintainers can validate the pinned local Harness contract with
`python tools/check_deepseek_harness_compat.py --json`.
The DSH bundle keeps the npm name `multisim-mcp-dsh-plugin`. Install the pinned
version with `dsh plugin --profile web add multisim-mcp-dsh-plugin@1.3.3`.
You can also download the release tarball, verify its SHA-256, and run
`dsh plugin --profile web add ./multisim-mcp-dsh-plugin-1.3.3.tgz`.
Restart the web profile after installation. [Download](https://github.com/yxy050208/multisim-mcp/releases/tag/v1.3.3) · [Publishing guide](docs/DEEPSEEK_HARNESS_NPM_RELEASE.md)

Manual MCP client configuration:

```json
{
  "mcpServers": {
    "multisim": {
      "command": "C:\\path\\to\\python32\\python.exe",
      "args": ["-m", "multisim_mcp.server"],
      "env": {
        "MULTISIM_MCP_TEMPLATE_DIR": "C:\\MultisimMcp\\component-pack"
      }
    }
  }
}
```

## Security

Only `op`, `dc`, `ac`, and `tran` are accepted by default. Arbitrary Multisim
command files are opt-in and disabled for normal use. Run this MCP only as a
trusted local stdio service; do not expose it directly to a network.

See [SECURITY.md](SECURITY.md).

Alpha users should read the [1.0 migration guide](docs/MIGRATION_TO_1.0.md).
Durable-job and artifact recovery procedures are documented in
[the recovery guide](docs/RECOVERY.md).
The 1.x record covers diagnosis, optimization and workstation design decisions. The shared EDA core and constrained SPICE adapter implement the transport-neutral design interface. [1.x history](docs/ROADMAP_1_X_HISTORY.md) · [EDA core](docs/EDA_CORE.md) Schematic generation and standalone SPICE simulation
plus synchronous, verified, and durable-worker complete experiments are routed
through application services while existing MCP signatures and persisted-job
formats remain compatible. Experiment staging, reporting, atomic publication,
and rollback now live in an independent injectable pipeline.
The stable response contract for DeepSeek Harness, other Agents, and the future
Workbench is documented in the [Agent API contract](docs/AGENT_API.md) and is
available from `runtime_status.api_contract`.
The product direction, approval-gated workflow, minimal UI principles, and the
AI engineering circuit control-plane positioning are documented in the
[Product Vision](docs/PRODUCT_VISION.md).

## License

Project-owned code is available under the MIT License. NI Multisim, trademarks,
file formats, installed samples, and third-party models remain subject to their
respective terms.
