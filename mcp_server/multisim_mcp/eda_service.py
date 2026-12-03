"""Transport-neutral application service for capability-driven EDA backends."""

from __future__ import annotations

from collections.abc import Iterable, Iterator

from .eda_backend import (
    BackendCapabilities,
    BackendCompatibilityRequest,
    BackendDiagnostic,
    BackendExecution,
    EdaBackend,
    SchematicRequest,
    SimulationRequest,
)
from .eda_core import CircuitDesign


class BackendCompatibilityError(ValueError):
    """Raised when no registered backend satisfies a compatibility request."""

    def __init__(
        self, diagnostics: dict[str, tuple[BackendDiagnostic, ...]]
    ) -> None:
        self.diagnostics = {
            backend_id: tuple(items) for backend_id, items in diagnostics.items()
        }
        summary = "; ".join(
            f"{backend_id}: {', '.join(item.code for item in items)}"
            for backend_id, items in self.diagnostics.items()
        )
        super().__init__(f"no compatible EDA backend: {summary or 'none'}")


class EdaApplicationService:
    """Register EDA backends and validate all cross-boundary dispatch results."""

    def __init__(self, backends: Iterable[EdaBackend] = (), *, fallback_backends: Iterable[str] = ()) -> None:
        self._backends: dict[str, EdaBackend] = {}
        self._fallback_backends = frozenset(fallback_backends)
        for backend in backends:
            self.register_backend(backend)

    def register_backend(self, backend: EdaBackend) -> None:
        if not isinstance(backend, EdaBackend):
            raise ValueError("backend must implement EdaBackend")
        backend_id = backend.backend_id
        if backend_id in self._backends:
            raise ValueError(f"backend {backend_id!r} is already registered")
        capabilities = backend.discover_capabilities()
        if capabilities.backend_id != backend_id:
            raise ValueError("backend capability id does not match backend_id")
        self._backends[backend_id] = backend

    def backend_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._backends))

    def discover_backends(self) -> tuple[BackendCapabilities, ...]:
        return tuple(
            self._backends[backend_id].discover_capabilities()
            for backend_id in self.backend_ids()
        )

    def _profile(self, backend_id: str, request: BackendCompatibilityRequest) -> BackendCapabilities:
        backend = self._backend(backend_id)
        by_version = getattr(backend, "capabilities_for_version", None)
        if request.engine_version is not None and callable(by_version):
            profile = by_version(request.engine_version)
            if not isinstance(profile, BackendCapabilities) or profile.backend_id != backend_id:
                raise RuntimeError("invalid version-specific backend profile")
            return profile
        return backend.discover_capabilities()

    def _candidates(
        self, request: BackendCompatibilityRequest
    ) -> Iterator[tuple[str, BackendCapabilities | None, tuple[BackendDiagnostic, ...]]]:
        if not isinstance(request, BackendCompatibilityRequest):
            raise ValueError("request must be BackendCompatibilityRequest")
        ids = (request.backend_id,) if request.backend_id else sorted(
            self._backends, key=lambda key: (key in self._fallback_backends, key)
        )
        for backend_id in ids:
            if backend_id not in self._backends:
                yield backend_id, None, (BackendDiagnostic(
                    "error", "backend-unknown", f"Unknown EDA backend {backend_id!r}."
                ),)
                continue
            profile = self._profile(backend_id, request)
            yield backend_id, profile, self._compatibility_diagnostics(profile, request)

    def compatible_backends(self, request: BackendCompatibilityRequest) -> tuple[BackendCapabilities, ...]:
        return tuple(profile for _, profile, issues in self._candidates(request) if profile is not None and not issues)

    def check_compatibility(self, backend_id: str, request: BackendCompatibilityRequest) -> tuple[BackendDiagnostic, ...]:
        if not isinstance(request, BackendCompatibilityRequest):
            raise ValueError("request must be BackendCompatibilityRequest")
        if request.backend_id is not None and request.backend_id != backend_id:
            return (BackendDiagnostic("error", "backend-id-mismatch", "Requested backend differs from candidate."),)
        return self._compatibility_diagnostics(self._profile(backend_id, request), request)

    def negotiate(self, request: BackendCompatibilityRequest) -> BackendCapabilities:
        """Select by stable identifier within each priority group."""
        failures = {}
        for backend_id, profile, issues in self._candidates(request):
            if profile is not None and not issues:
                return profile
            failures[backend_id] = issues
        raise BackendCompatibilityError(failures)

    def validate_design(
        self, backend_id: str, design: CircuitDesign
    ) -> tuple[BackendDiagnostic, ...]:
        backend = self._backend(backend_id)
        self._require_operation(backend, "validate", design)
        diagnostics = backend.validate_design(design)
        if any(not isinstance(item, BackendDiagnostic) for item in diagnostics):
            raise RuntimeError("backend returned invalid diagnostics")
        return tuple(diagnostics)

    def create_schematic(
        self, backend_id: str, request: SchematicRequest
    ) -> BackendExecution:
        backend = self._backend(backend_id)
        self._require_operation(backend, "schematic", request.design)
        result = backend.create_schematic(request)
        self._validate_execution(backend_id, "schematic", request.design, result)
        return result

    def simulate(
        self, backend_id: str, request: SimulationRequest
    ) -> BackendExecution:
        backend = self._backend(backend_id)
        self._require_operation(backend, "simulate", request.design)
        result = backend.simulate(request)
        self._validate_execution(backend_id, "simulate", request.design, result)
        return result

    def _backend(self, backend_id: str) -> EdaBackend:
        try:
            return self._backends[backend_id]
        except KeyError as exc:
            available = ", ".join(self.backend_ids()) or "none"
            raise KeyError(
                f"unknown EDA backend {backend_id!r}; available backends: {available}"
            ) from exc

    @staticmethod
    def _compatibility_diagnostics(
        capabilities: BackendCapabilities,
        request: BackendCompatibilityRequest,
    ) -> tuple[BackendDiagnostic, ...]:
        diagnostics: list[BackendDiagnostic] = []
        if request.design_schema_version not in capabilities.design_schema_versions:
            diagnostics.append(
                BackendDiagnostic(
                    severity="error",
                    code="design-schema-unsupported",
                    message=(
                        f"Backend {capabilities.backend_id!r} does not support "
                        f"design schema {request.design_schema_version}."
                    ),
                    details={
                        "requested": request.design_schema_version,
                        "supported": list(capabilities.design_schema_versions),
                    },
                )
            )
        if request.operation is not None and request.operation not in capabilities.operations:
            diagnostics.append(
                BackendDiagnostic(
                    severity="error",
                    code="operation-unsupported",
                    message=(
                        f"Backend {capabilities.backend_id!r} does not support "
                        f"operation {request.operation!r}."
                    ),
                    details={
                        "requested": request.operation,
                        "supported": list(capabilities.operations),
                    },
                )
            )
        if request.analysis is not None and request.analysis not in capabilities.analyses:
            diagnostics.append(
                BackendDiagnostic(
                    severity="error",
                    code="analysis-unsupported",
                    message=(
                        f"Backend {capabilities.backend_id!r} does not support "
                        f"analysis {request.analysis!r}."
                    ),
                    details={
                        "requested": request.analysis,
                        "supported": list(capabilities.analyses),
                    },
                )
            )
        if request.engine_version is not None:
            if not capabilities.engine_versions:
                diagnostics.append(
                    BackendDiagnostic(
                        severity="error",
                        code="engine-version-undisclosed",
                        message=(
                            f"Backend {capabilities.backend_id!r} did not declare "
                            "engine versions for an exact-version request."
                        ),
                        details={"requested": request.engine_version, "supported": []},
                    )
                )
            elif request.engine_version not in capabilities.engine_versions:
                diagnostics.append(
                    BackendDiagnostic(
                        severity="error",
                        code="engine-version-unsupported",
                        message=(
                            f"Backend {capabilities.backend_id!r} does not support "
                            f"engine version {request.engine_version!r}."
                        ),
                        details={
                            "requested": request.engine_version,
                            "supported": list(capabilities.engine_versions),
                        },
                    )
                )
        if (
            request.required_platform is not None
            and "any" not in capabilities.platforms
            and request.required_platform not in capabilities.platforms
        ):
            diagnostics.append(
                BackendDiagnostic(
                    severity="error",
                    code="platform-unsupported",
                    message=(
                        f"Backend {capabilities.backend_id!r} does not support "
                        f"platform {request.required_platform!r}."
                    ),
                    details={
                        "requested": request.required_platform,
                        "supported": list(capabilities.platforms),
                    },
                )
            )
        missing_features = sorted(
            set(request.required_features) - set(capabilities.features)
        )
        if missing_features:
            diagnostics.append(
                BackendDiagnostic(
                    severity="error",
                    code="feature-unsupported",
                    message=(
                        f"Backend {capabilities.backend_id!r} lacks requested "
                        f"features: {', '.join(missing_features)}."
                    ),
                    details={
                        "requested": list(request.required_features),
                        "supported": list(capabilities.features),
                        "missing": missing_features,
                    },
                )
            )
        return tuple(diagnostics)

    @staticmethod
    def _require_operation(backend: EdaBackend, operation: str, design: CircuitDesign) -> None:
        profile = backend.discover_capabilities()
        if design.schema_version not in profile.design_schema_versions:
            raise ValueError(f"backend {backend.backend_id!r} does not support design schema {design.schema_version}")
        if operation not in profile.operations:
            raise ValueError(
                f"backend {backend.backend_id!r} does not support {operation!r}"
            )

    @staticmethod
    def _validate_execution(
        backend_id: str,
        operation: str,
        design: CircuitDesign,
        result: BackendExecution,
    ) -> None:
        if not isinstance(result, BackendExecution):
            raise RuntimeError("backend returned an invalid execution result")
        if result.backend_id != backend_id or result.operation != operation:
            raise RuntimeError("backend execution identity does not match the request")
        if result.artifacts.design_id != design.design_id:
            raise RuntimeError("backend artifacts belong to a different design")


__all__ = ["BackendCompatibilityError", "EdaApplicationService"]
