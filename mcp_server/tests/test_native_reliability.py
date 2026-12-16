"""Failure injection at the COM boundary. Never attach to a real design."""
import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from multisim_mcp import cli_doctor, com_worker, com_worker_client, server
from multisim_mcp.api_contract import build_error
from multisim_mcp.multisim_client import MultisimClient

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


class NativeReliabilityTest(unittest.TestCase):
    def setUp(self):
        self.client = MultisimClient()
        self.circuit = Mock(SimulationState=0, LastErrorMessage="")
        self.client._circuit = self.circuit
        self.circuit.EnumOutputs.return_value = ["V(a)"]
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_activation_requires_an_explicit_boolean(self):
        for connected, expected in [(True, True), (False, False), (1, None), ("true", None), (None, None)]:
            with self.subTest(value=connected), patch.object(
                com_worker_client.WorkerMultisimClient, "connect", create=True,
                return_value={} if connected is None else {"connected": connected},
            ):
                result = cli_doctor._activation_diagnostics()
                self.assertIs(result["ready"], expected)

    def test_false_connection_invalidates_prior_binding(self):
        app = Mock(IsConnected=False)
        with patch.object(self.client, "_ensure_app", return_value=app):
            with self.assertRaises(RuntimeError):
                self.client.connect()
        self.assertIsNone(self.client._circuit)
        app.Connect.assert_called_once()

    def test_failed_switch_invalidates_old_binding(self):
        target = self.root / "next.ms14"
        for failure in ("missing", "open", "metadata", "new", "blank"):
            with self.subTest(failure=failure):
                self.client._circuit = self.circuit
                app = Mock(IsConnected=True)
                self.client._app = app
                if failure != "missing":
                    target.touch()
                app.NewFile.side_effect = RuntimeError("new failed")
                if failure == "metadata":
                    app.OpenFile.return_value = Mock(FileName=str(target), SimulationState=None)
                else:
                    app.OpenFile.side_effect = RuntimeError("open failed")
                with patch.object(self.client, "_ensure_app", return_value=app):
                    with self.assertRaises((OSError, RuntimeError, TypeError)):
                        if failure == "new":
                            self.client.new_circuit()
                        elif failure == "blank":
                            self.client.native_capability_probe(create_blank=True)
                        else:
                            self.client.open_circuit(str(target))
                with self.assertRaisesRegex(RuntimeError, "No circuit is open"):
                    self.client.run_transient("V(a)")
                self.circuit.RunSimulation.assert_not_called()

    def test_image_must_be_new_and_decodable(self):
        target = self.root / "design.png"
        for payload in (None, b"", b"invalid", PNG[:35]):
            with self.subTest(payload=payload):
                target.write_bytes(PNG)

                def export(fmt, name):
                    if payload is not None:
                        Path(name).write_bytes(payload)
                    return name

                self.circuit.GetCircuitImage.side_effect = export
                with patch.object(server, "client", self.client), self.assertRaises(RuntimeError):
                    server.get_circuit_image(str(target))
                self.assertEqual(target.read_bytes(), PNG)
                self.assertEqual(list(self.root.iterdir()), [target])

    @unittest.skipUnless(sys.platform == "win32", "Multisim image decoder requires Windows")
    def test_image_success_and_format_mismatch(self):
        target = self.root / "design.png"
        self.circuit.GetCircuitImage.side_effect = lambda fmt, path: Path(path).write_bytes(PNG)
        self.assertEqual(self.client.get_circuit_image(str(target)), str(target))
        self.assertEqual(target.read_bytes(), PNG)
        with self.assertRaises(RuntimeError):
            self.client.get_circuit_image(str(target), 1)

    def test_image_failure_cleans_own_partial_write(self):
        def export(fmt, name):
            Path(name).write_bytes(b"partial")
            raise PermissionError("denied")

        self.circuit.GetCircuitImage.side_effect = export
        with self.assertRaises(PermissionError):
            self.client.get_circuit_image(str(self.root / "x.png"))
        self.assertFalse(list(self.root.iterdir()))

    def test_permission_error_is_not_a_timeout(self):
        self.circuit.OutputReady.side_effect = PermissionError("denied")
        for call in (lambda: self.client.wait_ready("V(a)", .01),
                     lambda: self.client._collect_analysis_outputs("ac", ["V(a)"], .01, 20)):
            with self.subTest(call=call), self.assertRaises(PermissionError):
                call()

    def test_unknown_probe_does_not_start_or_stop_simulation(self):
        with self.assertRaisesRegex(ValueError, "output"):
            self.client.run_transient("unknown", timeout=.01)
        self.circuit.RunSimulation.assert_not_called()
        self.circuit.StopSimulation.assert_not_called()

    def test_busy_retries_only_polling(self):
        busy = RuntimeError("busy")
        busy.hresult = -2147417846
        self.circuit.OutputReady.side_effect = [busy, True]
        self.client.get_output_data = Mock(return_value={"rows": [[0, 1], [1, 2]]})
        self.assertTrue(self.client.run_transient("V(a)", timeout=1)["ready"])
        self.circuit.RunSimulation.assert_called_once()
        self.assertEqual(self.circuit.OutputReady.call_count, 2)

    def test_real_timeout_is_structured(self):
        self.circuit.OutputReady.return_value = False
        result = self.client.run_transient("V(a)", timeout=.01)
        self.assertFalse(result["ready"])
        self.assertTrue(result["timed_out"])
        self.assertEqual(result["diagnostic"]["reason"], "timeout")

    def test_ready_without_waveform_is_not_success(self):
        self.circuit.OutputReady.return_value = True
        for rows in ([], [[], []], [[0, 1], [2]], [[0, 1], [2, float("nan")]]):
            self.client.get_output_data = Mock(return_value={"rows": rows})
            with self.subTest(rows=rows), self.assertRaises(RuntimeError):
                self.client.run_transient("V(a)")
            with self.subTest(multi=rows), self.assertRaises(RuntimeError):
                self.client._collect_analysis_outputs("tran", ["V(a)"], .1, 20)

    def test_worker_preserves_safe_cause_and_redacts_raw_error(self):
        denied = RuntimeError("private-design-marker")
        denied.hresult = -2147352567
        denied.excepinfo = (0, None, "private-design-marker", None, 0, -2147024891)
        self.circuit.OutputReady.side_effect = denied
        with self.assertRaises(RuntimeError) as caught:
            self.client.run_transient("V(a)", timeout=.01)
        payload = com_worker._error_payload("id", caught.exception)
        remote = com_worker_client._remote_exception(json.loads(json.dumps(payload))["error"])
        error = build_error(remote)
        self.assertEqual(error["diagnostic"]["stage"], "OutputReady")
        self.assertEqual(error["diagnostic"]["reason"], "access_denied")
        for message in (json.dumps(error), str(server._tool_error(remote))):
            self.assertNotIn("private-design-marker", message)
            self.assertIn("0x80070005", message)
            self.assertIn("OutputReady", message)


    def test_wrong_file_is_not_bound(self):
        target = self.root / "requested.ms14"
        old = self.root / "old.ms14"
        for f in (target, old):
            f.touch()
        app = Mock(IsConnected=True)
        app.OpenFile.return_value = Mock(FileName=str(old), SimulationState=0)
        with patch.object(self.client, "_ensure_app", return_value=app), self.assertRaises(RuntimeError):
            self.client.open_circuit(str(target))
        self.assertIsNone(self.client._circuit)

    def test_proxy_rejects_unconfirmed_legacy_connections(self):
        worker = Mock()
        for reply in (None, {}, {"connected": False}):
            worker.call.return_value = reply
            with self.subTest(reply=reply), self.assertRaises(RuntimeError):
                com_worker_client.WorkerMultisimClient(worker).connect()

    def test_diagnostic_never_accepts_arbitrary_worker_fields(self):
        error = {"message": "private-marker", "diagnostic": {
            "stage": "Connect", "reason": "connection_failed",
            "hresult": "private-marker", "path": "private-marker",
        }}
        result = build_error(com_worker_client._remote_exception(error))
        self.assertNotIn("private-marker", json.dumps(result))

    def test_snapshot_failure_and_retry(self):
        client = Mock()
        client.circuit_info.return_value = {"name": "Fixture", "file": ""}
        client.enum_components.return_value = ["R1"]
        client.enum_inputs.return_value = []
        client.enum_outputs.return_value = []
        client.get_rlc_value.return_value = {"value": 1000.0}

        def export(path, probes, fmt):
            Path(path).write_bytes(content)
            if content == b"partial":
                raise RuntimeError("interrupted")
            return path

        client.report_netlist.side_effect = export
        with patch.object(server, "client", client):
            for content in (b"partial", b"\xff\xfe"):
                with self.assertRaises((RuntimeError, ValueError)):
                    server.snapshot_open_circuit(str(self.root))
                self.assertFalse(list(self.root.iterdir()))
            content = b"R1 in 0 1k\n.end\n"
            result = server.snapshot_open_circuit(str(self.root))
        self.assertEqual(Path(result["netlist_path"]).read_bytes(), content)
        self.assertEqual(result["export_result"], result["netlist_path"])

    def test_unbound_call_reports_missing_worker_dependency_without_prior_context(self):
        with patch.object(com_worker, "runtime_diagnostics", return_value={
            "windows": True, "python_bits": 32, "pywin32_available": False,
        }):
            self.client._circuit = None
            with self.assertRaises(RuntimeError) as caught:
                self.client.run_transient("V(a)")
            info = com_worker._error_payload("id", caught.exception)["error"]["diagnostic"]
            self.assertEqual(info, {"stage": "worker", "reason": "missing_pywin32"})

    def test_concurrent_snapshot_writer_is_preserved(self):
        def export(path, *args):
            (self.root / "keep.txt").write_bytes(b"original")
            Path(path).write_bytes(b"partial")
            raise RuntimeError("interrupted")
        client = Mock()
        client.report_netlist.side_effect = export
        with patch.object(server, "client", client), self.assertRaisesRegex(RuntimeError, "interrupted"):
            server.snapshot_open_circuit(str(self.root))
        self.assertEqual([f.name for f in self.root.iterdir()], ["keep.txt"])
        self.assertEqual((self.root / "keep.txt").read_bytes(), b"original")
