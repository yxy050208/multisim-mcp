"""Closed-loop evidence and return-current contracts, no vendor models in CI."""
from copy import deepcopy
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET
import zipfile

from multisim_mcp import closed_buck as closed, opamp_substitution as op

ROOT = Path(__file__).resolve().parents[2]
with patch.object(sys, "path", [str(ROOT/"tools"), *sys.path]):
    import rail_return as pi


class ClosedBuckTests(unittest.TestCase):
    def setUp(self):
        self.p = json.loads((ROOT/"examples/rail-sar-closed.json").read_bytes())
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        env = patch.dict(os.environ, MULTISIM_MCP_ARTIFACT_EXPORT_DIR=str(self.root))
        env.start()
        self.addCleanup(env.stop)

    def test_locked_host_and_calibration(self):
        closed.validate(self.p)
        for key, name, value in [
                ("power", "supply_v", [4., 4.2]), ("power", "max_ready_us", 501),
                ("power", "max_inrush_ma", 301), ("power", "ramp_us", 200),
                ("calibration", "correction", {}), ("loop", "nh", float("nan")),
                ("loop", "mohm", 5), ("loop", "extra", "x"), ("calibration", "min_ksps", 45)]:
            p = deepcopy(self.p)
            p[key][name] = value
            with self.subTest(key=key, name=name), self.assertRaises(ValueError):
                op.verify(p, str(self.root/"never"))
        self.assertFalse((self.root/"never").exists())

    def test_missing_or_changed_model(self):
        for bad in [False, True]:
            if bad:
                with zipfile.ZipFile(self.root/"lib.zip", "w") as z:
                    z.writestr("lib/sub/LTC3601.sub", "unknown")
            with self.assertRaises(closed.ti.Unverified):
                closed.library(self.root/"LTspice.exe")

    def test_unavailable_fails_closed(self):
        with patch.object(closed.lt, "executable", return_value=None):
            out = self.root/"proof"
            result = op.verify(self.p, str(out))
            self.assertEqual(result["reason"], "ltspice_missing")
            self.assertFalse(any(out.glob("*project.json")))
            with self.assertRaises(FileExistsError):
                op.verify(self.p, str(out))

    def test_ready_includes_ramp_and_last_excursion(self):
        def make(t):
            drive = 4.75*min(1, max(0, (t-1)/100))
            i = .27 if 10 < t < 100 else 0
            rail = (3.296 if 622 < t < 630 else 3.3) if t > 460 else 0.
            return [t, drive-i*.32, .6, rail, 4.7 if t % .5 > .25 else 0.,
                    4.05 if t else 0., 4., -i]
        rows = [make(i*.025) for i in range(26001)]
        def check():
            return closed.metrics(self.p, rows, 4.75, .27, 35)
        self.assertAlmostEqual(check()["ready_us"], 459.025)
        rows[20400][3] = 3.28
        self.assertIn("ready_us", check()["failed"])
        rows[20400][1] = 5.
        with self.assertRaisesRegex(closed.ti.Unverified, "wrong_source"):
            check()

    def test_switching_required(self):
        with self.assertRaises(closed.ti.Unverified):
            closed.metrics(self.p, [[0.]*8, [650.]*8], 4.75, .27, 35)
        text = closed.circuit(self.p["loop"], 4.75, .27, "fixture", 35)
        self.assertIn("fb vcc vcc bus bus bus 0 LTC3601", text)
        self.assertIn("threads=1", text)
        self.assertNotIn("Vpwm", text)

    def test_thermal_guard(self):
        self.assertGreaterEqual(closed.thermal(self.p)["margin_c"], 10)
        self.p["thermal"]["max_ambient_c"] = 80
        self.assertIn("thermal_margin", closed.thermal(self.p)["failed"])

    def test_interpolated_rail_preserves_excursion(self):
        q = [[t, 0., 0., v] for t, v in [(619., 3.3), (621., 3.3), (622., 3.295),
                                         (623., 3.3), (645., 3.3), (650., 3.3)]]
        text = closed.rail_source(q, 1)
        self.assertIn("2u 3.295", text)
        self.assertIn("30u 3.3", text)

    def test_reversed_and_orthogonal_mutual(self):
        a = ((0., 0., 0.), (20., 0., 0.), .3)
        b = ((0., 0., -.5), (20., 0., -.5), .3)
        m = pi.mutual(a, b)
        self.assertAlmostEqual(m, pi.partial(*a[:2], .5), delta=.002)
        self.assertAlmostEqual(m, -pi.mutual(a, (b[1], b[0], .3)))
        self.assertEqual(pi.mutual(a, ((5., 1., 0.), (5., -1., 0.), .3)), 0)

    def test_plane_seams_voids_and_near_edges(self):
        pts = [(0, 0), (20, 0), (20, 20), (0, 20), (0, 10)]
        hole = [(8, 10), (8, 12), (12, 12), (12, 8), (8, 8), (8, 10)]
        # Exact reversed seam from the boundary into the hole is not a slot.
        outline = pts+hole+[(0, 10)]
        self.assertTrue(pi.corridor(outline, (4, 4), (4, 16)))
        self.assertFalse(pi.corridor(outline, (9, 4), (9, 16)))
        self.assertFalse(pi.corridor(outline, (7.8, 4), (7.8, 16)))
        self.assertFalse(pi.corridor(outline, (8.8, 9), (10, 10)))
        self.assertFalse(pi.corridor(outline, (-4, 9), (-4, 10)))

    def test_impedance_dc_and_high_frequency(self):
        response = pi.impedance(50, 28)
        self.assertAlmostEqual(response["estimated_dc_drop_mv_at_100ma"], 27.)
        self.assertLess(response["switching"]["transfer"], .1)
        self.assertAlmostEqual(response["ideal_lc_hz"], 1/(2*math.pi*math.sqrt(28e-9*2.2e-6)))

    def test_native_missing_via_or_plane(self):
        with patch.object(sys, "path", [str(ROOT/"tools"), *sys.path]):
            import verify_buck_sar as board
            try:
                _, version = board.resolve_kicad_cli()
            except FileNotFoundError as exc:
                self.skipTest(str(exc))
            major = int(version.split(".")[0])
            out = self.root/"geom"
            loop = pi.prepare(out, [major])
        self.assertEqual(loop, self.p["loop"])
        path = out/f"after/kicad{major}/fabrication.xml"
        source = board.feed(path)
        details = pi.extract(path, source)
        self.assertLess(details["loop_nh"], details["uncoupled_nh"])
        for kind in ("plating", "layer", "ground"):
            xml = ET.parse(path)
            if kind == "plating":
                for hole in xml.findall(".//{*}Hole"):
                    hole.set("platingStatus", "NONPLATED")
            elif kind == "layer":
                xml.find(".//{*}LayerFeature[@layerRef='In1.Cu']").set("layerRef", "lost")
            else:
                for group in xml.findall(".//{*}Set[@net='0']"):
                    group.set("net", "")
            broken = self.root/"missing.xml"
            xml.write(broken)
            with self.assertRaises((KeyError, ValueError)):
                pi.extract(broken, source)
