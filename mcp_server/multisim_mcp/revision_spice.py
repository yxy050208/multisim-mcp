"""Read one generated DC operating point using the ngspice shared library of a KiCad install."""
import ctypes as ct
import ctypes.util
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys


def read_point(library, deck, node):
    if not re.fullmatch(r"(?:n[0-9]+|0)", node):
        raise ValueError("Expected a generated fixture node")
    if os.name == "nt":
        dll_dir = os.add_dll_directory(str(Path(library).resolve().parent))
    lib = ct.CDLL(library)
    log = []

    @ct.CFUNCTYPE(ct.c_int, ct.c_char_p, ct.c_int, ct.c_void_p)
    def output(message, ident, user):
        log.append(message.decode("utf-8", "replace"))
        return 0

    @ct.CFUNCTYPE(ct.c_int, ct.c_int, ct.c_bool, ct.c_bool, ct.c_int, ct.c_void_p)
    def stopped(status, immediate, quit_requested, ident, user):
        log.append(f"controlled exit {status}")
        return 0

    lib.ngSpice_Init.argtypes = [ct.c_void_p]*7
    lib.ngSpice_Circ.argtypes = [ct.POINTER(ct.c_char_p)]
    lib.ngSpice_Command.argtypes = [ct.c_char_p]
    class Vector(ct.Structure):
        _fields_ = [("name",ct.c_char_p),("kind",ct.c_int),("flags",ct.c_short),("real",ct.POINTER(ct.c_double)),
                    ("imag",ct.c_void_p),("length",ct.c_int)]
    lib.ngGet_Vec_Info.argtypes = [ct.c_char_p]
    lib.ngGet_Vec_Info.restype = ct.POINTER(Vector)
    lines = Path(deck).read_bytes().splitlines()
    buf = (ct.c_char_p*(len(lines)+1))(*lines, None)
    if lib.ngSpice_Init(output, None, stopped, None, None, None, None):
        raise ValueError("Cannot initialize KiCad ngspice")
    lib.ngSpice_Command(b"version")
    if lib.ngSpice_Circ(buf) or lib.ngSpice_Command(b"op") or any("controlled exit" in s for s in log):
        raise ValueError("Operating point failed: " + "\n".join(log[-8:]))
    # Ground is fixed by the solver and does not appear in op1.
    if node == "0":
        vector = lib.ngGet_Vec_Info(b"op1.vrail1#branch")
    else:
        vector = lib.ngGet_Vec_Info(f"op1.{node}".encode("ascii"))
    if not vector or vector.contents.length != 1 or not vector.contents.real:
        raise ValueError("Missing real operating-point result: " + "\n".join(log[-8:]))
    value = 0.0 if node == "0" else vector.contents.real[0]
    if not math.isfinite(value):
        raise ValueError("Nonfinite ngspice result")
    return {"voltage_v":value, "log":log}


def kicad_dc(deck, node, cli):
    directory = Path(cli).parent
    if os.name == "nt":
        library = directory/"ngspice.dll"
        if not library.is_file():
            raise ValueError("No ngspice shared library beside this KiCad CLI")
    else:
        paths = [directory.parent/"Frameworks/libngspice.dylib", directory.parent/"lib/libngspice.so"]
        library = next((p for p in paths if p.is_file()), None) or ctypes.util.find_library("ngspice")
        if not library:
            raise ValueError("KiCad's ngspice shared library could not be located")
    command = [sys.executable, "-m", "multisim_mcp.revision_spice", str(library), str(deck), node]
    proc = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=45)
    if proc.returncode:
        raise ValueError("KiCad ngspice worker failed: " + (proc.stderr or proc.stdout)[-1200:])
    result = json.loads(proc.stdout)
    result["library"] = str(library)
    return result


if __name__ == "__main__":
    # Each solve owns one library instance; no callbacks or circuit state survive a run.
    print(json.dumps(read_point(*sys.argv[1:]), ensure_ascii=True))
