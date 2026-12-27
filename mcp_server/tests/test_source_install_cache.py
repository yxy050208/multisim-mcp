"""Offline checks for source installation reuse and dual-interpreter builds."""
from base64 import urlsafe_b64encode
from contextlib import redirect_stderr
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from multisim_mcp import __version__

ROOT = Path(__file__).resolve().parents[2]
WHEEL = f"multisim_mcp-{__version__}-py3-none-any.whl"
with patch.object(sys, "path", sys.path.copy()):
    entry = runpy.run_path(str(ROOT / "install.py"))
runtime = entry["install_runtime"]
install = entry["install_runtimes"]


class RuntimeInstallTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {k: v for k, v in os.environ.items() if not k.startswith("PIP_")}, clear=True)
        env.start()
        self.addCleanup(env.stop)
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
        return subprocess.CompletedProcess([], 0, json.dumps({"ready": ready, "local_build": False, "deps_ready": True}))

    def test_dual_cold_start_builds_once_and_keeps_extras_on_frontend(self):
        commands = []
        project = runtime._config(ROOT / "mcp_server")["project"]

        def run(args, **kwargs):
            commands.append(args)
            if len(commands) == 1:
                self.assertEqual(args[0], str(self.worker))
                return subprocess.CompletedProcess(args, 0, json.dumps({"ready": False, "local_build": False}))
            if "wheel" in args:
                folder = Path(args[args.index("--wheel-dir") + 1])
                (folder / WHEEL).touch()
            elif "--require-hashes" in args:
                pin = Path(args[-1])
                self.assertEqual(pin.read_text().strip(), f"multisim-mcp=={__version__} --hash=sha256:" +
                                 sha256(b"").hexdigest())
                self.assertEqual(kwargs["env"]["PIP_FIND_LINKS"], pin.parent.as_uri())
            else:
                self.assertEqual(kwargs.get("env", os.environ)["PIP_FIND_LINKS"], "offline")

        with patch.dict(os.environ, PIP_FIND_LINKS="offline"), patch("subprocess.run", side_effect=run):
            install(self.worker, True)
        self.assertEqual(len(commands), 6)
        self.assertIn("--no-build-isolation", commands[1])
        self.assertIn("--no-deps", commands[1])
        for index, python in ((2, self.python), (4, str(self.worker))):
            extras = project["optional-dependencies"]["pcb-geometry"] if index == 2 else []
            self.assertEqual(commands[index], [python, "-m", "pip", "install", *project["dependencies"], *extras])
            self.assertEqual(commands[index + 1][:7], [python, "-m", "pip", "install", "--no-deps", "--no-index",
                                                       "--find-links"])
            self.assertIn("--require-hashes", commands[index + 1])
        self.assertEqual(commands[3][-1], commands[5][-1])
        self.assertFalse(Path(commands[3][-1]).parent.exists())

    def test_custom_pip_constraints_and_no_deps_keep_per_interpreter_resolution(self):
        for option in ("PIP_CONSTRAINT", "PIP_NO_DEPS"):
            with (self.subTest(option=option), patch.dict(os.environ, {option: "1"}),
                  patch("subprocess.run", return_value=self.worker_probe(False)) as run):
                install(self.worker, True)
                self.assertEqual(run.call_count, 3)
                source = str(ROOT / "mcp_server")
                self.assertEqual(run.call_args_list[1].args[0], [self.python, "-m", "pip", "install",
                                                                 "--no-build-isolation", source + "[pcb-geometry]"])
                self.assertEqual(run.call_args_list[2].args[0], [str(self.worker), "-m", "pip", "install", source])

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
                (folder / WHEEL).touch()

        with patch("subprocess.run", side_effect=run):
            install(self.worker, True)
        self.assertEqual(len(commands), 5)
        self.assertNotIn("--force-reinstall", commands[2])
        self.assertIn("shapely>=2.1,<3", commands[2])
        for command, python in zip(commands[3:], (self.python, str(self.worker))):
            self.assertEqual(command[:6], [python, "-m", "pip", "install", "--force-reinstall", "--no-deps"])
            self.assertIn("--require-hashes", command)

    def test_bad_worker_never_installs_frontend(self):
        with patch("subprocess.run", side_effect=subprocess.CalledProcessError(1, "worker")) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                install(self.worker, False)
            run.assert_called_once()

    def test_single_streamed_wheel_repairs_the_project_without_changing_dependencies(self):
        self.inspect.return_value.update(stream=True, same_version=True, deps_ready=True)
        commands = []

        def run(args, **kwargs):
            commands.append(args)
            if "--stream-wheel" in args:
                self.assertEqual(kwargs["cwd"], ROOT / "mcp_server")
                (Path(args[-1]) / WHEEL).touch()
            else:
                self.assertEqual(Path(args[-1]).read_text().strip(), f"multisim-mcp=={__version__} --hash=sha256:" +
                                 sha256(b"").hexdigest())

        with patch("subprocess.run", side_effect=run):
            install(None, False)
        self.assertEqual(len(commands), 2)
        self.assertEqual(commands[1][:8], [self.python, "-m", "pip", "install", "--force-reinstall",
                                           "--no-deps", "--no-index", "--find-links"])
        self.assertIn("--require-hashes", commands[1])
        self.assertFalse(Path(commands[1][-1]).parent.exists())

    def test_unresolved_dependencies_keep_normal_pip_resolution(self):
        self.inspect.return_value.update(stream=True, deps_ready=False)
        with patch("subprocess.run") as run:
            install(None, True)
        run.assert_called_once_with([self.python, "-m", "pip", "install", "--no-build-isolation",
                                     str(ROOT / "mcp_server") + "[pcb-geometry]"], check=True)

    def test_failed_stream_leaves_no_partial_wheel_for_shared_build(self):
        self.inspect.return_value.update(stream=True, deps_ready=True)
        commands = []

        def run(args, **kwargs):
            commands.append(args)
            if len(commands) == 1:
                return self.worker_probe(False)
            if "--stream-wheel" in args:
                (Path(args[-1]) / "multisim_mcp-1.3.2-py3-none-any.whl").touch()
                raise subprocess.CalledProcessError(1, args)
            if "wheel" in args:
                folder = Path(args[args.index("--wheel-dir") + 1])
                (folder / WHEEL).touch()
            else:
                self.assertTrue(Path(args[-1]).read_text().startswith(f"multisim-mcp=={__version__} "))

        with patch("subprocess.run", side_effect=run), redirect_stderr(StringIO()):
            install(self.worker, True)
        self.assertEqual(len(commands), 5)
        self.assertIn("--require-hashes", commands[3])
        self.assertIn("--require-hashes", commands[4])


class BuildRecipeTests(unittest.TestCase):
    def test_build_recipe_changes_disable_the_shortcut(self):
        package = ROOT / "mcp_server"
        config = runtime._config(package)
        with patch.dict(os.environ, {}, clear=True):
            self.assertTrue(runtime._can_stream(package, config))
            config["project"]["version"] = f"{__version__}.post1"
            self.assertTrue(runtime._can_stream(package, config))
            config["tool"]["setuptools"]["include-package-data"] = True
            self.assertFalse(runtime._can_stream(package, config))

    @unittest.skipUnless(runtime.dependencies_ready(["setuptools>=77"]), "Requires local setuptools>=77")
    def test_streamed_wheel_matches_standard_wheel_with_entries_and_board_assets(self):
        package = ROOT / "mcp_server"
        config = runtime._config(package)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "mcp_server"
            direct, standard = root / "direct", root / "standard"
            direct.mkdir()
            standard.mkdir()
            # Build away from the checkout. No stale build/lib or local
            # egg-info may influence either wheel or leak into the source.
            shutil.copytree(package / "multisim_mcp", source / "multisim_mcp",
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.xml", "*.ms14"))
            for filename in ("setup.py", "pyproject.toml", "README.md", "LICENSE", "MANIFEST.in"):
                shutil.copyfile(package / filename, source / filename)
            for path in runtime._inputs(package, config).values():
                if not path.is_relative_to(package):
                    dest = root / path.relative_to(ROOT)
                    dest.parent.mkdir(exist_ok=True, parents=True)
                    shutil.copyfile(path, dest)
            env = {k: v for k, v in os.environ.items() if not k.startswith("PIP_")}
            for args in (
                [str(ROOT / "tools/install_runtime.py"), "--stream-wheel", str(direct)],
                ["-c", "from setuptools.build_meta import build_wheel; import sys; build_wheel(sys.argv[1])",
                 str(standard)],
            ):
                subprocess.run([sys.executable, "-B", *args], cwd=source, check=True, env=env, capture_output=True)
            wheel, = standard.glob("*.whl")
            with ZipFile(wheel) as reference, ZipFile(direct / wheel.name) as actual:
                self.assertCountEqual(actual.namelist(), reference.namelist())
                for name in reference.namelist():
                    expected, content = reference.read(name), actual.read(name)
                    if name.endswith(".dist-info/RECORD"):
                        self.assertCountEqual(content.splitlines(), expected.splitlines())
                    else:
                        self.assertEqual(content, expected, name)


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

    def test_cached_dependency_metadata_still_checks_each_version_constraint(self):
        lookup = runtime.metadata.distribution
        with patch.object(runtime.metadata, "distribution", wraps=lookup) as get_dist:
            self.assertFalse(runtime.dependencies_ready(["Packaging>=9999", "packaging>=23"]))
            self.assertEqual([call.args[0] for call in get_dist.call_args_list].count("packaging"), 1)
