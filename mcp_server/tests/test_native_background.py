"""Regression checks for silent, bounded Multisim sessions (no desktop required)."""
import asyncio
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

from multisim_mcp import server
from multisim_mcp.com_worker_client import MultisimWorkerProcess, PROTOCOL_VERSION
from multisim_mcp.extension_models import COUNTER_PINS, counter_card
from multisim_mcp.multisim_client import MultisimClient
from multisim_mcp.multisim_templates import restore_timer_cards
from multisim_mcp.native_diagnostics import describe, error_diagnostic
from multisim_mcp.native_session import NativeSession
from multisim_mcp.simulation_netlist import prepare_simulation_netlist


class NativeBackgroundTests(unittest.TestCase):
    def setUp(self):
        # Lease tests must never compete with a real worker running in parallel.
        name = rf"Local\MultisimMcpTest-{os.getpid()}"
        lease = patch.object(NativeSession, "_name", name)
        lease.start()
        self.addCleanup(lease.stop)
        self.client = MultisimClient()
        self.circuit = self.client._circuit = Mock(SimulationState=0)
        self.circuit.EnumOutputs.return_value = ["V(PROBE1)"]

    def test_refuse_unconfirmed_desktop(self):
        from multisim_mcp.native_desktop import run_isolated

        with patch("multisim_mcp.native_desktop.desktop_name", return_value="Default"):
            with self.assertRaisesRegex(RuntimeError, "独立桌面"):
                run_isolated("EDA_MCP_expected")

    @unittest.skipUnless(os.name == "nt", "Windows desktop")
    def test_worker_on_private_desktop(self):
        if os.environ.get("MULTISIM_MCP_RUN_REAL_TESTS") != "1":
            self.skipTest("requires a configured 32-bit worker")
        worker = MultisimWorkerProcess()
        try:
            self.assertIs(worker.diagnostics()["private_desktop"], True)
        finally:
            worker.close()

    def test_unique_probe(self):
        self.assertEqual(self.client._resolve_probe(""), "V(PROBE1)")
        self.assertEqual(self.client._resolve_probe(" v(probe1) "), "V(PROBE1)")

    def test_ambiguous_does_not_guess(self):
        self.circuit.EnumOutputs.return_value = ["V(PROBE1)", "I(PROBE1)"]
        with self.assertRaises(ValueError) as caught:
            self.client.run_transient("")
        self.assertIn("多个输出", describe(error_diagnostic(caught.exception)))
        self.circuit.ClearOutputRequest.assert_not_called()

    def test_busy_does_not_stop_or_rebind(self):
        self.circuit.SimulationState = 1
        for run, name in [(self.client.run_transient, ""), (self.client.run_transient_outputs, ["V(PROBE1)"])]:
            with self.assertRaises(RuntimeError) as caught:
                run(name, sample_rate=100000, num_samples=100, duration=0.001)
            self.assertEqual(error_diagnostic(caught.exception)["reason"], "running")
        self.circuit.StopSimulation.assert_not_called()
        self.circuit.SetOutputRequest.assert_not_called()
        for operation in (self.client.run_dc_operating_point, self.client.run_ac_sweep,
                          self.client.run_ac_single_frequency):
            with self.assertRaises(RuntimeError):
                operation(["V(PROBE1)"])
        with self.assertRaises(RuntimeError):
            self.client.run_command_file("test", "test.log")
        self.circuit.DoCommandLine.assert_not_called()
        self.circuit.StopSimulation.assert_not_called()

    def test_timeout_stops_only_own_request(self):
        with patch.object(self.client, "wait_ready", return_value=False):
            result = self.client.run_transient("")
        self.assertTrue(result["stop_succeeded"] and result["request_cleared"])
        self.assertIn("未自动重跑", result["diagnostic"]["message_zh"])
        self.circuit.StopSimulation.assert_called_once()
        self.circuit.RunSimulation.assert_called_once()

    def test_uncertain_recovery(self):
        self.circuit.ClearOutputRequest.side_effect = RuntimeError()
        with patch.object(self.client, "wait_ready", return_value=False):
            result = self.client.run_transient("")
        self.assertIn("无法确认", result["diagnostic"]["message_zh"])

    def test_failed_start_never_stops_another_run(self):
        self.circuit.RunSimulation.side_effect = RuntimeError()
        with self.assertRaises(RuntimeError):
            self.client.run_transient("")
        self.circuit.StopSimulation.assert_not_called()

    def test_summary_and_raw(self):
        data = dict(ready=True, rows=[[0, 1, 2], [4, 0, 2]], output="V(X)", n_points=100)
        with patch.object(server, "_TOOL_PROFILE", "experiment"), patch.object(server, "client") as client:
            client.run_transient.return_value = data
            out = server.run_transient(timeout=900)
            self.assertEqual(client.run_transient.call_args.args[5], 80)
            self.assertNotIn("rows", out)
            self.assertEqual((out["sampled_min"], out["sampled_max"], out["last"]), (0, 4, 2))
            self.assertEqual((out["n_points"], out["sampled_points"]), (100, 3))
            self.assertEqual(server.run_transient(compact=False), data)
            with self.assertRaises(ValueError):
                server.run_transient(repeat_flag=True)
            client.run_transient.return_value = dict(ready=False, timed_out=True, last_error="private")
            self.assertEqual(server.run_transient(), dict(ready=False, timed_out=True))

    @unittest.skipUnless(os.name == "nt", "Windows COM lease")
    def test_exclusive_lease_released(self):
        with patch("multisim_mcp.native_session._running", return_value=False):
            first, second = NativeSession(), NativeSession()
            try:
                first.acquire()
                with self.assertRaises(RuntimeError):
                    second.acquire()
                first.release()
                second.acquire()
            finally:
                first.release()
                second.release()

    @unittest.skipUnless(os.name == "nt", "Windows COM lease")
    def test_user_session_protected(self):
        with patch("multisim_mcp.native_session._running", return_value=True):
            session = NativeSession()
            with self.assertRaises(RuntimeError) as caught:
                session.acquire()
            self.assertEqual(error_diagnostic(caught.exception)["reason"], "host_busy")
            self.assertIsNone(session._handle)

    def test_timeout_restarts_without_replay(self):
        code = """
import os, json, sys, time
print(json.dumps(dict(event="ready", pid=os.getpid(), protocol_version=PROTOCOL,
                      diagnostics=dict(python_bits=32, private_desktop=True))))
for line in sys.stdin:
    req = json.loads(line)
    if req["method"] == "shutdown":
        break
    with open(sys.argv[1], "a") as f:
        print(req["method"], os.environ["TEMP"], file=f)
    if req["method"] == "hang":
        time.sleep(20)
    print(json.dumps(dict(id=req["id"], protocol_version=PROTOCOL, ok=True, result=42)))
""".replace("PROTOCOL", repr(PROTOCOL_VERSION))
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "calls"
            worker = MultisimWorkerProcess([sys.executable, "-u", "-c", code, str(path)])
            try:
                worker.diagnostics()  # Exercise a submitted hang, not cold startup.
                with self.assertRaises(TimeoutError) as caught:
                    worker.call("client", "hang", rpc_timeout=0.2)
                self.assertEqual(error_diagnostic(caught.exception)["reason"], "worker_timeout")
                self.assertEqual(worker.call("client", "check", rpc_timeout=3), 42)
            finally:
                worker.close()
            calls = [x.split(" ", 1) for x in path.read_text().splitlines()]
            self.assertEqual([c[0] for c in calls], ["hang", "check"])
            self.assertNotEqual(calls[0][1], calls[1][1])
            self.assertFalse(any(Path(c[1]).exists() for c in calls))

    def test_reject_unknown_flat_macro(self):
        node = ET.Element("Item", Value="&ASC.subckt LM555 unknown .ends")
        with self.assertRaises(ValueError):
            restore_timer_cards(node)

    def test_counter_pins_and_stages(self):
        self.assertEqual(sorted(pin for _, pin in COUNTER_PINS), list(range(1, 17)))
        text = counter_card(tuple(str(i) for i in range(16)))
        self.assertEqual(text.count("Ar"), 10)
        self.assertIn("Ar0 d9 edge rst NULL d0", text)

    def test_switch_definition_once(self):
        out = prepare_simulation_netlist("* test\nS1 in out ctrl 0 SWB\nS2 in b c 0 SWB\n.end")
        self.assertEqual(out.upper().count(".MODEL SWB "), 1)

    def test_failed_experiment_releases_private_session(self):
        with (patch.object(server, "selected_experiment_backend", return_value="multisim"),
              patch.object(server, "MultisimWorkerProcess") as factory,
              patch.object(server, "MultisimExperimentPipeline") as pipeline):
            pipeline.return_value.run.side_effect = RuntimeError("interrupted")
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                server._run_circuit_experiment_transaction("* test", "op", "unused")
            worker = factory.return_value
            for action in pipeline.call_args.args:
                self.assertIs(action.keywords["experiment_worker"], worker)
                self.assertIsNot(worker, server._MULTISIM_WORKER)
            worker.close.assert_called_once()

    def test_busy_executor_does_not_queue_transient(self):
        async def check():
            fn = server.mcp._tool_manager.get_tool("run_transient").fn
            ready, release = threading.Event(), threading.Event()

            def block(*args):
                ready.set()
                release.wait(4)
                return {"ready": False}

            with patch.object(server, "_invoke_tool_on_worker_thread", side_effect=block):
                task = asyncio.create_task(fn())
                try:
                    self.assertTrue(await asyncio.to_thread(ready.wait, 2))
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                    with self.assertRaisesRegex(Exception, "未提交"):
                        await fn()
                finally:
                    release.set()
                    await asyncio.wrap_future(server._WORKER_EXECUTOR.submit(lambda: None))
        asyncio.run(check())
