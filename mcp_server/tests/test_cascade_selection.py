"""Paired sampling, budget gates and licensed vendor identity."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from multisim_mcp import native_cascade, native_selection, server
from multisim_mcp.cascade_filter import circuit
from multisim_mcp.cascade_selection import parse, ranking, sample_values, screen, wilson
from multisim_mcp.gain_acceptance import GainEvidenceError
from multisim_mcp.multisim_catalog import COMPONENT_DEFINITIONS
from multisim_mcp.tool_discovery import ToolWindow


def options(**kwargs):
    fields = dict(opamp_nv_sqrt_hz=40., opamp_pa_sqrt_hz=.05)
    parts = [dict(model="LM324AJ", unit_cost=1, package_iq_ma=1, **fields),
             dict(model="LF356BN", unit_cost=3, package_iq_ma=5.5, **fields)]
    return dict(order=4, gain=-1, cutoff_hz=1000, selection=dict(parts=parts, samples=32, **kwargs))


class SelectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg, inputs = parse(options(max_cost=4, max_idle_mw=100, min_yield_pct=95))
        cls.a, cls.b = [screen(part, goal, cls.cfg) for part, goal in inputs]

    def test_wilson_counts_independent_boards(self):
        self.assertAlmostEqual(wilson(128, 128)[0], 97.086304, places=4)
        self.assertAlmostEqual(wilson(0, 128)[1], 100-wilson(128, 128)[0])
        self.assertAlmostEqual(wilson(16, 32)[0]+wilson(16, 32)[1], 100.)
        self.assertIn("min_yield_pct", self.a["failed"])

    def test_per_package_cost_and_power_not_section_count(self):
        self.assertEqual((self.a["cost"], self.a["idle_mw"]), (2., 60.))
        self.assertEqual((self.b["cost"], self.b["idle_mw"]), (6., 330.))
        self.assertEqual(self.b["failed"], ["max_cost", "max_idle_mw", "min_yield_pct"])

    def test_sixth_order_decimal_budget_accepts_exact_limit(self):
        opts = options(max_cost=.3, max_idle_mw=9., min_yield_pct=0)
        opts["order"] = 6
        opts["selection"]["parts"][0].update(unit_cost=.1, package_iq_ma=.1)
        cfg, inputs = parse(opts)
        chosen = screen(*inputs[0], cfg)
        self.assertEqual(chosen["packages"], 3)
        self.assertEqual(chosen["failed"], [])

    def test_paired_reproducible_samples(self):
        left, right = [c["monte_carlo"]["records"] for c in (self.a, self.b)]
        self.assertEqual(len(left), 32)
        self.assertEqual([q["deviations"] for q in left], [q["deviations"] for q in right])
        self.assertNotEqual(left[0]["deviations"], left[1]["deviations"])
        self.assertEqual(len(native_selection._draws([self.a, self.b])), 3)
        self.assertNotEqual(native_selection._draws([self.a])[1][0], native_selection._draws([self.a])[2][0])

    def test_one_board_retains_deviation_across_temperature(self):
        cfg = self.a["goal"]["robustness"]
        plan = self.a["plan"]
        dev = self.a["monte_carlo"]["records"][0]["deviations"]
        x, y = [sample_values(plan, cfg, dev, t)[0] for t in (25., 70.)]
        for k in x:
            self.assertAlmostEqual(y[k]/x[k], 1+45*(50 if k.startswith("R") else 100)*1e-6, delta=.000011)

    def test_noise_and_cost_rank_different_candidates(self):
        a = dict(self.a, worst_noise_uv=13.)
        b = dict(self.b, worst_noise_uv=7.)
        for key in ("cost", "power"):
            self.assertLess(ranking(a, key), ranking(b, key))
        self.assertLess(ranking(b, "noise"), ranking(a, "noise"))

    def test_disallow_unknown_incomplete_and_duplicate_parts(self):
        for change in (dict(samples=0), dict(seed=-1), dict(seed=True), dict(samples=513),
                       dict(min_yield_pct=101), dict(max_cost=float("nan")), dict(parts=[]),
                       dict(parts=[dict(model="LF356BN")]), dict(prefer="random")):
            spec = options()
            spec["selection"].update(change)
            with self.assertRaises(ValueError):
                parse(spec)
        for name in ("OPAMP5", "LM324AJ", "LM324AM", "LF256"):
            spec = options()
            spec["selection"]["parts"][1]["model"] = name
            with self.assertRaises(ValueError):
                parse(spec)

    def test_lf356_is_a_distinct_five_terminal_model(self):
        src, _, _ = circuit(self.b["plan"])
        self.assertEqual(src.count(" LF356BN\n"), 2)
        self.assertNotIn("LM324AJ", src)
        self.assertEqual(COMPONENT_DEFINITIONS["LF356BN"].port_templates,
                         tuple(f"lf356bn_port{i}.xml" for i in (3, 4, 6, 7, 5, 1, 2)))
        src = "* test\nXU1 pos fb vcc vss link LF356BN\n.end\n"
        pins = {"U1": {"IN+": "pos", "IN-": "fb", "OUT": "link", "VS+": "vcc", "VS-": "vss"}}
        native_cascade.verify(src, pins, {}, {})
        pins["U1"]["VS+"] = "vss"
        with self.assertRaises(GainEvidenceError):
            native_cascade.verify(src, pins, {}, {})

    def test_discovery_and_preview_need_no_worker(self):
        window = ToolWindow(server.PROFILE_TOOL_NAMES["core"], True)
        self.assertIn("run_ac_sweep", window.search("蒙特卡洛")["tools"])
        with patch.object(server, "_WINDOW", window), patch.object(native_selection, "_compare") as call:
            result = server.run_ac_sweep([], active_filter=options())
            call.assert_not_called()
            self.assertFalse(result["native_verified"])
            self.assertNotIn("records", json.dumps(result))
            self.assertEqual(len(result["candidates"]), 2)

    def test_rejection_and_missing_pack_never_deliver(self):
        with tempfile.TemporaryDirectory() as root, patch.object(native_selection, "_compare") as call:
            for mode, limit in (("fail", 1.), ("unverified", 10.)):
                out = Path(root)/mode
                spec = options(max_cost=limit, min_yield_pct=0)
                with patch.object(native_selection, "_available", return_value=False):
                    result = native_selection.select(spec, str(out), 30., None)
                self.assertEqual(result["verdict"], mode)
                self.assertFalse(list(out.rglob("*.ms14")))
                self.assertEqual(json.loads((out/"evidence.json").read_bytes())["summary"], result)
            call.assert_not_called()

    def test_timeout_is_not_replayed_on_other_candidate(self):
        with tempfile.TemporaryDirectory() as root, patch.object(native_selection, "_available", return_value=True), \
                patch.object(native_selection, "_compare", side_effect=TimeoutError) as call:
            out = Path(root)/"new"
            result = native_selection.select(options(min_yield_pct=0), str(out), 30., None)
            self.assertEqual(call.call_count, 1)
            self.assertEqual(result["verdict"], "unverified")
            self.assertTrue(result["timed_out"])
