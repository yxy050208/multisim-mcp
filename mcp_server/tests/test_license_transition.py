"""Exercise license loss after binding, without activating or changing Multisim."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

from multisim_mcp.com_worker import _error_payload
from multisim_mcp.com_worker_client import MultisimWorkerProcess, _remote_exception
from multisim_mcp.native_diagnostics import error_diagnostic, support_summary


# A fresh process cannot inherit the previously bound design. Record actual
# protocol traffic to distinguish a new explicit request from a silent retry.
_SIMULATOR = r"""
import json, os, sys
from pathlib import Path
log = Path(sys.argv[1])
first = not log.exists()
bound = False
print(json.dumps({"event":"ready", "protocol_version":1, "pid":os.getpid(),
                  "diagnostics":{"python_bits":32,"private_desktop":True,"runtime_compatible":True}}))
for line in sys.stdin:
    request = json.loads(line)
    method = request["method"]
    with log.open("a", encoding="utf8") as f:
        print(method, file=f)
    if method == "shutdown":
        break
    if method == "open_circuit":
        bound = True
    reply = {"protocol_version":1, "id":request["id"], "ok":True, "result":bound}
    if method == "run_transient" and first:
        reply.update(ok=False, error={"diagnostic":{"stage":"OutputReady","reason":"license_rejected",
                                                   "hresult":"0x80040112"}})
    print(json.dumps(reply))
"""


class LicenseTransitionTests(unittest.TestCase):
    def test_late_license_failure_discards_only_owned_binding_and_never_replays(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        log = Path(directory.name) / "requests.txt"
        worker = MultisimWorkerProcess([sys.executable, "-B", "-u", "-c", _SIMULATOR, str(log)])
        self.addCleanup(worker.close)
        self.assertTrue(worker.call("client", "open_circuit", "first.ms14"))
        with self.assertRaises(RuntimeError) as caught:
            worker.call("client", "run_transient", "V(out)")
        self.assertEqual(error_diagnostic(caught.exception)["reason"], "license_rejected")
        self.assertIsNone(worker._process)
        self.assertFalse(worker.call("client", "circuit_info"))
        self.assertTrue(worker.call("client", "open_circuit", "next.ms14"))
        self.assertTrue(worker.call("client", "run_transient", "V(out)"))
        self.assertEqual(log.read_text(encoding="utf8").splitlines(), [
            "open_circuit", "run_transient", "shutdown", "circuit_info", "open_circuit", "run_transient",
        ])

    def test_unstaged_com_read_preserves_only_recognized_codes(self):
        for code, reason, status in ((0x80040112, "license_rejected", "rejected"),
                                     (0x80070005, "access_denied", "unknown"),
                                     (0x80010108, "com_disconnected", "unknown")):
            exc = RuntimeError("private vendor text")
            exc.hresult = -2147352567
            exc.excepinfo = (0, None, "private serial", None, 0, code - 2**32)
            wrapped = RuntimeError("private project")
            wrapped.__cause__ = exc
            payload = _error_payload("id", wrapped)
            self.assertNotIn("private", json.dumps(payload))
            info = error_diagnostic(_remote_exception(payload["error"]))
            self.assertEqual(info["reason"], reason)
            self.assertEqual(info["inner_hresult"], f"0x{code:08X}")
            self.assertEqual(support_summary({}, "failed", info)["license_status"], status)

    def test_plain_python_error_is_not_remapped(self):
        exc = ValueError("invalid argument")
        error = _error_payload("id", exc)["error"]
        self.assertIsNone(error["diagnostic"])
        self.assertIsInstance(_remote_exception(error), ValueError)
        self.assertEqual(error["message"], "invalid argument")
