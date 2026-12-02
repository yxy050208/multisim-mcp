"""Backend contracts shared by Multisim and future EDA engines."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Final, Mapping, Protocol, runtime_checkable

from .eda_core import (
    EDA_SCHEMA_VERSION,
    ArtifactSet,
    CircuitDesign,
    JsonValue,
    _freeze_mapping,
    _require_identifier,
    _require_text,
    _thaw_json,
)


_OPERATIONS: Final = frozenset({"validate", "schematic", "simulate"})
_ANALYSES: Final = frozenset({"op", "dc", "ac", "tran"})
_SEVERITIES: Final = frozenset({"info", "warning", "error"})


@dataclass(frozen=True, slots=True)
class BackendCapabilities:
    """Machine-readable backend capability discovery result."""

    backend_id: str
    display_name: str
    operations: tuple[str, ...]
    analyses: tuple[str, ...]
    platforms: tuple[str, ...]
    requires_local_runtime: bool
    supports_editable_schematic: bool
    supports_vendor_models: bool
    supports_batch: bool
    metadata: Mapping[str, JsonValue] = field(default_factory=dict)
    schema_version: int = EDA_SCHEMA_VERSION
    engine_versions: tuple[str, ...] = ()
    design_schema_versions: tuple[int, ...] = (EDA_SCHEMA_VERSION,)
    features: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.schema_version != EDA_SCHEMA_VERSION:
            raise ValueError(
                f"BackendCapabilities schema_version must be {EDA_SCHEMA_VERSION}"
            )
        object.__setattr__(
            self, "backend_id", _require_identifier(self.backend_id, "backend_id")
        )
        object.__setattr__(
            self, "display_name", _require_text(self.display_name, "display_name")
        )
        operations = tuple(dict.fromkeys(self.operations))
        analyses = tuple(dict.fromkeys(self.analyses))
        if any(not isinstance(item, str) for item in operations):
            raise ValueError("backend operations must be strings")
        if any(not isinstance(item, str) for item in analyses):
            raise ValueError("backend analyses must be strings")
        platforms = tuple(
            _require_identifier(item, "platform") for item in self.platforms
        )
        unsupported_operations = set(operations) - _OPERATIONS
        unsupported_analyses = set(analyses) - _ANALYSES
        if unsupported_operations:
            raise ValueError(
                f"unsupported backend operations: {sorted(unsupported_operations)}"
            )
        if unsupported_analyses:
            raise ValueError(
                f"unsupported backend analyses: {sorted(unsupported_analyses)}"
            )
        if "simulate" in operations and not analyses:
            raise ValueError("simulation backends must declare at least one analysis")
        for name in (
            "requires_local_runtime",
            "supports_editable_schematic",
            "supports_vendor_models",
            "supports_batch",
        ):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"{name} must be a boolean")
        if isinstance(self.metadata, Mapping) and "eda_compatibility" in self.metadata:
            raise ValueError("capabilities.metadata.eda_compatibility is reserved")
        raw_engine_versions = self.engine_versions
        if not isinstance(raw_engine_versions, (list, tuple)):
            raise ValueError("engine_versions must be an array")
        engine_versions = tuple(
            dict.fromkeys(
                _require_text(item, "engine version", maximum=128)
                for item in raw_engine_versions
            )
        )
        raw_design_schema_versions = self.design_schema_versions
        if not isinstance(raw_design_schema_versions, (list, tuple)):
            raise ValueError("design_schema_versions must be an array")
        if any(
            isinstance(item, bool)
            or not isinstance(item, int)
            or item <= 0
            for item in raw_design_schema_versions
        ):
            raise ValueError("design_schema_versions must contain positive integers")
        design_schema_versions = tuple(dict.fromkeys(raw_design_schema_versions))
        if not design_schema_versions:
            raise ValueError("design_schema_versions must declare at least one version")
        raw_features = self.features
        if not isinstance(raw_features, (list, tuple)):
            raise ValueError("features must be an array")
        features = tuple(
            dict.fromkeys(_require_identifier(item, "feature") for item in raw_features)
        )
        object.__setattr__(self, "operations", operations)
        object.__setattr__(self, "analyses", analyses)
        object.__setattr__(self, "platforms", platforms)
        object.__setattr__(self, "engine_versions", engine_versions)
        object.__setattr__(self, "design_schema_versions", design_schema_versions)
        object.__setattr__(self, "features", features)
        object.__setattr__(
            self, "metadata", _freeze_mapping(self.metadata, "capabilities.metadata")
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "backend_id": self.backend_id,
            "display_name": self.display_name,
            "operations": list(self.operations),
            "analyses": list(self.analyses),
            "platforms": list(self.platforms),
            "requires_local_runtime": self.requires_local_runtime,
            "supports_editable_schematic": self.supports_editable_schematic,
            "supports_vendor_models": self.supports_vendor_models,
            "supports_batch": self.supports_batch,
            "metadata": {
                **_thaw_json(self.metadata),
                "eda_compatibility": {
                    "engine_versions": list(self.engine_versions),
                    "design_schema_versions": list(self.design_schema_versions),
                    "features": list(self.features),
                },
            },
        }

    @classmethod
    def from_dict(cls, value: object) -> "BackendCapabilities":
        if not isinstance(value, Mapping):
            raise ValueError("BackendCapabilities must be an object")
        allowed = {
            "schema_version",
            "backend_id",
            "display_name",
            "operations",
            "analyses",
            "platforms",
            "requires_local_runtime",
            "supports_editable_schematic",
            "supports_vendor_models",
            "supports_batch",
            "metadata",
        }
        if value.get("schema_version") != EDA_SCHEMA_VERSION:
            raise ValueError(
                f"BackendCapabilities schema_version must be {EDA_SCHEMA_VERSION}"
            )
        unknown = set(value) - allowed
        if unknown:
            raise ValueError(
                f"BackendCapabilities contains unknown fields: {sorted(unknown)}"
            )
        metadata = value.get("metadata", {})
        if not isinstance(metadata, Mapping):
            raise ValueError("BackendCapabilities.metadata must be an object")
        metadata = dict(metadata)
        extension = metadata.pop("eda_compatibility", {})
        if not isinstance(extension, Mapping) or set(extension) - {
            "engine_versions", "design_schema_versions", "features"
        }:
            raise ValueError("invalid eda_compatibility extension")
        arrays: dict[str, tuple[Any, ...]] = {}
        for name in ("operations", "analyses", "platforms"):
            raw = value.get(name, [])
            if not isinstance(raw, (list, tuple)):
                raise ValueError(f"BackendCapabilities.{name} must be an array")
            arrays[name] = tuple(raw)
        return cls(
            schema_version=value["schema_version"],
            backend_id=value.get("backend_id", ""),
            display_name=value.get("display_name", ""),
            operations=arrays["operations"],
            analyses=arrays["analyses"],
            platforms=arrays["platforms"],
            requires_local_runtime=value.get("requires_local_runtime"),
            supports_editable_schematic=value.get("supports_editable_schematic"),
            supports_vendor_models=value.get("supports_vendor_models"),
            supports_batch=value.get("supports_batch"),
            engine_versions=extension.get("engine_versions", ()),
            design_schema_versions=extension.get("design_schema_versions", (EDA_SCHEMA_VERSION,)),
            features=extension.get("features", ()),
            metadata=metadata,
        )


@dataclass(frozen=True, slots=True)
class BackendDiagnostic:
    """Structured validation or execution evidence from a backend."""

    severity: str
    code: str
    message: str
    details: Mapping[str, JsonValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.severity not in _SEVERITIES:
            raise ValueError(f"unsupported diagnostic severity: {self.severity!r}")
        object.__setattr__(self, "code", _require_identifier(self.code, "code"))
        object.__setattr__(self, "message", _require_text(self.message, "message"))
        object.__setattr__(
            self, "details", _freeze_mapping(self.details, "diagnostic.details")
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
            "details": _thaw_json(self.details),
        }


@dataclass(frozen=True, slots=True)
class BackendCompatibilityRequest:
    """Requirements used to select a backend for one operation."""

    backend_id: str | None = None
    operation: str | None = None
    analysis: str | None = None
    design_schema_version: int = EDA_SCHEMA_VERSION
    engine_version: str | None = None
    required_platform: str | None = None
    required_features: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.backend_id is not None:
            object.__setattr__(
                self, "backend_id", _require_identifier(self.backend_id, "backend_id")
            )
        if self.operation is not None and (not isinstance(self.operation, str) or self.operation not in _OPERATIONS):
            raise ValueError(f"unsupported backend operation: {self.operation!r}")
        if self.analysis is not None and (not isinstance(self.analysis, str) or self.analysis not in _ANALYSES):
            raise ValueError(f"unsupported backend analysis: {self.analysis!r}")
        if self.analysis is not None and self.operation != "simulate":
            raise ValueError("analysis requires operation='simulate'")
        if (
            isinstance(self.design_schema_version, bool)
            or not isinstance(self.design_schema_version, int)
            or self.design_schema_version <= 0
        ):
            raise ValueError("design_schema_version must be a positive integer")
        if self.engine_version is not None:
            object.__setattr__(
                self,
                "engine_version",
                _require_text(self.engine_version, "engine_version", maximum=128),
            )
        if self.required_platform is not None:
            object.__setattr__(
                self,
                "required_platform",
                _require_identifier(self.required_platform, "required_platform"),
            )
        if not isinstance(self.required_features, (list, tuple)):
            raise ValueError("required_features must be an array")
        object.__setattr__(
            self,
            "required_features",
            tuple(
                dict.fromkeys(
                    _require_identifier(item, "required feature")
                    for item in self.required_features
                )
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "backend_id": self.backend_id,
            "operation": self.operation,
            "analysis": self.analysis,
            "design_schema_version": self.design_schema_version,
            "engine_version": self.engine_version,
            "required_platform": self.required_platform,
            "required_features": list(self.required_features),
        }

    @classmethod
    def from_dict(cls, value: object) -> "BackendCompatibilityRequest":
        if not isinstance(value, Mapping):
            raise ValueError("BackendCompatibilityRequest must be an object")
        allowed = {
            "backend_id",
            "operation",
            "analysis",
            "design_schema_version",
            "engine_version",
            "required_platform",
            "required_features",
        }
        unknown = set(value) - allowed
        if unknown:
            raise ValueError(
                "BackendCompatibilityRequest contains unknown fields: "
                f"{sorted(unknown)}"
            )
        raw_features = value.get("required_features", [])
        if not isinstance(raw_features, (list, tuple)):
            raise ValueError("BackendCompatibilityRequest.required_features must be an array")
        return cls(
            backend_id=value.get("backend_id"),
            operation=value.get("operation"),
            analysis=value.get("analysis"),
            design_schema_version=value.get(
                "design_schema_version", EDA_SCHEMA_VERSION
            ),
            engine_version=value.get("engine_version"),
            required_platform=value.get("required_platform"),
            required_features=tuple(raw_features),
        )


@dataclass(frozen=True, slots=True)
class SchematicRequest:
    """Backend-neutral request to render an editable schematic artifact."""

    design: CircuitDesign
    output_directory: str
    file_stem: str = "circuit"
    render_image: bool = True
    image_path: str | None = None
    open_after_build: bool = False
    include_experimental_probes: bool = False
    probe_nets: tuple[str, ...] = ()
    overwrite: bool = False
    component_positions: dict[str, Any] | None = None
    min_sheet_size: tuple[float, float] | None = None
    verify: bool = True
    require_layout_pass: bool = False
    # refdes -> "vertical" | "vertical-flip" | "horizontal-flip" | "native".
    # The builder rotates the symbol and its pins together, so wiring follows.
    component_orientations: dict[str, str] | None = None
    critical_nets: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.design, CircuitDesign):
            raise ValueError("SchematicRequest.design must be CircuitDesign")
        object.__setattr__(
            self,
            "output_directory",
            _require_text(self.output_directory, "output_directory", maximum=8192),
        )
        file_stem = _require_text(self.file_stem, "file_stem", maximum=255)
        if file_stem in {".", ".."} or any(
            character in file_stem for character in ("/", "\\", ":")
        ):
            raise ValueError("file_stem must be a plain file name")
        object.__setattr__(self, "file_stem", file_stem)
        if self.image_path is not None:
            object.__setattr__(
                self,
                "image_path",
                _require_text(self.image_path, "image_path", maximum=8192),
            )
            if not self.render_image:
                raise ValueError("image_path requires render_image=True")
        object.__setattr__(
            self,
            "probe_nets",
            tuple(_require_text(net, "probe net", maximum=255) for net in self.probe_nets),
        )
        if not isinstance(self.critical_nets, (tuple, list)):
            raise ValueError("critical_nets must be a sequence of net names")
        object.__setattr__(self, "critical_nets", tuple(
            _require_text(net, "critical net", maximum=255) for net in self.critical_nets
        ))
        for name in (
            "render_image",
            "open_after_build",
            "include_experimental_probes",
            "overwrite",
            "require_layout_pass",
        ):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"{name} must be a boolean")


@dataclass(frozen=True, slots=True)
class SimulationRequest:
    """Backend-neutral request for a validated SPICE-family analysis."""

    design: CircuitDesign
    commands: str
    output_directory: str | None = None
    timeout_seconds: float = 120.0
    max_points: int = 2000
    overwrite: bool = False
    unsafe_commands: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.design, CircuitDesign):
            raise ValueError("SimulationRequest.design must be CircuitDesign")
        object.__setattr__(
            self, "commands", _require_text(self.commands, "commands", maximum=64_000)
        )
        if self.output_directory is not None:
            object.__setattr__(
                self,
                "output_directory",
                _require_text(
                    self.output_directory, "output_directory", maximum=8192
                ),
            )
        if (
            isinstance(self.timeout_seconds, bool)
            or not isinstance(self.timeout_seconds, (int, float))
            or not 0 < float(self.timeout_seconds) <= 86_400
        ):
            raise ValueError("timeout_seconds must be between 0 and 86400")
        if (
            isinstance(self.max_points, bool)
            or not isinstance(self.max_points, int)
            or not 1 <= self.max_points <= 10_000_000
        ):
            raise ValueError("max_points must be between 1 and 10000000")
        for name in ("unsafe_commands", "overwrite"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"{name} must be a boolean")


@dataclass(frozen=True, slots=True)
class BackendExecution:
    """Transport-neutral result of one backend operation."""

    backend_id: str
    operation: str
    success: bool
    artifacts: ArtifactSet
    diagnostics: tuple[BackendDiagnostic, ...] = ()
    payload: Mapping[str, JsonValue] = field(default_factory=dict)
    schema_version: int = EDA_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.schema_version != EDA_SCHEMA_VERSION:
            raise ValueError(f"BackendExecution schema_version must be {EDA_SCHEMA_VERSION}")
        object.__setattr__(
            self, "backend_id", _require_identifier(self.backend_id, "backend_id")
        )
        if self.operation not in _OPERATIONS:
            raise ValueError(f"unsupported backend operation: {self.operation!r}")
        if not isinstance(self.success, bool):
            raise ValueError("success must be a boolean")
        if not isinstance(self.artifacts, ArtifactSet):
            raise ValueError("artifacts must be ArtifactSet")
        if self.artifacts.producer != self.backend_id:
            raise ValueError("ArtifactSet.producer must match backend_id")
        diagnostics = tuple(self.diagnostics)
        if any(not isinstance(item, BackendDiagnostic) for item in diagnostics):
            raise ValueError("diagnostics must contain BackendDiagnostic")
        if self.success and any(item.severity == "error" for item in diagnostics):
            raise ValueError("successful execution must not contain error diagnostics")
        object.__setattr__(self, "diagnostics", diagnostics)
        object.__setattr__(
            self, "payload", _freeze_mapping(self.payload, "execution.payload")
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "backend_id": self.backend_id,
            "operation": self.operation,
            "success": self.success,
            "artifacts": self.artifacts.to_dict(),
            "diagnostics": [item.to_dict() for item in self.diagnostics],
            "payload": _thaw_json(self.payload),
        }


@runtime_checkable
class EdaBackend(Protocol):
    """Capability-driven backend boundary used by the application service."""

    @property
    def backend_id(self) -> str: ...

    def discover_capabilities(self) -> BackendCapabilities: ...

    def validate_design(self, design: CircuitDesign) -> tuple[BackendDiagnostic, ...]: ...

    def create_schematic(self, request: SchematicRequest) -> BackendExecution: ...

    def simulate(self, request: SimulationRequest) -> BackendExecution: ...


__all__ = [
    "BackendCapabilities",
    "BackendCompatibilityRequest",
    "BackendDiagnostic",
    "BackendExecution",
    "EdaBackend",
    "SchematicRequest",
    "SimulationRequest",
]
