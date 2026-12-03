"""GNUCAP's native table, public selection and linear operating-point contract."""

from dataclasses import replace
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from multisim_mcp.conformance.native import read_op
from multisim_mcp.eda_backend import BackendCompatibilityRequest, SimulationRequest
from multisim_mcp.eda_core import CircuitComponent, CircuitDesign, CircuitModule
from multisim_mcp.gnucap_backend import GnucapBackend, read_gnucap_op
from multisim_mcp.spice_raw import parse_raw


BANNER = "main version: master 2017.10.03\n"
TITLE = "Multisim MCP GNUCAP DC operating point\n"
TABLE = "# v(P) v(n)\n 27.  1.25Meg  -3.2m\n"


class GnucapContractTest(unittest.TestCase):
    def test_native_units_version_and_result_width(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "native.txt"
            path.write_text(BANNER + TITLE + TABLE, encoding="utf-8")
            raw = read_gnucap_op(path)
            self.assertEqual(raw["columns"], ["v(p)", "v(n)"])
            self.assertEqual(raw["rows"], [[1.25e6, -0.0032]])
            with self.assertRaisesRegex(ValueError, "version"):
                read_op(path, gnucap_version="0.0")
            for data in (TABLE.replace("v(n)", "v(p)"), TABLE.replace("v(P)", "i(P)"),
                         TABLE.replace("-3.2m", "NaN"), TABLE.replace("-3.2m", ""),
                         TABLE + "27. 1 2\n", "singular matrix\n" + TABLE):
                path.write_text(BANNER + TITLE + data, encoding="utf-8")
                with self.subTest(data=data), self.assertRaises(ValueError):
                    read_gnucap_op(path)

    def test_qualified_selection_and_legacy_defaults(self):
        from multisim_mcp.server import _eda_application_service
        service = _eda_application_service()
        self.assertIn("gnucap", service.backend_ids())
        op = BackendCompatibilityRequest(operation="simulate", analysis="op", design_schema_version=2)
        self.assertEqual(service.negotiate(op).backend_id, "multisim")
        self.assertEqual(service.negotiate(replace(op, required_platform="linux")).backend_id, "ngspice")
        with patch.object(GnucapBackend, "probe_version", return_value="2017.10.03"):
            explicit = replace(op, backend_id="gnucap", engine_version="2017.10.03")
            self.assertEqual(service.negotiate(explicit).backend_id, "gnucap")
            rejected = service.check_compatibility("gnucap", replace(explicit, analysis="tran"))
            self.assertEqual([item.code for item in rejected], ["analysis-unsupported"])
            self.assertEqual(service.compatible_backends(replace(explicit, engine_version="0.0")), ())

    def test_unsupported_designs_and_commands_do_not_start_solver(self):
        c = CircuitComponent
        base = CircuitDesign("simple", "simple", (c("V1", "V", ("v", "0"), value="1"),))
        unused = CircuitModule("grounded", ("p",), (c("R1", "R", ("p", "0"), value="1k"),))
        floating = replace(base, schema_version=2, modules=(unused,), nets=(),
                           components=(c("R1", "R", ("a", "b"), value="10"),))
        wrong = [replace(base, source_netlist="V1 v 0 1\n.end"), floating,
                 replace(base, components=(c("V1", "I", ("v", "0"), value="1"),)),
                 replace(base, components=(c("V1", "V", ("v", "0"), value="1e999"),)),
                 replace(base, components=(c("D1", "D", ("v", "0"), model="vendor"),))]
        backend = GnucapBackend()
        with patch("subprocess.run") as process:
            for design in wrong:
                with self.subTest(design=design):
                    self.assertEqual(backend.validate_design(design)[0].code, "gnucap-design-unsupported")
                    with self.assertRaises(ValueError):
                        backend.simulate(SimulationRequest(design, "op"))
            for cmd in ("tran 1u 1m", "op\nop"):
                with self.assertRaisesRegex(ValueError, "single op"):
                    backend.simulate(SimulationRequest(base, cmd))
            process.assert_not_called()

    def test_retries_keep_distinct_artifacts_and_handle_native_failure(self):
        c = CircuitComponent
        design = CircuitDesign("probe", "Two probes", (c("V1", "V", ("p", "0"), value="1"),
                                                      c("V2", "V", ("n", "0"), value="2")))
        good = subprocess.CompletedProcess([], 0, (BANNER + TITLE + TABLE).encode(), b"")
        bad = subprocess.CompletedProcess([], 0, (BANNER + TITLE + "no operating point").encode(), b"")
        backend = GnucapBackend()
        with tempfile.TemporaryDirectory() as tmp, patch.object(backend, "_executable", return_value="gnucap"), \
                patch("subprocess.run", side_effect=[good, bad, subprocess.TimeoutExpired("gnucap", 1)]):
            request = SimulationRequest(design, "op", output_directory=tmp)
            first = backend.simulate(request)
            self.assertTrue(first.success)
            first_raw = Path(first.payload["compatibility_result"]["raw"])
            original = first_raw.read_bytes()
            for _ in range(2):
                result = backend.simulate(request)
                self.assertFalse(result.success)
                self.assertEqual(result.diagnostics[0].code, "gnucap-op-failed")
                self.assertIsNone(result.payload["compatibility_result"]["raw"])
                self.assertNotEqual(result.artifacts.artifact_set_id, first.artifacts.artifact_set_id)
            self.assertEqual(first_raw.read_bytes(), original)

    @unittest.skipUnless(GnucapBackend().probe_version(), "GNUCAP native runtime is unavailable")
    def test_real_controlled_sources_and_passives_at_dc(self):
        from multisim_mcp.server import run_spice_netlist
        c = CircuitComponent
        design = CircuitDesign("linear", "Linear devices at DC", (
            c("V1", "V", ("inp", "0"), value="2"), c("L1", "L", ("inp", "coil"), value="1m"),
            c("R1", "R", ("coil", "0"), value="1k"), c("C1", "C", ("coil", "0"), value="100n"),
            c("E1", "E", ("amp", "0", "inp", "0"), value="3"), c("R2", "R", ("amp", "0"), value="1k"),
            c("G1", "G", ("0", "sum", "inp", "0"), value="1m"), c("I1", "I", ("0", "sum"), value="1m"),
            c("R3", "R", ("sum", "0"), value="1k"),
        ))
        with tempfile.TemporaryDirectory() as tmp:
            result = run_spice_netlist(design.to_dict(), "op", tmp, backend="gnucap",
                                       engine_version=GnucapBackend().probe_version())
            self.assertTrue(result["success"], result)
            raw = parse_raw(result["raw"])
            volts = dict(zip(raw["columns"], raw["rows"][0]))
            for node, expected in (("inp", 2), ("coil", 2), ("amp", 6), ("sum", 3)):
                self.assertAlmostEqual(volts[f"v({node})"], expected, delta=5e-6)
            self.assertEqual(read_gnucap_op(Path(result["native_output"]))["rows"], raw["rows"])
