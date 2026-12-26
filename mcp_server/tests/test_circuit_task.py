"""The one-call workflow must not borrow or replay a live circuit."""
import asyncio
import hashlib
import json
import math
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from multisim_mcp import server
from multisim_mcp.circuit_task import _Budget
from multisim_mcp.tool_discovery import ToolWindow


class Worker:
    def __init__(self):
        self.actions = []
        self.closed = 0
        self.result = {"ready": True, "rows": [[0, .00025, .001], [0, 1, 1]],
                       "n_points": 3, "output": "V(OutProbe)"}
        self.info = {"state": 0}
        self.image = b"\x89PNG\r\n\x1a\n"
        self.connected = True

    def call(self, target, action, *args, rpc_timeout, **kwargs):
        assert target == "client" and 0 < rpc_timeout <= 95
        self.actions.append(action)
        if action == "connect":
            return {"connected": self.connected}
        if action == "open_circuit":
            self.info.setdefault("file", args[0])
            return self.info
        if action == "circuit_info":
            return self.info
        if action == "get_circuit_image":
            Path(args[0]).write_bytes(self.image)
            return args[0]
        if action == "run_transient":
            if isinstance(self.result, Exception):
                raise self.result
            return self.result
        if action == "enum_outputs":
            return ["V(OutProbe)", "V(OutProbe1)"]
        raise AssertionError(action)

    def close(self):
        self.closed += 1


class CircuitTaskTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "source.ms14"
        self.path.write_bytes(b"source")
        self.dest = self.root / "result"
        self.worker = Worker()
        for target, value in (("multisim_mcp.circuit_task.MultisimWorkerProcess", lambda: self.worker),
                              ("multisim_mcp.server._WINDOW", ToolWindow(server.PROFILE_TOOL_NAMES["full"], False))):
            mock = patch(target, value)
            mock.start()
            self.addCleanup(mock.stop)

    def run_copy(self, **options):
        result = server.run_transient(project_path=str(self.path), output_dir=str(self.dest), **options)
        self.assertEqual(self.worker.closed, 1)
        return result

    def test_unsent_timeout_is_not_an_ambiguous_simulation(self):
        self.worker.result = TimeoutError()
        self.worker.result.native_diagnostic = {"stage": "worker", "reason": "not_dispatched"}
        result = self.run_copy()
        self.assertTrue(result["timed_out"])
        self.assertEqual(result["simulation"], "not_started")
        self.assertEqual(self.worker.actions.count("run_transient"), 1)
        self.assertNotIn("stop_simulation", self.worker.actions)

    def test_private_snapshot_integrates_adaptive_samples(self):
        with patch.object(server, "client") as shared:
            result = self.run_copy()
            self.assertFalse(shared.mock_calls)
        self.assertTrue(result["success"])
        self.assertNotIn("rows", result)
        self.assertEqual(result["source_sha256"], hashlib.sha256(b"source").hexdigest())
        self.assertNotEqual(self.worker.info["file"], str(self.path))
        self.assertAlmostEqual(result["metrics"]["rms"], math.sqrt(5/6))
        self.assertEqual(result["metrics"]["peak_to_peak"], 1)
        self.assertEqual(self.path.read_bytes(), b"source")
        self.assertEqual(json.loads((self.dest/"summary.json").read_bytes()), result)
        self.assertEqual(len((self.dest/"waveform.csv").read_text().splitlines()), 4)

    def test_explicit_raw_is_not_in_manifest(self):
        self.assertEqual(self.run_copy(compact=False)["rows"], self.worker.result["rows"])
        self.assertNotIn("rows", json.loads((self.dest/"summary.json").read_bytes()))

    def test_collision_wrong_arguments_and_profile_fail_before_activation(self):
        self.dest.mkdir()
        with self.assertRaises(FileExistsError):
            self.run_copy()
        for options in (dict(netlist="R1 x 0 1k"), dict(repeat_flag=True),
                        dict(probe_net="out"), dict(timeout=81), dict(duration=float("nan"))):
            with self.assertRaises(ValueError):
                self.run_copy(**options)
        with patch.object(server, "_WINDOW", ToolWindow(server.PROFILE_TOOL_NAMES["core"], False)):
            with self.assertRaises(ValueError):
                server.run_transient(netlist="R1 out 0 1k", probe_net="out", output_dir=str(self.dest))
        self.assertFalse(self.worker.actions)

    def test_wrong_binding_or_busy_or_invalid_image_blocks_simulation(self):
        for kind in ("wrong", "busy", "image", "unconfirmed"):
            with self.subTest(kind=kind):
                self.dest = self.root / kind
                self.worker = Worker()
                if kind == "wrong":
                    self.worker.info["file"] = str(self.path)
                if kind == "busy":
                    self.worker.info["state"] = 1
                if kind == "image":
                    self.worker.image = b"old"
                if kind == "unconfirmed":
                    self.worker.connected = None
                self.assertFalse(self.run_copy()["success"])
                self.assertNotIn("run_transient", self.worker.actions)
                self.assertNotIn("stop_simulation", self.worker.actions)

    def test_busy_image_rebinds_before_one_read_only_retry(self):
        call = self.worker.call
        attempts = []

        def transient_busy(target, action, *args, **kwargs):
            if action == "get_circuit_image":
                attempts.append(action)
                if len(attempts) == 1:
                    exc = RuntimeError("private")
                    exc.native_diagnostic = {"stage": "GetCircuitImage", "reason": "busy"}
                    raise exc
            return call(target, action, *args, **kwargs)

        with patch.object(self.worker, "call", side_effect=transient_busy):
            result = self.run_copy()
        self.assertTrue(result["success"])
        self.assertTrue(result["image_retried"])
        self.assertEqual(len(attempts), 2)
        self.assertEqual(self.worker.actions.count("run_transient"), 1)

    def test_timeout_and_lost_worker_never_replay(self):
        for index, value in enumerate((TimeoutError("private machine path"),
                                       {"ready": False, "timed_out": True, "stop_succeeded": True,
                                        "request_cleared": False})):
            self.dest = self.root / str(index)
            self.worker = Worker()
            self.worker.result = value
            result = self.run_copy()
            self.assertTrue(result["timed_out"])
            self.assertFalse(result["success"])
            self.assertEqual(self.worker.actions.count("run_transient"), 1)
            self.assertNotIn("private machine path", str(result))
            self.assertFalse((self.dest / "waveform.csv").exists())
        self.assertFalse(result["request_cleared"])

    def test_ambiguous_probe_lists_choices_before_worker_closes(self):
        exc = ValueError("private")
        exc.native_diagnostic = {"stage": "EnumOutputs", "reason": "ambiguous"}
        self.worker.result = exc
        result = self.run_copy()
        self.assertEqual(len(result["choices"]), 2)
        self.assertIn("output_name", result["message"])
        self.assertNotIn("enum_outputs", result["message"])
        self.assertEqual(result["simulation"], "not_started")
        self.assertNotIn("private", str(result))

    def test_decimated_signal_is_not_a_timeout_or_a_valid_measurement(self):
        result = self.run_copy(max_points=2)
        self.assertFalse(result["ready"])
        self.assertEqual(result["simulation"], "completed")
        self.assertEqual(result["required_points"], 3)
        self.assertNotIn("metrics", result)
        self.assertNotIn("timed_out", result)
        self.assertEqual(self.worker.actions.count("run_transient"), 1)

    def test_refuses_partial_wrong_signal_and_nonfinite_evidence(self):
        for i, changes in enumerate(({"n_points": 4}, {"rows": [[0, .001, .001], [1, 2, 3]]},
                                     {"rows": [[0, .0003, .0007], [1, 2, 3]]},
                                     {"rows": [[0, .0003, .001], [1, 2, float("nan")]]},
                                     {"output": "V(other)"})):
            self.worker = Worker()
            self.dest = self.root / str(i)
            self.worker.result.update(changes)
            result = self.run_copy(output_name="V(OutProbe)")
            self.assertFalse(result["ready"])
            self.assertFalse((self.dest/"waveform.csv").exists())

    def test_unverified_roundtrip_cannot_trigger_simulation(self):
        with patch.object(server, "_create_schematic_impl", return_value={
            "success": True, "layout_validation": {"status": "pass"},
            "topology_diff": {"status": "pass", "pin_connections": {"status": "unverified"}},
        }):
            result = server.run_transient(netlist="R1 out 0 1k\n.end", probe_net="out",
                                          output_dir=str(self.dest))
        self.assertFalse(result["ready"])
        self.assertEqual(result["stage"], "verify")
        self.assertNotIn("run_transient", self.worker.actions)
        self.assertEqual(self.worker.closed, 1)

    def test_same_tick_rpc_budget_near_power_of_two(self):
        # The rounded sum crosses 2048.0 while the Windows timer hasn't advanced.
        with patch("time.monotonic", return_value=1960.001):
            self.assertTrue(self.run_copy()["success"])

    def test_expired_budget_and_concurrent_output_claim(self):
        expired = _Budget(self.worker, -1)
        with self.assertRaises(TimeoutError):
            expired.call("client", "connect")
        self.assertFalse(self.worker.actions)
        def run():
            try:
                return server.run_transient(project_path=str(self.path), output_dir=str(self.dest))["success"]
            except FileExistsError:
                return False
        async def pair():
            return await asyncio.gather(asyncio.to_thread(run), asyncio.to_thread(run))
        self.assertEqual(sorted(asyncio.run(pair())), [False, True])
        self.assertEqual(self.worker.actions.count("run_transient"), 1)
