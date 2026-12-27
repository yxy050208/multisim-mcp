"""Offline checks for version drift, native probe isolation and evidence replay."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from multisim_mcp.component_compat import (
    build_component_mapping_matrix, load_manifest_for_version, resolve_component_mapping, resolve_connector_mapping,
)
from multisim_mcp.multisim_client import native_capability_flags
from multisim_mcp.multisim_compat import compatibility_matrix_entry, parse_multisim_version
from multisim_mcp.native_diagnostics import PROG_ID
from tools import run_compatibility_matrix as capture
from tools.verify_version_matrix import verify


class VersionMatrixTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name) / "capture"
        self.runtime = dict(windows=True, runtime_compatible=True, python_bits=32, pywin32_available=True,
                            private_desktop=True, worker_isolated=True, worker_pid=1234,
                            com_registration=dict(registered=True, prog_id=PROG_ID, clsid="class-a"))
        members = ["DoACSweep", "DoDCOperatingPoint"]
        self.probe = dict(version="Multisim 14.3", app_members=["VersionInfo"], circuit_members=members,
                          capabilities=native_capability_flags(members), blank_circuit_created=True)
        process = patch.object(capture, "MultisimWorkerProcess")
        runtime = patch.object(capture, "worker_runtime_diagnostics", return_value=self.runtime)
        self.worker = process.start().return_value
        self.addCleanup(process.stop)
        self.runtime_check = runtime.start()
        self.addCleanup(runtime.stop)
        self.worker.call.return_value = self.probe

    def test_precise_patch_and_invalid_versions(self):
        self.assertEqual(parse_multisim_version(" NI Multisim 14.3.0 "), (14, 3, 0))
        for version in ("14.3.0.1", "14.3beta", "14.3 / 14.2", "not Multisim 14.3", "4" * 5000):
            self.assertEqual(parse_multisim_version(version), (0, 0, 0))
            entry = compatibility_matrix_entry(version, detected_version="14.3", native_probe=self.probe)
            self.assertEqual(entry["status"], "unsupported")

    def test_malformed_versions_cannot_match_via_zero_tuple(self):
        manifest = {"schema_version": 1, "multisim_version": "?", "components": [{
            "logical_family": "connector", "native_name": "HDR", "model_source": "test",
            "pin_signature": ["1"], "verified": True}]}
        part = {"part": "HDR", "pins": [{"number": 1}]}
        self.assertEqual(resolve_connector_mapping(manifest, part, "?")["status"], "unavailable")
        self.assertEqual(resolve_component_mapping(manifest, "connector", "?")["status"], "unavailable")
        (self.output.parent / "components-a.json").write_text(json.dumps(manifest))
        with self.assertRaises(ValueError):
            load_manifest_for_version(self.output.parent, "unknown")

    def test_component_rows_filter_different_declared_versions(self):
        manifest = {"schema_version": 1, "multisim_version": "14.3", "components": [{
            "logical_family": "resistor", "native_name": "R", "model_source": "local",
            "pin_signature": ["1", "2"], "verified": True, "supported_versions": ["14.2"]}]}
        (self.output.parent / "components-a.json").write_text(json.dumps(manifest))
        entry = build_component_mapping_matrix(self.output.parent, ["14.3"])["entries"][0]
        self.assertEqual(entry["mappings"], [])
        self.assertEqual(entry["manifest"]["verified_component_count"], 0)

    def test_failed_introspection_or_inconsistent_probe_never_verifies_api(self):
        for change in ({"version": "14.3.1"}, {"capabilities": {}}, {"circuit_members": []},
                       {"app_members": []}, {"blank_circuit_created": False}):
            entry = compatibility_matrix_entry("14.3", detected_version="14.3", native_probe={**self.probe, **change})
            self.assertEqual(entry["status"], "unverified")
            self.assertEqual(entry["observed_capabilities"], {})

    def test_unconfirmed_private_desktop_or_wrong_bitness_stops_before_activation(self):
        for key, bad in (("worker_isolated", False), ("private_desktop", False), ("python_bits", 64),
                         ("runtime_compatible", False), ("windows", False)):
            with patch.dict(self.runtime, {key: bad}):
                self.assertFalse(capture.run(["14.3"], self.output.parent / key)["verified_api_versions"])
        self.worker.call.assert_not_called()
        self.assertEqual(self.worker.close.call_count, 5)

    def test_timeout_does_not_replay_native_probe(self):
        self.worker.call.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            capture.run(["14.3"], self.output)
        self.worker.call.assert_called_once()
        self.worker.close.assert_called_once()
        self.assertFalse((self.output / "manifest.json").exists())

    def test_replaced_worker_or_registration_discards_same_version_probe(self):
        for index, change in enumerate((
            {"worker_pid": 1235}, {"com_registration": {"registered": False}},
            {"com_registration": dict(self.runtime["com_registration"], clsid="class-b")},
            {"private_desktop": False},
        )):
            self.runtime_check.side_effect = [self.runtime, {**self.runtime, **change}]
            output = self.output / str(index)
            matrix = capture.run(["14.3"], output)
            self.assertEqual(matrix["capture_failure"], "environment_changed")
            self.assertFalse(matrix["verified_api_versions"])
            self.assertFalse((output / "native-api.json").exists())
        self.assertEqual(self.worker.call.call_count, 4)

    def test_missing_version_or_bad_probe_never_published(self):
        for index, change in enumerate((
            {"version": ""}, {"version": "14.3 / 14.2"}, {"version": 14.3},
            {"blank_circuit_created": False}, {"circuit_members": []},
            {"capabilities": dict(self.probe["capabilities"], analysis_api=1)},
        )):
            self.worker.call.return_value = {**self.probe, **change}
            output = self.output / str(index)
            matrix = capture.run([], output)
            self.assertIn(matrix["capture_failure"], {"unknown_version", "incomplete_probe"})
            self.assertFalse(matrix["verified_api_versions"])
            self.assertFalse((output / "native-api.json").exists())

    def test_denied_probe_cannot_reuse_prior_verification(self):
        for index, (reason, license_status) in enumerate((
            ("license_rejected", "rejected"), ("access_denied", "unknown"),
        )):
            error = RuntimeError("private vendor text")
            error.native_diagnostic = {"stage": "NewFile", "reason": reason}
            self.worker.call.side_effect = error
            output = self.output / str(index)
            matrix = capture.run(["14.3"], output)
            self.assertEqual(matrix["capture_failure"], reason)
            self.assertEqual(matrix["runtime_error"]["license_status"], license_status)
            self.assertEqual(matrix["runtime_error"]["connection"], "unconfirmed")
            self.assertNotIn("private vendor text", (output / "matrix.json").read_text(encoding="utf-8"))
            self.assertFalse(matrix["verified_api_versions"])
            self.assertFalse((output / "native-api.json").exists())
        self.worker.call.side_effect = None
        self.assertEqual(capture.run(["14.3"], self.output / "repaired")["verified_api_versions"], ["14.3"])
        self.assertEqual(self.worker.call.call_count, 3)

    def test_independent_versions_and_same_version_ambiguity(self):
        targets = ["14.0", "14.2", "14.3", "14.3.1", "14.4", "?"]
        paths = []
        for version in ("14.0", "Multisim 14.3", "NI Multisim 14.3.0"):
            self.worker.call.return_value = {**self.probe, "version": version}
            paths.append(self.output / version)
            capture.run(targets, paths[-1])
        result = verify(targets, paths[:2])
        self.assertFalse(result["native_run"])
        self.assertEqual(set(result["capture_manifests"]), {"14.0", "Multisim 14.3"})
        self.assertEqual([entry["recorded_api"] for entry in result["targets"]], [
            "api-verified", "unverified", "api-verified", "unverified", "unverified", "unsupported",
        ])
        self.assertEqual(result["targets"][0]["mapping_count"], 0)
        with self.assertRaisesRegex(ValueError, "Duplicate capture"):
            verify(targets, paths)

    def test_replay_rejects_failed_runtime_even_with_fresh_hashes(self):
        capture.run(["14.3"], self.output)
        for change in ({"private_desktop": False}, {"worker_isolated": False},
                       {"com_registration": {"registered": False}}):
            capture._write_json(self.output / "runtime.json", {**self.runtime, **change})
            capture._write_manifest(self.output)
            with self.assertRaisesRegex(ValueError, "unsafe or failed"):
                verify(["14.3"], self.output)

    def test_cross_version_replay_separates_api_and_component_records(self):
        targets = ["14.0", "14.1", "14.2", "14.3", "14.3.1", "14.4"]
        self.assertTrue(all(row["recorded_api"] == "unverified" for row in verify(targets)["targets"]))
        capture.run(targets, self.output)
        result = verify(targets, self.output)
        self.assertFalse(result["native_run"])
        self.worker.call.assert_called_once_with("client", "native_capability_probe", create_blank=True, rpc_timeout=30)
        self.worker.close.assert_called_once()
        for entry in result["targets"]:
            version_match = entry["version"] == "14.3"
            self.assertEqual(entry["recorded_api"] == "api-verified", version_match)
            self.assertEqual(entry["mapping_count"] > 0, version_match)

    def test_changed_evidence_and_false_claims_are_rejected(self):
        capture.run(["14.3"], self.output)
        path = self.output / "native-api.json"
        path.write_bytes(path.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "integrity"):
            verify(["14.3"], self.output)
        self.probe["version"] = "14.3.1"
        capture._write_json(path, self.probe)
        capture._write_manifest(self.output)
        with self.assertRaisesRegex(ValueError, "versions disagree"):
            verify(["14.3"], self.output)
        self.probe["version"] = "14.3"
        self.probe["capabilities"]["native_temperature_control"] = True
        capture._write_json(path, self.probe)
        capture._write_manifest(self.output)
        with self.assertRaisesRegex(ValueError, "capability flags"):
            verify(["14.3"], self.output)
