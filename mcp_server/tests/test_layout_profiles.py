from __future__ import annotations

import unittest

from multisim_mcp.schematic_builder import ComponentSpec, _digital_stage_profile, _series_resistor_profile


class SeriesResistorProfileTest(unittest.TestCase):
    def setUp(self):
        self.source = ComponentSpec("V", "VS", ["vin", "0"])
        nodes = ["vin", *(f"n{i}" for i in range(1, 10)), "0"]
        self.parts = [ComponentSpec("R", f"R{i}", nodes[i:i+2]) for i in range(10)]

    def test_follows_electrical_order_with_shuffled_devices_and_reversed_pins(self):
        self.parts[0].nodes.reverse()
        profile = _series_resistor_profile([self.source, *reversed(self.parts)])
        positions = profile["positions"]
        self.assertLess(positions["R0"][0], positions["R1"][0])
        self.assertGreater(positions["R8"][0], positions["R9"][0])
        self.assertEqual(profile["orientations"]["R0"], "horizontal-flip")
        self.assertNotIn("R1", profile["orientations"])

    def test_other_topologies_keep_existing_layout(self):
        for extras in (
            [ComponentSpec("R", "RB", ["n2", "0"])],
            [ComponentSpec("R", "RA", ["x", "y"]), ComponentSpec("R", "RB", ["y", "x"])],
            [ComponentSpec("C", "C1", ["n1", "0"])],
        ):
            self.assertIsNone(_series_resistor_profile([self.source, *self.parts, *extras]))


class DigitalLayoutProfileTest(unittest.TestCase):
    def test_places_low_fanout_logic_in_signal_order_and_keeps_load_near_host(self) -> None:
        specs = [
            ComponentSpec("DNOT4", "A1", ["in", "n1"]),
            ComponentSpec("DAND5", "A2", ["n1", "n2", "vdd"]),
            ComponentSpec("DOR5", "A3", ["n2", "out", "vdd"]),
            ComponentSpec("R", "R1", ["out", "0"], value="1k"),
            ComponentSpec("GND", "0", ["0"]),
        ]

        profile = _digital_stage_profile(specs)

        self.assertIsNotNone(profile)
        positions = profile["positions"]  # type: ignore[index]
        self.assertLess(positions["A1"][0], positions["A2"][0])
        self.assertLess(positions["A2"][0], positions["A3"][0])
        self.assertEqual(positions["R1"][0], positions["A3"][0] + 270)
        self.assertIn("0", positions)

    def test_digital_profile_does_not_override_analog_active_layouts(self) -> None:
        specs = [
            ComponentSpec("DNOT4", "A1", ["in", "n1"]),
            ComponentSpec("DNOT4", "A2", ["n1", "out"]),
            ComponentSpec("DNOT4", "A3", ["out", "n2"]),
            ComponentSpec("QNPN", "Q1", ["c", "b", "e"]),
        ]

        self.assertIsNone(_digital_stage_profile(specs))


if __name__ == "__main__":
    unittest.main()
