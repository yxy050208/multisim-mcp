"""Offline regression contracts. No installed EDA applications or vendor data required."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from zipfile import ZipFile

from multisim_mcp import __version__
from tools import rehearse_package_upgrade, verify_local_upgrade as upgrade


class LocalUpgradeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.old = self.wheel("old", "1.3.2")
        self.stable = self.wheel("stable", rehearse_package_upgrade.PUBLISHED_VERSION)
        self.candidate = self.wheel("candidate", __version__)

    def wheel(self, label, version):
        folder = self.root / label
        folder.mkdir()
        path = folder / f"multisim_mcp-{version}-py3-none-any.whl"
        with ZipFile(path, "w") as archive:
            archive.writestr("multisim_mcp/__init__.py", label)
        return path

    def test_one_environment_rewinds_every_baseline_even_when_versions_match(self):
        rebuilt = self.wheel("rebuilt", rehearse_package_upgrade.PUBLISHED_VERSION)
        for candidate in (self.candidate, rebuilt):
            with self.subTest(candidate=candidate):
                sequence = upgrade._plan([self.old, self.stable], candidate)
                self.assertEqual(sequence, [("install", self.old), ("upgrade", self.stable),
                                            ("candidate", candidate), ("rollback", self.stable),
                                            ("rollback", self.old)])
        for baselines, candidate in [([], self.candidate), ([self.stable], self.stable),
                                     ([self.stable, self.old], self.candidate)]:
            with self.subTest(baselines=baselines), self.assertRaises(ValueError):
                upgrade._plan(baselines, candidate)

    def test_environment_keeps_scratch_local_and_drops_host_overrides(self):
        with patch.dict(os.environ, {"PYTHONPATH": "checkout", "PIP_TARGET": "real-install",
                                     "MULTISIM_MCP_TEMPLATE_DIR": "real-pack",
                                     "MULTISIM_MCP_WORKER_PYTHON": "real-worker"}):
            env = upgrade._environment(self.root)
        self.assertFalse(set(env) & {"PYTHONPATH", "PIP_TARGET", "MULTISIM_MCP_TEMPLATE_DIR",
                                     "MULTISIM_MCP_WORKER_PYTHON"})
        for key in ("HOME", "TEMP", "TMP", "APPDATA", "MULTISIM_MCP_PACK_HOME"):
            self.assertTrue(Path(env[key]).is_relative_to(self.root))

    def test_pack_copy_does_not_copy_other_user_data(self):
        folder = self.root / "licensed"
        folder.mkdir()
        manifest = folder / "local-pack-manifest.json"
        manifest.write_bytes(b"{}")
        (folder / "x.xml").write_bytes(b"<X/>")
        (folder / "unrelated.env").write_bytes(b"private")
        clone = self.root / "replica"
        upgrade._copy_pack(folder, clone)
        self.assertEqual(set(upgrade._snapshot(clone)), {manifest.name, "x.xml"})
        (clone / "x.xml").write_bytes(b"<Y/>")
        self.assertEqual((folder / "x.xml").read_bytes(), b"<X/>")

    def test_installed_bytes_detect_stale_modules_and_unchanged_versions(self):
        with patch.object(upgrade, "_run", return_value=str(self.root)):
            runtime = upgrade._Runtime(Path(sys.executable), self.root, {})
        files = self.root / "multisim_mcp"
        files.mkdir()
        entry = files / "__init__.py"
        entry.write_bytes(b"stable")
        with patch.object(upgrade, "_run") as runner:
            with self.assertRaisesRegex(ValueError, "stale"):
                runtime.install(self.candidate)
            entry.write_bytes(b"candidate")
            stale = files / "leftover.py"
            stale.touch()
            with self.assertRaisesRegex(ValueError, "stale"):
                runtime.install(self.candidate)
            stale.unlink()
            runtime.install(self.candidate)
            args = runner.call_args.args
            for flag in ("--python", "--no-index", "--no-deps", "--force-reinstall"):
                self.assertIn(flag, args)
            self.assertIn(runtime.python, args)

    def test_detection_rejects_accidental_activation_and_unexpected_templates(self):
        for activated, status in ((True, "fail"), (False, "pass")):
            reply = {"activation_checked": activated, "checks": [{
                "id": "schematic.template_pack", "search_paths": [], "status": status,
                "unavailable_kinds": [], "local_pack": {},
            }]}
            with patch.object(upgrade, "_run", return_value=json.dumps(reply)), self.assertRaises(ValueError):
                upgrade._doctor(Path(sys.executable), {}, None)

    def test_incomplete_upgrade_reports_only_bounded_recovery_details(self):
        upgrade._require_recovered({"status": "pass"})
        for missing, count, maintenance, expected in (
                (["TIMER8"], 1, {"state": "repaired", "reason": "timer_source_unavailable"},
                 r"TIMER8.*timer_source_unavailable.*MULTISIM_MCP_LICENSED_PACK"),
                (None, 51, {}, "missing=51"),
                ([], 0, {"state": "fallback", "reason": "invalid_pack"}, "invalid_pack")):
            with self.subTest(expected=expected), self.assertRaisesRegex(ValueError, expected) as error:
                upgrade._require_recovered({"status": "fail", "missing": missing, "missing_count": count,
                                            "maintenance": dict(maintenance, source="private-file")})
            self.assertNotIn("private-file", str(error.exception))

    def test_config_and_rollback_drift_fail_the_replay(self):
        for change in ("config", "rollback"):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                python = Path(sys.executable)
                config = json.dumps({"mcpServers": {"multisim": {
                    "command": str(python), "args": ["-m", "multisim_mcp.server"],
                    "env": {"MULTISIM_MCP_TOOL_PROFILE": "experiment"}}}})
                def probe(*_):
                    if change == "config":
                        (root / "client.json").write_bytes(b"changed")
                    return {"status": "fail"}
                clients = [{"ready": False, "tools": n, "status_bytes": 1200}
                           for n in (97, 97, 98, 98, 98, 98)]
                with (patch.object(upgrade, "_Runtime") as runtime,
                      patch.object(upgrade, "_run", return_value=config),
                      patch.object(upgrade, "_doctor", side_effect=probe),
                      patch.object(upgrade, "_handshake", new=AsyncMock(side_effect=clients))):
                    runtime.return_value.python = python
                    plan = upgrade._plan([self.old], self.candidate)
                    with self.assertRaisesRegex(ValueError, "Configuration" if change == "config" else "Rollback"):
                        upgrade.verify(root, plan, None, None)
