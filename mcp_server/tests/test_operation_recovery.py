"""Offline fault injection at the binding, export and simulation boundaries."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, PropertyMock, patch

from multisim_mcp import native_image
from multisim_mcp.com_worker import _error_payload
from multisim_mcp.com_worker_client import _remote_exception
from multisim_mcp.multisim_client import MultisimClient
from multisim_mcp.native_diagnostics import error_diagnostic
from multisim_mcp.native_session import _process_present, _wait_for_shutdown


class NativeShutdownTest(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows process snapshot")
    def test_worker_process_snapshot_uses_the_running_interpreter(self):
        self.assertTrue(_process_present(Path(sys.executable).name.upper()))
        self.assertFalse(_process_present("not/a/possible/image"))

    def test_failed_snapshot_is_not_an_occupied_host(self):
        with patch("multisim_mcp.native_session._process_present", side_effect=OSError()) as snapshot:
            with self.assertRaises(OSError) as caught:
                _wait_for_shutdown()
            self.assertEqual(error_diagnostic(caught.exception)["reason"], "host_unconfirmed")
            snapshot.assert_called_once_with("multisim.exe")

    def test_slow_shutdown_still_needs_a_positive_exit_observation(self):
        with (patch("multisim_mcp.native_session.time.sleep") as sleep,
              patch("multisim_mcp.native_session._running", side_effect=[True] * 5 + [False])):
            _wait_for_shutdown()
            self.assertEqual(sleep.call_count, 5)

    def test_only_prepare_after_a_confirmed_process_exit(self):
        with (patch("multisim_mcp.native_session.time.sleep") as sleep,
              patch("multisim_mcp.native_session._running", side_effect=[True, True, False]) as running):
            _wait_for_shutdown()
            self.assertEqual((running.call_count, sleep.call_count), (3, 2))
        with (patch("multisim_mcp.native_session.time.sleep") as sleep,
              patch("multisim_mcp.native_session._running", return_value=True)):
            with self.assertRaises(RuntimeError):
                _wait_for_shutdown()
            self.assertEqual(sleep.call_count, 6)
            self.assertLess(sum(call.args[0] for call in sleep.call_args_list), 5)

    def test_no_delay_for_idle_host_and_no_guess_after_an_error(self):
        with (patch("multisim_mcp.native_session.time.sleep") as sleep,
              patch("multisim_mcp.native_session._running", side_effect=[False, OSError(), False]) as running):
            _wait_for_shutdown()
            with self.assertRaises(OSError):
                _wait_for_shutdown()
            self.assertEqual(running.call_count, 2)
            sleep.assert_not_called()


def busy():
    exc = RuntimeError("untrusted server details")
    exc.hresult = -2147417846
    return exc


class OperationRecoveryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "current.ms14"
        self.other = self.root / "other.ms14"
        self.source.touch()
        self.other.touch()
        self.image = self.root / "previous.png"
        self.image.write_bytes(b"previous")
        self.client = MultisimClient()
        self.app = Mock(IsConnected=True)
        self.circuit = self.app.OpenFile.return_value
        self.circuit.configure_mock(FileName=str(self.source), CircuitName="test", SimulationState=0,
                                    LastErrorMessage="")
        self.client._ensure_app = Mock(return_value=self.app)
        self.circuit.EnumOutputs.return_value = ["V(out)"]
        self.circuit.OutputReady.return_value = True
        self.client.get_output_data = Mock(return_value={"rows": [[0, 1], [2, 3]]})
        no_delay = patch("time.sleep")
        self.sleep = no_delay.start()
        self.addCleanup(no_delay.stop)

    def open(self):
        return self.client.open_circuit(str(self.source))

    def test_late_filename_and_rejected_metadata_are_read_again_without_reopening(self):
        type(self.circuit).FileName = PropertyMock(side_effect=["", str(self.source)])
        type(self.circuit).SimulationState = PropertyMock(side_effect=[busy(), 0])
        self.assertEqual(self.open()["file"], str(self.source))
        self.app.OpenFile.assert_called_once()

    def test_open_failure_does_not_guess_which_project_to_bind(self):
        self.app.OpenFile.side_effect = busy()
        with self.assertRaises(RuntimeError) as caught:
            self.open()
        self.assertEqual(error_diagnostic(caught.exception)["reason"], "busy")
        self.app.OpenFile.assert_called_once()
        self.assertIsNone(self.client._circuit)

    def test_writes_and_simulation_are_blocked_after_binding_drift(self):
        for fn in (lambda: self.client.run_transient("V(out)"), self.client.save_circuit,
                   lambda: self.client.get_circuit_image(str(self.image))):
            self.circuit.FileName = str(self.source)
            self.open()
            self.circuit.FileName = str(self.other)
            with self.assertRaises(RuntimeError) as caught:
                fn()
            self.assertEqual(error_diagnostic(caught.exception)["reason"], "wrong_circuit")
            self.assertIsNone(self.client._circuit)
        self.circuit.Save.assert_not_called()
        self.circuit.RunSimulation.assert_not_called()
        self.circuit.GetCircuitImage.assert_not_called()

    def test_explicit_save_as_updates_binding_only_after_verification(self):
        self.open()
        self.circuit.SaveAs.side_effect = lambda path: setattr(self.circuit, "FileName", path)
        self.client.save_circuit(str(self.other))
        self.assertEqual(self.client.circuit_info()["file"], str(self.other))
        self.circuit.SaveAs.assert_called_once()
        self.circuit.SaveAs.side_effect = None
        with self.assertRaises(RuntimeError):
            self.client.save_circuit(str(self.source))
        self.assertIsNone(self.client._circuit)

    def test_143_save_copy_reopens_only_the_confirmed_destination(self):
        self.open()
        target = self.root / "copy.ms14"
        self.source.write_bytes(b"original")
        copy = Mock(FileName=str(target), SimulationState=0)
        self.app.OpenFile.return_value = copy

        def save(path):
            Path(path).write_bytes(b"fresh")
            return path

        self.circuit.SaveAs.side_effect = save
        self.assertEqual(self.client.save_circuit(str(target)), str(target))
        self.circuit.SaveAs.assert_called_once_with(str(target))
        self.assertEqual(self.app.OpenFile.call_count, 2)
        self.app.OpenFile.assert_called_with(str(target))
        self.assertEqual(self.client.circuit_info()["file"], str(target))
        self.assertEqual(self.source.read_bytes(), b"original")
        self.circuit.Save.assert_not_called()

    def test_save_copy_without_proof_never_reopens(self):
        for reason in ("stale", "empty", "missing", "wrong-result", "drift", "busy", "unconfirmed"):
            with self.subTest(reason=reason):
                self.circuit.FileName = str(self.source)
                self.circuit.SimulationState = 0
                self.open()
                self.app.OpenFile.reset_mock()
                target = self.root / f"{reason}.ms14"
                if reason == "stale":
                    target.write_bytes(b"old")

                def save(path):
                    if reason not in ("missing", "stale"):
                        Path(path).write_bytes(b"" if reason == "empty" else b"fresh")
                    if reason == "drift":
                        self.circuit.FileName = str(self.other)
                    if reason == "busy":
                        self.circuit.SimulationState = 1
                    if reason == "unconfirmed":
                        raise TimeoutError("lost acknowledgement")
                    return str(self.other) if reason == "wrong-result" else path

                self.circuit.SaveAs.side_effect = save
                with self.assertRaises((RuntimeError, TimeoutError)):
                    self.client.save_circuit(str(target))
                self.circuit.SaveAs.assert_called_once()
                self.assertIsNone(self.client._circuit)
                self.app.OpenFile.assert_not_called()
                self.circuit.StopSimulation.assert_not_called()

    @staticmethod
    def write_png(fmt, path):
        # Only the framing check is under test here, decoding is stubbed.
        Path(path).write_bytes(b"\x89PNG\r\n\x1a\npayloadIEND\xaeB\x60\x82")

    @patch.object(native_image, "_decode")
    def test_busy_export_uses_new_private_target_and_revalidates_binding(self, decode):
        self.open()
        targets = []

        def export(fmt, name):
            targets.append(name)
            if len(targets) == 1:
                Path(name).write_bytes(b"partial")
                raise busy()
            self.write_png(fmt, name)

        self.circuit.GetCircuitImage.side_effect = export
        self.client.get_circuit_image(str(self.image))
        self.assertEqual(len(set(targets)), 2)
        self.assertTrue(self.image.read_bytes().startswith(b"\x89PNG"))
        self.assertFalse(any(Path(p).exists() for p in targets))
        decode.assert_called_once()

    @patch.object(native_image, "_decode")
    def test_late_flush_only_rechecks_staged_file(self, decode):
        self.open()

        def export(fmt, name):
            Path(name).write_bytes(b"\x89PNG\r\n\x1a\n")
            self.sleep.side_effect = lambda delay: self.write_png(fmt, name)

        self.circuit.GetCircuitImage.side_effect = export
        self.client.get_circuit_image(str(self.image))
        self.circuit.GetCircuitImage.assert_called_once()
        decode.assert_called_once()

    @patch.object(native_image, "_decode")
    def test_project_switch_during_export_never_replaces_previous_file(self, decode):
        self.open()
        self.circuit.GetCircuitImage.side_effect = self.write_png
        decode.side_effect = lambda path: setattr(self.circuit, "FileName", str(self.other))
        with self.assertRaises(RuntimeError) as caught:
            self.client.get_circuit_image(str(self.image))
        self.assertEqual(error_diagnostic(caught.exception)["reason"], "wrong_circuit")
        self.assertEqual(self.image.read_bytes(), b"previous")
        self.assertIsNone(self.client._circuit)

    def test_persistent_busy_has_no_second_budget_at_task_boundary(self):
        self.open()
        self.circuit.GetCircuitImage.side_effect = [busy(), busy()]
        with self.assertRaises(RuntimeError) as caught:
            self.client.get_circuit_image(str(self.image))
        info = error_diagnostic(_remote_exception(_error_payload("id", caught.exception)["error"]))
        self.assertEqual(info["retry"], "exhausted")
        self.assertNotIn("untrusted", str(info))
        self.assertEqual(self.circuit.GetCircuitImage.call_count, 2)
        self.assertEqual(self.image.read_bytes(), b"previous")

    def test_never_export_over_active_project(self):
        self.open()
        with self.assertRaises(ValueError):
            self.client.get_circuit_image(str(self.source))
        self.circuit.GetCircuitImage.assert_not_called()

    def test_read_recovery_never_restarts_transient(self):
        self.open()
        self.circuit.EnumOutputs.side_effect = [busy(), ["V(out)"]]
        self.client.get_output_data.side_effect = [busy(), {"rows": [[0, 1], [1, 2]]}]
        self.assertTrue(self.client.run_transient("V(out)")["ready"])
        self.circuit.RunSimulation.assert_called_once()
        self.circuit.SetOutputRequest.assert_called_once()
        self.circuit.StopSimulation.assert_not_called()

    def test_analysis_timeout_rejected_before_dispatch(self):
        self.open()
        for method in (self.client.run_dc_operating_point, self.client.run_ac_sweep,
                       self.client.run_ac_single_frequency):
            with self.assertRaises(ValueError):
                method(["V(out)"], timeout=float("nan"))
        self.circuit.DoDCOperatingPoint.assert_not_called()
        self.circuit.DoACSweep.assert_not_called()
        self.circuit.DoACSingleFrequency.assert_not_called()

    def test_explicit_rejection_does_not_replay_start(self):
        self.open()
        self.circuit.RunSimulation.side_effect = busy()
        with self.assertRaises(RuntimeError):
            self.client.run_transient("V(out)")
        self.circuit.RunSimulation.assert_called_once()
        self.circuit.StopSimulation.assert_not_called()

    def test_project_changes_during_read_no_stop_or_stale_data(self):
        self.open()

        def read(*args):
            self.circuit.FileName = str(self.other)
            return {"rows": [[0, 1], [1, 2]]}

        self.client.get_output_data.side_effect = read
        with self.assertRaises(RuntimeError) as caught:
            self.client.run_transient("V(out)")
        self.assertEqual(error_diagnostic(caught.exception)["reason"], "wrong_circuit")
        self.circuit.RunSimulation.assert_called_once()
        self.circuit.StopSimulation.assert_not_called()
        self.circuit.ClearOutputRequest.assert_called_once()

    def test_multichannel_timeout_does_not_repeat_ambiguous_stop(self):
        self.open()
        self.circuit.RunSimulation.side_effect = lambda *args: setattr(self.circuit, "SimulationState", 1)
        self.circuit.StopSimulation.side_effect = RuntimeError("lost acknowledgement")
        self.client._wait_outputs = Mock(return_value=([], ["V(out)"]))
        result = self.client.run_transient_outputs(["V(out)"], 1e6, 1000, 0.001)
        self.assertTrue(result["timed_out"])
        self.assertFalse(result["stop_succeeded"])
        self.assertTrue(result["request_cleared"])
        self.circuit.StopSimulation.assert_called_once()
