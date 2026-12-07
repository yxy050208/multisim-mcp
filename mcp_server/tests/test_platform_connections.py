"""Exercise each platform connection using the client configuration and MCP stdio."""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

from mcp import Client
from mcp.client.stdio import StdioServerParameters, get_default_environment, stdio_client

from multisim_mcp.backend_selection import EXPERIMENT_BACKEND_ENV, selected_experiment_backend
from multisim_mcp.cli import render_client_config
from multisim_mcp.conformance import load_ladder
from multisim_mcp.platform_profiles import PLATFORM_ENV, PLATFORM_PROFILES


class PlatformConnectionTest(unittest.IsolatedAsyncioTestCase):
    def test_complete_experiment_uses_the_selected_platform(self):
        for backend, other in (("ngspice", "multisim"), ("multisim", "ngspice")):
            self.assertEqual(selected_experiment_backend({
                PLATFORM_ENV: backend, EXPERIMENT_BACKEND_ENV: other,
            }), backend)
        self.assertEqual(selected_experiment_backend({EXPERIMENT_BACKEND_ENV: "ngspice"}), "ngspice")

    async def check_connection(self, platform):
        profile = PLATFORM_PROFILES[platform]
        env = get_default_environment()
        saved = os.environ.get("EDA_MCP_TEST_CONFIG")
        if saved:
            spec = json.loads(Path(saved).read_text(encoding="utf-8"))
            self.assertEqual(spec["env"][PLATFORM_ENV], platform)
        else:
            spec = json.loads(render_client_config("generic", platform=platform))
            env["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p)
            env.update({key: os.environ[key] for key in profile.runtime_variables if key in os.environ})
        env.update({key: os.environ[key] for key in ("DISPLAY", "XAUTHORITY", "LD_LIBRARY_PATH") if key in os.environ})
        env.update(spec["env"])
        params = StdioServerParameters(command=spec["command"], args=spec["args"], env=env)
        other = "multisim" if platform != "multisim" else "ngspice"
        with tempfile.TemporaryDirectory() as tmp:
            async with Client(stdio_client(params)) as session:
                tools = {tool.name: tool for tool in (await session.list_tools()).tools}
                self.assertEqual(set(tools), profile.tools)
                plan = await session.call_tool("design_bridge_preamplifier", {
                    "design": load_ladder().to_dict(), "positive_node": "n1", "negative_node": "n2",
                    "positive_v": 2.51, "negative_v": 2.5, "corner": "maximum",
                })
                self.assertFalse(plan.is_error, plan.content)
                preamp = plan.structured_content or json.loads(plan.content[0].text)
                self.assertEqual(preamp["selected"], preamp["error_budget"]["maximum"])
                self.assertEqual(preamp["design"]["components"][-1]["nodes"][:2], ["n1", "n2"])
                status = await session.call_tool("runtime_status", {"backend_requirements": {"backend_id": other}})
                self.assertFalse(status.is_error, status.content)
                result = status.structured_content or json.loads(status.content[0].text)
                self.assertEqual(result["platform"], platform)
                self.assertEqual([p["backend_id"] for p in result["eda_backends"]], [platform])
                self.assertIsNone(result["backend_selection"]["selected"])
                available = result["native_runtime"]["available"]
                self.assertIsInstance(available, bool)
                if saved:
                    self.assertTrue(available, result["native_runtime"])
                if "lookup_component_mapping" in tools:
                    wrong_part = await session.call_tool("lookup_component_mapping", {
                        "part_number": "74LS74N", "backend": other, "target_version": "14.3",
                    })
                    self.assertTrue(wrong_part.is_error)
                if platform == "kicad":
                    output = await session.call_tool("export_kicad_schematic", {
                        "design": load_ladder().to_dict(), "output_dir": str(Path(tmp) / "schematic"),
                        "verify": available, "render_pdf": False,
                    })
                    self.assertFalse(output.is_error, output.content)
                    data = output.structured_content or json.loads(output.content[0].text)
                    self.assertIs(data["payload"]["native_verified"], available)
                else:
                    schema = tools["run_spice_netlist"].input_schema["properties"]
                    self.assertEqual(schema["backend"]["default"], platform)
                    netlist = {"netlist": load_ladder().to_dict(), "commands": "op",
                               "output_dir": str(Path(tmp) / "op")}
                    rejected = await session.call_tool("run_spice_netlist", {**netlist, "backend": other})
                    self.assertTrue(rejected.is_error)
                    self.assertIn(f"This connection uses {platform}", rejected.content[0].text)
                    if available and platform in ("ngspice", "gnucap", "ltspice"):
                        output = await session.call_tool("run_spice_netlist", netlist)
                        self.assertFalse(output.is_error, output.content)
                        data = output.structured_content or json.loads(output.content[0].text)
                        self.assertEqual(data["backend_id"], platform)
                        self.assertTrue(data["success"])

    async def test_kicad(self):
        await self.check_connection("kicad")

    async def test_ngspice(self):
        await self.check_connection("ngspice")

    async def test_ltspice(self):
        await self.check_connection("ltspice")

    async def test_gnucap(self):
        await self.check_connection("gnucap")

    async def test_multisim(self):
        await self.check_connection("multisim")
