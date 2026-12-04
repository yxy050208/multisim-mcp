"""Validate linear-only LTspice inputs and native AC results through the public MCP API."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from multisim_mcp.eda_backend import SimulationRequest
from multisim_mcp.eda_core import CircuitComponent, CircuitDesign
from multisim_mcp.ltspice_backend import LtspiceBackend, analysis_command, check_sweep
from multisim_mcp.spice_raw import parse_raw


def filter_design():
    c = CircuitComponent
    return CircuitDesign("filter", "AC filter", (c("V1", "V", ("in", "0"), model="DC 1 AC 1"),
        c("R1", "R", ("in", "out"), value="1k"), c("C1", "C", ("out", "0"), value="100n")))


class LtspiceTest(unittest.TestCase):
    def test_finite_bounded_command_and_structured_design(self):
        design, backend = filter_design(), LtspiceBackend()
        self.assertEqual(backend.validate_design(design), ())
        self.assertEqual(analysis_command(design, "DC V1 1 -1 -.25"), "dc V1 1 -1 -.25")
        with patch("subprocess.run") as process:
            for text in ("op\nop", "ac dec 10 10 0", "dc V1 0 1 -1", "dc R1 0 1 .1", "ac lin 999999 10 100",
                         "ac dec 10 1 1e999", "dc V1 0 1 1e-50", "tran 1n 100n", "op extra"):
                with self.subTest(text=text), self.assertRaises(ValueError):
                    backend.simulate(SimulationRequest(design, text))
            for bad in (replace(design, source_netlist="R1 x 0 1k\n.end"),
                        replace(design, components=(replace(design.components[0], model="DC 1 AC 1\n.end"),))):
                self.assertTrue(backend.validate_design(bad))
            process.assert_not_called()

    def test_truncated_axis_and_unicode_raw(self):
        data = {"header": {"plotname": "DC transfer characteristic"}, "rows": [[0.], [.25], [.5]],
                "value_representation": "real"}
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            check_sweep("dc V1 0 1 .25", data)
        sample = ("Title: filter\nPlotname: Operating Point\nFlags: real\nNo. Variables: 1\nNo. Points: 1\n"
                  "Variables:\n0 V(out) voltage\nValues:\n0 1.25\n")
        with TemporaryDirectory() as tmp:
            raw = Path(tmp)/"native.raw"
            for encoding in ("ascii", "utf-8-sig", "utf-16", "utf-16le"):
                raw.write_bytes(sample.encode(encoding))
                self.assertEqual(parse_raw(str(raw))["rows"], [[1.25]])

    def test_native_failures_preserve_separate_run_directories(self):
        backend = LtspiceBackend()
        with TemporaryDirectory() as tmp, patch("multisim_mcp.ltspice_backend.executable", return_value="test.exe"), \
                patch("multisim_mcp.ltspice_backend.run_native", side_effect=ValueError("incomplete raw")):
            request = SimulationRequest(filter_design(), "op", output_directory=tmp)
            a, b = [backend.simulate(request) for _ in range(2)]
            self.assertNotEqual(a.artifacts.artifact_set_id, b.artifacts.artifact_set_id)
            self.assertFalse(a.success)
            self.assertTrue(Path(a.payload["compatibility_result"]["netlist"]).exists())
            self.assertIsNone(a.payload["compatibility_result"]["raw"])

    def test_native_ac_preserves_phase_when_decimating(self):
        version = LtspiceBackend().probe_version()
        if not version:
            self.skipTest("LTspice native runtime is unavailable")
        from multisim_mcp.server import run_spice_netlist
        with TemporaryDirectory() as tmp:
            res = run_spice_netlist(filter_design().to_dict(), "ac dec 20 10 100k", tmp, max_points=3,
                                    backend="ltspice", engine_version=version)
            self.assertTrue(res["success"], res)
            self.assertEqual((res["point_count"], res["n_points"]), (81, 3))
            j = [n.lower() for n in res["columns"]].index("v(out)")
            self.assertAlmostEqual(res["phase_rows"][1][j], -32.1419076, places=5)
            self.assertEqual(res["real_rows"][1][j], parse_raw(res["raw"])["real_rows"][40][j])
