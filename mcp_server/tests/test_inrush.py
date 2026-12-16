"""Inrush, BOM locking and C1 manufacturing readback."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET
import zipfile

from multisim_mcp import inrush as m, opamp_substitution as op
from multisim_mcp.bridge_fabrication import inspect_fabrication

ROOT = Path(__file__).resolve().parents[2]


class InrushTests(unittest.TestCase):
    def setUp(self):
        self.p = json.loads((ROOT/"examples/rail-sar-inrush.json").read_bytes())
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name)
        env = patch.dict(os.environ, MULTISIM_MCP_ARTIFACT_EXPORT_DIR=str(self.root))
        env.start()
        self.addCleanup(env.stop)

    def test_locked_design(self):
        m.validate(self.p)
        for name, key, value in [("loop", "nh", 1), ("power", "max_inrush_ma", 310),
                                 ("architecture", "upper_ohm", [57600]),
                                 ("calibration", "correction", None), ("power", "max_ready_us", 510)]:
            p = deepcopy(self.p)
            p[name][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                op.verify(p, str(self.root/"bad"))
        for key, value in [("isolation_ohm", 100), ("cout_uf", 3.3), ("cout_uf", True)]:
            with self.assertRaises(ValueError):
                m.validate(dict(self.p, **{key: value}))

    def test_physical_model_replaces_clamp(self):
        net = m.closed.circuit(self.p["loop"], 5.25, None, "ldo", 35, front=m.inlet("bjt"))
        for text in ("LT3065.sub", "Rimax imax 0 1150", "Qpre", "Qcut", "BC817-40", "sw sw nc",
                     "Ru vbuck fb 59500", "C2 rail 0 1u", "C3 rail 0 100n", "C4 rail 0 100n",
                     "V(term)", "V(imax)", "Ro2 off 0 1000"):
            self.assertIn(text, net)
        self.assertNotIn("Blimit", net)
        self.assertNotIn("I=limit", net)
        self.assertIn("Blimit", m.closed.circuit(self.p["loop"], 5.25, .27, "ldo", 35))

    def test_early_window_tolerance_and_no_false_pass(self):
        net = m.closed.circuit(self.p["loop"], 4.75, None, "ldo", 8.75, front=m.inlet("bjt", .01),
                               temperature=0, stop_us=175)
        for text in ("Rimax imax 0 1138.5", "Roff term off 5039.9", "Ro2 off 0 990",
                     "Rp2 base 0 565.6", "Rpre term base 386.1", ".tran 0 175u 0 8.75n", ".temp 0"):
            self.assertIn(text, net)
        with self.assertRaises(ValueError):
            m.inlet("bjt", .1)
        with self.assertRaisesRegex(m.ti.Unverified, "time_axis"):
            m.check_source([[0.]*12], 4.75, 8.75, 175)
        with patch.object(m.lt, "executable", return_value=None):
            self.assertEqual(m.stress(self.p, str(self.root/"stress"))["verdict"], "unverified")

    def test_local_model_provenance(self):
        for duplicate in (False, True):
            with zipfile.ZipFile(self.root/"lib.zip", "w") as z:
                z.writestr("lib/sub/LT3065.sub", "different")
                z.writestr("lib/cmp/standard.bjt", (".model BC817-40 altered\n"*(1+duplicate)).encode("utf-16-le"))
            with self.assertRaises(m.ti.Unverified):
                m.models_from(self.root/"LTspice.exe")

    def test_no_solver_or_overwrite(self):
        out = self.root/"proof"
        with patch.object(m.lt, "executable", return_value=None):
            result = op.verify(self.p, str(out))
            self.assertFalse(result["success"] or result["purchase_approved"])
            self.assertEqual(result["verdict"], "unverified")
            with self.assertRaises(FileExistsError):
                op.verify(self.p, str(out))

    def test_bad_source_and_missing_cases(self):
        with self.assertRaisesRegex(m.ti.Unverified, "wrong_source"):
            m.analyze(self.p, [[0.]*7+[0., 5., 0., 0., 0.]], 4.75, 35, 27)
        with self.assertRaisesRegex(m.ti.Unverified, "missing_case"):
            m.summarize({}, [], m.thermal(self.p))

    def test_front_end_and_thermal_guard(self):
        heat = m.thermal(self.p)
        self.assertGreater(heat["limiter_tj_c"], 65)
        self.assertAlmostEqual(heat["margin_c"], 11.5197, places=3)
        self.p["thermal"]["max_ambient_c"] = 70
        self.assertIn("thermal_margin", m.thermal(self.p)["failed"])

    def test_native_order_and_reject_shifted_pin(self):
        with patch.object(sys, "path", [str(ROOT/"tools"), *sys.path]):
            import verify_inrush_sar as board
            try:
                _, version = board.resolve_kicad_cli()
            except FileNotFoundError as exc:
                self.skipTest(str(exc))
            n = int(version.split(".")[0])
            out = self.root/"review"
            result = board.review(out, [n])
        self.assertEqual(result["pads"], 132)
        self.assertEqual(result["components"], 42)
        self.assertEqual(json.loads((out/"input.json").read_bytes()), self.p)
        ipc = out/f"kicad{n}/fabrication.xml"
        for part in ("UD16", "DD10", "BJT23"):
            tree = ET.parse(ipc)
            pkg = next(q for q in tree.findall(".//{*}Package") if q.get("name").startswith(part+"_"))
            pin = pkg.find("{*}Pin[@number='1']/{*}Location")
            pin.set("x", "0.0")
            bad = self.root/"bad.xml"
            tree.write(bad)
            with self.assertRaisesRegex(ValueError, "pad position"):
                inspect_fabrication(bad, board.PARTS, board.IC)
