"""Keep MCP catalogs small without changing inputs, evidence or approval gates."""
from __future__ import annotations

import json
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch

from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, TextContent, Tool

from multisim_mcp import server
from multisim_mcp.dsh_schema import normalize_dsh_tool_schema
from multisim_mcp.tool_payloads import DESCRIPTIONS, compact_json_response, discovery_entry
from multisim_mcp.tool_profiles import ALL_TOOL_NAMES


class ToolPayloadTests(TestCase):
    def test_custom_labels_and_title_arguments_survive(self):
        schema = {
            "type": "object", "title": "Circuit parameters", "required": ["title"],
            "properties": {
                "title": {"type": "string", "title": "Title"},
                "input_hz": {"type": "number", "title": "Frequency (Hz)", "minimum": 0},
                "safety_limit": {"type": "integer", "title": "Safety Limit", "default": 5},
            },
        }
        source = Tool(name="custom", description="User-defined tool", inputSchema=schema)
        result = discovery_entry(source)
        self.assertEqual(result.description, source.description)
        self.assertEqual(result.input_schema["title"], "Circuit parameters")
        props = result.input_schema["properties"]
        self.assertEqual(props["input_hz"], schema["properties"]["input_hz"])
        self.assertEqual(props["title"], {"type": "string"})
        self.assertEqual(props["safety_limit"], {"type": "integer", "default": 5})
        self.assertIn("title", source.input_schema["properties"]["title"])

    def test_only_json_layout_changes(self):
        data = {"units": " 两 空格  \nV\u2028  with : separators", "rows": [[1e-30, -0.0, 1.02], []]}
        block = TextContent(type="text", text=json.dumps(data, indent=2, ensure_ascii=False))
        response = CallToolResult(content=[block], structuredContent=data, _meta={"evidence": True})
        result = compact_json_response(response)
        self.assertEqual(result.structured_content, data)
        self.assertEqual(result.meta, response.meta)
        self.assertEqual(json.loads(result.content[0].text), data)
        self.assertIn("-0.0", result.content[0].text)
        self.assertNotIn("\n", result.content[0].text)
        self.assertIn("\n", response.content[0].text)

    def test_error_and_mixed_content_are_not_rewritten(self):
        block = TextContent(type="text", text='{\n  "message": "stopped"\n}')
        for result in (CallToolResult(content=[block], isError=True),
                       CallToolResult(content=[block, block]),
                       CallToolResult(content=[TextContent(type="text", text="read\n  first")]),
                       CallToolResult(content=[]), object()):
            self.assertIs(compact_json_response(result), result)


class McpPayloadTests(IsolatedAsyncioTestCase):
    async def test_catalog_keeps_schema_contracts_and_shortens_long_descriptions(self):
        source = await MCPServer.list_tools(server.mcp)
        visible = {entry.name: entry for entry in await server.mcp.list_tools()}
        self.assertTrue(set(DESCRIPTIONS).issubset(ALL_TOOL_NAMES))
        for entry in source:
            if entry.name not in visible:
                continue
            with self.subTest(tool=entry.name):
                final = visible[entry.name]
                original = entry.model_dump()
                schema = normalize_dsh_tool_schema(entry.input_schema)
                if schema.get("title") == entry.name + "Arguments":
                    schema.pop("title")
                for key, value in schema["properties"].items():
                    if value.get("title") == key.replace("_", " ").title():
                        value.pop("title")
                self.assertEqual(final.input_schema, schema)
                if entry.name in DESCRIPTIONS:
                    self.assertLess(len(final.description), len(entry.description))
                    self.assertEqual(final.description, DESCRIPTIONS[entry.name])
                self.assertEqual(final.model_dump(), {
                    **original, "input_schema": schema, "description": final.description,
                })
        self.assertIn("unsafe_commands", DESCRIPTIONS["run_spice_netlist"])
        self.assertIn("Disabled by default", DESCRIPTIONS["do_command_line"])
        self.assertIn("compact=false", DESCRIPTIONS["run_transient"])
        self.assertIn("summary.unassessed", DESCRIPTIONS["compare_board_revisions"])
        for name in ("set_component_positions", "set_sheet_size"):
            self.assertIn("in place", DESCRIPTIONS[name])

    async def test_default_lookup_is_lossless_and_smaller_than_sdk_pretty_print(self):
        params = {"backend": "multisim", "part_number": "1N4001GP", "target_version": "14.3"}
        name = "lookup_component_mapping"
        old = await MCPServer.call_tool(server.mcp, name, params)
        new = await server.mcp.call_tool(name, params)
        self.assertFalse(new.is_error)
        self.assertEqual(new.structured_content, old.structured_content)
        self.assertEqual(json.loads(new.content[0].text), json.loads(old.content[0].text))
        self.assertNotIn("\n", new.content[0].text)
        self.assertLessEqual(len(new.content[0].text), len(old.content[0].text))

    async def test_explicit_full_data_and_unknown_tool_text_are_untouched(self):
        block = TextContent(type="text", text='{\n  "rows": [[1,2]]\n}')
        original = CallToolResult(content=[block])
        with patch.object(MCPServer, "call_tool", AsyncMock(return_value=original)):
            for name, params in (
                ("runtime_status", {"compact": False}), ("run_transient", {"compact": False}),
                ("generate_functional_board", {"include_aligned_frames": True}),
                ("get_output_data", {}), ("read_experiment_artifact", {}), ("third_party", {}),
            ):
                self.assertIs(await server.mcp.call_tool(name, params), original)
