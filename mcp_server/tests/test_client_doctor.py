import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from multisim_mcp.cli import main
from multisim_mcp.client_doctor import diagnose, inspect_config
from multisim_mcp.connections import render_client_config


class ClientDoctorTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "test.json"
        self.payload = json.loads(render_client_config("workbuddy", platform="multisim", on_demand=True))
        self.spec = self.payload["mcpServers"]["eda-multisim"]

    def write(self, data):
        self.path.write_text(json.dumps(data), encoding="utf8")

    def test_real_probe_is_separate_from_host_and_eda(self):
        self.write(self.payload)
        before = self.path.read_bytes()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(["doctor", "--client", "workbody", "--config", str(self.path), "--lang", "zh", "--json"])
        report = json.loads(output.getvalue())
        self.assertEqual(code, 0, report)
        self.assertEqual(report["initial_count"], 2)
        self.assertTrue(report["refresh_checked"])
        self.assertEqual(report["host_call"], "unverified")
        self.assertEqual(report["eda"], "unverified")
        self.assertEqual(before, self.path.read_bytes())

    @patch("multisim_mcp.client_doctor.probe", new_callable=AsyncMock)
    def test_refuse_launch_disabled_secrets_wrong_platform_and_duplicates(self, mock):
        for update, expected in [
            ({"command": "untrusted"}, "python"), ({"args": ["wrong"]}, "launch"),
            ({"disabled": True}, "disabled"), ({"enabled": False}, "disabled"),
            ({"env": {"MULTISIM_MCP_PLATFORM": "ngspice"}}, "scope"),
            ({"env": {"MULTISIM_MCP_TOOL_PROFILE": "unknown"}}, "scope"),
            ({"env": {"MULTISIM_MCP_ON_DEMAND": "maybe"}}, "scope"),
            ({"env": {"PYTHONPATH": "untrusted"}}, "python"),
            ({"env": {"HUNYUAN_API_KEY": "do-not-print"}}, "secret"),
        ]:
            self.write({"mcpServers": {"eda-multisim": {**self.spec, **update}}})
            report = diagnose("workbuddy", self.path, None, "en")
            self.assertFalse(report["success"])
            self.assertEqual(report["config"], expected)
            self.assertNotIn("do-not-print", json.dumps(report))
        self.path.write_text('{"mcpServers": {}, "mcpServers": {}}', encoding="utf8")
        self.assertEqual(diagnose("workbuddy", self.path, None, "en")["config"], "invalid")
        mock.assert_not_called()

    def test_select_and_bound_files(self):
        self.assertEqual(inspect_config("workbuddy", self.path, None)[0], "missing")
        self.write({"mcpServers": {"a": self.spec, "b": self.spec}})
        self.assertEqual(inspect_config("workbuddy", self.path, None)[0], "ambiguous")
        self.assertEqual(inspect_config("workbuddy", self.path, "a")[0], "ok")
        self.assertEqual(inspect_config("workbuddy", self.path, "c")[0], "absent")
        self.path.write_bytes(b" " * (1024 * 1024 + 1))
        self.assertEqual(inspect_config("workbuddy", self.path, None)[0], "invalid")
        self.path.write_text(render_client_config("grok", platform="kicad"), encoding="utf8")
        self.assertEqual(inspect_config("grok", self.path, None)[0],
                         "ok" if sys.version_info >= (3, 11) else "unsupported")

    @patch("multisim_mcp.client_doctor.probe", new_callable=AsyncMock)
    def test_timeout_no_retry_or_error_leak(self, probe):
        self.write(self.payload)
        with patch("multisim_mcp.client_doctor.default_path", return_value=self.path):
            probe.side_effect = TimeoutError("unredacted error")
            report = diagnose("workbuddy", None, None, "zh")
        self.assertEqual(report["local_mcp"], "timeout")
        self.assertNotIn("unredacted", str(report))
        probe.assert_awaited_once_with(platform="multisim", profile="full", on_demand=True)
