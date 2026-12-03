# Architecture

## Data flow

A design enters as a constrained SPICE netlist or a structured `CircuitDesign`. Flat designs use schema v1. Schema v2 adds reusable modules, ports and hierarchical instances. Backend selection considers the operation, engine version, platform and declared features. [Shared design objects](EDA_CORE.md) · [Versioned backend profiles](EDA_COMPATIBILITY.md)

| Code in `mcp_server/multisim_mcp/` | Responsibility |
| --- | --- |
| `spice_parser.py`, `spice_adapter.py` | Parse the supported SPICE dialect, including continuation lines and subcircuits. The adapter imports and exports the shared design representation. Both can be imported without loading the XML renderer. |
| `eda_core.py`, `eda_backend.py`, `eda_service.py` | Represent designs, patches and artifacts. Describe backend capabilities and choose an adapter for the requested operation. |
| `simulation_netlist.py` | Prepare the execution deck for the Multisim command engine or ngspice. Standard SPICE, hierarchy, function generators and supported logic gates work with an empty template directory. A native carrier reference loads its optional XML adapter on demand. |
| `multisim_catalog.py`, `multisim_templates.py`, `schematic_builder.py` | Describe native families and pin maps, read the user's local templates, and build editable Multisim XML. The schematic builder clones templates before changing IDs, connectivity or geometry. The deck compiler reuses read-only carrier templates within one preparation. |
| `multisim_backend.py`, `ngspice_backend.py`, `kicad_backend.py` | Execute the supported validation, simulation or schematic export for one backend. ngspice imports the deck compiler directly. The original `schematic_builder.prepare_simulation_netlist` import remains available. |
| `cli.py`, `cli_doctor.py`, `cli_capabilities.py` | Preserve the public CLI and client configuration. Each discovery command owns its arguments, output and exit codes. |
| `cli_experiments.py` | Handle `course-demo`, `behavioral-reference` and `execute-handoff`. A course bundle can be prepared and a handoff validated before loading the simulator. |
| `cli_projects.py` | Handle `natural-engineering`, `native-project-run` and `inspect-project`. The CLI delegates RC planning, native project runs and directory manifest snapshots to their existing services. Rule-based RC previews defer schematic construction until execution. |
| `cli_commands.py` | Handle the remaining workflows, including the model provider, design patch and Workbench commands. |
| `server.py`, `workbench_api.py` | Expose MCP operations and the optional local HTTP API. |

## Native Multisim execution

1. The builder turns supported components and nets into XML. The pinned `electronics-workbench-decoder` codec encodes it as an editable `.ms14` schematic.
2. The frontend sends an allowlisted request through `com_worker_client.py`. The 32-bit `com_worker.py` owns `MultisimClient` and opens the project through local COM. On a capable host, native netlist readback verifies the generated connections.
3. The command engine runs the analysis on the prepared simulation netlist. `spice_raw.py` parses the results for CSV and SVG export. The experiment tool writes a Markdown report.
4. `experiment_resources.py` registers completed artifacts under an opaque handle. Long runs use the persistent queue in `job_engine.py` and an isolated `job_worker.py` process. The parent publishes artifacts after a complete transaction.

## MCP 2 and isolated COM ownership

MCP Python SDK 2 executes ordinary synchronous handlers on general worker
threads. The server keeps blocking calls off the event loop and serializes them
through one frontend executor. The executor does not initialize COM: it sends
newline-delimited, versioned JSON requests to a lazy, long-lived 32-bit worker.
Only the worker imports the COM adapter, owns the apartment, connection, and
current circuit, and executes allowlisted public methods.

Prompts, job-control tools, and artifact-only Resources do not access COM and
use the SDK's normal handler execution, so job status and cancellation remain
responsive while a synchronous COM tool is busy. Completed durable jobs restore
their experiment resource handles automatically after restart; other historical
directories can be restored with `register_experiment_artifacts`.

The worker reader thread can receive cancellation while the main worker thread
is inside `run_command_file`. Heartbeat events flow back to the calling job,
while cancellation flows to a worker-owned event checked by `MultisimClient`.
RPC timeout or invalid protocol output terminates only the child; the next call
starts a clean worker. A parent-PID watcher prevents orphan COM workers.

## Resilient job architecture

Synchronous compatibility tools use the same isolated COM worker proxy.
`submit_circuit_experiment` additionally runs the complete workflow in a fresh
job subprocess. The parent persists
the specification and public state through the same atomic JSON writer that the
worker uses for progress and results. A brief Windows file-sharing conflict
during polling is retried before surfacing a write failure. The parent monitors worker heartbeats
and terminates only the isolated worker on cancellation, overall timeout,
heartbeat timeout, or crash. A parent-liveness watcher prevents orphan workers.

Each output directory has both an active-job reservation and a sibling lock
lease. A queue-wide worker lease also preserves single-worker execution when
multiple MCP frontend processes share the same state directory. Artifacts are
built in a unique staging directory and atomically
published only after the full 15-file set is verified. An interrupted
`running`/`cancelling` record is recovered as `queued` when the MCP server
restarts; the new attempt rebuilds from the source specification instead of
trusting partial files.

The MCP frontend may use 32-bit or 64-bit Python. `MULTISIM_MCP_WORKER_PYTHON`
can select the 32-bit runtime explicitly; otherwise a 32-bit frontend reuses
itself and a 64-bit Windows frontend tries the `py -3-32` launcher. Source mode
injects only the project root, never the frontend's architecture-specific
`site-packages`. The state machine intentionally does not depend on transport types;
MCP SDK 2.0 exposes Tasks protocol types but not high-level server/client task
handlers, so a future official Tasks adapter can map existing job IDs and states
without a storage migration.

This process boundary provides:

- COM thread affinity and serialized circuit ownership.
- responsive MCP cancellation and timeout handling;
- worker restart after Multisim crashes or hangs;
- easier installation of the modern MCP SDK;
- a clearer security boundary for filesystem and command operations.

Component assets should also be split from the MIT-licensed engine before a
public release. The intended distribution model is:

- an open registry/adapter API for SPICE and Multisim component families;
- clean-room or explicitly redistributable core symbols in the wheel;
- optional user-local component packs generated from that user's licensed
  Multisim installation; and
- a provenance manifest and compatibility test for every pack.

This avoids treating every Multisim database SKU as project source code and
keeps reverse-engineered NI sample assets out of a public release unless their
redistribution terms are confirmed.

## Maturity contract

- Stable: covered by COM-free CI and a documented real-Multisim result.
- Experimental: callable, but format/version coverage remains narrow.
- Unsafe: hidden behind an explicit server-side environment opt-in.
