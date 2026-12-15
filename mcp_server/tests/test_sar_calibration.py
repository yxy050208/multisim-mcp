"""Calibration must generalize beyond the fitted endpoints and survive a frozen replay."""
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from multisim_mcp import opamp_substitution, rail_sar, sar_calibration as cal
from multisim_mcp.ti_dual import Unverified


EXAMPLE = Path(__file__).resolve().parents[2] / "examples/rail-sar-v2.json"


def point(config, *args, fine=False):
    code = {.12: 596, .64: 3175, .55: 2729, .333: 1652}[config["input_v"]]
    runs = {pre: dict(rail_sample_v=3.3, held_v=code*3.3/4096,
                      ideal_gain_error_lsb=abs(code-cal.ideal(config["input_v"])),
                      pin_kick_mv=config["load_pf"]/100) for pre in cal.PRELOADS}
    failed = ["pin_kick_mv"] if config["load_pf"] == 470 else []
    yield dict(runs=runs, worst={"pin_kick_mv": config["load_pf"]/100}, failed=failed)


class CalibrationTests(unittest.TestCase):
    def setUp(self):
        self.project = json.loads(EXAMPLE.read_bytes())
        self.cfg = self.project["calibration"]
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        guard = patch.dict(os.environ, MULTISIM_MCP_ARTIFACT_EXPORT_DIR=root.name)
        guard.start()
        self.addCleanup(guard.stop)

    def verify(self, callback=point, name="out"):
        with patch.object(rail_sar.ti, "solver", return_value=("fake", "47")), \
                patch.object(rail_sar, "evaluate", callback):
            return opamp_substitution.verify(self.project, str(self.root/name))

    def test_search_replay_and_fixed_integer_formula(self):
        original = deepcopy(self.project)
        with patch.object(cal, "fit", wraps=cal.fit) as fit:
            result = self.verify()
            self.assertEqual(fit.call_count, 2)  # Two eligible configurations. No replay refit.
        self.assertTrue(result["success"])
        self.assertEqual(original, self.project)
        self.assertEqual(result["selected"]["clock_khz"], 800)
        self.assertEqual(result["selected"]["load_pf"], 1200)
        self.assertEqual(result["selected"]["points"], 4)
        self.assertAlmostEqual(result["selected"]["budget_ksps"], 26.6667)
        self.assertLess(result["selected"]["after_lsb"], .5)
        self.assertGreater(result["selected"]["before_lsb"], 1.6)
        self.assertLess(len(json.dumps(result)), 1600)
        evidence = json.loads((self.root/"out/evidence.json").read_bytes())
        self.assertEqual(len(evidence["rate_exclusions"]), 2)
        self.project = json.loads(Path(result["project"]).read_bytes())
        coeff = self.project["calibration"]["correction"]
        self.assertAlmostEqual(cal.correct(2729, coeff), 2731.0324, delta=.002)
        with patch.object(cal, "fit", side_effect=AssertionError("must not refit")):
            self.assertTrue(self.verify(name="reopen")["success"])
            coeff["offset_q20"] += cal.Q
            self.assertEqual(self.verify(name="shifted")["verdict"], "rejected")
        self.assertFalse((self.root/"shifted/verified-project.json").exists())

    def test_independent_check_and_high_preload_block_bad_candidate(self):
        def nonlinear(config, *args, **kwargs):
            row, = point(config)
            if config["input_v"] == .333:
                row["runs"]["high"]["held_v"] -= 3.3/4096
            yield row
        self.assertEqual(self.verify(nonlinear)["verdict"], "rejected")
        self.assertFalse((self.root/"out/verified-project.json").exists())

    def test_reference_high_preload_is_not_absorbed_in_fit(self):
        def changed(config, *args, **kwargs):
            row, = point(config)
            if config["input_v"] == .12:
                row["runs"]["high"]["held_v"] += 3.3/4096
            yield row
        self.assertEqual(self.verify(changed)["verdict"], "rejected")

    def test_replay_changed_code_is_unverified_even_with_loose_limits(self):
        self.cfg["max_error_lsb"] = 3

        def shifted(config, *args, fine=False):
            row, = point(config)
            if fine:
                row["runs"]["high"]["held_v"] += 3.3/4096
            yield row
        result = self.verify(shifted)
        self.assertEqual(result["reason"], "replay_disagreement")
        self.assertFalse((self.root/"out/verified-project.json").exists())

    def test_rate_priority_and_slow_fallback(self):
        self.cfg["min_ksps"] = 10
        self.assertEqual(self.verify()["selected"]["clock_khz"], 800)

        def too_fast(config, *args, **kwargs):
            row, = point(config)
            if config["clock_khz"] == 800:
                row["failed"].append("acquisition_lsb")
            yield row
        self.assertEqual(self.verify(too_fast, "fallback")["selected"]["clock_khz"], 500)

    def test_model_failure_cannot_be_treated_as_a_worse_candidate(self):
        def interrupted(config, *args, **kwargs):
            if config["isolation_ohm"] == 500:
                raise Unverified("timeout")
            yield from point(config)
        self.assertEqual(self.verify(interrupted)["verdict"], "unverified")
        self.assertFalse((self.root/"out/verified-project.json").exists())

    def test_no_extrapolation_no_duplicates_no_unbounded_grid(self):
        for delta in (dict(reference_v=[.64, .12]), dict(reference_v=[.1, .18]),
                      dict(check_v=[.12]), dict(check_v=[.55]), dict(check_v=[]),
                      dict(max_error_lsb=float("nan")), dict(min_ksps=True), dict(extra=0),
                      dict(clock_options_khz=[400, 700]), dict(clock_options_khz=[500]),
                      dict(rc_options=[dict(isolation_ohm=200, load_pf=470)]),
                      dict(rc_options=[dict(isolation_ohm="1k", load_pf=470)]),
                      dict(correction=dict(gain_q20=cal.Q, offset_q20=0))):
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                cal.validate(dict(self.project, calibration=dict(self.cfg, **delta)))
        with self.assertRaises(ValueError):
            cal.validate(dict(self.project, alternatives=["TLV75533PDBVR"]))

    def test_invalid_codes_and_collapsed_span(self):
        coeff = dict(gain_q20=cal.Q, offset_q20=0)
        for code in (True, -1, 4096, 3.1):
            with self.assertRaises(ValueError):
                cal.correct(code, coeff)
        with self.assertRaisesRegex(Unverified, "clipped"):
            cal.raw_code(dict(held_v=3.3, rail_sample_v=3.3))
        a, = point(self.project)
        with self.assertRaisesRegex(Unverified, "non_monotone"):
            cal.fit([a, a])

    def test_no_sub_lsb_claim_from_continuous_voltage(self):
        sample = dict(held_v=2048.49, rail_sample_v=4096)
        self.assertEqual(cal.raw_code(sample), 2048)
        self.assertEqual(cal.raw_code(dict(sample, held_v=2048.5)), 2049)
        self.cfg["max_error_lsb"] = .1
        self.assertEqual(self.verify()["verdict"], "rejected")

    @unittest.skipUnless(all(os.getenv("MULTISIM_MCP_"+key) for key in
                             ("POWER_MODELS", "TI_MODELS", "NGSPICE")), "optional TI models and ngspice")
    def test_model_backed_calibration_and_replay(self):
        result = opamp_substitution.verify(self.project, str(self.root/"live"), timeout=300)
        self.assertTrue(result["success"], result)
        self.assertGreater(result["baseline"]["nominal_analog_error_lsb"], 4)
        self.assertIn("pin_kick_mv", result["baseline"]["failed"])
        chosen = result["selected"]
        self.assertEqual((chosen["isolation_ohm"], chosen["load_pf"], chosen["clock_khz"]), (100, 1200, 800))
        self.assertGreater(chosen["before_lsb"], 1)
        self.assertLess(chosen["after_lsb"], .5)
        report = json.loads((self.root/"live/evidence.json").read_bytes())
        self.assertEqual(len(report["replay"]["points"]), 4)
        for point in report["replay"]["points"]:
            for sample in point["runs"].values():
                self.assertLessEqual(sample["residual_lsb"], .5)
                self.assertLessEqual(sample["pin_kick_mv"], 45)
