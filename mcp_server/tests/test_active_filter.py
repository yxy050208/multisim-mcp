"""Exercise the filter contract and independent native readback gates without NI."""
from __future__ import annotations

import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from multisim_mcp import native_filter, server
from multisim_mcp.active_filter import endpoints, measure, netlist, request, response, synthesize
from multisim_mcp.gain_acceptance import GainEvidenceError
from multisim_mcp.tool_discovery import ToolWindow


def spec(**kwargs):
    return request(dict(cutoff_hz=1000, **kwargs))


def traces(q=.707, gain=1., pole=1000.):
    f = [10*10**(n/100) for n in range(301)]
    y = [gain/(1-(hz/pole)**2+1j*hz/(pole*q)) for hz in f]
    return f, [1.]*len(f), y


class FilterTests(unittest.TestCase):
    def test_known_sallen_key_and_mfb(self):
        sk = response("sallen_key", dict(R1=1e4, R2=1e4, C1=20e-9, C2=10e-9))
        self.assertAlmostEqual(sk["q"], 1/math.sqrt(2))
        self.assertAlmostEqual(sk["pole_hz"], sk["cutoff_hz"])
        mfb = response("mfb", dict(R1=1e4, R2=1e4, R3=1e4, C1=1e-9, C2=4.5e-9))
        self.assertEqual(mfb["gain"], -1.)
        self.assertAlmostEqual(mfb["q"], 1/math.sqrt(2))
        with self.assertRaises(ValueError):
            response("sallen_key", dict(R1=1e4, R2=1e4, R3=2e4, R4=1e4, C1=20e-9, C2=10e-9))

    def test_distinguish_pole_and_cutoff(self):
        result = measure(*traces(q=1., gain=-1.), spec(topology="mfb", q=1.))
        self.assertAlmostEqual(result["pole_hz"], 1000., places=6)
        self.assertAlmostEqual(result["cutoff_hz"], 1000*math.sqrt((1+math.sqrt(5))/2), delta=.3)
        self.assertAlmostEqual(result["q"], 1., delta=.001)
        self.assertFalse(result["passed"])

    def test_inverted_or_truncated_curve(self):
        f, x, y = traces()
        for bad in [(f, x, [-v for v in y]), (f[:-1], x[:-1], y[:-1]), (f, [0]*301, y),
                    (f, x, [1]*301), (f, x, [math.nan]*301),
                    (f, x, y[:240]+[1]+y[241:])]:
            with self.assertRaises(GainEvidenceError):
                measure(*bad, spec())

    def test_search_and_all_independent_corners(self):
        for extra, count in [({}, 16), (dict(topology="mfb"), 32), (dict(gain=2, q=.9), 64)]:
            goal = spec(resistor_pct=1, capacitor_pct=2, tolerance_pct=10, **extra)
            design = synthesize(goal)
            self.assertLess(design["nominal_error_pct"], 3)
            vals = design["values"]
            cases = list(endpoints(goal, vals))
            self.assertEqual(design["endpoint_count"], count)
            self.assertEqual(len({tuple(sorted(v.items())) for v in cases}), count)
            self.assertNotIn("R9", vals)
            self.assertIn("vcc vss out LM324AJ", netlist(goal, vals))
            self.assertGreaterEqual(design["worst_ideal_pct"], design["nominal_error_pct"])

    def test_invalid_inputs(self):
        for bad in (dict(gain=-1), dict(topology="mfb", gain=1), dict(gain=True),
                    dict(q=math.inf), dict(resistor_pct=-1), dict(topology="bandpass"),
                    dict(q=0), dict(hz=100), dict(tolerance_pct=0)):
            with self.assertRaises(ValueError):
                spec(**bad)

    def test_native_opamp_identity(self):
        parts = dict(R1=3000, R2=12000, C1=47e-9, C2=15e-9)
        values = dict(parts, R9=100000)
        pins = dict(R1={1: "in", 2: "mid"}, R2={1: "mid", 2: "pos"},
                    R9={1: "out", 2: "0"}, C1={1: "out", 2: "mid"}, C2={1: "pos", 2: "0"},
                    V1={1: "in", 2: "0"}, VCC={1: "vcc", 2: "0"}, VSS={1: "vss", 2: "0"},
                    U1A={"1OUT": "out", "1IN+": "pos", "1IN-": "out", "VS+": "vcc", "VS-": "vss"})
        native_filter._verify("sallen_key", pins, values, parts)
        for bad in (dict(pins, U1A={**pins["U1A"], "VS+": "vss", "VS-": "vcc"}),
                    dict(pins, R2=pins["R1"]), dict(pins, U1A={}), dict(pins, V1={1: "0", 2: "in"})):
            with self.assertRaises(GainEvidenceError):
                native_filter._verify("sallen_key", bad, values, parts)
        with self.assertRaises(GainEvidenceError):
            native_filter._verify("sallen_key", pins, dict(values, C1=1e-9), parts)

    def test_preview_and_tool_profiles(self):
        window = ToolWindow(server.PROFILE_TOOL_NAMES["core"], True)
        self.assertIn("run_ac_sweep", window.search("二阶低通")["tools"])
        with patch.object(server, "_WINDOW", window), patch.object(native_filter, "MultisimWorkerProcess") as w:
            data = server.run_ac_sweep([], active_filter={"cutoff_hz": 1000})
            self.assertEqual(data["verdict"], "preview")
            self.assertFalse(data["native_verified"])
            with self.assertRaises(ValueError):
                server.run_ac_sweep([], active_filter={"cutoff_hz": 1000}, output_dir="not-created")
            with self.assertRaises(ValueError):
                server.run_ac_sweep(["V(in)"], active_filter={"cutoff_hz": 1000}, project_path="live.ms14")
            w.assert_not_called()

    def test_unchanged_or_incomplete_sweep_fails_closed(self):
        result = measure(*traces(), spec())
        for cases in [[], [result]]:
            with self.assertRaises(GainEvidenceError):
                native_filter._verdict(dict(generated=result, reopened=result,
                                            endpoints=cases, design=dict(endpoint_count=1)))

    def test_reject_one_bad_endpoint(self):
        good = measure(*traces(), spec())
        bad = measure(*traces(pole=1300.), spec())
        status = native_filter._verdict(dict(generated=good, reopened=good,
                                             endpoints=[bad], design=dict(endpoint_count=1)))
        self.assertEqual(status["verdict"], "fail")
        self.assertEqual(status["failed_endpoints"], 1)

    def test_timeout_never_retries_or_delivers(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(
                native_filter, "_build", side_effect=TimeoutError("private")) as build:
            out = Path(temp)/"new"
            result = native_filter.design_filter({"cutoff_hz": 1000}, str(out), 5, None)
            self.assertEqual(result["verdict"], "unverified")
            self.assertTrue(result["timed_out"])
            self.assertEqual(build.call_count, 1)
            self.assertEqual(json.loads((out/"evidence.json").read_bytes())["summary"], result)
            self.assertFalse(list(out.glob("*.ms14")))
            with self.assertRaises(FileExistsError):
                native_filter.design_filter({"cutoff_hz": 1000}, str(out), 5, None)
