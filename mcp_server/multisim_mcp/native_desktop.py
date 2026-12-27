"""Start the COM apartment on a private Windows desktop, never the input desktop.

The COM service manager uses the caller's process startup desktop. Switching
only the calling thread after process creation does not isolate the NI splash.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import uuid


def package_bootstrap() -> str:
    """Bind only the reviewed Python package, never the frontend's native dependencies.

    A saved worker interpreter can still have a pre-isolation package after a
    frontend upgrade. The supervisor and desktop child must use the same code.
    Keep pywin32 and every other binary dependency local to the 32-bit worker.
    """
    init = Path(__file__).resolve().with_name("__init__.py")
    return (
        "import sys;sys.path[:]=[p for p in sys.path if p];import importlib.util;"
        f"s=importlib.util.spec_from_file_location('multisim_mcp',{str(init)!r});"
        "m=importlib.util.module_from_spec(s);sys.modules[s.name]=m;"
        "s.loader.exec_module(m);"
    )


def desktop_name() -> str:
    """Read only this thread's desktop. No access to the user's input desktop."""
    if os.name != "nt":
        return ""
    import ctypes
    from ctypes import wintypes

    user = ctypes.WinDLL("user32", use_last_error=True)
    user.GetThreadDesktop.restype = wintypes.HANDLE
    handle = user.GetThreadDesktop(ctypes.windll.kernel32.GetCurrentThreadId())
    name = ctypes.create_unicode_buffer(256)
    size = wintypes.DWORD()
    if handle and user.GetUserObjectInformationW(
        wintypes.HANDLE(handle), 2, name, ctypes.sizeof(name), ctypes.byref(size)
    ):
        return name.value
    return ""


def run_isolated(expected: str) -> int:
    if not expected or desktop_name() != expected:
        raise RuntimeError("未能确认独立桌面，已取消启动 Multisim。")
    from .com_worker import main
    return main()


def launch() -> int:
    if os.name != "nt":
        from .com_worker import main
        return main()

    try:
        import win32api
        import win32con
        import win32event
        import win32job
        import win32process
        import win32service
    except ImportError:
        # Preserve codec and architecture diagnostics without enabling COM.
        from . import multisim_client
        multisim_client.win32_client = None
        from .com_worker import main
        return main()

    desktop_name = "EDA_MCP_" + uuid.uuid4().hex
    desktop = win32service.CreateDesktop(desktop_name, 0, 0x01FF, None)
    job = win32job.CreateJobObject(None, "Local\\Job_" + desktop_name)
    limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
    limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)
    startup = win32process.STARTUPINFO()
    startup.lpDesktop = desktop_name
    startup.dwFlags = win32con.STARTF_USESTDHANDLES
    startup.hStdInput = win32api.GetStdHandle(-10)
    startup.hStdOutput = win32api.GetStdHandle(-11)
    startup.hStdError = win32api.GetStdHandle(-12)
    code = package_bootstrap() + (
        f"from multisim_mcp.native_desktop import run_isolated;sys.exit(run_isolated({desktop_name!r}))"
    )
    args = [sys.executable, "-B", "-X", "utf8", "-c", code, *sys.argv[1:]]
    process, thread, _, _ = win32process.CreateProcess(
        sys.executable, subprocess.list2cmdline(args), None, None, True,
        win32con.CREATE_SUSPENDED | subprocess.CREATE_NO_WINDOW, None, None, startup,
    )
    try:
        try:
            win32job.AssignProcessToJobObject(job, process)
        except BaseException:
            win32process.TerminateProcess(process, 1)
            raise
        win32process.ResumeThread(thread)
        win32event.WaitForSingleObject(process, win32event.INFINITE)
        return win32process.GetExitCodeProcess(process)
    finally:
        job.Close()
        process.Close()
        thread.Close()
        desktop.CloseDesktop()
