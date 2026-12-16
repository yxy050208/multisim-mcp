"""C8 board, native model binding and independent SAR checks."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from multisim_mcp import opamp_substitution, rail_c8 as board, sar_quiet as adc

ROOT = Path(__file__).resolve().parents[2]


class ReferenceTests(unittest.TestCase):
    def test_dispatch_and_fixed_input(self):
        for check in ("pdn", "adc", "stress", "supply"):
            project = json.loads((ROOT/f"examples/rail-sar-c8-{check}.json").read_bytes())
            self.assertEqual(project, dict(board.FIXED, check=check))
            with patch.object(board, "verify", return_value=check):
                self.assertEqual(opamp_substitution.verify(project, ""), check)
            for extra in (dict(index=True), dict(index=8), dict(check="impedance"),
                          dict(revision="C7"), dict(reference="test"), dict(cshunt=1)):
                with self.assertRaises(ValueError):
                    board.verify(dict(project, **extra), "")

    def test_split_rail(self):
        for pitch, mesh in board.geometry().items():
            self.assertEqual(mesh["revision"], "C8")
            self.assertEqual(mesh["mesh"]["pitch_mm"], int(pitch))
            for name in ("C4.2", "U2.8"):
                self.assertEqual(mesh["pins"][name]["net"], "vref")
                self.assertNotIn("node", mesh["pins"][name])
            for name in ("C21.1", "U1.8", "R7.1"):
                self.assertEqual(mesh["pins"][name]["net"], "v3v3")
            self.assertEqual(len(mesh["reference"]), 6)
            self.assertTrue(all(x["nh"] > 0 and x["mohm"] > 0 for x in mesh["reference"]))
        with patch.object(board, "GEOMETRY", "bad"), self.assertRaises(board.Unverified):
            board.geometry()

    def test_local_model_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp)/"LTspice.exe"
            with self.assertRaisesRegex(board.Unverified, "missing_adr4533"):
                board.reference_model(exe)
            with zipfile.ZipFile(exe.parent/"lib.zip", "w") as archive:
                archive.writestr("lib/sub/ADR4533.sub", "a different revision")
            with self.assertRaisesRegex(board.Unverified, "adr4533_changed"):
                board.reference_model(exe)

    def test_rejection_survives_timeout(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, MULTISIM_MCP_ARTIFACT_EXPORT_DIR=tmp):
            with patch.object(board.prior.u, "load"), patch.object(board.c.plane, "libraries"), patch.object(
                    board, "job_net"), patch.object(board, "solve_options", return_value={}), patch.object(
                    board.c.plane, "solve", side_effect=[[], board.Unverified("timeout")]), patch.object(
                    board, "assess", return_value=dict(failed=["reference_ready_us"])):
                result = board.verify(dict(board.FIXED, check="pdn"), str(Path(tmp)/"test"))
            self.assertEqual(result["verdict"], "rejected")
            self.assertEqual(result["failed"], ["reference_ready_us"])
            self.assertTrue(result["incomplete"])
            self.assertEqual(result["completed"], 1)

    def test_guard_includes_track_and_last_bit(self):
        self.assertEqual(adc.window(605.), (603.125, 620.))
        self.assertTrue(adc.allowed(605.))
        for t in (606., 620., 634., 636., 636.875):
            self.assertFalse(adc.allowed(t))
        self.assertTrue(adc.allowed(637.))
        windows = adc.sequence([[580., 3.3], [650., 3.3]])
        self.assertEqual(adc.select(windows)["aperture_us"], 585.)
        for x in windows[:3]:
            x["span_v"] = adc.SPAN_V*1.01
        with self.assertRaisesRegex(board.Unverified, "no_quiet_window"):
            adc.select(windows)
        with self.assertRaises(board.Unverified):
            adc.select(windows[:-1])

    def test_reference_spike_between_decisions(self):
        windows = adc.sequence([[580., 3.3], [585.9, 3.3], [586., 3.301], [586.1, 3.3], [650., 3.3]])
        self.assertEqual(windows[0]["references_v"], [3.3]*12)
        self.assertAlmostEqual(windows[0]["span_v"], .001)
        self.assertEqual(adc.select(windows)["aperture_us"], 595.)
        for rows in ([[580., 3.3], [648., 3.3]], [[580., 3.3], [580., 3.3], [650., 3.3]]):
            with self.assertRaises(board.Unverified):
                adc.sequence(rows)

    def test_independent_levels(self):
        old = adc.adc.base
        self.assertFalse(set(adc.NEW).intersection(old.ANCHORS+old.BLIND+old.HOLDOUT+adc.adc.FRESH))
        self.assertEqual(len(set(adc.NEW)), 8)
        with self.assertRaisesRegex(board.Unverified, "independent_grid"):
            adc.independent([{"independent": []}])

    def test_supply_bound_to_corners(self):
        meta = board.metadata("supply")
        self.assertNotIn("ibis_sha256", meta)
        self.assertEqual(meta["columns"][3], "ldo_output_a")
        cases = [dict(volts=v, temperature_c=t, skew=s, mode="supply", ready_us=470,
                      inrush_ma=250, reference_ready_us=402, margin_c=20,
                      efficiency_pct=70, failed=[]) for (v, t, s), *_ in board.SUPPLY]
        metrics = board.summarize(board.SUPPLY, cases)
        self.assertEqual(metrics["max_reference_ready_us"], 402)
        for bad in (cases[::-1], cases[1:]):
            with self.assertRaises(board.Unverified):
                board.summarize(board.SUPPLY, bad)
        with patch.object(board.c.drive, "operating_point", return_value={"failed": []}):
            with self.assertRaisesRegex(board.Unverified, "precharged"):
                board.assess(board.SUPPLY[0], [[0., 3.3]])

    def test_native_board(self):
        from multisim_mcp.kicad_backend import resolve_kicad_cli
        with patch.object(sys, "path", [str(ROOT/"tools"), *sys.path]):
            import verify_c8_sar as fixture
        try:
            _, version = resolve_kicad_cli()
        except FileNotFoundError as exc:
            self.skipTest(str(exc))
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)/"c8"
            report = fixture.review(dest, [int(version.split(".")[0])])
            self.assertEqual((report["components"], report["pads"], report["nets"]), (48, 142, 38))
            self.assertFalse(report["purchase_approved"])
            with self.assertRaises(FileExistsError):
                fixture.review(dest, [9])
