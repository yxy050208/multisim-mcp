"""Offline checks for source installation reuse and dual-interpreter builds."""
from base64 import urlsafe_b64encode
from contextlib import redirect_stderr
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
with patch.object(sys, "path", sys.path.copy()):
    entry = runpy.run_path(str(ROOT / "install.py"))
runtime = entry["install_runtime"]
install = entry["install_runtimes"]


class RuntimeInstallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.worker = root / "worker.exe"
        self.worker.touch()
        self.python = str(Path(sys.executable))
        self.probe = patch.object(runtime, "inspect_runtime")
        self.inspect = self.probe.start()
        self.addCleanup(self.probe.stop)
        self.inspect.return_value = {"ready": False, "local_build": True}

    @staticmethod
    def worker_probe(ready):
        return subprocess.CompletedProcess([], 0, json.dumps({"ready": ready, "local_build": False}))

    def test_dual_cold_start_builds_once_and_keeps_extras_on_frontend(self):
        commands = []

        def run(args, **kwargs):
            commands.append(args)
            if len(commands) == 1:
                self.assertEqual(args[0], str(self.worker))
                return self.worker_probe(False)
            if "wheel" in args:
                folder = Path(args[args.index("--wheel-dir") + 1])
                (folder / "multisim_mcp-1.3.3-py3-none-any.whl").touch()

        with patch("subprocess.run", side_effect=run):
            install(self.worker, True)
        self.assertEqual(len(commands), 4)
        self.assertIn("--no-build-isolation", commands[1])
        self.assertIn("--no-deps", commands[1])
        self.assertEqual(commands[2][:4], [self.python, "-m", "pip", "install"])
        self.assertEqual(commands[3][:4], [str(self.worker), "-m", "pip", "install"])
        self.assertEqual(commands[2][-1], commands[3][-1] + "[pcb-geometry]")
        self.assertFalse(Path(commands[3][-1]).parent.exists())

    def test_warm_installer_skips_only_verified_environments(self):
        self.inspect.return_value = {"ready": True, "local_build": False}
        with patch("subprocess.run", return_value=self.worker_probe(True)) as run, redirect_stderr(StringIO()):
            install(self.worker, False)
            run.assert_called_once()
            self.assertNotIn("pip", run.call_args.args[0])
        with patch("subprocess.run", return_value=self.worker_probe(False)) as run, redirect_stderr(StringIO()):
            install(self.worker, False)
            self.assertEqual(run.call_count, 2)
            self.assertEqual(run.call_args.args[0], [str(self.worker), "-m", "pip", "install", str(ROOT / "mcp_server")])

    def test_changed_same_version_wheel_replaces_only_the_project(self):
        commands = []
        self.inspect.return_value.update(same_version=True, deps_ready=False)

        def run(args, **kwargs):
            commands.append(args)
            if len(commands) == 1:
                return subprocess.CompletedProcess(args, 0, json.dumps({**self.inspect.return_value, "deps_ready": True}))
            if "wheel" in args:
                folder = Path(args[args.index("--wheel-dir") + 1])
                (folder / "multisim_mcp-1.3.3-py3-none-any.whl").touch()

        with patch("subprocess.run", side_effect=run):
            install(self.worker, True)
        self.assertEqual(len(commands), 5)
        self.assertNotIn("--force-reinstall", commands[2])
        self.assertTrue(commands[2][-1].endswith(".whl[pcb-geometry]"))
        for command, python in zip(commands[3:], (self.python, str(self.worker))):
            self.assertEqual(command[:-1], [python, "-m", "pip", "install", "--force-reinstall", "--no-deps"])
            self.assertTrue(command[-1].endswith(".whl"))

    def test_bad_worker_never_installs_frontend(self):
        with patch("subprocess.run", side_effect=subprocess.CalledProcessError(1, "worker")) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                install(self.worker, False)
            run.assert_called_once()


class SourceMatchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.package = root / "source"
        self.target = root / "installed"
        self.module = "multisim_mcp/__init__.py"
        self.asset = "multisim_mcp/board_reference/design.json"
        self.script = "multisim-mcp.exe" if os.name == "nt" else "multisim-mcp"
        self.info = "multisim_mcp-1.3.3.dist-info/"
        self.files = {
            self.module: b"__version__ = '1.3.3'",
            self.asset: b'{"volts": 5}',
            self.info + "entry_points.txt": b"[console_scripts]\nmultisim-mcp = multisim_mcp.cli:main\n",
            self.info + "METADATA": (b"Metadata-Version: 2.2\nName: multisim-mcp\nVersion: 1.3.3\n"
                                     b"Requires-Dist: packaging>=23\nRequires-Dist: nonexistent-probe; extra == 'pcb-geometry'\n"),
            "bin/" + self.script: b"#!" + sys.executable.encode("utf8"),
        }
        self.inputs = {}
        records = []
        for name, data in self.files.items():
            destination = self.target / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
            if name.startswith("multisim_mcp/"):
                path = self.package / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                self.inputs[name] = path
            record = "../../" + name if name.startswith("bin/") else name
            digest = urlsafe_b64encode(sha256(data).digest()).decode().rstrip("=")
            records.append(f"{record},sha256={digest},{len(data)}\n")
        (self.target / "bin" / self.script).chmod(0o700)
        for source in ("README.md", "LICENSE", "setup.py", "pyproject.toml"):
            (self.package / source).touch()
        self.record = self.target / self.info / "RECORD"
        self.record.write_text("".join(records) + self.info + "RECORD,,\n", encoding="utf8")
        self.config = {"project": {"version": "1.3.3", "scripts": {"multisim-mcp": "multisim_mcp.cli:main"},
                                   "dependencies": ["packaging>=23"],
                                   "optional-dependencies": {"pcb-geometry": ["nonexistent-probe"]}}}

    def matches(self, extras=()):
        with (patch.dict(os.environ, {"PIP_TARGET": str(self.target)}, clear=True),
              patch.object(sys, "path", [str(self.target), *sys.path]),
              patch.object(runtime, "_inputs", return_value=self.inputs)):
            return runtime._installed(self.package, self.config, extras)

    def test_same_version_changed_code_assets_or_entrypoint_are_not_reused(self):
        self.assertTrue(self.matches())
        with patch.object(sys, "executable", sys.executable + ".moved"):
            self.assertFalse(self.matches())
        for name in self.module, self.asset, "bin/" + self.script, self.info + "entry_points.txt":
            with self.subTest(name=name):
                path = self.target / name
                path.write_bytes(self.files[name].replace(self.files[name][:1], b"!"))
                self.assertFalse(self.matches())
                path.write_bytes(self.files[name])
        self.inputs[self.module].write_bytes(b"__version__ = '1.3.3'\n")
        self.assertFalse(self.matches())

    def test_extra_new_constraint_and_incomplete_record_invalidate_reuse(self):
        self.assertFalse(self.matches(("pcb-geometry",)))
        self.config["project"]["dependencies"].append("another-package")
        self.assertFalse(self.matches())
        self.config["project"]["dependencies"].pop()
        self.record.write_text("".join(self.record.read_text().splitlines(keepends=True)[1:]))
        self.assertFalse(self.matches())

    def test_only_active_satisfied_requirements_enable_the_fast_path(self):
        self.assertTrue(runtime.dependencies_ready(["packaging>=23", 'not-installed; python_version < "1"']))
        self.assertFalse(runtime.dependencies_ready(["packaging>=9999"]))
        self.assertFalse(runtime.dependencies_ready(["packaging[extra-not-provided]"]))
        self.assertFalse(runtime.dependencies_ready(["malformed dependency()"]))
