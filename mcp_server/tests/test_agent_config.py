import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tools.generate_agent_config import build_config


class AgentConfigTest(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt" and shutil.which("powershell.exe"), "requires Windows PowerShell")
    def test_powershell_installer_detects_interpreter_word_size(self):
        installer = Path(__file__).resolve().parents[2] / "tools" / "install-agent.ps1"
        with tempfile.TemporaryDirectory(prefix="EDA agent ") as directory:
            result = subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(installer),
                 "-Client", "all", "-Python32", sys.executable, "-Output", directory],
                capture_output=True, text=True, errors="replace", timeout=30,
            )
            output = Path(directory)
            if struct.calcsize("P") == 4:
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual({p.stem for p in output.glob("*.json")},
                                 {"qwen", "chatgpt", "clawcode", "workbody", "deepseek"})
                for path in output.glob("*.json"):
                    config = json.loads(path.read_text(encoding="utf-8"))
                    self.assertTrue(Path(config["mcpServers"]["multisim"]["command"][0]).samefile(sys.executable))
            else:
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("detected 64", result.stderr)
                self.assertEqual(list(output.iterdir()), [])

    def test_supported_clients_share_worker_shape(self):
        for client in ("qwen", "chatgpt", "clawcode", "workbody", "deepseek"):
            config = build_config(client, r"C:\Python32\python.exe", "repo", "work")
            self.assertEqual(config["mcpServers"]["multisim"]["command"][0], r"C:\Python32\python.exe")
            self.assertEqual(config["runtime"]["worker_python_bits"], 32)
            self.assertTrue(config["mcpServers"]["multisim"]["env"]["PYTHONPATH"].endswith("mcp_server"))

    def test_output_is_json_serializable(self):
        with tempfile.TemporaryDirectory() as tmp:
            value = build_config("qwen", "python32", "repo", "work")
            Path(tmp, "config.json").write_text(json.dumps(value), encoding="utf-8")
