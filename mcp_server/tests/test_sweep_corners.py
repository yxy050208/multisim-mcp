"""Corner arithmetic, native supply validation and private replay boundaries."""
from __future__ import annotations

import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from xml.etree import ElementTree as ET

from multisim_mcp import server
from multisim_mcp.gain_acceptance import GainEvidenceError
from multisim_mcp.native_supply import configure_rails, read_supplies
from multisim_mcp.sweep_corners import plan_corners, select_candidate, summary, verify_cases
from multisim_mcp.sweep_acceptance import SweepGoal
from multisim_mcp.tool_discovery import ToolWindow
from tests.test_sweep_acceptance import NAMES, response
from tests.test_gain_acceptance import FakeWorker


RAILS = {"VCC": {"probe": "V(plus)", "values_v": [12, 13]},
         "VSS": {"probe": "V(minus)", "values_v": [-12, -13]}}


class CornerTest(unittest.TestCase):
    def test_synchronized_rails_with_full_tolerance_endpoints(self):
        p = plan_corners({"tolerances_pct": {"R1": 1, "R2": 5}, "supplies": RAILS}, NAMES)
        self.assertEqual(p.count, 15)
        self.assertEqual(p.rails[1], {"VCC": 13, "VSS": -13})
        self.assertEqual(p.offsets[0]["factors"], {"R1": 1, "R2": 1})
        self.assertEqual(p.offsets[2]["factors"], {"R1": .99, "R2": 1.05})

    def test_temperature_scales_each_tolerance_endpoint(self):
        p = plan_corners({"passive_tempco_ppm_c": {"C1": -200}, "tolerances_pct": {"C1": 2},
                          "passive_temperatures_c": [-25, 75]}, NAMES)
        self.assertEqual(p.count, 9)
        self.assertEqual(p.offsets[0]["passive_c"], 25)
        self.assertAlmostEqual(p.offsets[-1]["factors"]["C1"], 1.02*.99)

    def test_invalid_or_over_budget(self):
        for data in [{}, {"temperature_c": 55}, {"tolerances_pct": {"R1": 0}},
                     {"tolerances_pct": {"R1": math.inf}}, {"tolerances_pct": {"R1": True}},
                     {"passive_tempco_ppm_c": {"R1": 100}},
                     {"passive_temperatures_c": [25], "passive_tempco_ppm_c": {"R1": 100}},
                     {"supplies": dict(RAILS, VCC=dict(RAILS["VCC"], values_v=[10]))},
                     {"supplies": {"V1": dict(probe=NAMES[0], values_v=[2])}},
                     {"supplies": RAILS, "tolerances_pct": {"R1": 1, "R2": 1, "C1": 1}}]:
            with self.subTest(data=data), self.assertRaises(ValueError):
                plan_corners(data, NAMES, "R1", [20000])
        for part, values in [(None, [1]), ("R1", None), ("R1", []), ("R1", [1]*5)]:
            with self.assertRaises(ValueError):
                plan_corners({"supplies": RAILS}, NAMES, part, values)

    def test_worst_and_no_regression(self):
        def row(n, score):
            return {"case": n, "worst_ratio": score, "pass": score <= 1,
                    "checks": {"gain": {"pass": score <= 1, "error": score, "limit": 1,
                                        "value": 2, "target": 2}},
                    "offset_pct": {}, "passive_c": 25, "supply_v": {}}
        base = [row(0, .1), row(1, 4)]
        self.assertTrue(summary(base)["nominal_pass"])
        self.assertEqual(summary(base)["worst_case"], 1)
        self.assertFalse(summary(base)["pass"])
        self.assertIsNone(select_candidate(base, {12: [row(0, 1.1), row(1, .2)]}, 10))
        self.assertEqual(select_candidate(base, {11: [row(0, .9), row(1, .1)],
                                                12: [row(0, .1), row(1, .4)]}, 10), 12)
        with self.assertRaises(ValueError):
            verify_cases(base, base[:1])
        with self.assertRaises(ValueError):
            verify_cases(base, list(reversed(base)))

    def test_resolve_limits_only_with_direct_measurements(self):
        for kind, boundary, freq, passed in [
                ("lowpass", 105, 104.95, True), ("lowpass", 105, 105.1, False),
                ("highpass", 95, 94.99, False), ("highpass", 95, 95.05, True)]:
            with self.subTest(kind=kind, freq=freq):
                low = kind == "lowpass"
                mask = dict(response=kind, reference_hz=1 if low else 10000,
                            cutoff_hz=100, tolerance_pct=5)
                goal = SweepGoal(NAMES, 1, 10000, 100, 500, mask)
                def transfer(hz):
                    return 2/(1+1j*hz/freq) if low else 2/(1-1j*freq/hz)
                def probe(hz):
                    self.assertAlmostEqual(hz, boundary)
                    return {"gain": abs(transfer(hz)), "phase_deg": 0}
                result = goal.evaluate(response(transfer), edge_probe=probe)
                self.assertEqual(result["pass"], passed)
                self.assertEqual(len(result["edge_samples"]), 1)
                with self.assertRaises(GainEvidenceError):
                    goal.evaluate(response(transfer), edge_probe=lambda _: {"gain": 1000})

    def test_clean_sweep_needs_no_supplemental_call(self):
        goal = SweepGoal(NAMES, 1, 10000, 100, 500, {"points": [
            {"hz": 10, "gain": 2, "tolerance_pct": 1}]})
        self.assertTrue(goal.evaluate(response(lambda _: 2), edge_probe=self.fail)["pass"])

    def test_discovery(self):
        window = ToolWindow(server.PROFILE_TOOL_NAMES["full"], True)
        self.assertIn("run_ac_sweep", window.search("容差和温漂")["tools"])


class SupplyTest(unittest.TestCase):
    def test_scalar_dc_only(self):
        root = ET.fromstring("""<doc><CiComponent LocalName="&amp;ASCVCC">
          <strings><Item Value="&amp;ASCDC_POWER"/></strings>
          <CiaSpiceTmpltExprt String="&amp;ASCv%p %t1 %t2 DC 15"/>
          <CiaParamList><doubles><Item/><Item Value="15"/><Item/><Item Value="0"/><Item/><Item/></doubles>
          <parameters><Item/><Item Value="&amp;ASC15"/><Item/><Item/><Item/><Item/></parameters></CiaParamList>
          </CiComponent></doc>""")
        self.assertEqual(configure_rails(root, {"VCC": 12}), {"VCC": 15})
        self.assertEqual(root.find(".//CiaSpiceTmpltExprt").get("String"), "&ASCv%p %t1 %t2 DC 12")
        self.assertEqual(root.findall(".//doubles/Item")[1].get("Value"), "12")
        self.assertEqual(root.findall(".//parameters/Item")[1].get("Value"), "&ASC12")
        for change in ({"VCC": -12}, {"VSS": -12}):
            with self.assertRaises(GainEvidenceError):
                configure_rails(root, change)
        root.findall(".//doubles/Item")[1].set("Value", "9")
        with self.assertRaises(GainEvidenceError):
            configure_rails(root, {"VCC": 12})

    def test_dc_mismatch_and_incomplete_readback(self):
        client = MagicMock()
        name = "V(plus)"
        client.enum_outputs.return_value = [name]
        client.circuit_info.return_value = {"file": __file__, "state": 0}
        block = {"output": name, "rows": [[0], [15]], "sampled_points": 1, "n_points": 1}
        client.run_dc_operating_point.return_value = {
            "analysis": "dc", "ready": True, "requested_outputs": [name], "ready_outputs": [name],
            "results": {name: block}}
        def check():
            return read_supplies(client, Path(__file__), {"VCC": name}, {"VCC": 12}, 10)
        with self.assertRaises(GainEvidenceError):
            check()
        block["rows"][1] = [12]
        self.assertEqual(check(), {"VCC": 12})
        block["sampled_points"] = 0
        with self.assertRaises(GainEvidenceError):
            check()


class CornerWorker(FakeWorker):
    def call(self, target, action, *args, rpc_timeout, **kwargs):
        if action != "run_ac_sweep":
            return super().call(target, action, *args, rpc_timeout=rpc_timeout, **kwargs)
        self.calls.append(action)
        if self.fault == "timeout":
            raise TimeoutError()
        bad_corner = self.fault == "drift" and self.reopened and self.value > 1201
        return response(lambda f: (2 if bad_corner else self.value/400))


class NativeCornerTest(unittest.TestCase):
    def execute(self, fault=None, tuning=True, part="R1"):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        root = Path(d.name)
        src = root/"original.ms14"
        src.write_text("1600")
        out = root/"proof"
        workers = []
        def factory(**kwargs):
            w = CornerWorker(fault, len(workers) >= 2)
            workers.append(w)
            return w
        with patch("multisim_mcp.native_gain_task.MultisimWorkerProcess", factory), \
                patch.object(server, "_WINDOW", ToolWindow(server.PROFILE_TOOL_NAMES["full"], False)), \
                patch.object(server, "client") as current:
            result = server.run_ac_sweep(
                NAMES, start_frequency=1, stop_frequency=10000, output_dir=str(out),
                project_path=str(src), acceptance={"points": [{"hz": 100, "gain": 3, "tolerance_pct": 2}]},
                corners={"tolerances_pct": {part: 1}},
                **({"adjust_component": "R1", "candidate_values": [1200]} if tuning else {}))
            self.assertFalse(current.mock_calls)
        self.assertTrue(all(w.closed for w in workers))
        self.assertEqual(src.read_text(), "1600")
        self.assertFalse(list(out.glob("trial-*")))
        self.assertEqual((out/"candidate.ms14").exists(), "candidate" in result)
        if "candidate" in result:
            self.assertEqual(float((out/result["candidate"]).read_text()), 1200)
        self.assertEqual(json.loads((out/"evidence.json").read_bytes())["summary"], result)
        self.assertNotIn("curve", json.dumps(result))
        return result, workers

    def test_replay_entire_matrix_and_deliver_nominal(self):
        result, workers = self.execute()
        self.assertTrue(result["success"])
        self.assertEqual(result["sweeps"], 9)
        self.assertEqual(len(workers), 3)
        self.assertFalse(result["global_temperature_verified"])

    def test_off_nominal_replay_failure(self):
        result, _ = self.execute("drift")
        self.assertEqual(result["stage"], "reopen")
        self.assertEqual(result["verdict"], "unverified")

    def test_readonly_isolated_verification(self):
        result, workers = self.execute(tuning=False)
        self.assertEqual(result["verdict"], "fail")
        self.assertEqual(result["sweeps"], 3)
        self.assertNotIn("save_circuit", workers[0].calls)

    def test_missing_part_and_timeout(self):
        result, _ = self.execute(part="R9")
        self.assertEqual(result["reason"], "unknown_part")
        result, workers = self.execute("timeout")
        self.assertTrue(result["timed_out"])
        self.assertEqual(workers[0].calls.count("run_ac_sweep"), 1)
