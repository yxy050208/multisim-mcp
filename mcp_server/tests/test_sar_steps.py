"""Known sub-LSB reference stimuli and integer calibration replay."""
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from multisim_mcp import sar_calibration as cal
from multisim_mcp.ti_dual import Unverified

EXAMPLE = Path(__file__).resolve().parents[2]/"examples/rail-sar-v2-stepped.json"


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        self.project = json.loads(EXAMPLE.read_bytes())

    def test_stimuli_and_model_range(self):
        cal.validate(self.project)
        for v in self.project["calibration"]["reference_v"]:
            levels = list(cal.stimuli(v))
            self.assertEqual(len(levels), 8)
            self.assertAlmostEqual(sum(levels)/8, v)
            self.assertAlmostEqual(cal.ideal(levels[-1])-cal.ideal(levels[0]), 7/8)
        for field, value in (("reference_steps", True), ("reference_steps", 9),
                             ("reference_v", [.1, .64]), ("reference_v", [.12, .65])):
            cfg = dict(self.project["calibration"], **{field: value})
            with self.assertRaises(ValueError):
                cal.validate(dict(self.project, calibration=cfg))

    def test_regression_at_quantization_boundary_and_frozen_copy(self):
        raw = {.12: 595.696, .64: 3175.159, .333: 1652.284, .334443: 1659.44, .55: 2728.713}
        calls = []

        def run(config):
            return dict(failed=[], runs={pre: dict(held_v=raw[config["input_v"]], rail_sample_v=4096)
                                         for pre in cal.PRELOADS})

        def trace(config, pre):
            self.assertEqual(pre, "low")
            v = config["input_v"]
            ref = min((.12, .64), key=lambda x: abs(x-v))
            code = raw[ref]+cal.ideal(v-ref)
            calls.append(code)
            return cal.rail.Trace([[0, 4096, 0, code], [30, 4096, 0, code]])

        candidate = dict(self.project, clock_khz=800, load_pf=1200, isolation_ohm=100)
        cfg = dict(candidate["calibration"], rc_options=[], clock_options_khz=[])
        single = cal.qualify(dict(candidate, calibration=dict(cfg, reference_steps=1)), run)
        self.assertIn("absolute_error", single["failed"])
        self.assertGreater(single["after_lsb"], .55)
        result = cal.qualify(candidate, run, trace)
        self.assertEqual(result["failed"], [])
        self.assertEqual(len(calls), 16)
        self.assertEqual([p["mean_code"] for p in result["points"][1:3]], [595.75, 3175.125])
        coeff = result["correction"]
        self.assertEqual(coeff, dict(gain_q20=1049530, offset_q20=-534982))
        frozen = dict(candidate, calibration=dict(cfg, correction=coeff))
        cal.validate(frozen)
        with patch.object(cal, "fit", side_effect=AssertionError("no re-fit")):
            replay = cal.qualify(frozen, run)
        self.assertEqual(replay["after_lsb"], result["after_lsb"])
        self.assertLess(replay["after_lsb"], .46)

    def test_reversed_or_inconsistent_reference_stimuli_fail_closed(self):
        point = dict(input_v=.12, runs={"low": dict(held_v=596, rail_sample_v=4096)})
        for codes in ([596, 595]*4, [595]*4+[597]*4, [592]*8):
            seq = iter(codes)

            def wave(config, pre):
                return cal.rail.Trace([[0, 4096, 0, 0], [18.875, 4096, 0, next(seq)]])

            project = dict(self.project, clock_khz=800)
            with self.assertRaisesRegex(Unverified, "inconsistent_reference_steps"):
                cal.reference_codes(project, point, wave)
