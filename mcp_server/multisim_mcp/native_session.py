"""Own a Multisim worker session without attaching to an interactive project."""
from __future__ import annotations

import ctypes
import os
import subprocess
import time

from .native_diagnostics import native_stage


def _running() -> bool:
    # Do not start a COM server when another design could own the singleton.
    result = subprocess.run(
        [os.path.join(os.environ["SystemRoot"], "System32", "tasklist.exe"),
         "/FI", "IMAGENAME eq multisim.exe", "/FO", "CSV", "/NH"],
        capture_output=True, timeout=3, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode or not result.stdout.strip():
        raise RuntimeError("Cannot establish Multisim ownership")
    return b'"multisim.exe"' in result.stdout.lower()


def _wait_for_shutdown() -> None:
    """A previous isolated process may outlive its COM client during shutdown."""
    # Only recheck a positive process observation under our exclusive lease.
    # A failed check, a competing lease or an occupied host never permits COM.
    if not _running():
        return
    for delay in (0.2, 0.4, 0.8):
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
