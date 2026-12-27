"""Short-lived Multisim sessions exclusively for independent transient copies."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import shutil
import tempfile
import threading
from typing import Callable, Iterator

from .circuit_task import _binding, _digest
from .com_worker_client import MultisimWorkerProcess, WorkerMultisimClient
from .native_session import _process_ids, _wait_for_shutdown


class TransientSessions:
    """One producer. A group can submit concurrent reads of one disposable circuit."""

    def __init__(self, *, limit: int = 288, cancelled: Callable[[], bool] | None = None,
                 event: Callable[[dict], None] | None = None) -> None:
        if type(limit) is not int or not 1 <= limit <= 288:
            raise ValueError("Expected 1..288 simulations per session")
        self.limit = limit
        self.cancelled = cancelled
        self.event = event
        self.sessions = self.completed = self.opens = 0
        self.version = ""
        self._worker = self._scratch = self._client = None
        self._host = self._pid = self._count = self._projects = 0
        self._slow = self._failed = self._closed = False
        self._gate = threading.Lock()
        self._last = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._closed = True
        self._release("aborted" if exc[0] or self._failed else "finished")

    def _emit(self, name, **fields):
        if self.event:
            self.event(dict(event=name, batch=self.sessions, **fields))

    def _check_cancel(self):
        if self.cancelled and self.cancelled():
            raise InterruptedError("Transient batch cancelled")

    def _start(self):
        self._check_cancel()
        self._scratch = tempfile.TemporaryDirectory(prefix="ms-transients-")
        self._worker = MultisimWorkerProcess(single_session=True)
        info = self._worker.diagnostics()
        if info.get("private_desktop") is not True or info["python_bits"] != 32:
            raise RuntimeError("Native batch requires a private 32-bit worker")
        self._pid = info["worker_pid"]
        self._client = WorkerMultisimClient(self._worker)
        version = self._client.connect(require_owned=True, cancel_requested=self.cancelled)["version"]
        hosts = _process_ids("multisim.exe")
        if len(hosts) != 1 or not version or (self.version and version != self.version):
            raise RuntimeError("Multisim ownership or version unconfirmed")
        self._host, = hosts
        self.version = version
        self.sessions += 1
        self._emit("connected", host_pid=self._host, worker_pid=self._pid)

    def _release(self, reason):
        # Only owned workers, never PID-based termination or in-memory state replay.
        try:
            if self._worker is not None:
                timing = self._worker.transient_timing()
                self._worker.close()
            if self._host:
                _wait_for_shutdown()
                self._emit("released", reason=reason, completed=self._count, projects=self._projects,
                           timing=timing)
        finally:
            self._worker = self._client = self._last = None
            self._host = self._pid = self._count = self._projects = 0
            self._slow = False
            if self._scratch is not None:
                self._scratch.cleanup()
                self._scratch = None

    def _verify(self):
        if self._worker.diagnostics()["worker_pid"] != self._pid or _process_ids("multisim.exe") != {self._host}:
            raise RuntimeError("Transient session changed")
        _binding(self._client.circuit_info(), self._last)

    @contextmanager
    def project(self, source: Path, count: int, *, sha256: str) -> Iterator[Callable]:
        """One complete group, including result validation and persistence, per open."""
        if type(count) is not int or not 1 <= count <= self.limit:
            raise ValueError("A project group must fit into one session")
        if not self._gate.acquire(blocking=False):
            raise RuntimeError("Another project group is active")
        try:
            if self._failed or self._closed:
                raise RuntimeError("Batch stopped; no automatic replay")
            self._check_cancel()
            if self._worker is not None:
                self._verify()
                if self._slow or self._count + count > self.limit or self._projects >= 128:
                    self._release("slow" if self._slow else "limit")
            if self._worker is None:
                self._start()
            # The source may have unsaved edits elsewhere. Only the snapshot on
            # disk is copied. Never open, save or close the original project.
            path = Path(self._scratch.name) / str(self._projects) / "circuit.ms14"
            path.parent.mkdir()
            shutil.copyfile(source, path)
            if _digest(path) != sha256:
                raise RuntimeError("Source changed before dispatch")
            self._check_cancel()
            client = self._client
            _binding(client.open_circuit(str(path), cancel_requested=self.cancelled), path)
            self._last = path
            self.opens += 1
            self._projects += 1
            guard = threading.Lock()
            issued = received = 0
            accepting = True

            def simulate(*args):
                nonlocal issued, received
                with guard:
                    if not accepting or issued >= count:
                        raise RuntimeError("Group closed or request count exceeded")
                    issued += 1
                data = client.run_transient(*args, cancel_requested=self.cancelled)
                if data.get("ready") is not True or data.get("timed_out"):
                    raise RuntimeError("Transient outcome unconfirmed; stopping without replay")
                with guard:
                    received += 1
                return data

            try:
                yield simulate
            finally:
                with guard:
                    accepting = False
            if received != count:
                raise RuntimeError("Unfinished transient group")
            self._verify()
            if _digest(source) != sha256:
                raise RuntimeError("Original project changed")
            self._count += count
            self.completed += count
            self._slow = self._worker.transient_timing()["slow"]
        except BaseException:
            self._failed = True
            raise
        finally:
            self._gate.release()
