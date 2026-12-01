# EDA Compatibility Contract

The EDA layer uses a transport-neutral circuit design IR and a capability contract. Backend adapters expose the contract through BackendCapabilities, and callers describe their requirements with BackendCompatibilityRequest.

## Compatibility dimensions

- design_schema_versions identifies the CircuitDesign schema versions that an adapter can consume.
- engine_versions identifies exact vendor or simulator versions validated by the adapter.
- operations and analyses describe executable behavior.
- platforms identifies supported host platforms.
- features carries extensible requirements such as editable-schematic, source-netlist, vendor-models, and batch.

EdaApplicationService.negotiate() evaluates registered adapters in stable backend identifier order. A request succeeds only when every declared requirement is satisfied. BackendCompatibilityError.diagnostics retains per-backend structured rejection codes for API clients and logs.

## Current Multisim profile

The Multisim adapter currently advertises:

- EDA design schema 1
- validated engine version 14.3
- Windows host execution
- validate, schematic, and simulate operations
- op, dc, ac, and tran analyses
- batch, editable-schematic, source-netlist, and vendor-models features

The version declaration is tied to the validated local Multisim 14.3 template pack. A future adapter can publish additional versions without changing the shared service or IR.

## Growth path

The compatibility contract supports adding ngspice, LTspice, KiCad, and other EDA adapters behind the same service boundary. Each adapter owns its native file formats, model loading, simulation execution, and artifact evidence. The shared layer owns design identity, schema negotiation, capability selection, diagnostics, and result validation.

Arbitrary circuit complexity remains an IR and backend responsibility. The IR can preserve structured components, nets, parameters, model references, and source dialects. Each backend must report unsupported topology, device models, analyses, or artifact guarantees through diagnostics before execution. Complex-circuit work should extend the IR and backend validators in small schema-compatible steps.
