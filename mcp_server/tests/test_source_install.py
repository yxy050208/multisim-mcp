"""Regression checks for single- and multi-platform source installation."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from multisim_mcp.platform_profiles import PLATFORM_ENV


ROOT = Path(__file__).resolve().parents[2]
with patch.object(sys, "path", sys.path.copy()):
    install = runpy.run_path(str(ROOT / "install.py"))["main"]


class SourceInstallTest(unittest.TestCase):
    def setUp(self):
        # These tests cover the ordinary cold pip path regardless of whether
        # the CI host already has an identical checkout installed.
        probe = patch.object(install.__globals__["install_runtime"], "inspect_runtime",
                             return_value={"ready": False, "local_build": False})
        probe.start()
        self.addCleanup(probe.stop)

    def test_worker_connections_render_before_pip_installs_dependencies(self):
        # Exercise the source checkout without user, system or venv site-packages.
        script = """
import json, runpy, sys
render = runpy.run_path(sys.argv[1])["render_client_config"]
for platform in ("all", "multisim"):
    config = json.loads(render("generic", platform=platform, worker_python=sys.argv[2]))
    assert config["env"]["MULTISIM_MCP_WORKER_PYTHON"] == sys.argv[2]
assert "multisim_mcp.com_worker_client" not in sys.modules
"""
        subprocess.run([sys.executable, "-I", "-S", "-B", "-c", script,
                        str(ROOT / "install.py"), str(Path(sys.executable).resolve())], check=True)

    def test_first_setup_distinguishes_limited_from_complete_templates(self):
        initialize = install.__globals__["initialize_multisim"]
        for count, missing in ((207, ["TIMER8"]), (217, [])):
            result = {"state": "initialized", "files": count, "missing": missing}
            with (self.subTest(missing=missing), redirect_stderr(StringIO()) as status,
                  patch.dict(install.__globals__, os=SimpleNamespace(name="nt", environ={})),
                  patch("subprocess.run", return_value=subprocess.CompletedProcess(
                      [], 0, stdout=json.dumps(result))) as setup):
                initialize(None)
                setup.assert_called_once()
                message = status.getvalue()
                if missing:
                    self.assertIn("limited 207", message)
                    self.assertIn("TIMER8", message)
                    self.assertIn("LM555CN", message)
                    self.assertIn("MULTISIM_MCP_LICENSED_PACK", message)
                    self.assertNotIn("initialized", message)
                else:
                    self.assertEqual(message.strip(), "Multisim templates initialized 217")

    @unittest.skipUnless(os.name == "nt", "Windows source installer")
    def test_first_native_setup_is_optional_and_inherits_worker(self):
        with (tempfile.TemporaryDirectory() as tmp, patch("subprocess.run") as run,
              patch.dict(os.environ, {"MULTISIM_MCP_TEMPLATE_DIR": ""}),
              redirect_stdout(StringIO()), redirect_stderr(StringIO())):
            run.side_effect = [None, None, OSError("unavailable")]
            args = ["multisim", "--worker-python", sys.executable, "--output-dir", tmp]
            self.assertEqual(install(args), 0)
            call = run.call_args_list[-1]
            self.assertEqual(call.args[0][-1], "multisim_mcp.first_run")
            self.assertEqual(call.kwargs["env"]["MULTISIM_MCP_WORKER_PYTHON"], str(Path(sys.executable).resolve()))
            self.assertTrue((Path(tmp) / "eda-multisim.json").is_file())
            run.reset_mock(side_effect=True)
            with patch.dict(os.environ, {"MULTISIM_MCP_TEMPLATE_DIR": tmp}):
                self.assertEqual(install(["multisim", "--output-dir", tmp, "--force"]), 0)
            run.assert_called_once()

    def test_host_formats_and_aliases_follow_platform_selection(self):
        for name, suffix in (("Gork", "toml"), ("grok-ui", "json"), ("ccswitch", "json"),
                             ("hunyuan", "json"), ("workbody", "json"), ("claudecode", "json")):
            with (self.subTest(name=name), tempfile.TemporaryDirectory() as tmp,
                  patch("subprocess.run") as run, redirect_stdout(StringIO())):
                self.assertEqual(install(["kicad", "--client", name, "--output-dir", tmp]), 0)
                run.assert_called_once()
                data = (Path(tmp) / f"eda-kicad.{suffix}").read_text(encoding="utf-8")
                if suffix == "json":
                    entry = json.loads(data)["mcpServers"]["eda-kicad"]
                    self.assertEqual(entry["env"][PLATFORM_ENV], "kicad")
                else:
                    self.assertIn("[mcp_servers.eda-kicad]", data)
                self.assertNotIn("MULTISIM_MCP_WORKER_PYTHON", data)

    def test_combined_install_only_provisions_python_and_scopes_runtime_paths(self):
        with tempfile.TemporaryDirectory() as tmp, patch("subprocess.run") as run, redirect_stdout(StringIO()):
            args = ["kicad", "ngspice", "ngspice", "--output-dir", tmp]
            with patch.dict(os.environ, {"MULTISIM_MCP_KICAD_CLI": "kc", "MULTISIM_MCP_NGSPICE": "ng"}):
                self.assertEqual(install(args), 0)
                self.assertEqual(install(args), 0)
            self.assertEqual(len(run.call_args_list), 2)
            for call in run.call_args_list:
                self.assertEqual(call.args[0], [sys.executable, "-m", "pip", "install", str(ROOT / "mcp_server")])
            paths = sorted(Path(tmp).glob("*.json"))
            self.assertEqual([p.stem for p in paths], ["eda-kicad", "eda-ngspice"])
            for path, key, value, other in (
                (paths[0], "MULTISIM_MCP_KICAD_CLI", "kc", "MULTISIM_MCP_NGSPICE"),
                (paths[1], "MULTISIM_MCP_NGSPICE", "ng", "MULTISIM_MCP_KICAD_CLI"),
            ):
                spec = json.loads(path.read_text(encoding="utf-8"))["mcpServers"][path.stem]
                self.assertEqual(spec["command"], sys.executable)
                self.assertEqual(spec["env"][PLATFORM_ENV], path.stem[4:])
                self.assertEqual(spec["env"][key], value)
                self.assertNotIn(other, spec["env"])

    def test_lceda_only_adds_geometry_to_64_bit_frontend(self):
        for bits, suffix in ((64, "[pcb-geometry]"), (32, "")):
            with self.subTest(bits=bits), tempfile.TemporaryDirectory() as tmp, patch("subprocess.run") as run:
                with patch.object(sys, "maxsize", 2 ** (bits - 1) - 1), redirect_stdout(StringIO()):
                    self.assertEqual(install(["lceda-pro", "--output-dir", tmp]), 0)
                run.assert_called_once_with([sys.executable, "-m", "pip", "install", str(ROOT / "mcp_server") + suffix],
                                            check=True)
                self.assertEqual([p.stem for p in Path(tmp).glob("*.json")], ["eda-lceda-pro"])

    def test_universal_is_default_and_existing_client_edits_survive(self):
        with tempfile.TemporaryDirectory() as tmp, patch("subprocess.run") as run:
            args = ["--output-dir", tmp, "--client", "generic"]
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                self.assertEqual(install(args), 0)
                path = Path(tmp) / "eda.json"
                self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["env"][PLATFORM_ENV], "all")
                path.write_text("local configuration", encoding="utf-8")
                with self.assertRaises(SystemExit) as error:
                    install(args)
                self.assertEqual(error.exception.code, 1)
                run.assert_called_once()
                self.assertEqual(path.read_text(encoding="utf-8"), "local configuration")
                self.assertEqual(install([*args, "--force"]), 0)
                self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["env"][PLATFORM_ENV], "all")

    def test_invalid_selection_does_not_run_pip(self):
        with patch("subprocess.run") as run, redirect_stderr(StringIO()):
            with self.assertRaises(SystemExit) as error:
                install(["unknown"])
            self.assertEqual(error.exception.code, 2)
            run.assert_not_called()
