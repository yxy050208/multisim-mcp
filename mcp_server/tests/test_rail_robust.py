"""Fixed C1/C2 thermal compatibility, copy provenance and copper readback."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from multisim_mcp import opamp_substitution as dispatch, rail_robust as m

ROOT = Path(__file__).resolve().parents[2]
CLAMP = ".subckt d_d 1 2\nd1 1 2 dd\n.model dd d\n+ is=1e-015\n+ n=0.01\n.ends d_d"


class RobustTest(unittest.TestCase):
    def setUp(self):
        self.p = json.loads((ROOT/"examples/rail-sar-robust.json").read_bytes())
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        env = patch.dict(os.environ, MULTISIM_MCP_ARTIFACT_EXPORT_DIR=str(self.root))
        env.start()
        self.addCleanup(env.stop)

    def test_only_hot_clamp_changes(self):
        for text in ("", CLAMP*2, CLAMP.replace("0.01", "0.02")):
            with self.assertRaises(m.ti.Unverified):
                m.clamp_compatibility(text)
        for temp in (0, 27, 65):
            net = m.circuit(self.p, CLAMP, "bjt", m.BASE, (4.75, temp, 0))
            self.assertEqual(net.count("temp=27"), int(temp == 65))
            self.assertIn(f".temp {temp}\n", net)
            self.assertIn(CLAMP, net.replace(" temp=27", ""))
            self.assertNotIn("Blimit", net)

    def test_search_and_tolerance_budget(self):
        self.assertEqual(m.rank()[0], (1300, 4420, 5.6))
        self.assertNotIn(m.BASE, m.rank())
        factors = m.factors(65, 1)
        self.assertAlmostEqual(factors["resistor_skew"], .0138)
        self.assertAlmostEqual(factors["capacitance_scale"], .684)
        self.assertGreater(5.6*factors["capacitance_scale"], 3.3)
        net = m.circuit(self.p, CLAMP, "bjt", m.rank()[0], (4.75, 65, 1))
        self.assertIn("Cin bus 0 3.8304u", net)
        self.assertIn("C2 rail 0 0.684u", net)
        with self.assertRaises(ValueError):
            m.factors(100, 1)

    def test_independent_resistors(self):
        def make(signs):
            return m.circuit(self.p, CLAMP, "bjt", m.rank()[0], (4.75, 0, -1), resistor_signs=signs)
        a = make((1,)*5).splitlines()
        b = make((1, 1, 1, -1, 1)).splitlines()
        self.assertEqual([x.split()[0] for x, y in zip(a, b) if x != y], ["Roff"])
        with self.assertRaises(ValueError):
            make((1, 1, 1))

    def test_screen_rejects_peak_or_advances(self):
        raw = [[0.]*12, [1.]+[0.]*10+[-.31]]
        ok = [raw[0], [1.]+[0.]*10+[-.27]]
        with patch.object(m.c1, "check_source"), patch.object(m, "simulate", side_effect=[raw, ok, ok, ok]):
            self.assertEqual(m.screen(self.p, None, {"screen": []}, 0), m.rank()[1])
        with patch.object(m.c1, "check_source"), patch.object(m, "simulate", return_value=raw):
            with self.assertRaisesRegex(m.ti.Unverified, "reserve"):
                m.screen(self.p, None, {"screen": []}, 0)

    def test_no_false_pass(self):
        out = self.root/"evidence"
        with patch.object(m.c1.lt, "executable", return_value=None):
            verdict = dispatch.verify(self.p, str(out))
            self.assertFalse(verdict["success"] or verdict["purchase_approved"] or verdict["unmodified_hot_verified"])
            self.assertEqual(verdict["reason"], "ltspice_missing")
            with self.assertRaises(FileExistsError):
                dispatch.verify(self.p, str(out))
        with self.assertRaises(m.ti.Unverified):
            m.summarize({}, {"cases": []})
        self.p["thermal"]["max_ambient_c"] = 60
        with self.assertRaises(ValueError):
            m.validate(self.p)

    def test_copy_only_three_values(self):
        with patch.object(sys, "path", [str(ROOT/"tools"), *sys.path]):
            import verify_robust_sar as board
        src = ROOT/"examples/inrush-sar/project"
        before = (src/"rail.kicad_pcb").read_bytes()
        dest = self.root/"out"
        parts = board.revision(src, dest, m.rank()[0])
        self.assertEqual({k for k in parts if parts[k] != board.PARTS[k]}, {"R12", "R19", "C6"})
        self.assertEqual((src/"rail.kicad_pcb").read_bytes(), before)
        with self.assertRaises(ValueError):
            board.revision(dest, self.root/"dest", m.rank()[0])

    def test_load_end_is_a_separate_gate(self):
        with patch.object(sys, "path", [str(ROOT/"tools"), *sys.path]):
            import verify_robust_sar as board
        cases = []
        for sign, value in ((0, 3.30), (1, 3.295), (-1, 3.287)):
            point = board.point_of_load([[622., 2.9], [624., value]], ["time", "V(sink)"], self.p["limits"])
            self.assertEqual(point["load_screen_passed"], sign != -1)
            cases.append(dict(skew=sign, point_of_load=point, failed=[]))
        self.assertEqual(board.board_verdict(cases), "rejected")
        self.assertEqual(board.board_verdict(cases[:2]), "unverified")

    def test_native_paths_and_missing_plane(self):
        from multisim_mcp.kicad_backend import resolve_kicad_cli
        with patch.object(sys, "path", [str(ROOT/"tools"), *sys.path]):
            import verify_robust_sar as board
        try:
            _, version = resolve_kicad_cli()
        except FileNotFoundError as exc:
            self.skipTest(str(exc))
        major = int(version.split(".")[0])
        result = board.review(self.root/"check", [major])
        self.assertEqual(result["ports"], 11)
        self.assertEqual(result["verdict"], "layout_only")
        ipc = self.root/f"check/C2/kicad{major}/fabrication.xml"
        tree = ET.parse(ipc)
        plane = tree.find(".//{*}LayerFeature[@layerRef='In2.Cu']")
        for group in plane.findall("{*}Set[@net='v3v3']"):
            group.set("net", "unknown")
        tree.write(self.root/"bad.xml")
        pi = board.extract_board(self.root/"bad.xml")
        self.assertEqual(set(pi["unverified"]), {"driver", "adc", "pulse"})
        plane.set("layerRef", "missing")
        tree.write(self.root/"bad.xml")
        with self.assertRaises(ValueError):
            board.extract_board(self.root/"bad.xml")
