"""Automatic upgrades use private local fragments only. No COM, npm, or NI fixtures."""
import hashlib
import json
import os
import subprocess
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from multisim_mcp import template_extensions as extensions, template_maintenance as packs
from multisim_mcp.multisim_templates import load_template, template_search_paths
from multisim_mcp.platform_profiles import platform_environment


class TemplateMaintenanceTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "local pack"
        self.root.mkdir()
        self.core = self.root / "mnmos_element.xml"
        self.core.write_text('<Item><CiComponent><CiaSpiceTmpltExprt String="old"/></CiComponent></Item>')
        self.manifest = self.root / packs.MANIFEST
        self.meta = {
            "local_only": True, "schema_version": 2,
            "generator": {"name": "multisim-mcp", "version": "1.3.2"},
            "structural_source": {"kind": "automation_blank", "multisim_version": "Multisim 14.3"},
            "files": [self.core.name],
        }
        self.save()
        self.start(patch.dict(os.environ, {
            "MULTISIM_MCP_TEMPLATE_DIR": str(self.root), "MULTISIM_MCP_TEMPLATE_ONLY": "1",
            "MULTISIM_MCP_PLATFORM": "all", packs.AUTO_ENV: "1",
            packs.SAMPLES_ENV: str(self.root.parent / "samples"),
        }))
        self.start(patch.object(packs, "_last", None))
        self.start(patch.object(packs, "_core_files", return_value={self.core.name}))
        self.start(patch.object(extensions, "EXTENSIONS", ("SWB",)))
        self.start(patch.object(extensions, "timer_sources", return_value=[]))

    def start(self, p):
        self.addCleanup(p.stop)
        return p.start()

    def save(self):
        self.manifest.write_text(json.dumps(self.meta), encoding="utf8")

    def snapshot(self):
        return {p.name: p.read_bytes() for p in self.root.iterdir()}

    def test_legacy_source_stays_first_and_intact_on_upgrade_and_downgrade(self):
        (self.root / "custom.xml").write_bytes(b"<Item><custom/></Item>")
        before = self.snapshot()
        with patch.object(packs, "__version__", "1.3.4rc1"):
            paths = template_search_paths()
            self.assertEqual(paths[0], self.root)
            self.assertEqual(packs.diagnostics(paths), {"state": "repaired"})
            self.assertEqual(len(paths), 2)
            self.assertEqual({p.name for p in paths[1].iterdir()}, {"swb_element.xml", "repair.json"})
            self.assertIsNotNone(load_template("swb_element.xml").find("CiComponent"))
            self.assertEqual(os.environ["MULTISIM_MCP_TEMPLATE_DIR"], str(self.root))
            packs._last = None
            with patch.object(extensions, "extend", side_effect=AssertionError):
                self.assertEqual(template_search_paths(), paths)
                self.assertEqual(packs.diagnostics(paths), {"state": "cached"})
        with patch.dict(os.environ, {packs.AUTO_ENV: "0"}):
            self.assertEqual(template_search_paths(), [self.root])
            self.assertFalse(packs.diagnostics([self.root]))
        self.assertEqual(self.snapshot(), before)

    def _custom_pack(self):
        custom = self.root / "swb_element.xml"
        custom.write_bytes(b"<Item><CiComponent marker='mine'/></Item>")
        self.meta["overlays"] = [{"files": [{"path": custom.name, "sha256": packs._sha(custom)}]}]
        self.meta["generator"]["version"] = "1.3.3"
        self.save()
        self.start(patch.object(extensions, "extend", side_effect=AssertionError))
        return custom

    def _check_with_fixed_directory_time(self):
        # Set the same representable timestamp before BOTH checks. Never wait
        # for the filesystem clock or the 60-second maintenance TTL to advance.
        stamp = 1_700_000_000_000_000_000
        os.utime(self.root, ns=(stamp, stamp))
        self.assertEqual(self.root.stat().st_mtime_ns, stamp)
        return packs.maintain(self.root)

    def test_complete_custom_pack_needs_no_write_or_decoder(self):
        custom = self._custom_pack()
        before = self.snapshot()
        self.assertEqual(packs.maintain(self.root).state, "ready")
        self.assertEqual(load_template(custom.name).find("CiComponent").get("marker"), "mine")
        self.assertEqual(self.snapshot(), before)

    def test_deleted_user_overlay_with_unchanged_directory_time(self):
        custom = self._custom_pack()
        self.assertEqual(self._check_with_fixed_directory_time().state, "ready")
        custom.unlink()
        result = self._check_with_fixed_directory_time()
        self.assertEqual(result.report(), {"state": "fallback", "reason": "missing_user_overlay"})
        self.assertIsNone(result.overlay)
        self.assertFalse(custom.exists())

    def test_restored_user_overlay_with_unchanged_directory_time(self):
        custom = self._custom_pack()
        original = custom.read_bytes()
        custom.unlink()
        self.assertEqual(self._check_with_fixed_directory_time().reason, "missing_user_overlay")
        custom.write_bytes(original)
        self.assertEqual(self._check_with_fixed_directory_time().state, "ready")
        self.assertEqual(packs.diagnostics([self.root]), {"state": "ready"})

    def test_modified_user_overlay_with_unchanged_directory_time(self):
        custom = self._custom_pack()
        original = custom.read_bytes()
        os.utime(custom, (1_700_000_000, 1_700_000_000))
        self.assertEqual(self._check_with_fixed_directory_time().state, "ready")
        # Same length, valid XML, different file timestamp and digest.
        custom.write_bytes(original.replace(b"mine", b"edit"))
        os.utime(custom, (1_700_000_002, 1_700_000_002))
        self.assertEqual(self._check_with_fixed_directory_time().reason, "modified_template")
        custom.write_bytes(original)
        os.utime(custom, (1_700_000_004, 1_700_000_004))
        self.assertEqual(self._check_with_fixed_directory_time().state, "ready")

    def test_deleted_custom_core_invalidates_generated_overlay(self):
        self.meta["overlays"] = [{"files": [{"path": self.core.name, "sha256": packs._sha(self.core)}]}]
        self.save()
        original = self.core.read_bytes()
        repaired = self._check_with_fixed_directory_time()
        self.assertEqual(repaired.state, "repaired")
        self.core.unlink()
        missing = self._check_with_fixed_directory_time()
        self.assertEqual(missing.reason, "missing_user_overlay")
        self.assertIsNone(missing.overlay)
        self.core.write_bytes(original)
        self.assertEqual(self._check_with_fixed_directory_time().overlay, repaired.overlay)

    def test_replaced_manifest_with_unchanged_file_and_directory_times(self):
        custom = self.root / "swb_element.xml"
        custom.write_bytes(b"<Item><CiComponent/></Item>")
        stamp = self.manifest.stat().st_mtime_ns
        self.assertEqual(self._check_with_fixed_directory_time().state, "ready")
        self.meta["overlays"] = [{"files": [{"path": custom.name, "sha256": "different"}]}]
        temp = self.manifest.with_suffix(".tmp")
        temp.write_text(json.dumps(self.meta), encoding="utf8")
        os.utime(temp, ns=(stamp, stamp))
        temp.replace(self.manifest)
        self.assertEqual(self.manifest.stat().st_mtime_ns, stamp)
        self.assertEqual(self._check_with_fixed_directory_time().reason, "modified_template")

    def test_overlay_changed_during_validation_is_not_published(self):
        custom = self._custom_pack()
        validate = packs._validate_xml

        def replace_after_validation(path):
            validate(path)
            if path == custom:
                custom.write_bytes(b"<Item><CiComponent/></Item>")

        with patch.object(packs, "_validate_xml", side_effect=replace_after_validation):
            self.assertEqual(self._check_with_fixed_directory_time().reason, "source_changed")
        self.assertEqual(self._check_with_fixed_directory_time().reason, "modified_template")

    def test_overlay_access_returns_without_waiting_for_cache_expiry(self):
        custom = self._custom_pack()
        lstat = Path.lstat

        def denied(path):
            if path == custom:
                raise PermissionError
            return lstat(path)

        with patch.object(Path, "lstat", denied):
            self.assertEqual(self._check_with_fixed_directory_time().reason, "local_io")
            with patch.object(packs, "_upgrade", side_effect=AssertionError):
                self.assertEqual(self._check_with_fixed_directory_time().reason, "local_io")
        self.assertEqual(self._check_with_fixed_directory_time().state, "ready")

    def test_warm_overlay_checks_only_declared_catalog_file_metadata(self):
        custom = self.root / "swb_element.xml"
        custom.write_bytes(b"<Item><CiComponent/></Item>")
        self.meta["overlays"] = [{"files": [
            {"path": custom.name, "sha256": packs._sha(custom)},
            {"path": "../outside.xml", "sha256": "untrusted"},
        ]}]
        self.save()
        with patch.object(packs, "_overlay_stamp", wraps=packs._overlay_stamp) as observe:
            self.assertEqual(packs.maintain(self.root).state, "ready")
            self.assertEqual([call.args[0] for call in observe.call_args_list], [custom, custom])
            observe.reset_mock()
            with patch.object(packs, "_upgrade", side_effect=AssertionError), \
                    patch.object(Path, "iterdir", side_effect=AssertionError), \
                    patch.object(Path, "read_bytes", side_effect=AssertionError):
                self.assertEqual(packs.maintain(self.root).state, "ready")
            observe.assert_called_once_with(custom)

    def test_no_overlay_does_not_scan_catalog_on_cache_hit(self):
        self.assertEqual(packs.maintain(self.root).state, "repaired")
        with patch.object(packs, "_upgrade", side_effect=AssertionError), \
                patch.object(packs, "_overlay_stamp", side_effect=AssertionError):
            self.assertEqual(packs.maintain(self.root).state, "repaired")

    def test_corrupt_cache_is_never_loaded_or_overwritten(self):
        first = packs.maintain(self.root).overlay
        bad = first / "swb_element.xml"
        bad.write_bytes(b"damaged")
        with patch.object(packs.time, "monotonic", return_value=packs._last.expires + 1):
            result = packs.maintain(self.root)
        self.assertEqual(result.state, "repaired")
        self.assertNotEqual(first, result.overlay)
        self.assertEqual(bad.read_bytes(), b"damaged")

    def test_deleted_overlay_member_is_recovered(self):
        first = packs.maintain(self.root).overlay
        (first / "swb_element.xml").unlink()
        # A coarse-grained filesystem may otherwise use the same timestamp.
        os.utime(first, (1_700_000_000, 1_700_000_000))
        paths = template_search_paths()
        self.assertNotEqual(paths[-1], first)
        self.assertTrue((paths[-1] / "swb_element.xml").is_file())

    def test_missing_model_after_failure_is_not_reported_as_available(self):
        from multisim_mcp.schematic_builder import template_completeness
        with patch.object(extensions, "EXTENSIONS", ("DFF8",)):
            for name in extensions.extension_files("DFF8"):
                if not name.endswith("_model.xml"):
                    (self.root / name).write_bytes(self.core.read_bytes())
            report = template_completeness()
            self.assertFalse(report["complete"])
            self.assertEqual(report["maintenance"]["state"], "fallback")
            self.assertEqual(report["missing_by_kind"]["DFF8"], ["dff8_model.xml"])

    def test_unsupported_manifest_or_core_does_not_write(self):
        for change in (
            {"schema_version": 1}, {"local_only": False}, {"files": ["../file.xml"]},
            {"generator": {"version": "99.0", "name": "multisim-mcp"}},
            {"generator": {"version": "1.3.2", "name": "other"}},
            {"structural_source": {"kind": "automation_blank", "multisim_version": "Multisim 14.2"}},
        ):
            with self.subTest(change=change):
                self.manifest.write_text(json.dumps({**self.meta, **change}))
                packs._last = None
                self.assertEqual(packs.maintain(self.root).state, "fallback")
        self.manifest.write_text("[]")
        packs._last = None
        self.assertEqual(packs.maintain(self.root).state, "fallback")
        self.save()
        self.core.write_bytes(b"<Item/>")
        packs._last = None
        self.assertEqual(packs.maintain(self.root).state, "fallback")
        self.assertEqual(list(self.root.parent.iterdir()), [self.root])

    def test_partial_publication_timeout_and_io_failure_restore_original_only(self):
        before = self.snapshot()
        for failure in (subprocess.TimeoutExpired("ewd", 6), PermissionError(), ValueError()):
            def fail(destination, *args, **kwargs):
                (destination / "swb_element.xml").write_text("<Item/>")
                raise failure
            with self.subTest(error=type(failure)), patch.object(extensions, "extend", side_effect=fail) as call:
                packs._last = None
                self.assertEqual(template_search_paths(), [self.root])
                self.assertEqual(packs.maintain(self.root).state, "fallback")
                self.assertEqual(call.call_count, 1)
                self.assertEqual(self.snapshot(), before)
                self.assertEqual(list(self.root.parent.iterdir()), [self.root])

    def test_rejects_changed_inputs(self):
        original = extensions.extend
        def race(*a, **kw):
            result = original(*a, **kw)
            self.core.write_bytes(b"<Item><CiComponent/></Item>")
            return result
        with patch.object(extensions, "extend", side_effect=race):
            self.assertEqual(packs.maintain(self.root).reason, "source_changed")

    def test_inconsistent_hash_blocks_activation(self):
        self.core.write_text('<Item><CiComponent><CiaSpiceTmpltExprt String="old"/></CiComponent></Item>')
        self.meta["extensions"] = {"SWB": {"sha256": {"swb_element.xml": hashlib.sha256(b"other").hexdigest()}}}
        self.save()
        packs._last = None
        self.assertEqual(packs.maintain(self.root).reason, "validation_failed")
        self.assertEqual(list(self.root.parent.iterdir()), [self.root])

    def test_missing_timer_source_does_not_invent_timer_or_block_switch(self):
        with patch.object(extensions, "EXTENSIONS", ("SWB", "TIMER8")):
            result = packs.maintain(self.root)
            self.assertEqual(result.reason, "timer_source_unavailable")
            self.assertTrue((result.overlay / "swb_element.xml").is_file())
            self.assertFalse((result.overlay / "timer8_element.xml").exists())

    def test_failed_family_never_publishes_other_families(self):
        with patch.object(extensions, "EXTENSIONS", ("SWB", "LF356BN")):
            self.assertEqual(packs.maintain(self.root).reason, "cannot_derive_LF356BN")
            self.assertEqual(list(self.root.parent.iterdir()), [self.root])

    def test_only_multisim_hosts_receive_local_repair_settings(self):
        env = {packs.AUTO_ENV: "0", packs.SAMPLES_ENV: "samples", "MULTISIM_MCP_LICENSED_PACK": "pack"}
        self.assertEqual(platform_environment("multisim", env), env)
        self.assertEqual(platform_environment("kicad", env), {})
        with patch.dict(os.environ, {"MULTISIM_MCP_PLATFORM": "kicad"}):
            self.assertEqual(template_search_paths(), [self.root])
            self.assertFalse(packs.diagnostics([self.root]))
        self.assertEqual(list(self.root.parent.iterdir()), [self.root])

    def test_simultaneous_readers_publish_only_once(self):
        with patch.object(extensions, "extend", wraps=extensions.extend) as called:
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(packs.maintain, [self.root] * 8))
        self.assertEqual(called.call_count, 1)
        self.assertEqual({result.state for result in results}, {"repaired"})
        self.assertEqual(len({result.overlay for result in results}), 1)

    def test_stdio_start_does_not_wait_for_offline_check(self):
        from multisim_mcp import server
        entered = threading.Event()
        release = threading.Event()
        finished = threading.Event()
        def hold():
            entered.set()
            release.wait(5)
            finished.set()
        def run():
            self.assertTrue(entered.wait(2))
            self.assertFalse(finished.is_set())
        try:
            with patch("multisim_mcp.multisim_templates.template_search_paths", hold), \
                    patch.object(server, "_PLATFORM_ID", None), patch.object(server.mcp, "run", run):
                server.main()
        finally:
            release.set()
        self.assertTrue(finished.wait(2))

    def test_auto_decoder_never_uses_npx_even_with_download_opt_in(self):
        with patch.dict(os.environ, {"MULTISIM_MCP_ALLOW_NPX_DOWNLOAD": "1", "MULTISIM_MCP_EWD": ""}), \
                patch("multisim_mcp.multisim_client.shutil.which", side_effect=lambda tool: "npx" if tool == "npx" else None), \
                patch("subprocess.run") as run:
            with self.assertRaises(RuntimeError):
                packs._LocalDecoder().decode("sample.ms14")
            run.assert_not_called()
