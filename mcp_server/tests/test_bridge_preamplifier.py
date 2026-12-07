"""DC design, tolerance witnesses and safe composition with existing circuits."""

from dataclasses import replace
import unittest

from multisim_mcp import server
from multisim_mcp.eda_core import CircuitComponent, CircuitDesign
from multisim_mcp.spice_adapter import circuit_design_to_spice


class BridgePreamplifierTest(unittest.TestCase):
    def setUp(self):
        self.source = CircuitDesign("differential", "DC source", (
            CircuitComponent("VP", "V", ("P", "0"), "2.506"),
            CircuitComponent("VN", "V", ("N", "0"), "2.494"),
        ), nets=("P", "N", "0", "spare"), annotations={"project": "sensor"})

    def plan(self, **overrides):
        arguments = dict(design=self.source.to_dict(), positive_node="p", negative_node="n",
                         positive_v=2.506, negative_v=2.494)
        return server.design_bridge_preamplifier(**{**arguments, **overrides})

    def test_extends_structured_source_and_preserves_original(self):
        report = self.plan()
        circuit = CircuitDesign.from_dict(report["design"])
        self.assertEqual(circuit.components[:2], self.source.components)
        self.assertEqual(circuit.nets[:4], self.source.nets)
        self.assertEqual(circuit.revision, self.source.revision + 1)
        self.assertEqual(circuit.annotations, self.source.annotations)
        self.assertEqual(circuit.components[-1].nodes[:2], ("P", "N"))
        self.assertIn("RG fb_p fb_n 200\n", circuit_design_to_spice(circuit))
        self.assertEqual(self.source.schema_version, 1)
        closed_gain = 101 / (1 + 101 / 100000) / (1 + 2 / 100000)
        self.assertAlmostEqual(report["nominal"]["differential_gain_v_per_v"], closed_gain)
        self.assertAlmostEqual(report["nominal"]["nodes_v"]["afe_out"], 1.65 / 1.00002 + closed_gain * 0.012)

    def test_corner_circuits_realize_bounds_at_both_polarities(self):
        for p, n, sign in [(2.506, 2.494, 1), (2.494, 2.506, -1)]:
            low = self.plan(positive_v=p, negative_v=n, corner="minimum")
            high = self.plan(positive_v=p, negative_v=n, corner="maximum")
            bounds = low["error_budget"]["output_range_v"]
            for point, idx, direction in ((low, 0, -1), (high, 1, 1)):
                selected = point["selected"]
                self.assertEqual(selected["nodes_v"]["afe_out"], bounds[idx])
                parts = {c["refdes"]: c for c in point["design"]["modules"][-1]["components"]}
                self.assertAlmostEqual(float(parts["VOS"]["value"]), direction * 50e-6)
                self.assertAlmostEqual(float(parts["RG"]["value"]), 200 * (1 - sign * direction * 0.001))
                self.assertAlmostEqual(float(point["design"]["components"][-2]["value"]), 1.65 + direction * 0.002)
            self.assertLess(bounds[0], low["nominal"]["nodes_v"]["afe_out"])
            self.assertGreater(bounds[1], high["nominal"]["nodes_v"]["afe_out"])
            self.assertLess(low["error_budget"]["worst_absolute_error_v"], 0.012)

    def test_zero_tolerances_and_headroom_at_each_stage(self):
        zero = dict(input_offset_uv=0, gain_resistor_percent=0, subtractor_ratio_percent=0, reference_mv=0)
        lower, nominal = self.plan(corner="minimum", **zero), self.plan(**zero)
        self.assertEqual(lower["design"], nominal["design"])
        self.assertEqual(nominal["error_budget"]["output_range_v"], [nominal["selected"]["nodes_v"]["afe_out"]] * 2)
        self.assertEqual(set(self.plan(positive_v=5, negative_v=5)["swing"]["out_of_range_nodes"]),
                         {"afe_buf_p", "afe_buf_n"})
        self.assertEqual(self.plan(gain=180)["swing"]["out_of_range_nodes"], ["afe_out"])
        # Even with a nominally valid ADC output an offset corner can exceed the guard band.
        marginal = self.plan(positive_v=2.5153, negative_v=2.5, input_offset_uv=200)
        self.assertLess(marginal["nominal"]["nodes_v"]["afe_out"], 3.2)
        self.assertLess(marginal["swing"]["worst_margin_v"]["afe_out"], 0)

    def test_rejects_ambiguous_inputs_and_out_of_domain_limits(self):
        invalid = ({"positive_node": "N"}, {"negative_node": "spare"}, {"negative_node": "missing"},
                   {"design": replace(self.source, nets=(*self.source.nets, "AFE_OUT")).to_dict()},
                   {"design": replace(self.source, source_netlist="VP P 0 2.506").to_dict()},
                   {"design": self.plan()["design"]}, {"gain": 1}, {"gain": float("inf")},
                   {"positive_v": float("nan")}, {"reference_mv": -1}, {"subtractor_ratio_percent": 100},
                   {"corner": "best"})
        for args in invalid:
            with self.subTest(keys=tuple(args)), self.assertRaises(ValueError):
                self.plan(**args)
