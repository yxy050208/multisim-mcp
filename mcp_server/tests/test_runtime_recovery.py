"""Offline COM registration, licensing and worker lifecycle regression tests."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

from multisim_mcp import multisim_client as native
from multisim_mcp.com_worker_client import (
    MultisimWorkerProcess, WorkerUnavailableError, worker_runtime_diagnostics,
)
from multisim_mcp.native_diagnostics import (
    PROG_ID, _inspect_registration, describe, diagnostic, error_diagnostic, support_summary,
)


class _Registry:
    HKEY_CLASSES_ROOT = 0
    KEY_READ, KEY_WOW64_32KEY, KEY_WOW64_64KEY = 1, 2, 4

    def __init__(self):
        self.entries = {}
        self.other = {}

    def OpenKey(self, root, key, reserved, access):
        if root != self.HKEY_CLASSES_ROOT or reserved or access not in (3, 5):
            raise AssertionError("Expected a read-only request with an explicit registry view")
        values = self.entries if access == 3 else self.other
        if key not in values:
            raise FileNotFoundError(key)
        return nullcontext(values[key])

    @staticmethod
    def QueryValue(handle, name):
        return handle


class RegistrationTest(unittest.TestCase):
    CLSID = "{A0000001-B002-C003-D004-000000000005}"

    def setUp(self):
        self.registry = _Registry()
        self.entries = self.registry.entries
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.binary = Path(tmp.name) / "MSInterface.dll"
        self.primary = PROG_ID + r"\CLSID"
        self.server = rf"CLSID\{self.CLSID}\InprocServer32"

    def status(self):
        info = _inspect_registration(self.registry)
        self.assertNotIn(str(self.binary.parent), str(info))
        return info["status"]

    def test_broken_32bit_chain_cannot_be_masked_by_64bit_alias(self):
        self.assertEqual(self.status(), "missing")
        self.registry.other[self.primary] = self.CLSID
        self.assertEqual(self.status(), "wrong_view")
        self.entries[self.primary] = "bad"
        self.assertEqual(self.status(), "invalid_clsid")
        self.entries[self.primary] = self.CLSID
        self.assertEqual(self.status(), "missing_server")
        self.entries[self.server] = str(self.binary)
        self.assertEqual(self.status(), "missing_binary")
        self.binary.touch()
        self.assertEqual(self.status(), "registered")

    def test_only_verified_curver_can_repair_activation_in_memory(self):
        alternate = PROG_ID + ".1"
        self.entries[PROG_ID + r"\CurVer"] = alternate
        self.entries[alternate + r"\CLSID"] = self.CLSID
        self.entries[self.server] = str(self.binary)
        self.binary.touch()
        self.assertEqual(self.status(), "missing")
        self.entries[rf"CLSID\{self.CLSID}\ProgID"] = alternate
        self.assertEqual(self.status(), "curver")
        registration = _inspect_registration(self.registry)
        client = native.MultisimClient()
        client._session = Mock()
        with (patch.object(native, "require_compatible_runtime"),
              patch.object(native, "pythoncom", Mock()),
              patch.object(native, "com_registration", return_value=registration),
              patch.object(native, "win32_client", Mock()) as com):
            client._ensure_app()
            com.gencache.EnsureDispatch.assert_called_once_with(alternate)
        self.assertNotIn(self.primary, self.entries)
        self.entries[PROG_ID + r"\CurVer"] = "unrelated.application.1"
        self.assertEqual(self.status(), "missing")

    def test_registration_rechecked_after_license_rejection_no_replay(self):
        exc = RuntimeError("private license text")
        exc.hresult = -2147352567  # DISP_E_EXCEPTION
        exc.excepinfo = (0, None, "private serial", None, 0, 0x80040112)
        client = native.MultisimClient()
        client._session = Mock()
        stale = Mock(IsConnected=False)
        stale.Connect.side_effect = exc
        client._app = stale
        client._circuit = object()
        with patch.object(client, "_ensure_app", return_value=stale), self.assertRaises(RuntimeError) as caught:
            client.connect()
        stale.Connect.assert_called_once()
        stale.Disconnect.assert_not_called()
        client._session.release.assert_called_once()
        self.assertIsNone(client._app)
        self.assertIsNone(client._circuit)
        info = error_diagnostic(caught.exception)
        self.assertEqual(info["reason"], "license_rejected")
        self.assertEqual(info["inner_hresult"], "0x80040112")
        self.assertNotIn("private", describe(info))
        self.assertEqual(support_summary({}, "failed", info)["license_status"], "rejected")
        with (patch.object(native, "require_compatible_runtime"),
              patch.object(native, "pythoncom", Mock()),
              patch.object(native, "com_registration", return_value={"registered": False, "status": "missing"}),
              patch.object(native, "win32_client", Mock()) as com,
              self.assertRaises(RuntimeError) as next_error):
            client.connect()
        self.assertEqual(error_diagnostic(next_error.exception)["reason"], "com_unregistered")
        com.gencache.EnsureDispatch.assert_not_called()

    def test_other_hresult_failures_do_not_imply_a_license_problem(self):
        for code, reason in ((0x80070005, "access_denied"), (0x80040154, "com_unregistered"),
                             (0x80080005, "com_launch_failed"), (0x80010108, "com_disconnected")):
            exc = RuntimeError("private")
            exc.hresult = code
            wrapped = RuntimeError("private")
            wrapped.__cause__ = exc
            info = diagnostic("Connect", "failed", wrapped)
            self.assertEqual(info["reason"], reason)
            self.assertEqual(support_summary({}, "failed", info)["license_status"], "unknown")

    def test_32bit_probe_overrides_frontend_and_blocks_false_readiness(self):
        worker = Mock()
        for status, expected in (("missing_binary", "com_server_missing"), ("unknown", "com_unreadable")):
            worker.diagnostics.return_value = {
                "windows": True, "runtime_compatible": True, "python_bits": 32,
                "pywin32_available": True, "com_registration": {"registered": False, "status": status},
            }
            with patch("multisim_mcp.com_worker_client.com_registration") as frontend:
                report = worker_runtime_diagnostics(worker)
                frontend.assert_not_called()
            self.assertFalse(report["runtime_compatible"])
            self.assertTrue(support_summary(report)["worker_compatible"])
            self.assertIn(expected, report["runtime_message"])
            self.assertEqual(support_summary(report)["license_status"], "unknown")


_WORKER = r"""
import json, os, sys
from pathlib import Path
log = Path(sys.argv[1])
mode = sys.argv[2]
first = not log.exists()
def record(operation):
    with log.open("a", encoding="utf-8") as stream:
        print(operation, file=stream)
record("start")
if mode == "early" and first or mode == "always":
    sys.exit(7)
diagnostics = {"python_bits": 32, "runtime_compatible": True, "private_desktop": mode != "desktop"}
if mode == "refresh":
    diagnostics.update(windows=True, com_registration={"registered":False,"status":"missing"})
print(json.dumps({"event":"ready", "protocol_version":1, "pid":0 if mode == "bad" else os.getpid(),
                  "diagnostics":diagnostics}), flush=True)
for line in sys.stdin:
    request = json.loads(line)
    if request["target"] == "control":
        break
    record(request["method"])
    if mode == "exit" and first:
        sys.exit(7)
    reply = {"protocol_version":1, "id":request["id"], "ok":True, "result":1}
    if mode == "refresh":
        reply.update(result={"registered":True,"status":"registered"})
    if mode == "disconnect" and first:
        reply.update(ok=False, error={"diagnostic":{"stage":"Circuit","reason":"com_disconnected"}})
    if mode == "invalid" and first:
        reply.update(ok=1)
    print(json.dumps(reply), flush=True)
"""


class WorkerRecoveryTest(unittest.TestCase):
    def worker(self, mode):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.log = Path(temp.name) / "steps.txt"
        worker = MultisimWorkerProcess([sys.executable, "-B", "-u", "-c", _WORKER, str(self.log), mode])
        self.addCleanup(worker.close)
        return worker

    def steps(self):
        return self.log.read_text(encoding="utf-8").splitlines()

    def test_retry_only_before_request_and_at_most_once(self):
        worker = self.worker("early")
        self.assertEqual(worker.call("system", "ping"), 1)
        self.assertEqual(self.steps(), ["start", "start", "ping"])
        self.assertEqual(worker.diagnostics()["worker_recovery"]["attempts"], 2)
        worker = self.worker("always")
        report = worker_runtime_diagnostics(worker)
        self.assertFalse(report["runtime_compatible"])
        self.assertEqual(self.steps(), ["start", "start"])

    def test_registration_repair_seen_on_same_worker_without_activation(self):
        worker = self.worker("refresh")
        self.assertFalse(worker_runtime_diagnostics(worker)["runtime_compatible"])
        self.assertTrue(worker_runtime_diagnostics(worker)["runtime_compatible"])
        self.assertEqual(self.steps(), ["start", "com_registration"])

    def test_no_replay_after_dispatch_and_next_request_has_a_fresh_worker(self):
        for mode, reason in (("exit", "worker_lost"), ("disconnect", "com_disconnected"),
                             ("invalid", "worker_protocol")):
            with self.subTest(mode=mode):
                worker = self.worker(mode)
                with self.assertRaises(RuntimeError) as caught:
                    worker.call("client", "save")
                self.assertEqual(error_diagnostic(caught.exception)["reason"], reason)
                self.assertEqual(self.steps(), ["start", "save"])
                self.assertIsNone(worker._process)
                self.assertEqual(worker.call("system", "ping"), 1)
                self.assertEqual(self.steps(), ["start", "save", "start", "ping"])
                self.assertEqual(worker.diagnostics()["worker_recovery"]["reason"], "worker_exit")

    def test_malformed_protocol_or_missing_capability_never_dispatches(self):
        for mode, reason in (("bad", "worker_protocol"), ("desktop", "worker_desktop"),
                             ("legacy", "worker_protocol")):
            worker = self.worker(mode)
            with self.assertRaises(WorkerUnavailableError) as caught:
                worker.call("system", "prepare_template_shell")
            self.assertEqual(error_diagnostic(caught.exception)["reason"], reason)
            self.assertEqual(self.steps(), ["start"])

    def test_default_worker_ignores_unrelated_pythonpath(self):
        with tempfile.TemporaryDirectory() as root:
            fake = Path(root) / "multisim_mcp"
            fake.mkdir()
            (fake / "__init__.py").write_text("raise AssertionError('stale worker')", encoding="utf-8")
            worker = MultisimWorkerProcess(require_32bit=False)
            try:
                with patch.dict(os.environ, {"PYTHONPATH": root, "MULTISIM_MCP_WORKER_PYTHON": sys.executable}):
                    self.assertEqual(worker.call("system", "ping")["protocol_version"], 1)
            finally:
                worker.close()
