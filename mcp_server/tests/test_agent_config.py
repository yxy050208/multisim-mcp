import io
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tools import generate_agent_config
from tools.generate_agent_config import build_config, render_config
from multisim_mcp.cli import client_extension, render_client_config
from unittest.mock import patch


class AgentConfigTest(unittest.TestCase):
    def test_custom_decoder_and_first_pack_paths_are_forwarded(self):
        with tempfile.TemporaryDirectory() as tmp:
            values = {"MULTISIM_MCP_" + key: str(Path(tmp) / name)
                      for key, name in (("EWD", "ewd.js"), ("EWE", "ewe.js"), ("PACK_HOME", "packs"))}
            with patch.dict(os.environ, values):
                env = build_config("qwen", sys.executable, tmp, tmp)["mcpServers"]["multisim"]["env"]
            for key, value in values.items():
                self.assertEqual(Path(env[key]), Path(value))

    @unittest.skipUnless(os.name == "nt" and shutil.which("powershell.exe"), "requires Windows PowerShell")
    def test_powershell_installer_detects_interpreter_word_size(self):
        installer = Path(__file__).resolve().parents[2] / "tools" / "install-agent.ps1"
        with tempfile.TemporaryDirectory(prefix="EDA agent ") as directory:
            hook = Path(directory, "hooks")
            hook.mkdir()
            counter = hook / "starts"
            (hook / "sitecustomize.py").write_text(
                'from pathlib import Path\n'
                'with Path(__file__).with_name("starts").open("a") as f: f.write("1")\n',
                encoding="utf-8",
            )
            env = dict(os.environ, PYTHONPATH=str(hook) + os.pathsep + os.getenv("PYTHONPATH", ""))
            output = Path(directory, "new configs")
            result = subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(installer),
                 "-Client", "all", "-Python32", sys.executable, "-Output", str(output)],
                capture_output=True, text=True, errors="replace", timeout=30, env=env,
            )
            self.assertEqual(counter.read_text(), "1", result.stderr)
            if struct.calcsize("P") == 4:
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual({p.stem for p in output.glob("*.json")},
                                 {"qwen", "chatgpt", "clawcode", "workbody", "deepseek",
                                  "qwen-code", "claude-code", "workbuddy", "grok-ui",
                                  "cc-switch", "hunyuan"})
                self.assertIn("[mcp_servers.multisim]", (output / "grok.toml").read_text("utf-8"))
                for path in output.glob("*.json"):
                    config = json.loads(path.read_text(encoding="utf-8"))
                    self.assertTrue(Path(config["mcpServers"]["multisim"]["command"]).samefile(sys.executable))
            else:
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("detected 64", result.stderr)
                self.assertFalse(output.exists())

    def test_upgrade_keeps_existing_fragments_and_repairs_missing_ones(self):
        with tempfile.TemporaryDirectory() as directory, patch("sys.stdout", new_callable=io.StringIO) as stdout:
            root = Path(directory)
            custom = root / "qwen.json"
            custom.write_bytes(b'\xef\xbb\xbf{"other": true}\r\n')
            (root / "grok.toml").write_bytes(b"# custom\r\n")
            args = ["--client", "all", "--output-dir", directory, "--python32", "worker",
                    "--python", "frontend", "--on-demand"]
            self.assertEqual(generate_agent_config.main(args), 0)
            self.assertEqual(custom.read_bytes(), b'\xef\xbb\xbf{"other": true}\r\n')
            self.assertEqual((root / "grok.toml").read_bytes(), b"# custom\r\n")
            self.assertIn("qwen.json", stdout.getvalue())
            self.assertEqual(len(list(root.iterdir())), 12)
            new = json.loads((root / "workbody.json").read_text("utf-8"))["mcpServers"]["multisim"]
            self.assertEqual(new["command"], os.path.abspath("frontend"))
            self.assertEqual(new["env"]["MULTISIM_MCP_ON_DEMAND"], "1")
            self.assertEqual(new["env"]["MULTISIM_MCP_WORKER_PYTHON"], os.path.abspath("worker"))
            before = {p: p.stat().st_mtime_ns for p in root.iterdir()}
            self.assertEqual(generate_agent_config.main(args), 0)
            self.assertEqual({p: p.stat().st_mtime_ns for p in root.iterdir()}, before)
            self.assertEqual(generate_agent_config.main(
                ["--client", "gork", "--output-dir", directory, "--force"]), 0)
            self.assertIn("[mcp_servers.multisim]", (root / "gork.toml").read_text("utf-8"))
            self.assertEqual(generate_agent_config.main(args + ["--force"]), 0)
            self.assertIn("mcpServers", json.loads(custom.read_text("utf-8")))

    def test_rollback_restores_custom_bytes_and_removes_only_own_additions(self):
        with tempfile.TemporaryDirectory() as directory:
            # The generator resolves --output-dir, including Windows short names.
            root = Path(directory).resolve()
            old = b'\xef\xbb\xbf{"custom": true}\r\n'
            (root / "qwen.json").write_bytes(old)
            (root / "clawcode.json").write_bytes(b"locked")
            original_replace = os.replace

            def fail_one(source, dest):
                if Path(dest) == root / "clawcode.json":
                    raise PermissionError("locked")
                return original_replace(source, dest)

            with patch("os.replace", side_effect=fail_one), patch("sys.stderr", new_callable=io.StringIO) as stderr:
                with self.assertRaises(SystemExit):
                    generate_agent_config.main(["--client", "all", "--output-dir", directory, "--force"])
                self.assertIn("locked", stderr.getvalue())
            self.assertEqual({p.name: p.read_bytes() for p in root.iterdir()},
                             {"qwen.json": old, "clawcode.json": b"locked"})

    def test_single_file_generator_still_requires_force_on_conflict(self):
        with tempfile.TemporaryDirectory() as directory, patch("sys.stderr", new_callable=io.StringIO):
            path = Path(directory, "custom.json")
            path.write_text("custom", encoding="utf-8")
            with self.assertRaises(SystemExit):
                generate_agent_config.main(["--client", "qwen", "--output", str(path)])
            self.assertEqual(path.read_bytes(), b"custom")

    def test_rollback_preserves_concurrent_edits_and_reports_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            first = root / "qwen.json"
            second = root / "chatgpt.json"
            first.write_bytes(b"custom")
            second.write_bytes(b"locked")
            original_replace = os.replace

            def edit_and_fail(source, dest):
                if Path(dest) == second:
                    first.write_bytes(b"concurrent edit")
                    raise PermissionError("locked")
                return original_replace(source, dest)

            with patch("os.replace", side_effect=edit_and_fail), patch("sys.stderr", new_callable=io.StringIO) as stderr:
                with self.assertRaises(SystemExit):
                    generate_agent_config.main(["--client", "all", "--output-dir", directory, "--force"])
            self.assertEqual(first.read_bytes(), b"concurrent edit")
            self.assertEqual(second.read_bytes(), b"locked")
            recovery, = root.glob(".eda-config-*")
            self.assertIn(str(recovery), stderr.getvalue())
            self.assertEqual((recovery / "qwen.json.bak").read_bytes(), b"custom")

    def test_source_and_installed_configs_use_separate_args_and_worker(self):
        for name in ("qwen", "chatgpt", "clawcode", "workbody", "deepseek", "grok-ui", "cc-switch"):
            with self.subTest(client=name):
                config = json.loads(render_config(name, "worker32", "repo", None, frontend="frontend"))
                self.assertEqual(set(config), {"mcpServers"})
                server = config["mcpServers"]["multisim"]
                self.assertEqual(server["command"], os.path.abspath("frontend"))
                self.assertEqual(server["args"], ["-m", "multisim_mcp.server"])
                self.assertEqual(server["env"]["MULTISIM_MCP_WORKER_PYTHON"], os.path.abspath("worker32"))
                self.assertTrue(server["env"]["PYTHONPATH"].endswith("mcp_server"))

    def test_aliases_and_host_types(self):
        for alias, canonical in (("qwen", "qwen-code"), ("clawcode", "claude-code"),
                                 ("claudecode", "claude-code"), ("workbody", "workbuddy"),
                                 ("ccswitch", "cc-switch"), ("gork", "grok"), ("混元", "hunyuan")):
            self.assertEqual(render_client_config(alias), render_client_config(canonical))
            self.assertEqual(client_extension(alias), client_extension(canonical))
        for name in ("claude-code", "workbuddy", "cc-switch", "qwen", "grok-ui"):
            spec = json.loads(render_client_config(name, platform="multisim"))["mcpServers"]["eda-multisim"]
            self.assertEqual(spec["env"]["MULTISIM_MCP_COMPACT_TRANSIENT"], "1")
            self.assertNotIn("trust", spec)
            if name in ("workbuddy", "qwen"):
                self.assertEqual(spec["timeout"], 120000)
            if name in ("claude-code", "workbuddy", "cc-switch"):
                self.assertEqual(spec["type"], "stdio")

    def test_grok_toml_quotes_dotted_names(self):
        text = render_client_config("gork", server_name="eda.lab", platform="kicad")
        self.assertIn('[mcp_servers."eda.lab"]', text)
        self.assertIn("tool_timeout_sec = 120", text)
        if sys.version_info >= (3, 11):
            import tomllib
            server = tomllib.loads(text)["mcp_servers"]["eda.lab"]
            self.assertEqual(server["env"], {"MULTISIM_MCP_PLATFORM": "kicad"})
            self.assertEqual(server["args"], ["-m", "multisim_mcp.server"])

    def test_hunyuan_host_does_not_inline_credentials_or_read_endpoint_overrides(self):
        with patch.dict(os.environ, HUNYUAN_API_KEY="secret-test-value", HUNYUAN_BASE_URL="https://unsafe.invalid"):
            text = render_client_config("hunyuan", platform="lceda-pro")
        self.assertNotIn("secret-test-value", text)
        self.assertNotIn("unsafe.invalid", text)
        data = json.loads(text)
        model = data["modelProviders"]["openai"][0]
        self.assertEqual(model["envKey"], "HUNYUAN_API_KEY")
        self.assertEqual(data["model"]["name"], model["id"])
        self.assertEqual(data["security"]["auth"]["selectedType"], "openai")
        self.assertNotIn("HUNYUAN_API_KEY", json.dumps(data["mcpServers"]))

    def test_new_client_compact_default_allows_explicit_waveform(self):
        from multisim_mcp import server

        raw = dict(ready=True, output="V(out)", rows=[[0, 1], [1, 2]])
        with (patch.dict(os.environ, MULTISIM_MCP_COMPACT_TRANSIENT="1"),
              patch.object(server, "_TOOL_PROFILE", "full"), patch.object(server, "client") as client):
            client.run_transient.return_value = raw
            self.assertNotIn("rows", server.run_transient())
            self.assertEqual(server.run_transient(compact=False), raw)

    def test_output_is_json_serializable(self):
        with tempfile.TemporaryDirectory() as tmp:
            value = build_config("qwen", "python32", "repo", "work")
            Path(tmp, "config.json").write_text(json.dumps(value), encoding="utf-8")
