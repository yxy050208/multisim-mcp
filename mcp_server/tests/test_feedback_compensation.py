"""Topology, complex feedback ratios, E-series screening and native pass boundaries."""
from __future__ import annotations

import math
import unittest
from unittest.mock import patch

from multisim_mcp import native_loop
from multisim_mcp.feedback_compensation import (
    describe_branch, feedback_trace, shortlist,
)
from multisim_mcp.gain_acceptance import GainEvidenceError
from multisim_mcp.loop_stability import assess, pulse, step_response
from tests.test_loop_stability import PINS, VALUES, plan, row


def network(kind, request="auto"):
    branches = {
        "parallel_c": {"C2": {1: "sense", 2: "fb"}},
        "lead_rc": {"R5": {1: "fb", 2: "mid"}, "C2": {1: "mid", 2: "sense"}},
        "lag_rc": {"C2": {1: "0", 2: "mid"}, "R5": {1: "mid", 2: "fb"}},
    }
    values = dict(VALUES, C2=47e-12)
    if kind != "parallel_c":
        values["R5"] = 1000
    spec = dict(plan(), part=None, compensation=request)
    pins = {**PINS, **branches[kind]}
    return native_loop._network(pins, values, spec), values, spec, pins


class FeedbackTests(unittest.TestCase):
    def test_feedback_zero_pole_and_measured_loading(self):
        for kind in ("parallel_c", "lead_rc", "lag_rc"):
            net, values, _, _ = network(kind)
            self.assertEqual(net["branch"]["kind"], kind)
            branch = describe_branch(net, values)
            self.assertEqual(branch["zero_hz"] > branch["pole_hz"], kind == "lag_rc")
            freq = [10, 100000, 500000, 1e7]
            beta = [(1+1j*f/branch["zero_hz"])/(1+1j*f/branch["pole_hz"])/3 for f in freq]
            signals = [[1]*4, [-2]*4, [0]*4, [0]*4, beta]
            traces = feedback_trace(freq, signals, net, values)
            for i, (hz, gain, yin) in enumerate(traces):
                self.assertAlmostEqual(abs(yin), 0)
                self.assertAlmostEqual(gain*beta[i], 2)
            beta[-1] *= 1.1
            with self.assertRaises(GainEvidenceError):
                feedback_trace(freq, signals, net, values)

    def test_reversed_rc_and_ambiguous_taps(self):
        net, values, spec, pins = network("lag_rc")
        rev = dict(pins, C2=pins["R5"], R5=pins["C2"])
        self.assertEqual(native_loop._network(rev, values, spec), net)
        for bad in (dict(pins, D1={1: "mid", 2: "0"}),
                    dict(pins, R5={1: "drive", 2: "mid"}),
                    dict(pins, C2={1: "vcc", 2: "mid"}),
                    dict(pins, C3={1: "sense", 2: "fb"})):
            with self.assertRaises(GainEvidenceError):
                native_loop._network(bad, values, spec)
        with self.assertRaises(GainEvidenceError):
            native_loop._network(PINS, VALUES, spec)

    def test_wrong_part_even_if_baseline_would_pass(self):
        for values in ({"C1": 1e-9}, {"C2": 22e-12}, {"R4": 100, "C2": 22e-12}):
            with self.assertRaises(GainEvidenceError):
                network("lead_rc", [values])

    def test_mixed_modes_and_bad_units(self):
        with self.assertRaises(ValueError):
            plan(compensation="auto")
        for bad in ("parallel", [], [dict(C2=True)], [dict(C2=math.inf)], [dict(C2=1)]*5):
            with self.assertRaises(ValueError):
                native_loop._plan(dict(compensation=bad), list("abcde"), 10, 1e7, 100, 2000, None, None)
        for edge in (0, -1, True, math.inf):
            with self.assertRaises(ValueError):
                plan(max_transition_us=edge)

    def test_filter_long_tail_without_claiming_simulation(self):
        net, values, spec, _ = network("lag_rc")
        base = [row(1, 1e-9, 25)]
        options = [{"C2": 1e-9, "R5": 18000}, {"C2": 2.2e-12, "R5": 33000}]
        data = {}
        with patch("multisim_mcp.feedback_compensation._options", return_value=options), \
                patch("multisim_mcp.feedback_compensation._forecast",
                      return_value=dict(phase_margin_deg=55, gain_margin_db=15)) as forecast:
            trials = shortlist(spec, net, values, base, [[(100, 1, 0)]], data)
        self.assertEqual(trials, {"trial1": options[1]})
        self.assertEqual(forecast.call_count, 1)
        self.assertEqual(data["screen"]["estimated_slow"], 1)
        self.assertNotIn("pass", data["screen"])

    def test_lag_alternative_reduces_feedback_tail(self):
        net, values, spec, _ = network("lag_rc")
        base = [dict(row(220, 1e-9, 35), unity_hz=200000)]
        options = [dict(C2=c*1e-12, R5=100000) for c in (82, 56, 3.9)]
        with patch("multisim_mcp.feedback_compensation._options", return_value=options), \
                patch("multisim_mcp.feedback_compensation._forecast",
                      return_value=dict(phase_margin_deg=55, gain_margin_db=15)):
            trials = shortlist(spec, net, values, base, [[(100, 1, 0)]], {})
        self.assertEqual(list(trials.values()), [options[0], options[-1]])

    def test_manual_order_and_load_budget(self):
        candidates = [dict(C2=v*1e-12) for v in (33, 22, 15)]
        net, values, spec, _ = network("parallel_c", candidates)
        with self.assertRaises(GainEvidenceError):
            shortlist(spec, net, values, [None]*6, [], {})
        self.assertEqual(list(shortlist(spec, net, values, [None]*3, [], {}).values()), candidates)

    def test_slowest_edge_and_optional_limit(self):
        t, x = pulse(.01)
        y = [3*v for v in x]
        for i in range(100):
            y[2000+i] = -.03+.06*min(1, i/50)
            y[4000+i] = .03-.06*i/100
        result = step_response(t, [y, y, x, y, x], .01)
        self.assertAlmostEqual(result["rise"]["transition_us"], .8)
        self.assertAlmostEqual(result["fall"]["transition_us"], 1.6)
        self.assertAlmostEqual(result["transition_us"], 1.6)
        result.update(phase_margin_deg=55, gain_margin_db=20)
        assess(result, plan())
        self.assertFalse(result["issues"])
        assess(result, plan(max_transition_us=1.5))
        self.assertEqual(result["issues"], ["边沿过慢"])

    def test_replay_edge_regression(self):
        good = dict(row(1, 2.2e-9, 56), transition_us=1.25)
        with self.assertRaises(GainEvidenceError):
            native_loop._compare([good], [dict(good, transition_us=2.)])
