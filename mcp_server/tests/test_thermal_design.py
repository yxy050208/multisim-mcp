"""The DBV screen must not implicitly change a supply, load or calibration."""
from copy import deepcopy
import json
import os
import subprocess
from pathlib import Path
import runpy
import shutil
import tempfile
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

from multisim_mcp import thermal_design as th


class ThermalDesignTests(unittest.TestCase):
    def setUp(self):
        example = Path(__file__).resolve().parents[2]/"examples/rail-sar-thermal.json"
        self.project = json.loads(example.read_bytes())
        self.cfg = self.project["thermal"]
        self.report = {"trials": []}

    def test_thread_budget_is_local_to_rail_solver(self):
        from multisim_mcp import rail_sar_solver as solver

        def inspect(argv, cwd, **kwargs):
            self.assertIn("set num_threads=1", (cwd/"driver.cir").read_text())
            self.assertLessEqual(kwargs["timeout"], 40)
            self.assertEqual(kwargs["env"]["OMP_THREAD_LIMIT"], "1")
            self.assertEqual(kwargs["env"]["OMP_WAIT_POLICY"], "PASSIVE")
            self.assertEqual(os.environ["OMP_THREAD_LIMIT"], "8")
            raise subprocess.TimeoutExpired(argv, 1)

        with patch.dict(os.environ, OMP_THREAD_LIMIT="8"), patch.object(solver.ti, "remaining", return_value=80):
            with patch.object(subprocess, "run", side_effect=inspect):
                with self.assertRaisesRegex(th.Unverified, "timeout"):
                    solver._transient("ngspice", 80, "", solver.START_COLUMNS, .25, 2000)
            with patch.object(subprocess, "run") as run:
                solver.ti._process(["ngspice"], None, 10)
                self.assertIsNone(run.call_args.kwargs["env"])

    def test_heat_and_dropout_are_independent(self):
        th.power.validate(self.project)
        old = th.screen(self.project, [4.75, 5.25])
        self.assertEqual(old["failed"], ["thermal_margin"])
        new = th.screen(self.project, [4, 4.2])
        self.assertEqual(new["failed"], [])
        self.assertAlmostEqual(new["tj_c"], 96.74338, places=4)
        self.assertGreater(new["max_theta_c_w"], new["theta_c_w"])
        self.assertLess(old["max_ambient_c"], 35)
        self.assertEqual(th.screen(self.project, [3.6, 4])["failed"], ["headroom_mv"])

    def test_closed_schema(self):
        for change in [dict(theta_scale=.5), dict(max_ambient_c=59), dict(extra_load_ma=True),
                       dict(typo=1), dict(load_tolerance_pct=float("nan")),
                       *[dict(supply_options_v=x) for x in
                         ([[4, 4]], [[4.75, 5.25]], [[4, 6]], [[3]], [[4, 4.2]]*4, None)]]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                th.power.validate(dict(self.project, thermal=dict(self.cfg, **change)))
        for key in ("ramp_options_us", "cout_options_uf"):
            with self.assertRaises(ValueError):
                th.power.validate(dict(self.project, power=dict(self.project["power"], **{key: [30 if key.startswith("ramp") else 2]})))

    def search(self):
        return th.search(self.project, None, None, None, self.report, None)

    def test_fixed_supply_rejected_before_simulation(self):
        self.cfg["supply_options_v"] = []
        with patch.object(th.power, "search") as sim, self.assertRaisesRegex(th.Unverified, "no_feasible"):
            self.search()
        sim.assert_not_called()
        self.assertEqual(self.report["trials"][0]["failed"], ["thermal_margin"])

    def test_retry_then_lock_only_permitted_supply(self):
        self.cfg["supply_options_v"].append([4, 4.1])
        original = deepcopy(self.project)

        def simulate(project, exe, deadline, roots, checks, stream):
            th.power.validate(project)
            checks["replay"] = dict(failed=[], corners=[])
            return json.dumps(project)

        def stress(project, replay, exe, deadline, roots, stream, record):
            record["stress"] = [dict(inrush_ma=50, points=[dict(runs={"low": dict(held_v=1, rail_sample_v=3.3)})])]
            return project["power"]["supply_v"][1] == 4.2

        with patch.object(th.power, "search", simulate), patch.object(th, "_stress", stress):
            selected = json.loads(self.search())
        self.assertEqual(self.project, original)
        self.assertEqual(selected["thermal"]["supply_options_v"], [])
        self.assertEqual(selected["power"]["supply_v"], [4, 4.2])
        self.assertEqual(selected["calibration"], original["calibration"])
        self.assertEqual(self.report["trials"][2]["failed"], ["tolerance_stress"])

    def test_ambiguous_replay_never_recommends(self):
        with patch.object(th.power, "search", side_effect=th.Unverified("replay_disagreement")):
            with self.assertRaisesRegex(th.Unverified, "replay_disagreement"):
                self.search()
        self.assertNotIn("replay", self.report)

    def test_drift_at_nearest_transition_rejects(self):
        def point(value):
            return dict(runs={"high": dict(held_v=value, rail_sample_v=4096)}, input_v=value)

        replay = dict(corners=[dict(source_v=4., points=[point(.32), point(.499)])])
        sample = dict(held_v=1., rail_sample_v=3.3, power=dict(headroom_mv=300, peak_ldo_ma=100))
        result = dict(failed=[], runs={"low": sample})
        record = {}
        with patch.object(th.power, "_start", return_value=dict(failed=[])), \
                patch.object(th.rail, "evaluate", return_value=[result]) as sim:
            self.assertFalse(th._stress(self.project, replay, None, None, None, None, record))
        config = sim.call_args.args[0]
        self.assertEqual(config["input_v"], .499)
        self.assertEqual(config["cout_uf"], .8)
        self.assertEqual(record["stress"][0]["failed"], ["absolute_error"])

    def test_native_board_and_wrong_fet_land(self):
        from multisim_mcp.bridge_fabrication import inspect_fabrication

        tool = runpy.run_path(str(Path(__file__).resolve().parents[2]/"tools/verify_thermal_sar.py"))
        try:
            cli, version = tool["resolve_kicad_cli"]()
        except FileNotFoundError as exc:
            self.skipTest(str(exc))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root/"copy.json"
            target.write_text(json.dumps(self.project))
            with self.assertRaises(ValueError):
                tool["check_copy"](target)
            self.project["power"]["supply_v"] = self.cfg["supply_options_v"].pop()
            target.write_text(json.dumps(self.project))
            self.assertEqual(len(tool["check_copy"](target)), 64)
            project = root/"project"
            shutil.copytree(tool["EXAMPLES"]/"thermal-sar/project", project)
            parts, pins = tool["PARTS"], tool["IC"]
            result = tool["verify_board"](cli, tool["kicad_environment"](root, version), root,
                                          project/"rail.kicad_sch", project/"rail.kicad_pcb", parts, pins)
            self.assertEqual(result["pads"], 60)
            fab = root/"fabrication.xml"
            with self.assertRaisesRegex(ValueError, "terminal order"):
                inspect_fabrication(fab, parts, dict(pins, Q1=("D", "G", "S")))
            doc = ET.parse(fab)
            package, = [p for p in doc.iterfind(".//{*}Package") if p.get("name").startswith("F3_")]
            package.find("{*}Pin[@number='1']/{*}Location").set("y", "-0.175")
            doc.write(fab, encoding="utf8")
            with self.assertRaisesRegex(ValueError, "wrong pad position"):
                inspect_fabrication(fab, parts, pins)
