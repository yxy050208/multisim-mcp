"""Own a Multisim worker session without attaching to an interactive project."""
from __future__ import annotations

import ctypes
import os
import time

from .native_diagnostics import native_stage


def _process_ids(image: str) -> set[int]:
    """Check the process snapshot without starting a console or parsing localized text."""
    from ctypes import wintypes as w

    class Entry(ctypes.Structure):
        # PROCESSENTRY32W has a pointer-sized heap ID, including in an x86 worker.
        _fields_ = [
            ("size", w.DWORD), ("usage", w.DWORD), ("pid", w.DWORD),
            ("heap", ctypes.c_size_t), ("module", w.DWORD), ("threads", w.DWORD),
            ("parent", w.DWORD), ("priority", w.LONG), ("flags", w.DWORD),
            ("image", w.WCHAR * 260),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    snapshot = kernel.CreateToolhelp32Snapshot
    snapshot.argtypes = [w.DWORD, w.DWORD]
    snapshot.restype = w.HANDLE
    first, advance = kernel.Process32FirstW, kernel.Process32NextW
    for fn in (first, advance):
        fn.argtypes = [w.HANDLE, ctypes.POINTER(Entry)]
        fn.restype = w.BOOL
    kernel.CloseHandle.argtypes = [w.HANDLE]
    handle = snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if not handle or handle == w.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        row = Entry(size=ctypes.sizeof(Entry))
        if not first(handle, ctypes.byref(row)):
            raise ctypes.WinError(ctypes.get_last_error())
        own_pid, seen_self = os.getpid(), False
        found = set()
        while True:
            if row.image.casefold() == image.casefold():
                found.add(int(row.pid))
            seen_self |= row.pid == own_pid
            if not advance(handle, ctypes.byref(row)):
                code = ctypes.get_last_error()
                if code != 18 or not seen_self:  # ERROR_NO_MORE_FILES
                    raise RuntimeError("Incomplete process snapshot")
                return found
    finally:
        kernel.CloseHandle(handle)


def _process_present(image: str) -> bool:
    return bool(_process_ids(image))


def _running() -> bool:
    with native_stage("Connect", "host_unconfirmed"):
        return _process_present("multisim.exe")


def _wait_for_shutdown() -> None:
    """A previous isolated process may outlive its COM client during shutdown."""
    # Only recheck a positive process observation under our exclusive lease.
    # A failed check, a competing lease or an occupied host never permits COM.
    if not _running():
        return
    for delay in (0.2, 0.4, 0.8, 1.0, 1.0, 1.0):
        time.sleep(delay)
        if not _running():
            return
    raise RuntimeError("Multisim already open in another session")


class NativeSession:
    """A named handle is released by Windows even after a hard worker timeout."""

    _name = r"Local\MultisimMcpAutomationSession"

    def __init__(self) -> None:
        self._handle: int | None = None

    def acquire(self) -> None:
        if os.name != "nt" or self._handle is not None:
            return
        with native_stage("Connect", "host_busy"):
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            create = kernel.CreateMutexW
            create.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
            create.restype = ctypes.c_void_p
            ctypes.set_last_error(0)
            handle = create(None, False, self._name)
            existed = ctypes.get_last_error() == 183
            if not handle:
                raise RuntimeError("Cannot reserve Multisim")
            self._handle = handle
            try:
                if existed:
                    raise RuntimeError("Another worker owns Multisim")
                _wait_for_shutdown()
            except BaseException:
                self.release()
                raise

    def __del__(self) -> None:
        self.release()

    def release(self) -> None:
        if self._handle is not None:
            ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(self._handle))
            self._handle = None
