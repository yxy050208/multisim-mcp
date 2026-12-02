from __future__ import annotations

import unittest

from multisim_mcp.layout_validation import validate_schematic_geometry


class LayoutValidationTest(unittest.TestCase):
    def test_readability_attributes_contacts_lengths_and_group_boundaries(self):
        result = validate_schematic_geometry(
            [], {"out": [[(0, 5), (20, 5), (20, 15)]],
                 "clock": [[(4, 0), (4, 10)]], "tap": [[(8, 5), (8, 15)]]},
            net_groups={"out": ["XA", "XB"], "tap": ["XA"], "unused": ["XB"]},
            critical_nets=["out", "unused", "typo"],
        )
        self.assertEqual(result["status"], "pass")
        report = result["readability"]
        self.assertEqual(report["cross_group_net_count"], 1)
        out, unused, unknown = report["critical_nets"]
        self.assertEqual((out["groups"], out["longest_wire"], out["crossings"], out["touches"]),
                         (["XA", "XB"], 30, 1, 1))
        self.assertEqual((unused["status"], unknown["status"]), ("no-routed-wire", "unknown-net"))
        self.assertEqual(report["longest_cross_group_nets"][0]["net"], "out")
        self.assertEqual(report["most_crossed_nets"][0]["net"], "out")

    def test_bad_sibling_path_preserves_report_for_valid_wire(self):
        result = validate_schematic_geometry(
            [], {"out": [[(0, 0), (10, 0)], []]}, pin_points={"out": [(0, 0), (10, 0)]},
            critical_nets=["out"],
        )
        self.assertEqual(result["status"], "fail")
        self.assertEqual(result["readability"]["critical_nets"][0]["length"], 10)

    def test_reports_overlapping_components(self) -> None:
        result = validate_schematic_geometry(
            [{"refdes": "R1", "x": 0, "y": 0}, {"refdes": "R2", "x": 50, "y": 0}],
            {},
        )
        self.assertEqual(result["status"], "fail")
        self.assertEqual(result["findings"][0]["code"], "component-overlap")

    def test_accepts_separated_components_and_wires(self) -> None:
        result = validate_schematic_geometry(
            [{"refdes": "R1", "x": 0, "y": 0}, {"refdes": "R2", "x": 300, "y": 0}],
            {"n1": [[(126, 54), (300, 54)]]},
        )
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["wire_count"], 1)

    def test_rejects_wire_endpoint_that_misses_pin(self) -> None:
        result = validate_schematic_geometry(
            [{"refdes": "R1", "x": 0, "y": 0}],
            {"n1": [[(126, 54), (220, 54)]]},
            pin_points={"n1": [(126, 54)]},
        )
        self.assertEqual(result["status"], "fail")
        self.assertIn("wire-endpoint-off-pin", {item["code"] for item in result["findings"]})

    def test_crossing_rate_is_a_hard_geometry_finding(self) -> None:
        result = validate_schematic_geometry(
            [],
            {
                "a": [[(0, 10), (30, 10)]],
                "b": [[(15, 0), (15, 20)]],
            },
            max_crossings_per_wire=0.5,
        )
        self.assertEqual(result["different_net_crossings"], 1)
        self.assertEqual(result["crossings_per_wire"], 0.5)
        self.assertEqual(result["crossings_limit_per_wire"], 0.5)
        self.assertEqual(result["status"], "pass")

        result = validate_schematic_geometry(
            [],
            {
                "a": [[(0, 10), (30, 10)]],
                "b": [[(15, 0), (15, 20)]],
            },
            max_crossings_per_wire=0.49,
        )
        self.assertEqual(result["status"], "fail")
        finding = next(item for item in result["findings"] if item["code"] == "excessive-wire-crossings")
        self.assertEqual(finding["crossings"], 1)
        self.assertEqual(finding["wires"], 2)

    def test_crossing_limit_rejects_invalid_values(self) -> None:
        with self.assertRaises(ValueError):
            validate_schematic_geometry([], {}, max_crossings_per_wire=-1)
        with self.assertRaises(ValueError):
            validate_schematic_geometry([], {}, max_crossings_per_wire=True)
        with self.assertRaises(ValueError):
            validate_schematic_geometry([], {}, clearance=float("nan"))

    def test_rejects_nonfinite_or_nonpositive_component_geometry(self) -> None:
        for placement in (
            {"refdes": "R1", "x": float("nan"), "y": 0},
            {"refdes": "R1", "x": 0, "y": float("inf")},
            {"refdes": "R1", "x": 0, "y": 0, "width": 0},
            {"refdes": "R1", "x": 0, "y": 0, "height": -1},
        ):
            with self.subTest(placement=placement):
                result = validate_schematic_geometry([placement], {})
                self.assertEqual(result["status"], "fail")
                self.assertIn("invalid-placement", {item["code"] for item in result["findings"]})

    def test_rejects_nonfinite_and_zero_length_wire_segments(self) -> None:
        for path in (
            [(0, 0), (float("nan"), 10)],
            [(0, 0), (0, 0)],
            [(0, 0), None],
        ):
            with self.subTest(path=path):
                result = validate_schematic_geometry([], {"n1": [path]})
                self.assertEqual(result["status"], "fail")
                self.assertTrue(
                    {item["code"] for item in result["findings"]}
                    & {"invalid-wire-point", "degenerate-wire"}
                )

    def test_accepts_probe_on_wire_interior(self) -> None:
        result = validate_schematic_geometry(
            [],
            {"out": [[(0, 0), (100, 0)]]},
            probe_points={"out": [(50, 0)]},
        )
        self.assertEqual(result["status"], "pass", result)

    def test_rejects_probe_that_is_not_on_requested_net(self) -> None:
        result = validate_schematic_geometry(
            [],
            {"out": [[(0, 0), (100, 0)]]},
            probe_points={"out": [(50, 20)]},
        )
        self.assertEqual(result["status"], "fail")
        self.assertIn("probe-off-wire", {item["code"] for item in result["findings"]})


if __name__ == "__main__":
    unittest.main()
