"""Shared-rail and switched-capacitor acceptance, including fail-closed replay."""
from copy import deepcopy
import gzip
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from multisim_mcp import opamp_substitution, rail_sar as chain
from multisim_mcp.rail_sar_metrics import Trace, energy, measure

solver, ti = chain.solver, chain.ti
EXAMPLE = Path(__file__).resolve().parents[2] / "examples/rail-sar-v1.json"


def waveform(exe, deadline, project, models, preload, *, fine=False):
    start, end = solver.acquisition(project)
    rows = []
    for t in sorted({0, 1, 1.9, 2, 2.03, 2.25, 5, 9, 10.02, 10.04, 10.27, 15, 30,
                     start-.002, start, start+.01, end}):
        active = 2 < t <= 10.02
        rail = 3.3 - (.02 if project["regulator"].startswith("TLV755") else .002)*active
        h = (3.3 if preload == "high" else 0) if t <= start or not preload else 2.2
        rows.append([t, rail, 2.2, h, .01 if active else rail, .1 if active else 0,
                     3.3 if active else 0, 0])
    return rows


class RailTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "out"
        self.project = json.loads(EXAMPLE.read_bytes())
        guard = patch.dict(os.environ, MULTISIM_MCP_ARTIFACT_EXPORT_DIR=tmp.name)
        guard.start()
        self.addCleanup(guard.stop)

    def run_fixture(self, callback=waveform):
        with patch.object(ti, "solver", return_value=("fake", "47")), \
                patch.object(solver, "library", return_value="test"), \
                patch.object(ti, "load_model", return_value="test"), \
                patch.object(solver, "simulate", callback):
            return opamp_substitution.verify(self.project, str(self.out))

    def test_no_mutation_and_replay_from_single_choice(self):
        before = deepcopy(self.project)
        result = self.run_fixture()
        self.assertEqual(before, self.project)
        self.assertTrue(result["success"])
        self.assertFalse(result["purchase_approved"])
        self.assertEqual(result["evaluated"], 4)
        choice = json.loads(Path(result["project"]).read_bytes())
        self.assertEqual(choice["regulator"], before["alternatives"][0])
        self.assertEqual(choice["delay_us"], 15)
        self.assertEqual(choice["alternatives"], [])
        chain.validate(choice)
        with gzip.open(self.out/"traces.jsonl.gz") as f:
            self.assertEqual([json.loads(line)["fine"] for line in f], [False]*10+[True]*3)
        with self.assertRaises(FileExistsError):
            self.run_fixture()

    def test_rail_reference_can_fail_after_capacitor_settles(self):
        result = self.run_fixture()
        self.assertEqual(result["baseline"]["acquisition_lsb"], 0)
        self.assertGreater(result["baseline"]["code_shift_lsb"], 10)
        self.assertIn("code_shift_lsb", result["baseline"]["failed"])

    def test_strict_limits_reject(self):
        self.project["limits"]["max_droop_mv"] = .1
        self.assertEqual(self.run_fixture()["verdict"], "rejected")
        self.assertFalse((self.out/"verified-project.json").exists())

    def test_replay_drift_within_spec_still_blocks_copy(self):
        def changed(*args, **kwargs):
            rows = waveform(*args, **kwargs)
            if kwargs["fine"] and args[4] == "high":
                rows[4][1] -= .002
            return rows
        self.assertEqual(self.run_fixture(changed)["reason"], "replay_disagreement")
        self.assertFalse((self.out/"verified-project.json").exists())

    def test_timeout_is_not_a_failed_measurement(self):
        def expired(*args, **kwargs):
            raise ti.Unverified("timeout")
        result = self.run_fixture(expired)
        self.assertEqual((result["verdict"], result["reason"]), ("unverified", "timeout"))
        self.assertFalse((self.out/"verified-project.json").exists())

    def test_fields_bounds_and_directory(self):
        for patch_data in (dict(load_ohm=True), dict(input_v=float("nan")), dict(delay_options_us=[0]),
                           dict(regulator="TLV75533PDBVR\n.end"), dict(clock_khz=1),
                           dict(cout_uf="4.7"), dict(extra=1), dict(alternatives=[{}])):
            with self.assertRaises(ValueError):
                opamp_substitution.verify(dict(self.project, **patch_data), str(self.out))
        with self.assertRaises(ValueError):
            opamp_substitution.verify(self.project, str(self.root.parent))
        self.assertFalse(self.out.exists())

    def test_corrupt_or_missing_library(self):
        with self.assertRaisesRegex(ti.Unverified, "unavailable"):
            solver.library("CSD13380F3", self.root)
        with zipfile.ZipFile(self.root/"slpm241a.zip", "w") as z:
            z.writestr("CSD13380F3.LIB", ".SUBCKT CSD13380F3 1 2 3")
        with self.assertRaisesRegex(ti.Unverified, "digest"):
            solver.library("CSD13380F3", self.root)

    def test_invalid_trace_and_wrong_preload(self):
        rows = waveform(None, None, self.project, [], "low")
        for damaged in (rows[:-1], rows[:2]+rows[1:], rows[::-1], [[0, float("nan")]]):
            with self.assertRaises(ti.Unverified):
                solver.validate_trace(damaged, 30)
        with self.assertRaises(ti.Unverified):
            measure(self.project, Trace(rows), Trace(rows), "high")
        for row in rows:
            row[2] = 0
        with self.assertRaisesRegex(ti.Unverified, "driver_bias"):
            measure(self.project, Trace(rows), Trace(rows), "low")

    def test_energy_interpolates_both_edges_and_converts_units(self):
        trace = Trace([[0, 1, .004], [.2, 1, .004], [1, 1, .004]])
        self.assertAlmostEqual(energy(trace, .1, 1, 2), 1.)

    @unittest.skipUnless(all(os.getenv("MULTISIM_MCP_"+k) for k in
                             ("POWER_MODELS", "TI_MODELS", "NGSPICE")), "optional pinned TI models and ngspice")
    def test_real_rail_and_sar(self):
        result = opamp_substitution.verify(self.project, str(self.out), timeout=240)
        self.assertTrue(result["success"], result)
        self.assertEqual(result["evaluated"], 4)
        self.assertGreater(result["baseline"]["code_shift_lsb"], 5)
        self.assertLess(result["baseline"]["acquisition_lsb"], .5)
        self.assertEqual(result["selected"]["delay_us"], 15)
        self.assertEqual(result["selected"]["regulator"], "TLV73333PDBVR")
        self.assertGreater(result["selected"]["pin_kick_mv"], 30)
        self.assertLess(result["selected"]["code_shift_lsb"], .5)
        self.assertLess(len(json.dumps(result)), 1700)
