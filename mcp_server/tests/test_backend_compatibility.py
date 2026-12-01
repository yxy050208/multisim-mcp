from __future__ import annotations

import unittest

from multisim_mcp.eda_backend import (
    BackendCapabilities,
    BackendCompatibilityRequest,
)
from multisim_mcp.eda_service import (
    BackendCompatibilityError,
    EdaApplicationService,
)
from multisim_mcp.multisim_backend import MultisimBackend


class BackendCompatibilityTest(unittest.TestCase):
    def _service(self) -> EdaApplicationService:
        return EdaApplicationService(
            [
                MultisimBackend(
                    lambda *args, **kwargs: {},
                    lambda *args, **kwargs: {},
                )
            ]
        )

    def test_capability_versions_and_features_round_trip(self) -> None:
        capabilities = self._service().discover_backends()[0]
        encoded = capabilities.to_dict()
        decoded = BackendCapabilities.from_dict(encoded)

        self.assertEqual(decoded.to_dict(), encoded)
        self.assertEqual(decoded.engine_versions, ("14.3",))
        self.assertEqual(decoded.design_schema_versions, (1,))
        self.assertEqual(
            decoded.features,
            ("batch", "editable-schematic", "source-netlist", "vendor-models"),
        )

    def test_request_round_trip_and_deterministic_negotiation(self) -> None:
        request = BackendCompatibilityRequest(
            operation="simulate",
            analysis="tran",
            design_schema_version=1,
            engine_version="14.3",
            required_platform="windows",
            required_features=("source-netlist", "vendor-models"),
        )
        restored = BackendCompatibilityRequest.from_dict(request.to_dict())

        self.assertEqual(restored, request)
        selected = self._service().negotiate(restored)
        self.assertEqual(selected.backend_id, "multisim")
        self.assertEqual(
            tuple(item.backend_id for item in self._service().compatible_backends(restored)),
            ("multisim",),
        )

    def test_rejection_exposes_structured_diagnostics(self) -> None:
        request = BackendCompatibilityRequest(
            operation="simulate",
            analysis="ac",
            engine_version="15.0",
            required_features=("arbitrary-topology",),
        )

        with self.assertRaises(BackendCompatibilityError) as context:
            self._service().negotiate(request)

        diagnostics = context.exception.diagnostics["multisim"]
        codes = {item.code for item in diagnostics}
        self.assertIn("engine-version-unsupported", codes)
        self.assertIn("feature-unsupported", codes)
        self.assertIn("no compatible EDA backend", str(context.exception))


if __name__ == "__main__":
    unittest.main()
