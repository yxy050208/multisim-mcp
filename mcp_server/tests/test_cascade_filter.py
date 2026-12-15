"""Independent prototype checks, measured response gates and private delivery."""
from __future__ import annotations

import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from multisim_mcp import native_cascade, server
from multisim_mcp.cascade_filter import allocate, assess, circuit, design, loading, metrics, request, shape
from multisim_mcp.gain_acceptance import GainEvidenceError
from multisim_mcp.tool_discovery import ToolWindow


def goal(**options):
    return request(dict(cutoff_hz=1000, **options))


def ideal(spec):
    targets = allocate(spec)
    f = [10*10**(i/100) for i in range(301)]
    channels = [[1.]*len(f)]
    for s in targets:
        u = [hz/s["pole_hz"] for hz in f]
        channels.append([s["gain"]*v/(1-z*z+1j*z/s["q"]) for v, z in zip(channels[-1], u)])
    return f, channels, targets


class CascadeTests(unittest.TestCase):
    def test_signed_allocation_and_normalization(self):
        for family in ("butterworth", "matched", "bessel", "chebyshev1"):
            for order in (4, 6):
                spec = goal(order=order, family=family, gain=-4)
                targets = allocate(spec)
                self.assertEqual(len(targets), order//2)
                self.assertAlmostEqual(math.prod(t["gain"] for t in targets), -4)
                self.assertEqual(targets[-1]["topology"], "mfb")
                self.assertEqual(targets, sorted(targets, key=lambda s: s["q"]))
                self.assertAlmostEqual(shape(targets, 1000), -10*math.log10(2))
                self.assertTrue(assess(*ideal(spec)[:2], spec, targets)["passed"])

    def test_classic_butterworth_and_matched_are_distinct(self):
        for n in (4, 6):
            sections = allocate(goal(order=n))
            for factor in (.5, .8, 1, 1.5, 2):
                self.assertAlmostEqual(shape(sections, factor*1000), -10*math.log10(1+factor**(2*n)))
        same = allocate(goal(family="matched"))
        self.assertAlmostEqual(same[0]["pole_hz"], 1246.5047, places=4)

    def test_reverse_bessel_roots(self):
        for n, coefficients in [(4, [105, 105, 45, 10, 1]), (6, [10395, 10395, 4725, 1260, 210, 21, 1])]:
            sections = allocate(goal(family="bessel", order=n))
            scale = (math.prod(t["pole_hz"]**2 for t in sections)/coefficients[0])**(1/n)
            for stage in sections:
                c = -1/(2*stage["q"])
                pole = complex(c, math.sqrt(1-c*c))*stage["pole_hz"]/scale
                self.assertLess(abs(sum(a*pole**i for i, a in enumerate(coefficients))), 1e-5)

    def test_chebyshev_ripple(self):
        for n in (4, 6):
            targets = allocate(goal(family="chebyshev1", order=n, ripple_db=.5))
            peak = max(shape(targets, i) for i in range(1001))
            self.assertAlmostEqual(peak, .5, places=4)
            g = goal(order=n, family="chebyshev1", max_ripple_db=.45)
            freq, data, stages = ideal(g)
            actual = assess(freq, data, g, stages)
            self.assertGreater(actual["sampled_ripple_db"], .45)
            self.assertFalse(actual["passed"])
            for section in design(g)["selected"]:
                v = section["values"]
                self.assertGreaterEqual(1/(1/v["R1"]+1/v["R2"]), 2000)

    def test_high_q_low_frequency_capacitor_range(self):
        for gain in (-8, -1, 1):
            plan = design(request(dict(order=6, family="chebyshev1", cutoff_hz=100, gain=gain)))
            self.assertLess(max(x["error_pct"] for x in plan["selected"]), 5.)
            last = plan["selected"][-1]["values"]
            self.assertTrue(220e-9 < max(last["C1"], last["C2"]) <= 1e-6)

    def test_invalid_options(self):
        for bad in [dict(max_ripple_db=1), dict(family="chebyshev1", max_ripple_db=0),
                    dict(order=5), dict(order=4.), dict(gain=.2), dict(gain=True),
                    dict(gain=math.nan), dict(q=.7), dict(topology="mfb"), dict(ripple_db=.1),
                    dict(family="chebyshev1", ripple_db=0), dict(loads_ohm=[1000, 1000]),
                    dict(loads_ohm=[1]), dict(loads_ohm=[math.inf]), dict(family="unknown")]:
            with self.assertRaises(ValueError):
                goal(**bad)

    def test_isolation_is_relative_to_same_channel(self):
        delta = loading([10, 100, 1000], [1, .9j, -1], [1, 1, 2], 100)
        self.assertAlmostEqual(delta["max_db"], -20*math.log10(.9))
        self.assertAlmostEqual(delta["max_phase_deg"], 90)
        with self.assertRaises(GainEvidenceError):
            loading([1, 2], [1, 2], [1, 0], 2)

    def test_bad_interstage_or_wrong_phase_cannot_pass(self):
        g = goal(order=6)
        f, signals, targets = ideal(g)
        signals[1] = [2*v for v in signals[1]]
        self.assertFalse(assess(f, signals, g, targets)["passed"])
        with self.assertRaises(GainEvidenceError):
            metrics(f, [v.conjugate() for v in signals[1]], 1, section=True)
        with self.assertRaises(GainEvidenceError):
            assess(f, signals[:-1], g, targets)

    def test_injection_never_drives_downstream_resistor(self):
        plan = design(goal(order=6, gain=-1))
        src, parts, nodes = circuit(plan)
        self.assertNotIn("driver", src)
        self.assertEqual(len(nodes), 4)
        for stage, next_part in enumerate(("R11", "R21", "R9")):
            test, adjusted, _ = circuit(plan, injection=stage)
            self.assertEqual(parts, adjusted)
            self.assertIn(f"{next_part} driver ", test)
            self.assertIn(f"V2 {nodes[stage+1]} driver DC 0 AC 1", test)
            self.assertIn("V1 in 0 DC 0 AC 0", test)

    def test_pin_evidence_rejects_crossed_rails(self):
        source = "* test\nXU2 pos fb vcc vss link LM324AJ\nV2 link driver DC 0 AC 1\n.end\n"
        pins = {"U2A": {"1IN+": "pos", "1IN-": "fb", "1OUT": "link", "VS+": "vcc", "VS-": "vss"},
                "V2": {1: "driver", 2: "link"}}
        native_cascade.verify(source, pins, {}, {})
        for bad in [dict(pins, V2={1: "link", 2: "driver"}),
                    dict(pins, U2A={**pins["U2A"], "VS+": "vss", "VS-": "vcc"})]:
            with self.assertRaises(GainEvidenceError):
                native_cascade.verify(source, bad, {}, {})

    def test_verdict_rejects_one_weak_loop_or_missing_load(self):
        spec = goal(loads_ohm=[])
        stage = dict(gain=1., cutoff_hz=1000., passed=True)
        rows = [dict(load_ohm=1e5, reference=stage, optimized=stage, loading=[dict(max_db=.01)])]
        loops = [dict(load_ohm=1e5, stage=i, phase_margin_deg=50, gain_margin_db=15) for i in (1, 2)]
        self.assertTrue(native_cascade.verdict(spec, rows, loops)["success"])
        loops[1]["phase_margin_deg"] = 44
        self.assertFalse(native_cascade.verdict(spec, rows, loops)["success"])
        with self.assertRaises(GainEvidenceError):
            native_cascade.verdict(spec, rows, loops[:1])
        with self.assertRaises(GainEvidenceError):
            native_cascade._same([[1, 2]], [[1, 3]])

    def test_core_preview_and_discovery(self):
        window = ToolWindow(server.PROFILE_TOOL_NAMES["core"], True)
        self.assertIn("run_ac_sweep", window.search("六阶级联")["tools"])
        with patch.object(server, "_WINDOW", window), patch.object(native_cascade, "MultisimWorkerProcess") as w:
            result = server.run_ac_sweep([], active_filter=dict(cutoff_hz=1000, order=4, family="matched"))
            self.assertEqual(len(result["targets"]), 2)
            self.assertFalse(result["native_verified"])
            w.assert_not_called()

    def test_timeout_never_retries_or_delivers(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(
                native_cascade, "_fixture", side_effect=TimeoutError("private")) as fixture:
            folder = Path(tmp)/"filter"
            s = native_cascade.design_cascade(dict(order=4, cutoff_hz=1000), str(folder), 5, None)
            self.assertTrue(s["timed_out"])
            self.assertEqual(s["verdict"], "unverified")
            self.assertEqual(fixture.call_count, 1)
            self.assertFalse(list(folder.glob("*.ms14")))
