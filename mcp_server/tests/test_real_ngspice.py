"""Real open-backend smoke tests; skipped when ngspice is not installed."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import multisim_mcp
from multisim_mcp import server
from multisim_mcp.backend_selection import EXPERIMENT_BACKEND_ENV
from multisim_mcp.conformance import ABS_TOL_V, VOLTAGES, load_ladder
from multisim_mcp.conformance.native import read_op
from multisim_mcp.eda_backend import SimulationRequest
from multisim_mcp.ngspice_backend import NgspiceBackend, resolve_ngspice_executable
from multisim_mcp.spice_adapter import circuit_design_from_spice
from multisim_mcp.spice_raw import parse_raw
from multisim_mcp.virtual_instruments import logic_analyzer


NGSPICE_AVAILABLE = resolve_ngspice_executable(required=False) is not None
NETLIST = """V1 in 0 PULSE(0 5 0 1n 1n 5u 10u)
R1 in out 1k
C1 out 0 1u
.end
"""


@unittest.skipUnless(NGSPICE_AVAILABLE, "ngspice is not installed")
class RealNgspiceTest(unittest.TestCase):
    def test_course_demo_cli_writes_verified_waveform_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "course"
            result = subprocess.run(
                [sys.executable, "-X", "utf8", "-m", "multisim_mcp", "course-demo",
                 "--output", str(output), "--run", "--json"],
                cwd=Path(multisim_mcp.__file__).resolve().parents[1],
                env={**os.environ, EXPERIMENT_BACKEND_ENV: "ngspice"},
                capture_output=True, timeout=150,
            )
            self.assertEqual(result.returncode, 0, (result.stderr, result.stdout[-2000:]))
            experiment = json.loads(result.stdout)["experiment"]
            self.assertEqual(experiment["verification"]["counts"], {"pass": 12, "fail": 0, "unverified": 0})
            verification = Path(experiment["verification_path"]).read_bytes()
            evidence = json.loads((output / "course-experiment-evidence.json").read_bytes())
            self.assertEqual(evidence["backend_id"], "ngspice")
            self.assertEqual(evidence["artifact_sha256"], hashlib.sha256(verification).hexdigest())
            self.assertTrue(evidence["integrity"]["matches_manifest"])

    def test_template_free_operating_point_in_a_fresh_interpreter(self) -> None:
        program = r"""
import sys
from multisim_mcp.eda_backend import SimulationRequest
from multisim_mcp.ngspice_backend import NgspiceBackend
from multisim_mcp.spice_adapter import circuit_design_from_spice

design = circuit_design_from_spice("V1 in GND 5\nR1 in out\n+ 2k\nR2 out GND 3k\n.end")
execution = NgspiceBackend().simulate(SimulationRequest(
    design=design, commands="op", output_directory=sys.argv[1],
))
assert execution.success, execution.to_dict()
native_modules = {"schematic_builder", "multisim_templates", "native_xml", "orthogonal_routing"}
loaded = {name for name in native_modules if "multisim_mcp." + name in sys.modules}
assert not loaded, loaded
"""
        package_root = Path(multisim_mcp.__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp) / "templates"
            pack.mkdir()
            output = Path(tmp) / "results"
            env = dict(os.environ, MULTISIM_MCP_TEMPLATE_DIR=str(pack), MULTISIM_MCP_TEMPLATE_ONLY="1")
            subprocess.run(
                [sys.executable, "-c", program, str(output)],
                cwd=package_root, env=env, check=True, timeout=45,
            )
            raw = parse_raw(str(output / "result.raw"))
            index = [name.lower() for name in raw["columns"]].index("v(out)")
            self.assertAlmostEqual(raw["rows"][0][index], 3.0, places=5)

    def test_two_level_18_port_ladder_via_public_tools(self) -> None:
        import re
        banner = NgspiceBackend().probe_runtime()["version"]
        version = re.search(r"(?i)ngspice[- ]+(\d+(?:\.\d+)*)", banner).group(1)
        status = server.runtime_status(backend_requirements={
            "backend_id": "ngspice", "operation": "simulate", "analysis": "op",
            "engine_version": version, "design_schema_version": 2,
            "required_features": ["hierarchical-simulation"],
        })
        self.assertEqual(status["backend_selection"]["selected"]["backend_id"], "ngspice")
        with tempfile.TemporaryDirectory() as tmp:
            result = server.run_spice_netlist(load_ladder().to_dict(), "op", output_dir=tmp, backend="ngspice", engine_version=version)
            self.assertTrue(result["success"], result)
            voltages = read_op(Path(result["raw"]))["voltages"]
            self.assertEqual(voltages.keys(), VOLTAGES.keys())
            for node, value in VOLTAGES.items():
                self.assertAlmostEqual(voltages[node]["value"], value, delta=ABS_TOL_V, msg=node)
            print(f"ngspice {version}: all 33 ladder node voltages verified")

    def test_real_backend_emits_parseable_bounded_artifacts(self) -> None:
        backend = NgspiceBackend()
        probe = backend.probe_runtime()
        self.assertTrue(probe["available"], probe)
        design = circuit_design_from_spice(NETLIST, title="Real ngspice RC")
        with tempfile.TemporaryDirectory() as tmp:
            result = backend.simulate(
                SimulationRequest(
                    design=design,
                    commands="tran 1u 20u",
                    output_directory=tmp,
                    max_points=12,
                )
            )
            self.assertTrue(result.success, result.to_dict())
            parsed = parse_raw(str(Path(tmp) / "result.raw"))
            self.assertLessEqual(parsed["n_points"], 12)
            self.assertIn("v(out)", {name.casefold() for name in parsed["columns"]})
            self.assertTrue((Path(tmp) / "data.csv").is_file())

    def test_real_complete_pipeline_produces_open_experiment_package(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {EXPERIMENT_BACKEND_ENV: "ngspice"}
        ):
            output = Path(tmp) / "complete"
            result = server._run_circuit_experiment_transaction(
                NETLIST,
                "tran 1u 20u",
                str(output),
                title="Real ngspice complete experiment",
                max_points=20,
            )
            self.assertTrue(result["success"])
            self.assertEqual(result["backend_id"], "ngspice")
            self.assertTrue((output / "schematic.svg").is_file())
            self.assertTrue((output / "report.zh-CN.pdf").is_file())
            self.assertFalse((output / "circuit.ms14").exists())

    def test_real_behavioral_reference_observes_complementary_dff_outputs(self) -> None:
        native = """\
VCC vcc 0 5
VD d 0 PULSE(0 5 0 1n 1n 50u 100u)
VPR pr 0 5
VCLR clr 0 5
VCLK clk 0 PULSE(0 5 0 1n 1n 5u 10u)
XU1 d pr clr clk q nq 0 vcc 7474N
.end
"""
        with tempfile.TemporaryDirectory() as tmp:
            result = server.run_behavioral_reference(
                native,
                "tran 100n 100u",
                output_dir=tmp,
                max_points=512,
            )
            self.assertTrue(result["success"], result)
            self.assertEqual(result["backend_id"], "ngspice")
            self.assertEqual(result["output_dir"], str(Path(tmp).resolve()))
            self.assertLessEqual(result["n_points"], 512)
            columns = {name.casefold() for name in result["columns"]}
            self.assertIn("v(q)", columns)
            self.assertIn("v(nq)", columns)
            observation = result["digital_observation"]
            self.assertEqual(observation["overall_status"], "complete")
            self.assertGreaterEqual(observation["counts"]["observed"], 2)
            parsed = parse_raw(result["raw"])
            logic = logic_analyzer(parsed, ["v(d)", "v(clk)", "v(q)", "v(nq)"])
            summaries = {item["signal"]: item for item in logic["signals"]}
            self.assertGreaterEqual(summaries["v(q)"]["rising_edges"], 1)
            self.assertGreaterEqual(summaries["v(q)"]["falling_edges"], 1)
            self.assertEqual(summaries["v(q)"]["initial"], 0)
            self.assertEqual(summaries["v(nq)"]["initial"], 1)


if __name__ == "__main__":
    unittest.main()
