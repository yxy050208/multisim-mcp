"""Exercise real isolated Multisim sessions using three disposable 1 kHz RC projects."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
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
from multisim_mcp.transient_session import TransientSessions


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


def _run_limits(rounds, minutes, callers):
    if not 1 <= callers <= 16 or (rounds is not None and minutes is not None):
        raise ValueError("Choose either rounds or minutes and 1..16 callers")
    if minutes is not None:
        if not 1 <= minutes <= 120:
            raise ValueError("Choose 1..120 minutes")
        return None, minutes * 60
    if rounds is not None and not 1 <= rounds <= 2000:
        raise ValueError("Choose 1..2000 rounds")
    return rounds or 10, None


def _latency(samples):
    return dict(median_s=round(statistics.median(samples), 4),
                p95_s=round(sorted(samples)[math.ceil(.95 * len(samples)) - 1], 4),
                max_s=round(max(samples), 4))


@contextmanager
def _single(report):
    """Preserve the original unrotated control, including its PID checks."""
    worker = MultisimWorkerProcess()
    try:
        client = WorkerMultisimClient(worker)
        initial = worker.diagnostics()
        _check(initial.get("private_desktop") and initial["python_bits"] == 32, "Isolation required")
        report["version"] = client.connect()["version"]
        _check_contention()
        report.update(second_worker_rejected=True, sessions=1)

        @contextmanager
        def project(path, count, *, sha256):
            _binding(client.open_circuit(str(path)), path)
            yield client.run_transient
            _binding(client.circuit_info(), path)

        def verify():
            current = worker.diagnostics()
            _check(current["worker_pid"] == initial["worker_pid"] and current.get("private_desktop"),
                   "Worker changed")

        yield project, verify
    finally:
        worker.close()


@contextmanager
def _managed(folder, report, limit, stop):
    with (folder / "events.jsonl").open("x", encoding="utf8") as records:
        def event(item):
            print(json.dumps(dict(item, at=time.time())), file=records, flush=True)
            if item["event"] == "connected":
                report["sessions"] = item["batch"]
                if item["batch"] == 1:
                    _check_contention()
                    report["second_worker_rejected"] = True
            elif item["event"] == "released":
                report["released"] = item["batch"]

        try:
            with TransientSessions(limit=limit, event=event, cancelled=stop.is_set) as sessions:
                def verify():
                    report["version"] = sessions.version
                    _check(report["completed"] == sessions.completed and report["opens"] == sessions.opens,
                           "Managed count mismatch")
                yield sessions.project, verify
            _check(report["released"] == report["sessions"], "Incomplete session cleanup")
        except BaseException:
            event(dict(event="aborted"))
            raise
        event(dict(event="done"))


def exercise(folder, rounds, callers, report, stop, checkpoint, *, seconds=None, batch_size=None):
    _check((rounds is None) != (seconds is None), "Expected exactly one workload limit")
    paths = [folder / f"R{k}" / "circuit.ms14" for k in (1, 2, 3)]
    original = _identity(paths)
    started = time.monotonic()
    latencies = []
    manager = _single(report) if batch_size is None else _managed(folder, report, batch_size, stop)
    with manager as (project, verify):
        report.update(batch_size=batch_size, completed=0, opens=0, max_relative_error=0.)
        start_runs = time.monotonic()

        def run(k, barrier, simulate):
            barrier.wait(timeout=10)
            t = time.monotonic()
            result = simulate("V(OutProbe)", 1e6, 5000, .005, False, 20., 20000)
            return _measure(result, k), time.monotonic() - t

        cycle = 0
        window_start = start_runs
        window_index = 0
        report["windows"] = []
        with ThreadPoolExecutor(max_workers=callers) as pool:
            while rounds is None or cycle < rounds:
                for k, path in enumerate(paths, start=1):
                    _check(not stop.is_set(), "Isolation check failed")
                    batch_start = time.monotonic()
                    with project(path, callers, sha256=original[path.parent.name]) as simulate:
                        report["opens"] += 1
                        # A project change is a barrier, never concurrent with a running analysis.
                        barrier = threading.Barrier(callers)
                        jobs = [pool.submit(run, k, barrier, simulate) for _ in range(callers)]
                        for job in jobs:
                            error, elapsed = job.result()
                            report["completed"] += 1
                            report["max_relative_error"] = max(report["max_relative_error"], error)
                            latencies.append(elapsed)
                    if seconds is not None:
                        _check(time.monotonic() - batch_start < 60, "Interrupted native workload")
                cycle += 1
                now = time.monotonic()
                done = now - start_runs >= seconds if seconds is not None else cycle == rounds
                if cycle == 1 or now - window_start >= 60 or done:
                    verify()
                    report.update(run_seconds=round(now - start_runs, 3), rounds=cycle)
                    segment = latencies[window_index:]
                    report["windows"].append(dict(end_s=report["run_seconds"], count=len(segment),
                                                  **_latency(segment)))
                    window_start, window_index = now, len(latencies)
                    checkpoint()
                if done:
                    break
        report.update(sources_unchanged=_identity(paths) == original, **_latency(latencies))
        _check(report["sources_unchanged"], "Source file changed")
    report["elapsed_s"] = round(time.monotonic() - started, 3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="new local directory")
    limit = parser.add_mutually_exclusive_group()
    limit.add_argument("--rounds", type=int, help="three projects per round (default: 10)")
    limit.add_argument("--minutes", type=int, help="minimum continuous workload, finish the last round")
    parser.add_argument("--callers", type=int, default=4, help="concurrent requests per project")
    parser.add_argument("--batch-size", type=int, help="limit calls per owned session (omit for control)")
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("Requires Windows")
    try:
        rounds, seconds = _run_limits(args.rounds, args.minutes, args.callers)
        if args.batch_size is not None and not args.callers <= args.batch_size <= 288:
            raise ValueError("Choose callers <= batch-size <= 288")
    except ValueError as exc:
        parser.error(str(exc))
    import win32gui  # noqa: F401 - preflight the monitor before any native work
    import win32process  # noqa: F401

    folder = args.output.resolve()
    folder.mkdir(parents=True, exist_ok=False)
    focus = dict(samples=0, unreadable=0, multisim_foreground=0)
    stop = threading.Event()
    watch = threading.Thread(target=_watch, args=(stop, focus), daemon=True)
    report = dict(passed=False, rounds=0, callers=args.callers, focus=focus,
                  requested_rounds=rounds, minimum_seconds=seconds)

    def checkpoint():
        pending = folder / "summary.tmp"
        pending.write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf8")
        pending.replace(folder / "summary.json")

    watch.start()
    try:
        _generate(folder)
        exercise(folder, rounds, args.callers, report, stop, checkpoint, seconds=seconds,
                 batch_size=args.batch_size)
        _check(focus["samples"] and watch.is_alive() and not stop.is_set(), "Isolation unconfirmed")
        report["passed"] = True
    finally:
        stop.set()
        watch.join()
        if focus["multisim_foreground"]:
            report["passed"] = False
        checkpoint()
    print(json.dumps({k: v for k, v in report.items() if k != "windows"}))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
