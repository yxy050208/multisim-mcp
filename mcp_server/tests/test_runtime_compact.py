"""Bound runtime diagnostics without weakening discovery or activation evidence."""
import json
import os
from unittest import TestCase
from unittest.mock import patch

from multisim_mcp import server, __version__
from multisim_mcp.platform_profiles import PLATFORM_PROFILES
from multisim_mcp.tool_discovery import ToolWindow
from multisim_mcp.tool_profiles import ALL_TOOL_NAMES


class CompactRuntimeTest(TestCase):
    def setUp(self):
        self.start(patch.dict(os.environ, MULTISIM_MCP_COMPACT_TRANSIENT="0"))
        self.start(patch.object(server, "_TOOL_PROFILE", "full"))
        self.start(patch.object(server, "_WINDOW", ToolWindow(ALL_TOOL_NAMES, False)))
        self.start(patch.object(server, "_PLATFORM_ID", None))
        self.start(patch.object(server, "_PLATFORM", None))
        self.worker = self.start(patch.object(server, "worker_runtime_diagnostics", side_effect=lambda _: {
            "multisim_mcp": __version__, "frontend_python_bits": 64, "python_bits": 32,
            "runtime_compatible": True, "pywin32_available": True,
            "private_desktop": True, "worker_isolated": True, "worker_pid": 111,
            "worker_version_check": {"frontend_version": __version__, "status": "match",
                                     "worker_version": __version__, "hint": "private_path"},
            "python_executable": "private_path", "worker_error": "private_log",
        }))
        self.templates = self.start(patch.object(server, "template_completeness", return_value={
            "search_paths": [], "core_missing_kinds": ["R"], "extended_missing_kinds": ["TIMER8"],
            "unavailable_kinds": ["R", "TIMER8"], "missing_by_kind": {"R": ["private_path"]},
            "complete": False, "maintenance": {"state": "fallback", "reason": "decoder_timeout"},
        }))
        self.start(patch.object(server.NgspiceBackend, "probe_runtime", return_value={
            "available": True, "version": "ngspice-47\nprivate_log", "executable": "private_path",
        }))

    def start(self, change):
        self.addCleanup(change.stop)
        return change.start()

    def test_default_full_is_unchanged_and_summary_preserves_the_verdict(self):
        original = server.runtime_status("14.3")
        self.assertEqual(original, server.runtime_status("14.3", compact=False))
        small = server.runtime_status("14.3", compact=True)
        self.assertEqual(self.worker.call_count, 3)
        self.assertTrue(small["compact"])
        self.assertNotIn("compact", original)
        self.assertIn("agent_workflow", original["api_contract"])
        self.assertEqual(small["api_contract"]["server_version"], __version__)
        self.assertEqual(small["worker_version_check"]["frontend_version"], __version__)
        self.assertEqual(small["worker_version_check"]["status"], "match")
        self.assertEqual(small["api_contract"]["engineering"]["component_mappings"]["target_version"], "14.3")
        for name in ("worker_isolated", "private_desktop", "worker_pid", "python_bits",
                     "frontend_python_bits", "pywin32_available", "multisim_mcp",
                     "support_summary", "schematic_templates_ready", "schematic_templates_status",
                     "unavailable_component_kinds", "template_maintenance"):
            self.assertEqual(small[name], original[name])
        self.assertFalse(small["engineering_runtime"]["activation_checked"])
        self.assertFalse(small["engineering_runtime"]["current_machine_native_verified"])
        self.assertEqual(small["ngspice_runtime"]["version"], "47")
        self.assertNotIn("private_path", json.dumps(small))
        self.assertNotIn("private_log", json.dumps(small))
        self.assertLess(len(json.dumps(small)), len(json.dumps(original)) // 5)

    def test_first_use_and_worker_fault_are_not_hidden_by_compaction(self):
        self.worker.side_effect = None
        self.worker.return_value = {
            "runtime_compatible": False,
            "com_registration": {"status": "missing_binary"},
            "worker_diagnostic": {"stage": "worker", "reason": "missing_pywin32"},
            "worker_error": "private_log",
        }
        self.templates.return_value["maintenance"] = {"state": "pending"}
        small = server.runtime_status(compact=True)
        self.assertFalse(small["schematic_templates_ready"])
        self.assertEqual(small["template_maintenance"]["state"], "pending")
        support = small["support_summary"]
        self.assertEqual(support["com_registration"], "missing_binary")
        self.assertEqual(support["worker_diagnostic"]["reason"], "missing_pywin32")
        self.assertEqual(support["license_status"], "unknown")
        self.assertEqual(support["connection"], "not_run")
        self.assertNotIn("private_log", json.dumps(small))

    def test_recovered_worker_distinguishes_installed_and_running_versions(self):
        self.worker.side_effect = None
        self.worker.return_value = {
            "multisim_mcp": __version__, "worker_installed_version": "1.3.1",
            "worker_version_check": {"status": "older", "worker_version": "1.3.1"},
            "worker_recovery": {"reason": "worker_package", "action": "frontend_code",
                                "attempts": 1, "log": "private_log"},
        }
        small = server.runtime_status(compact=True)
        self.assertEqual(small["multisim_mcp"], __version__)
        self.assertEqual(small["worker_installed_version"], "1.3.1")
        self.assertEqual(small["worker_version_check"]["status"], "older")
        self.assertEqual(small["support_summary"]["worker_recovery"], "worker_package")
        self.assertEqual(small["worker_recovery"]["action"], "frontend_code")
        self.assertNotIn("private_log", json.dumps(small))

    def test_compact_defaults_and_full_override_in_each_profile(self):
        for profile, transient, discovery in (("experiment", "0", False), ("full", "1", False),
                                               ("core", "0", True)):
            with self.subTest(profile=profile), patch.object(server, "_TOOL_PROFILE", profile), \
                    patch.dict(os.environ, MULTISIM_MCP_COMPACT_TRANSIENT=transient), \
                    patch.object(server, "_WINDOW", ToolWindow(ALL_TOOL_NAMES, discovery)):
                small = server.runtime_status()
                full = server.runtime_status(compact=False)
                self.assertTrue(small["compact"])
                self.assertEqual(small["tool_profile"]["name"], profile)
                self.assertIn("missing_component_templates", full)
                self.assertNotIn("missing_component_templates", small)
                if discovery:
                    self.assertEqual(small["tool_profile"]["visible_tools"], ["discover_tools", "runtime_status"])

    def test_backend_rejections_stay_explicit_without_raw_details(self):
        rejected = server.runtime_status(backend_requirements={"backend_id": "unknown"}, compact=True)
        selection = rejected["backend_selection"]
        self.assertIsNone(selection["selected"])
        self.assertEqual(selection["diagnostics"]["unknown"][0]["code"], "backend-unknown")
        with self.assertRaises(ValueError):
            server.runtime_status(target_version="invalid", compact=True)

    def test_multisim_profile_keeps_maintenance_and_sanitized_failure(self):
        native = {
            "available": False, "activation_checked": False, "full_workflow_ready": False,
            "support_summary": {"license_status": "unknown", "worker_diagnostic": {"reason": "failed"}},
            "checks": [
                {"id": "schematic.template_pack", "status": "warn", "search_paths": ["private_path"],
                 "unavailable_kinds": ["TIMER8"], "local_pack": {"manifest": "private_path",
                                                                 "maintenance": {"state": "limited"}}},
                {"id": "multisim.com_registration", "status": "fail", "message": "private_log"},
            ],
        }
        profile = PLATFORM_PROFILES["multisim"]
        with patch.object(server, "_PLATFORM_ID", "multisim"), patch.object(server, "_PLATFORM", profile), \
                patch("multisim_mcp.cli_doctor.collect_doctor_report", return_value={
                    **native, "automation_ready": False,
                }):
            result = server.runtime_status(compact=True)["native_runtime"]
        self.worker.assert_not_called()
        self.assertFalse(result["available"])
        self.assertFalse(result["activation_checked"])
        self.assertEqual(result["support_summary"], native["support_summary"])
        self.assertEqual(result["checks"][0]["local_pack"], {"maintenance": {"state": "limited"}})
        self.assertEqual(result["checks"][0]["unavailable_kinds"], ["TIMER8"])
        self.assertEqual(result["checks"][1]["status"], "fail")
        self.assertNotIn("private_", json.dumps(result))
