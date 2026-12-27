"""Deadlines, binding changes and unclean exits using real stdio pipes, without COM."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from multisim_mcp import server
from multisim_mcp.com_worker_client import MultisimWorkerProcess, WorkerUnavailableError
from multisim_mcp.native_diagnostics import error_diagnostic
from multisim_mcp.worker_protocol import PROTOCOL_VERSION


_CHILD = r"""
import json, os, sys, time
if sys.argv[2] == 'stall':
    time.sleep(20)
protocol = int(sys.argv[3])
print(json.dumps(dict(event='ready', pid=os.getpid(), protocol_version=protocol,
                      diagnostics=dict(python_bits=32, private_desktop=True))))
for line in sys.stdin:
    req = json.loads(line)
    if req['method'] == 'shutdown':
        break
    with open(sys.argv[1], 'a', encoding='utf8') as log:
        print(req['method'], file=log)
    if req['method'] == 'interrupted':
        os._exit(37)
    if req['method'] == 'truncated':
        print('{"protocol_version":', end='', flush=True)
        os._exit(38)
    if req['method'] == 'deep':
        print('[' * 3000 + ']' * 3000)
        continue
    print(json.dumps(dict(protocol_version=protocol, id=req['id'], ok=True,
                          result=[os.getpid(), req['args']])))
"""


class PressureTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = Path(tmp.name) / "dispatch"
        self.worker = MultisimWorkerProcess(
            [sys.executable, "-u", "-c", _CHILD, str(self.log), "normal", str(PROTOCOL_VERSION)]
        )
        self.addCleanup(self.worker.close)

    def test_cancelled_in_queue_is_not_written_to_pipe(self):
        self.worker.diagnostics()
        with self.assertRaises(InterruptedError):
            self.worker.call("client", "run_transient", cancel_requested=lambda: True)
        self.assertFalse(self.log.exists())

    def test_batch_worker_exit_rejects_waiters_without_starting_another_process(self):
        self.worker = MultisimWorkerProcess(
            [sys.executable, "-u", "-c", _CHILD, str(self.log), "normal", str(PROTOCOL_VERSION)],
            single_session=True)
        self.addCleanup(self.worker.close)
        with self.assertRaises(WorkerUnavailableError):
            self.worker.call("client", "interrupted")
        with self.assertRaises(WorkerUnavailableError):
            self.worker.call("client", "run_transient")
        self.assertEqual(self.log.read_text().splitlines(), ["interrupted"])

    def test_queue_deadline_never_cancels_owner_or_dispatches_later(self):
        pid = self.worker.diagnostics()["worker_pid"]
        with ThreadPoolExecutor(max_workers=6) as pool:
            with self.worker._call_lock:
                jobs = [pool.submit(self.worker.call, "client", "save_circuit", rpc_timeout=.05)
                        for _ in range(12)]
                for job in jobs:
                    with self.assertRaises(TimeoutError) as exc:
                        job.result(timeout=4)
                    self.assertEqual(error_diagnostic(exc.exception)["reason"], "not_dispatched")
        self.assertEqual(self.worker.call("system", "ping"), [pid, []])
        self.assertEqual(self.log.read_text().splitlines(), ["ping"])

    def test_startup_stall_not_confused_with_execution_timeout(self):
        self.worker._worker_command[-2] = "stall"
        with self.assertRaises(TimeoutError) as caught:
            self.worker.call("client", "run_transient", rpc_timeout=.1)
        self.assertEqual(error_diagnostic(caught.exception)["reason"], "not_dispatched")
        self.assertIsNone(self.worker._process)
        self.assertFalse(self.log.exists())

    def test_partial_responses_and_mid_call_exit_never_replayed(self):
        for action, reason in (("interrupted", "worker_lost"), ("truncated", "worker_protocol"),
                               ("deep", "worker_protocol")):
            with self.subTest(action=action):
                self.worker.diagnostics()
                with self.assertRaises(WorkerUnavailableError) as caught:
                    self.worker.call("client", action, rpc_timeout=4)
                self.assertEqual(error_diagnostic(caught.exception)["reason"], reason)
                self.assertIsNone(self.worker._process)
                self.assertEqual(self.worker.diagnostics()["worker_recovery"]["reason"], "worker_exit")
                self.worker.call("system", "ping")
        self.assertEqual(self.log.read_text().splitlines(),
                         ["interrupted", "ping", "truncated", "ping", "deep", "ping"])

    def test_parallel_requests_keep_arguments_across_restarts(self):
        with ThreadPoolExecutor(max_workers=12) as pool:
            for iteration in range(3):
                calls = [pool.submit(self.worker.call, "system", "ping", iteration, i) for i in range(120)]
                replies = [call.result(timeout=15) for call in calls]
                self.assertEqual(len({r[0] for r in replies}), 1)
                self.assertEqual([r[1] for r in replies], [[iteration, i] for i in range(120)])
                self.worker.close()
        self.assertEqual(len(self.log.read_text().splitlines()), 360)


class ServerPressureTest(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_switch_still_blocks_late_reads_and_writes(self):
        tool = server.mcp._tool_manager.get_tool
        started, release = threading.Event(), threading.Event()

        def hold(*args):
            started.set()
            release.wait(8)
            return {}

        with patch.object(server, "_invoke_tool_on_worker_thread", side_effect=hold) as invoke:
            task = asyncio.create_task(tool("open_circuit").fn("new.ms14"))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 3))
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                for name in ("save_circuit", "run_transient", "circuit_info", "stop_simulation",
                             "disconnect", "new_circuit", "run_dc_operating_point"):
                    with self.assertRaisesRegex(server.ToolError, "未提交"):
                        await tool(name).fn()
                self.assertEqual(invoke.call_count, 1)
            finally:
                release.set()
                await asyncio.wrap_future(server._WORKER_EXECUTOR.submit(lambda: None))
            await tool("circuit_info").fn()
            self.assertEqual(invoke.call_count, 2)

    async def test_bounded_reader_queue_blocks_overflow_and_switch(self):
        tool = server.mcp._tool_manager.get_tool
        release = threading.Event()
        with patch.object(server, "_invoke_tool_on_worker_thread", side_effect=lambda *_: release.wait(8)):
            tasks = [asyncio.create_task(tool("circuit_info").fn()) for _ in range(server._MAX_PENDING_CALLS)]
            try:
                await asyncio.sleep(0)
                self.assertEqual(server._PENDING_CALLS, server._MAX_PENDING_CALLS)
                for name in ("circuit_info", "open_circuit", "set_rlc_value"):
                    with self.assertRaisesRegex(server.ToolError, "未提交"):
                        await tool(name).fn()
            finally:
                release.set()
                await asyncio.gather(*tasks)
        self.assertEqual(server._PENDING_CALLS, 0)
