"""Exercise real isolated Multisim sessions using three disposable 1 kHz RC projects."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import math
import os
from pathlib import Path
import statistics
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp_server"))
from multisim_mcp.com_worker_client import MultisimWorkerProcess, WorkerMultisimClient
from multisim_mcp.native_diagnostics import error_diagnostic


def _check(condition, message):
    if not condition:
        raise RuntimeError(message)


def _generate(folder):
    from multisim_mcp import server

    for k in (1, 2, 3):
        netlist = (f"* RC filter\nV1 in 0 SIN(0 1 1000)\nR1 in out {k}k\n"
                   "C1 out 0 100n\n.end\n")
        output = folder / f"R{k}"
        result = server.run_transient(netlist=netlist, probe_net="out", output_dir=str(output),
                                      duration=.005, num_samples=5000, sample_rate=1e6, max_points=20000)
        _check(result.get("success") and result["metrics"]["output"] == "V(OutProbe)",
               f"Cannot prepare R{k} fixture: {result.get('stage')}")


def _measure(result, k):
    _check(result.get("ready") is True and not result.get("timed_out"), "Simulation not ready")
    axis, values = result["rows"][:2]
    _check(len(axis) == len(values) == result["n_points"] and len(axis) > 10
           and all(math.isfinite(x) for row in (axis, values) for x in row)
           and all(a < b for a, b in zip(axis, axis[1:]))
           and abs(axis[0]) < 1e-12 and abs(axis[-1] - .005) < 1e-9, "Invalid waveform")
    tail = [v for t, v in zip(axis, values) if t >= .003]
    _check(len(tail) >= 8, "Insufficient steady-state samples")
    amplitude = (max(tail) - min(tail)) / 2
    expected = 1 / math.hypot(1, math.tau * 1000 * k * 1000 * 100e-9)
    error = abs(amplitude / expected - 1)
    _check(error <= .01, f"Unexpected amplitude for R{k}, possible cross-project data")
    return error


def _binding(info, path):
    _check(info.get("state") == 0 and path.samefile(info["file"]), "Project mismatch or still running")


def _identity(paths):
    return {p.parent.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}


def _watch(stop, result):
    # Read process identity only. Never record titles, images or other application names.
    import win32api
    import win32gui
    import win32process

    while not stop.wait(.1):
        try:
            _, pid = win32process.GetWindowThreadProcessId(win32gui.GetForegroundWindow())
            process = win32api.OpenProcess(0x0410, False, pid)
            try:
                image = Path(win32process.GetModuleFileNameEx(process, 0)).name.casefold()
            finally:
                process.Close()
        except Exception:
            result["unreadable"] += 1
            continue
        result["samples"] += 1
        if image == "multisim.exe":
            result["multisim_foreground"] += 1
            stop.set()


def _check_contention():
    other = MultisimWorkerProcess()
    try:
        try:
            WorkerMultisimClient(other).connect()
        except RuntimeError as exc:
            if (error_diagnostic(exc) or {}).get("reason") == "host_busy":
                return
            raise
        raise RuntimeError("Competing worker was allowed to take ownership")
    finally:
        other.close()


def exercise(folder, rounds, callers, report, stop, checkpoint):
    paths = [folder / f"R{k}" / "circuit.ms14" for k in (1, 2, 3)]
    original = _identity(paths)
    worker = MultisimWorkerProcess()
    client = WorkerMultisimClient(worker)
    started = time.monotonic()
    latencies = []
    try:
        initial = worker.diagnostics()
        _check(initial.get("private_desktop") and initial["python_bits"] == 32, "Isolation required")
        report["version"] = client.connect()["version"]
        _check_contention()
        report.update(second_worker_rejected=True, completed=0, opens=0, max_relative_error=0.)
        start_runs = time.monotonic()

        def run(k, barrier):
            barrier.wait(timeout=10)
            t = time.monotonic()
            result = client.run_transient("V(OutProbe)", 1e6, 5000, .005, False, 20., 20000)
            return _measure(result, k), time.monotonic() - t

        with ThreadPoolExecutor(max_workers=callers) as pool:
            for cycle in range(rounds):
                for k, path in enumerate(paths, start=1):
                    _check(not stop.is_set(), "Isolation check failed")
                    _binding(client.open_circuit(str(path)), path)
                    report["opens"] += 1
                    # A project change is a barrier, never concurrent with a running analysis.
                    barrier = threading.Barrier(callers)
                    jobs = [pool.submit(run, k, barrier) for _ in range(callers)]
                    for job in jobs:
                        error, elapsed = job.result()
                        report["completed"] += 1
                        report["max_relative_error"] = max(report["max_relative_error"], error)
                        latencies.append(elapsed)
                    _binding(client.circuit_info(), path)
                if cycle % 10 == 0 or cycle + 1 == rounds:
                    _check(worker.diagnostics()["worker_pid"] == initial["worker_pid"], "Worker changed")
                    report["run_seconds"] = round(time.monotonic() - start_runs, 3)
                    checkpoint()
        report.update(sources_unchanged=_identity(paths) == original,
                      median_s=round(statistics.median(latencies), 4),
                      p95_s=round(sorted(latencies)[math.ceil(.95 * len(latencies)) - 1], 4),
                      max_s=round(max(latencies), 4))
        _check(report["sources_unchanged"], "Source file changed")
    finally:
        worker.close()
        report["elapsed_s"] = round(time.monotonic() - started, 3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="new local directory")
    parser.add_argument("--rounds", type=int, default=10, help="three projects per round")
    parser.add_argument("--callers", type=int, default=4, help="concurrent requests per project")
    args = parser.parse_args()
    if os.name != "nt" or not (1 <= args.rounds <= 2000 and 1 <= args.callers <= 16):
        parser.error("Requires Windows, 1..2000 rounds and 1..16 callers")
    import win32gui  # noqa: F401 - preflight the monitor before any native work
    import win32process  # noqa: F401

    folder = args.output.resolve()
    folder.mkdir(parents=True, exist_ok=False)
    focus = dict(samples=0, unreadable=0, multisim_foreground=0)
    stop = threading.Event()
    watch = threading.Thread(target=_watch, args=(stop, focus), daemon=True)
    report = dict(passed=False, rounds=args.rounds, callers=args.callers, focus=focus)

    def checkpoint():
        (folder / "summary.json").write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf8")

    watch.start()
    try:
        _generate(folder)
        exercise(folder, args.rounds, args.callers, report, stop, checkpoint)
        _check(focus["samples"] and watch.is_alive() and not stop.is_set(), "Isolation unconfirmed")
        report["passed"] = True
    finally:
        stop.set()
        watch.join()
        if focus["multisim_foreground"]:
            report["passed"] = False
        checkpoint()
    print(json.dumps(report))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
