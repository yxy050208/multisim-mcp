"""A model header or a cheap quote alone can never produce a verified copy."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from multisim_mcp import opamp_substitution as sub, ti_dual as ti


EXAMPLE = Path(__file__).resolve().parents[2] / "examples/dual-opamp-v1.json"
BASE, ALT = "TLV9002IDR", "TLV9062IDR"


def measurements(exe, deadline, mpn, model, c):
    gain = 1 + c["rf_ohm"]/c["rg_ohm"]
    dc = [[x, x*gain] for x in (.1, .5, 1)]
    fc = 2e5 if mpn == BASE else 2e6
    return dc, [[10, gain], [fc/2, gain*.95], [fc, gain*.7]], []


class SubstitutionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "out"
        self.project = json.loads(EXAMPLE.read_bytes())
        for p in (patch.dict(os.environ, MULTISIM_MCP_ARTIFACT_EXPORT_DIR=tmp.name),
                  patch.object(ti, "solver", return_value=("fake", "47"))):
            p.start()
            self.addCleanup(p.stop)

    def run_project(self, callback=measurements):
        with patch.object(ti, "load_model", return_value="fixture"), patch.object(ti, "measure", callback):
            return sub.verify(self.project, str(self.out))

    def test_price_alone_does_not_win(self):
        source = deepcopy(self.project)
        result = self.run_project()
        self.assertEqual(source, self.project)
        self.assertEqual(result["baseline"]["failed"], ["bandwidth"])
        self.assertEqual(result["selected"]["mpn"], ALT)
        self.assertEqual(result["total"], "8.00")
        self.assertNotIn("dc", result["selected"])
        self.assertLess(len(json.dumps(result)), 1500)
        copy = json.loads(Path(result["project"]).read_bytes())
        self.assertEqual(copy["sourcing"]["items"][0]["mpn"], ALT)
        self.assertEqual(copy["sourcing"]["items"][0]["alternates"], [BASE])
        with self.assertRaises(FileExistsError):
            self.run_project()

    def test_feedback_repair_prefers_original_part(self):
        self.project["targets"]["min_bandwidth_hz"] = 50000
        self.project["circuit"]["rf_ohm"] = 27000
        self.project["rf_options_ohm"] = [30000]
        row = self.run_project()["selected"]
        self.assertEqual((row["mpn"], row["rf_ohm"]), (BASE, 30000))

    def test_no_candidate_fits_budget(self):
        self.project["sourcing"]["budget"] = "7.99"
        self.assertEqual(self.run_project()["verdict"], "rejected")
        self.assertFalse((self.out/"verified-project.json").exists())

    def test_unpriced_is_unresolved(self):
        del self.project["sourcing"]["quotes"][ALT]
        self.assertEqual(self.run_project()["verdict"], "unverified")
        self.assertFalse((self.out/"verified-project.json").exists())

    def test_same_shape_replay_drift(self):
        calls = []

        def drift(*args):
            calls.append(1)
            dc, ac, recovery = measurements(*args)
            if len(calls) == 5:
                dc[1][1] += .005
            return dc, ac, recovery

        self.assertEqual(self.run_project(drift)["reason"], "replay_drift")
        self.assertFalse((self.out/"verified-project.json").exists())

    def test_unverified_pin_map_blocks_solver(self):
        self.project["sourcing"]["items"][0]["pins"] = {"3": "1IN-"}
        self.assertEqual(self.run_project()["reason"], "source_pin_or_rating_check")

    def test_invalid_digest_and_control_input(self):
        (self.root/"tlv9002.lib").write_text(".control\nquit\n.endc")
        with patch.object(ti, "measure") as process:
            self.assertEqual(sub.verify(self.project, str(self.out), models=self.root)["reason"],
                             "model_digest_mismatch")
            process.assert_not_called()
        self.project["circuit"]["vdd_v"] = "5\n.control"
        with self.assertRaises(ValueError):
            self.run_project()

    def test_timeout_never_becomes_rejection(self):
        def timeout(*args):
            raise ti.Unverified("timeout")
        self.assertEqual(self.run_project(timeout)["verdict"], "unverified")
        with patch.object(ti, "_process", side_effect=subprocess.TimeoutExpired("ng", 2)):
            with self.assertRaisesRegex(ti.Unverified, "timeout"):
                ti._sweep("test", time.monotonic()+1, "R1 a 0 1k", "ac dec 1 10 100", "ac")

    def test_unresolved_band_edge_and_wrong_waveform(self):
        self.project["targets"]["min_bandwidth_hz"] = 1.5e6
        self.assertEqual(self.run_project()["verdict"], "unverified")
        with patch.object(ti, "_sweep", return_value=([[.1, 1]], False)):
            with self.assertRaisesRegex(ti.Unverified, "waveform_axis"):
                ti.measure(None, None, BASE, "fake", self.project["circuit"])

    def test_dual_terminal_order(self):
        deck = ti.fixture(self.project["circuit"], "TLV9002")
        self.assertIn("XU1A inp inv vp 0 out TLV9002", deck)
        self.assertIn("XU1B mid spare vp 0 spare TLV9002", deck)
        self.assertEqual(ti.PADS, (("3","2","8","4","1"), ("5","6","8","4","7")))

    def test_bounded_and_scoped(self):
        with self.assertRaises(ValueError):
            sub.verify(self.project, str(self.root.parent/"escape"))
        self.project["rf_options_ohm"] = [1e3]*4
        with self.assertRaises(ValueError):
            self.run_project()
        self.assertFalse(self.out.exists())


@unittest.skipUnless(os.getenv("MULTISIM_MCP_TI_MODELS") and os.getenv("MULTISIM_MCP_NGSPICE"),
                     "requires pinned local TI models and ngspice")
class ActualModels(unittest.TestCase):
    def test_real_ti_dc_ac_and_copy(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, MULTISIM_MCP_ARTIFACT_EXPORT_DIR=root):
            result = sub.verify(json.loads(EXAMPLE.read_bytes()), str(Path(root)/"verify"))
            self.assertTrue(result["success"], result)
            self.assertIn("bandwidth", result["baseline"]["failed"])
            self.assertGreater(result["selected"]["bandwidth_floor_hz"], 600000)
            self.assertEqual(result["selected"]["mpn"], ALT)
            evidence = json.loads((Path(root)/"verify/evidence.json").read_bytes())
            self.assertEqual(len(evidence["replay"]["dc"]), 41)
            self.assertEqual(len(evidence["replay"]["ac"]), 145)
