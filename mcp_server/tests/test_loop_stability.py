"""Guard phase unwrap, native channels, copy-only decisions and fail-closed delivery."""
from __future__ import annotations

import cmath
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from multisim_mcp import native_loop, server
from multisim_mcp.gain_acceptance import GainEvidenceError
from multisim_mcp.loop_stability import (
    assess, channels, check_loop, margins, pulse, step_response, summary,
)
from multisim_mcp.tool_discovery import ToolWindow


NAMES = ["sense", "drive", "in", "out", "fb"]
PINS = {"U1A": {"1IN+": "in", "1IN-": "fb", "1OUT": "drive", "VS+": "vcc", "VS-": "vss"},
        "V1": {1: "in", 2: "0"}, "V2": {1: "drive", 2: "sense"},
        "R1": {1: "sense", 2: "fb"}, "R2": {1: "fb", 2: "0"},
        "R3": {1: "out", 2: "0"}, "C1": {1: "out", 2: "0"}, "R4": {1: "drive", 2: "out"}}
VALUES = dict(R1=20000, R2=10000, R3=10000, R4=1, C1=2.2e-9)


def curve(db, phase):
    return [cmath.rect(10**(g/20), math.radians(p)) for g, p in zip(db, phase)]


def plan(**options):
    return native_loop._plan(options, NAMES, 10, 1e7, 100, 2000, "R4", None)


def row(rs, cap, pm):
    result = dict(gain=3, load_f=cap, isolation_ohm=rs, phase_margin_deg=pm,
                  gain_margin_db=20, unity_hz=10000, inversion_hz=20000,
                  overshoot_pct=5, rebound_pct=.2, settling_us=2)
    assess(result, plan())
    return result


class LoopTests(unittest.TestCase):
    def test_log_interpolation_and_wrapping(self):
        loop = curve([30, 10, -10, -30], [-20, -100, -160, -200])
        result, db, angles = margins([1, 10, 100, 1000], loop)
        self.assertAlmostEqual(result["unity_hz"], math.sqrt(1000))
        self.assertAlmostEqual(result["phase_margin_deg"], 50)
        self.assertAlmostEqual(result["inversion_hz"], math.sqrt(100000))
        self.assertAlmostEqual(result["gain_margin_db"], 20)
        self.assertAlmostEqual(angles[-1], -200)

    def test_negative_margins_and_exact_samples(self):
        loop = curve([40, 20, 10, 0, -30], [-30, -100, -180, -210, -230])
        result, _, _ = margins([1, 2, 3, 4, 5], loop)
        self.assertAlmostEqual(result["phase_margin_deg"], -30)
        self.assertAlmostEqual(result["gain_margin_db"], -10)

    def test_unknown_not_infinite(self):
        for db, phase in [([20, 0, -20], [-40, -120, -160]),
                          ([20, 0, 20], [-40, -120, -210]),
                          ([20, 1, -1, 2, -20], [-40, -120, -150, -175, -190]),
                          ([20, 1, -1], [-40, -170, -220]),
                          ([20, 1, -1], [-40, -110, -540])]:
            with self.assertRaises(GainEvidenceError):
                margins(list(range(1, len(db)+1)), curve(db, phase))

    def test_injection_and_load_phasor(self):
        f = [1, 10, 100, 1000]
        loop = curve([30, 10, -10, -30], [-20, -100, -160, -200])
        sense = [1/(1+v) for v in loop]
        drive = [a-1 for a in sense]
        output = [v/(1+100*(.0001+2j*math.pi*hz*1e-6)) for hz, v in zip(f, drive)]
        traces = [sense, drive, [0]*4, output, [a/3 for a in sense]]
        check_loop(f, traces, 100, 10000, 1e-6, 1/3)
        for index in range(5):
            bad = traces.copy()
            bad[index] = [1]*4
            with self.assertRaises(GainEvidenceError):
                check_loop(f, bad, 100, 10000, 1e-6, 1/3)

    def test_wrong_axis_and_sampled_rows(self):
        block = dict(n_points=3, sampled_points=3, rows=[[0, 1, 2], [1, 2, 3]])
        data = dict(ready=True, requested_outputs=NAMES, ready_outputs=NAMES, analysis="tran",
                    results={name: dict(block, output=name) for name in NAMES})
        channels(data, NAMES, "tran")
        for bad in [dict(sampled_points=2), dict(rows=[[0, 1, 3], [1, 2, 3]]), dict(output="other")]:
            data["results"]["out"] = dict(block, output="out")
            data["results"]["out"].update(bad)
            with self.assertRaises(GainEvidenceError):
                channels(data, NAMES, "tran")

    def test_step_uses_both_edges_offset_and_last_departure(self):
        axis, vin = pulse(.01)
        out = [3*v+.004 for v in vin]
        out[2005] += .006
        out[2010] -= .002
        out[4007] -= .009
        out[4100] += .003
        traces = [out, out, vin, out, vin]
        result = step_response(axis, traces, .01)
        self.assertAlmostEqual(result["gain"], 3)
        self.assertAlmostEqual(result["overshoot_pct"], 15)
        self.assertAlmostEqual(result["rebound_pct"], 5)
        self.assertAlmostEqual(result["settling_us"], 2.03)
        out[-10] += .005
        with self.assertRaises(GainEvidenceError):
            step_response(axis, traces, .01)
        vin[2] = 0
        with self.assertRaises(GainEvidenceError):
            step_response(axis, traces, .01)

    def test_topology(self):
        self.assertEqual(native_loop._network(PINS, VALUES, plan())["isolation"], "R4")
        for bad in [dict(PINS, V2={1: "sense", 2: "drive"}), dict(PINS, R4={1: "sense", 2: "out"}),
                    dict(PINS, C2={1: "drive", 2: "fb"}), dict(PINS, U2A=PINS["U1A"])]:
            with self.assertRaises(GainEvidenceError):
                native_loop._network(bad, VALUES, plan())
        with self.assertRaises(GainEvidenceError):
            native_loop._network(PINS, VALUES, dict(plan(), part="R1"))

    def test_reject_unsupported_options(self):
        for bad in [dict(loads_f=[0]), dict(loads_f=[math.nan]), dict(loads_f=[1, 1]),
                    dict(step_peak_v=1), dict(gain=True), dict(phase=1), dict(injection="V1")]:
            with self.assertRaises(ValueError):
                plan(**bad)
        with self.assertRaises(ValueError):
            server.run_ac_sweep(NAMES, loop_stability={}, acceptance={})

    def test_issues_and_false_improvement(self):
        good = row(220, 1e-9, 55)
        bad = dict(good, isolation_ohm=330, gain=2.9)
        assess(bad, plan())
        self.assertFalse(summary([good, bad])["pass"])
        with self.assertRaises(GainEvidenceError):
            native_loop._compare([good], [dict(good, unity_hz=500)])
        with self.assertRaises(GainEvidenceError):
            native_loop._compare([good], [bad])

    def test_discovery(self):
        window = ToolWindow(server.PROFILE_TOOL_NAMES["full"], True)
        for key in ("容性负载", "环路", "补偿网络", "振铃", "gain margin"):
            self.assertIn("run_ac_sweep", window.search(key)["tools"])

    def test_private_save_and_reopen_mismatch(self):
        for mismatch in (False, True):
            with self.subTest(mismatch=mismatch), tempfile.TemporaryDirectory() as tmp:
                src = Path(tmp)/"a.ms14"
                src.write_bytes(b"original")
                folder = Path(tmp)/"proof"

                def evaluate(path, dest, spec, deadline, timeout, evidence, expected=None):
                    self.assertNotEqual(path, src)
                    if expected:
                        self.assertEqual(expected[1], dict(VALUES, R4=220))
                        self.assertEqual(path.read_bytes(), b"saved")
                        evidence["reopened"] = [row(220, 2.2e-9, 51 if mismatch else 50)]
                    else:
                        evidence.update(baseline=[row(1, 2.2e-9, 30)],
                                        trials={270: [row(270, 2.2e-9, 55)], 220: [row(220, 2.2e-9, 50)]})
                        path.write_bytes(b"last load")
                    return PINS, VALUES

                def session(path, deadline):
                    self.assertEqual(path.read_bytes(), b"original")
                    ctx = MagicMock()
                    ctx.__enter__.return_value.save_circuit.side_effect = lambda: path.write_bytes(b"saved")
                    return ctx

                with patch.object(native_loop, "_evaluate", evaluate), patch.object(native_loop, "_session", session), \
                        patch.object(native_loop, "_binding"), patch.object(native_loop, "_verify_inventory"), \
                        patch.object(native_loop, "_set") as setter:
                    result = server.run_ac_sweep(NAMES, project_path=str(src), output_dir=str(folder),
                                                 loop_stability={}, adjust_component="R4")
                self.assertEqual(setter.call_args.args[2:], ("R4", 220))
                self.assertEqual(src.read_bytes(), b"original")
                self.assertEqual((folder/"candidate.ms14").exists(), not mismatch)
                self.assertEqual(result["verdict"], "unverified" if mismatch else "pass")
                self.assertEqual(result, json.loads((folder/"evidence.json").read_bytes())["summary"])
