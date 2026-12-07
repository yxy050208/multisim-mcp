"""Regression tests for component selection, measurement bounds and loaded phase envelopes."""
import cmath
from contextlib import redirect_stdout
import io
import json
from itertools import product
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from multisim_mcp import sar_filter_matching as match
from multisim_mcp.cli import main
from multisim_mcp.functional_board import generate_board
from multisim_mcp.sar_filter_response import loaded_bound, loaded_outputs


def readings():
    return {"board_id": "EXAMPLE", "resistance_error_pct": .01, "capacitance_error_pct": .02,
            "A": {"base_ohm": 9760, "cap_nf": 9.9}, "B": {"base_ohm": 9760, "cap_nf": 10.1}}


class FilterMatchingTest(unittest.TestCase):
    def test_trim_selection_and_measurement_limits(self):
        board = generate_board("dual-channel simultaneous sampling board", filter_measurements=readings())
        record = board["plan"]["filter_assembly"]
        self.assertEqual(record["population"], "selected_from_readings")
        self.assertEqual(record["channels"]["A"]["trim_part_number"], "ERA6AEB3480V")
        self.assertEqual(record["channels"]["B"]["trim_ohm"], 143)
        self.assertEqual(record["channels"]["A"]["cap_range_nf"][0], 9.9)
        self.assertEqual(record["channels"]["B"]["cap_range_nf"][1], 10.1)
        # An exact tie belongs to the lower resistance.
        self.assertEqual(match.select_trim(match.TARGET_NS / 10 - 246, 10), 243)
        for field, value in (("resistance_error_pct", .0101), ("capacitance_error_pct", .0201),
                             ("board_id", " "), ("A", {"base_ohm": 9760, "cap_nf": 9.8}),
                             ("A", {"base_ohm": 9760, "cap_nf": float("nan")}),
                             ("A", {"base_ohm": True, "cap_nf": 10})):
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                match.assembly({**readings(), field: value})
        for request in ("dual-channel sampling board", "sensor bridge"):
            with self.subTest(request=request), self.assertRaisesRegex(ValueError, "simultaneous SAR"):
                generate_board(request, filter_measurements=readings())

    def test_cli_selects_from_json_and_rejects_invalid_readings(self):
        with TemporaryDirectory() as tmp:
            file = Path(tmp)/"readings.json"
            args = ["board", "design", "dual-channel simultaneous sampling board", "--json", "--filter-measurements", str(file)]
            file.write_text(json.dumps(readings()), encoding="utf-8-sig")
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(args), 0)
            self.assertEqual(json.loads(output.getvalue())["plan"]["filter_assembly"]["channels"]["A"]["trim_ohm"], 348)
            file.write_text("null", encoding="utf-8")
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(args), 2)
            self.assertIn("JSON object", output.getvalue())

    def test_continuous_bound_covers_tolerance_corners_and_trim_decisions(self):
        envelope = match.population_bound()
        self.assertLess(envelope["rc_phase_bound_ns"]["1000"], match.PHASE_LIMIT_NS)
        limit = envelope["time_constant_error_ns"]
        rc_signs = list(product((-1, 0, 1), repeat=2))
        for r_sign, c_sign in rc_signs:
            r = match.BASE_OHM * (1 + r_sign * match.R_TOL)
            c = match.CAP_NF * (1 + c_sign * match.C_TOL)
            for r_bias, c_bias in rc_signs:
                trim = match.select_trim(r * (1 + r_bias * match.MAX_R_READ_ERROR),
                                         c * (1 + c_bias * match.MAX_C_READ_ERROR))
                for trim_value in match.interval(trim, match.R_TOL):
                    self.assertLessEqual(abs((r + trim_value) * c - match.TARGET_NS), limit)
        for slow in (False, True):
            cases = match.population_cases(slow)
            self.assertGreater(len({s["trim_nominal_ohm"] for s in cases}), 30)
            for case in cases:
                self.assertEqual(match.select_trim(case["read_base_ohm"], case["read_cap_nf"]), case["trim_nominal_ohm"])
                self.assertLessEqual(abs(case["tau_ns"] - match.TARGET_NS), limit)

    def test_loaded_phase_envelope_against_independent_network_solution(self):
        hz = 1000
        r_limits = (9800, 10200)
        tau_limits = (99900, 100100)
        # Known diagonal buffers reduce to two first-order filters.
        ideal = ((0, 0, 1, 0), (0, 0, 0, 1))
        self.assertAlmostEqual(loaded_bound(hz, ideal, r_limits, tau_limits),
                               match.phase_delay_ns(hz, *tau_limits), places=7)
        # Solve both KCL equations directly for a coupled, asymmetric load at interior and edge points.
        ya, yb, yc = 1j*1e-8, 2j*1e-8, 3j*1e-9
        ports = ((ya+yc, -yc, .998, .001), (-yc, yb+yc, .0004, .997))
        bound = loaded_bound(hz, ports, r_limits, tau_limits)
        for ra, rb in product((*r_limits, 10000), repeat=2):
            for ta, tb in product((*tau_limits, 100000), repeat=2):
                aa = (1 + 2j*math.pi*hz*ta*1e-9)/ra + ya + yc
                bb = (1 + 2j*math.pi*hz*tb*1e-9)/rb + yb + yc
                determinant = aa*bb - yc*yc
                a = (bb/ra + yc/rb) / determinant
                b = (aa/rb + yc/ra) / determinant
                expected = (.001*a + .997*b) / (.998*a + .0004*b)
                num_a, num_b = loaded_outputs(hz, ports, ra, ta, rb, tb)
                self.assertAlmostEqual(abs(num_b/num_a - expected), 0, places=12)
                self.assertLessEqual(abs(cmath.phase(expected))*1e9/(2*math.pi*hz), bound + 1e-7)
