"""First-use policy and atomic publication. Never start the native application here."""
from contextlib import ExitStack, nullcontext
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from multisim_mcp import first_run as first, template_maintenance as maintenance
from multisim_mcp.com_worker import _WorkerService


class InitializationTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.target = self.root / "packs" / "multisim-14.3"
        stack.enter_context(patch.dict(os.environ, {maintenance.AUTO_ENV: "1", maintenance.SAMPLES_ENV: str(self.root),
                                                   "MULTISIM_MCP_PLATFORM": "all"}))
        stack.enter_context(patch.object(first, "managed_pack", return_value=self.target))
        self.lock = stack.enter_context(patch.object(first, "_reservation", return_value=nullcontext()))
        self.decoder = stack.enter_context(patch.object(first, "_OfflineDecoder"))
        stack.enter_context(patch.object(maintenance, "_core_files", return_value={"test.xml"}))
        stack.enter_context(patch("multisim_mcp.template_extensions.EXTENSIONS", ()))
        self.build = stack.enter_context(patch("multisim_mcp.local_pack.build_pack", side_effect=self.make))

    def make(self, samples, stage, force, **kwargs):
        self.assertTrue(samples.samefile(self.root), (samples, self.root))
        self.assertFalse(force)
        stage.mkdir()
        (stage / "test.xml").write_bytes(b"<Item><child/></Item>")
        meta = {"schema_version": 2, "local_only": True, "files": ["test.xml"], "extensions": {},
                "structural_source": {"kind": "automation_blank", "multisim_version": "Multisim 14.3"}}
        (stage / maintenance.MANIFEST).write_text(json.dumps(meta), encoding="utf-8")
        return meta

    def test_creates_once_and_reuses_worker(self):
        owner = object()
        self.assertTrue(first.pending())
        self.assertEqual(first.initialize(owner), {"state": "initialized", "files": 1, "missing": []})
        self.assertIs(self.build.call_args.kwargs["worker"], owner)
        self.assertFalse(first.pending())
        first.ensure_for_build()
        self.build.assert_called_once()

    def test_untouched_when_disabled_or_another_backend(self):
        for key, value in [(maintenance.AUTO_ENV, "off"), ("MULTISIM_MCP_PLATFORM", "kicad")]:
            with patch.dict(os.environ, {key: value}):
                self.assertFalse(first.pending())
                self.assertEqual(first.initialize()["state"], "skipped")
        self.decoder.assert_not_called()

    def test_no_source_or_codec_no_worker(self):
        with patch.dict(os.environ, {maintenance.SAMPLES_ENV: str(self.root / "missing")}):
            self.assertEqual(first.initialize()["reason"], "samples")
        self.decoder.side_effect = FileNotFoundError()
        self.assertEqual(first.initialize()["reason"], "codec")
        self.build.assert_not_called()
        self.assertFalse(self.target.parent.exists())

    def test_custom_files_preserved(self):
        self.target.mkdir(parents=True)
        keep = self.target / "mine"
        keep.write_bytes(b"custom")
        self.assertEqual(first.initialize()["reason"], "occupied")
        self.assertEqual(keep.read_bytes(), b"custom")
        self.decoder.assert_not_called()

    def test_other_initializer_finishes_while_waiting(self):
        def reserve(target):
            target.mkdir(parents=True)
            (target / maintenance.MANIFEST).write_bytes(b"{}")
            return nullcontext()
        self.lock.side_effect = reserve
        self.assertEqual(first.initialize()["state"], "existing")
        self.build.assert_not_called()

    def test_partial_files_discarded_and_retry_succeeds(self):
        def broken(*args, **kwargs):
            self.make(*args, **kwargs)
            raise subprocess.TimeoutExpired("test", 1)
        self.build.side_effect = broken
        self.assertEqual(first.initialize()["reason"], "timeout")
        self.assertEqual(list(self.target.parent.iterdir()), [])
        self.build.side_effect = self.make
        self.assertEqual(first.initialize()["state"], "initialized")

    def test_invalid_staging_never_published(self):
        with patch.object(maintenance, "_core_files", return_value={"not-found.xml"}):
            self.assertEqual(first.initialize()["reason"], "validation")
            self.assertEqual(list(self.target.parent.iterdir()), [])
        with patch("multisim_mcp.template_extensions.EXTENSIONS", ("DFF8",)):
            self.assertEqual(first.initialize()["reason"], "validation")
            self.assertEqual(list(self.target.parent.iterdir()), [])

    def test_only_unavailable_licensed_timer_can_be_missing(self):
        from multisim_mcp.template_extensions import TIMER_SOURCE_UNAVAILABLE

        def limited(samples, stage, force, **kwargs):
            meta = self.make(samples, stage, force, **kwargs)
            meta["extensions"][kind] = {"unavailable": message}
            (stage / maintenance.MANIFEST).write_text(json.dumps(meta), encoding="utf-8")
            return meta

        self.build.side_effect = limited
        for kind, message in (("DFF8", "missing source"), ("TIMER8", "write failed"),
                              ("TIMER8", TIMER_SOURCE_UNAVAILABLE)):
            with patch("multisim_mcp.template_extensions.EXTENSIONS", (kind,)):
                result = first.initialize()
                if message == TIMER_SOURCE_UNAVAILABLE:
                    self.assertEqual(result["missing"], ["TIMER8"])
                else:
                    self.assertEqual(result["reason"], "validation")
                    self.assertFalse(self.target.exists())

    def test_no_real_desktop_or_replacing_existing_design(self):
        client = Mock()
        service = _WorkerService(client=client, codec=Mock())
        path = self.root / "multisim-mcp-pack-test" / "multisim-mcp-blank.ms14"
        path.parent.mkdir()
        request = {"target": "system", "method": "prepare_template_shell", "args": [str(path)]}
        with patch("multisim_mcp.native_desktop.desktop_name", return_value="Default"):
            with self.assertRaises(RuntimeError):
                service.dispatch(request, Mock(), Mock())
        with patch("multisim_mcp.native_desktop.desktop_name", return_value="EDA_MCP_test"):
            with self.assertRaises(RuntimeError):
                service.dispatch(request, Mock(), Mock())
            client.connect.assert_not_called()
            client._circuit = None
            client.connect.return_value = {"connected": True, "version": "Multisim 14.2"}
            with self.assertRaises(RuntimeError):
                service.dispatch(request, Mock(), Mock())
            client._app.NewFile.assert_not_called()
            client.connect.return_value["version"] = "Multisim 14.3"
            service.dispatch(request, Mock(), Mock())
            client._app.NewFile.return_value.SaveAs.assert_called_once_with(str(path))
            self.assertIsNone(client._circuit)
            rejected = RuntimeError("sensitive activation details")
            rejected.hresult = -2147221230  # 0x80040112
            client._app.NewFile.side_effect = rejected
            with self.assertRaises(RuntimeError):
                service.dispatch(request, Mock(), Mock())
            self.build.side_effect = rejected
            status = first.initialize()
            self.assertEqual(status["diagnostic"]["stage"], "NewFile")
            self.assertEqual(status["reason"], "license_rejected")
            self.assertNotIn("sensitive", json.dumps(status))
            path.touch()
            with self.assertRaises(ValueError):
                service.dispatch(request, Mock(), Mock())

    def test_offline_build_and_preflight_never_activate_com(self):
        from multisim_mcp import server
        netlist = "* divider\nV1 in 0 DC 5\nR1 in out 1k\nR2 out 0 1k\n.end\n"
        out = self.root / "first.ms14"
        with patch.object(server, "_require_schematic_prerequisites", side_effect=RuntimeError("stop")):
            for verify, open_after in [(False, True), (True, False)]:
                with self.assertRaisesRegex(RuntimeError, "stop"):
                    server._create_schematic_impl(netlist, str(out), None, False, open_after, None, False,
                                                  verify=verify)
            out.touch()
            with self.assertRaises(FileExistsError):
                server._create_schematic_impl(netlist, str(out), None, False, True, None, False)
            self.decoder.assert_not_called()
            with self.assertRaisesRegex(RuntimeError, "stop"):
                server._create_schematic_impl(netlist, str(out), None, False, True, None, True)
            self.assertIsNone(self.build.call_args.kwargs["worker"])
