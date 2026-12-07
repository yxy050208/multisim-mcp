"""Discovery for the board-review connection, which operates on existing projects."""
from .eda_backend import BackendCapabilities, BackendDiagnostic
from .lceda_board import VERSION


class LcedaReviewBackend:
    backend_id = "lceda-pro"

    def discover_capabilities(self):
        return BackendCapabilities(
            backend_id=self.backend_id, display_name="LCEDA Pro revision review", operations=(), analyses=(),
            platforms=("windows", "linux", "macos"), requires_local_runtime=False, supports_editable_schematic=False,
            supports_vendor_models=False, supports_batch=True, engine_versions=(VERSION,),
            features=("board-revision-comparison", "native-rule-report-locations", "dc-fixture", "waveform-csv",
                      "native-erc-import", "native-drc-import", "two-layer-fabrication-continuity",
                      "four-layer-fabrication-continuity"),
            metadata={"project_format": ".epro2", "project_extensions": [".epro", ".epro2"],
                      "native_capture_requires": "open registered desktop editor session"},
        )

    def validate_design(self, design):
        return (BackendDiagnostic("error", "review-existing-project", "Supply two EasyEDA Pro V3 (.epro or .epro2) revisions."),)

    def create_schematic(self, request):
        raise ValueError("This connection reviews existing EasyEDA Pro V3 projects")

    def simulate(self, request):
        raise ValueError("Use compare_board_revisions with a DC fixture or exported waveform pair")
