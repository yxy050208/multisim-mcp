import asyncio
import json
import os
import sys
import unittest

from mcp import Client
from mcp.client.stdio import StdioServerParameters, get_default_environment, stdio_client
from multisim_mcp.connections import render_client_config
from multisim_mcp.platform_profiles import PLATFORM_PROFILES
from multisim_mcp.tool_discovery import DISCOVERY_ENV, PAGE_SIZE, START, ToolWindow, enabled
from multisim_mcp.tool_profiles import PROFILE_TOOL_NAMES


class ToolDiscoveryTest(unittest.TestCase):
    def test_all_eligible_tools_are_reachable_with_no_cross_profile_access(self):
        for names in PROFILE_TOOL_NAMES.values():
            for platform in (None, *PLATFORM_PROFILES.values()):
                allowed = names & platform.tools if platform else names
                window = ToolWindow(allowed, True)
                visible = set(window.visible)
                if window.active:
                    offset = 0
                    while offset is not None:
                        page = window.search("*", offset)
                        self.assertLessEqual(len(page["tools"]), PAGE_SIZE)
                        self.assertLessEqual(window.visible, allowed | START)
                        visible.update(window.visible)
                        offset = page["next_offset"]
                self.assertEqual(visible - {"discover_tools"}, allowed)

    def test_config_defaults_and_isolation(self):
        for flag in ("", "false", "0"):
            self.assertFalse(enabled(flag))
        with self.assertRaises(ValueError):
            enabled("typo")
        for host in ("workbuddy", "cc-switch", "grok-ui", "codex", "deepseek-harness"):
            self.assertNotIn(DISCOVERY_ENV, render_client_config(host))
            self.assertIn(DISCOVERY_ENV, render_client_config(host, on_demand=True))
        a, b = [ToolWindow(PLATFORM_PROFILES["multisim"].tools, True) for _ in range(2)]
        self.assertTrue(a.search("截图")["changed"])
        self.assertEqual(b.visible, START)
        self.assertFalse(a.search("not-a-real-tool")["changed"])
        self.assertFalse(a.search("get_circuit_image")["changed"])
        for args in (("x" * 101, 0), ("*", -1)):
            with self.assertRaises(ValueError):
                a.search(*args)


class DiscoveryStdioTest(unittest.IsolatedAsyncioTestCase):
    async def test_real_stdio_refresh_on_both_handshakes(self):
        for mode in ("legacy", "2026-07-28"):
            with self.subTest(mode=mode):
                spec = json.loads(render_client_config(
                    "generic", platform="multisim", on_demand=True, tool_profile="core"))
                env = get_default_environment()
                env.update(spec["env"])
                env["PYTHONPATH"] = os.pathsep.join(path for path in sys.path if path)
                params = StdioServerParameters(command=sys.executable, args=spec["args"], env=env)
                events = []

                async def on_message(message):
                    events.append(type(message).__name__)

                async with Client(stdio_client(params), mode=mode, read_timeout_seconds=20,
                                  message_handler=on_message) as client:
                    async def names():
                        return {tool.name for tool in (await client.list_tools()).tools}

                    self.assertEqual(await names(), START)
                    denied = await client.call_tool("connect", {})
                    self.assertTrue(denied.is_error)
                    if mode == "legacy":
                        self.assertTrue(client.server_capabilities.tools.list_changed)
                        response = await client.call_tool("discover_tools", {"query": "截图"})
                        self.assertIn("ToolListChangedNotification", events)
                    else:
                        async with client.listen(tools_list_changed=True) as subscription:
                            response = await client.call_tool("discover_tools", {"query": "截图"})
                            event = await asyncio.wait_for(anext(aiter(subscription)), timeout=5)
                            self.assertEqual(type(event).__name__, "ToolsListChanged")
                    self.assertFalse(response.is_error, response.content)
                    self.assertEqual(await names(), START | {"get_circuit_image"})
                    await client.call_tool("discover_tools", {"query": "仿真"})
                    active = await names()
                    self.assertIn("run_transient", active)
                    self.assertNotIn("get_circuit_image", active)
                    self.assertNotIn("run_spice_netlist", active)
                    missing = await client.call_tool("discover_tools", {"query": "export_kicad_schematic"})
                    self.assertFalse(missing.is_error)
                    self.assertEqual(await names(), active)
