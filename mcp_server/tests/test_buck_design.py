"""Fixed host power and post-layout evidence gates."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from multisim_mcp import buck_design as design
from multisim_mcp import opamp_substitution
from multisim_mcp.rail_sar_metrics import Trace

ROOT = Path(__file__).resolve().parents[2]


class BuckTests(unittest.TestCase):
    def setUp(self):
        self.project = json.loads((ROOT/"examples/rail-sar-buck.json").read_bytes())
        self.a = self.project["architecture"]
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, MULTISIM_MCP_ARTIFACT_EXPORT_DIR=str(self.root))
        env.start()
        self.addCleanup(env.stop)

    def test_host_and_frozen_calibration_are_required(self):
        design.validate(self.project)
        for block, field, value in [
                ("power", "supply_v", [4., 4.2]), ("thermal", "supply_options_v", [[4., 4.2]]),
                ("architecture", "filter_id", ["fast", "fast"]), ("architecture", "upper_ohm", [None]),
                ("architecture", "ldos", ["unqualified"]), ("architecture", "path_nh", float("nan")),
                ("architecture", "damping_ohm", [.001]), ("calibration", "correction", None),
                ("architecture", "path_mohm", True), ("architecture", "script", "invalid")]:
            bad = deepcopy(self.project)
            bad[block][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                opamp_substitution.verify(bad, str(self.root/"invalid"))
        self.assertEqual(list(self.root.iterdir()), [])

    def test_headroom_heat_and_efficiency(self):
        def check(upper):
            return design.screen(self.project, upper, "TLV73333PDBVR", .22, "fast")
        self.assertIn("headroom_mv", check(53600)["failed"])
        self.assertIn("thermal_margin", check(60400)["failed"])
        chosen = check(57600)
        self.assertEqual(chosen["failed"], [])
        self.assertAlmostEqual(chosen["stage"]["target_v"], 4.056)
        self.assertAlmostEqual(chosen["margin_c"], 15.301898, places=5)
        self.a["min_efficiency_pct"] = 50
        self.assertIn("thermal_margin", check(57600)["failed"])

    def test_budget_failure_keeps_source_unchanged(self):
        self.a["upper_ohm"] = [60400]
        original = deepcopy(self.project)
        out = self.root/"rejected"
        with patch.object(design.ti, "solver", return_value=("exe", "47")):
            result = opamp_substitution.verify(self.project, str(out))
        self.assertEqual(result["verdict"], "rejected")
        self.assertFalse((out/"candidate-project.json").exists())
        self.assertEqual(self.project, original)
        with self.assertRaises(FileExistsError):
            opamp_substitution.verify(self.project, str(out))

    def test_timeout_never_delivers_a_copy(self):
        out = self.root/"timeout"
        with patch.object(design.ti, "solver", side_effect=design.ti.Unverified("timeout")):
            result = design.verify(self.project, str(out))
        self.assertFalse(result["success"])
        self.assertEqual(result["reason"], "timeout")
        self.assertFalse(any(out.glob("*project.json")))

    def test_flat_switch_node_cannot_pass(self):
        c = dict(self.project, stage={"mhz": 2.25}, source_v=5.)
        rows = [[t]+[0.]*14 for t in (0., 9., 26., 30.)]
        for x in rows:
            x[9], x[11] = .11, 5.
        with self.assertRaisesRegex(design.ti.Unverified, "buck_trace"):
            design.buck.metrics(c, Trace(rows))

    def test_wrong_frequency_and_wrong_source_are_rejected(self):
        rows = []
        for i in range(301):
            row = [i/10]+[0.]*14
            row[9], row[11], row[12], row[14] = .1, 5., .11, float(i % 10 < 5)
            rows.append(row)
        trace = Trace(rows)
        c = dict(self.project, stage={"mhz": 1.}, source_v=5.)
        self.assertEqual(design.buck.metrics(c, trace)["peak_il_ma"], 110.)
        with self.assertRaisesRegex(design.ti.Unverified, "frequency"):
            design.buck.metrics(dict(c, stage={"mhz": 2.25}), trace)
        with self.assertRaisesRegex(design.ti.Unverified, "mismatch"):
            design.buck.metrics(dict(c, source_v=4.75), trace)

    def test_startup_failure_never_emits_verified_project(self):
        out = self.root/"partial"
        row = design.screen(self.project, 57600, "TLV73333PDBVR", .22, "fast")
        row.update(startup={"summary": {"failed": ["ready_us"]}}, rail_pp_mv=.3, intermediate_pp_mv=3.,
                   buck_pp_mv=4., boundary_lsb=.05, peak_il_ma=220., after_lsb=.46)
        with patch.object(design.ti, "solver", return_value=("exe", "47")), \
                patch.object(design, "search", return_value=(self.project, row)):
            verdict = design.verify(self.project, str(out))
        self.assertTrue((out/"candidate-project.json").exists())
        self.assertFalse((out/"verified-project.json").exists())
        self.assertEqual(verdict["verdict"], "partial")
        self.assertFalse(verdict["success"] or verdict["purchase_approved"])

    def test_ripple_and_adc_can_fail_independently(self):
        project = dict(self.project, input_v=.334443)
        for held, pp, reason in ((1659, 1., "rail_ripple"), (1660, .1, "absolute_error")):
            sample = dict(held_v=held*3.3/4096, rail_sample_v=3.3,
                          switching=dict(buck_pp_mv=4., intermediate_pp_mv=3., rail_pp_mv=pp, min_vin=4.,
                                         peak_il_ma=200., path_peak_mv=23.))
            row = dict(failed=[])
            design._record(row, dict(failed=[], runs={"low": sample}), project)
            self.assertEqual(row["failed"], [reason])

    def test_native_revision_and_broken_feed(self):
        with patch.object(sys, "path", [str(ROOT/"tools"), *sys.path]):
            import verify_buck_sar as board
        try:
            _, version = board.resolve_kicad_cli()
        except FileNotFoundError as exc:
            self.skipTest(str(exc))
        copy = deepcopy(self.project)
        copy["architecture"].update(upper_ohm=[57600], damping_ohm=[.22],
                                    ldos=["TLV73333PDBVR"], filter_id=["fast"])
        out = self.root/"revision"
        major = int(version.split(".")[0])
        result = board.prepare(self.project, copy, out, [major])
        old, new = result["before"]["feed"], result["after"]["feed"]
        self.assertEqual(old["length_mm"], new["length_mm"])
        self.assertLess(new["path_mohm"], old["path_mohm"])
        self.assertLess(new["path_nh"], old["path_nh"])
        self.assertEqual(result["after"]["pads"], 81)
        self.assertEqual(json.loads((out/"after/input.json").read_bytes())["architecture"]["path_nh"],
                         new["path_nh"])
        doc = ET.parse(out/f"after/kicad{major}/fabrication.xml")
        line = doc.find(".//{*}Set[@net='vin']/{*}Features/{*}UserSpecial/{*}Line")
        line.set("startX", "42")
        wrong = self.root/"broken.xml"
        doc.write(wrong)
        with self.assertRaises(ValueError):
            board.feed(wrong)
