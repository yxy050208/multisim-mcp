"""Check an installed candidate through saved 1.3.1 and platform-specific stdio entries."""

from __future__ import annotations

import argparse
import asyncio
import json
from importlib.metadata import version
from pathlib import Path
import sys

from mcp import Client
from mcp.client.stdio import StdioServerParameters, stdio_client
from multisim_mcp import __version__
from multisim_mcp.platform_profiles import PLATFORM_ENV, PLATFORM_PROFILES
from multisim_mcp.tool_profiles import ALL_TOOL_NAMES


async def check_entry(spec: dict, platform: str | None, expected_version: str) -> None:
    assert spec.get("env", {}).get(PLATFORM_ENV) == platform
    params = StdioServerParameters(**spec)
    expected_tools = PLATFORM_PROFILES[platform].tools if platform == "lceda-pro" else ALL_TOOL_NAMES
    for mode, protocol in (("auto", "2026-07-28"), ("legacy", "2025-11-25")):
        async with Client(stdio_client(params), mode=mode) as client:
            assert client.protocol_version == protocol, client.protocol_version
            tools = (await client.list_tools()).tools
            assert {tool.name for tool in tools} == expected_tools and len(tools) == len(expected_tools)
            reply = await client.call_tool("runtime_status", {})
            assert not reply.is_error, reply.content
            status = reply.structured_content or json.loads(reply.content[0].text)
            if platform == "lceda-pro":
                assert status["platform"] == platform
            else:
                assert status["api_contract"]["server_version"] == expected_version
                assert status["worker_version_check"]["frontend_version"] == expected_version
            print(platform or "1.3.1 connection", protocol, len(tools), "tools", flush=True)


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("expected_version")
    args = parser.parse_args()
    assert version("multisim-mcp") == __version__ == args.expected_version
    root = args.directory
    original = (root / "published.json").read_bytes()
    assert original == (root / "existing-client.json").read_bytes(), "The original client entry has changed"
    print(f"Installed {__version__} on {sys.platform} Python {sys.version.split()[0]}", flush=True)
    await check_entry(json.loads(original), None, args.expected_version)
    for platform, filename in (("all", "eda.json"), ("lceda-pro", "eda-lceda-pro.json")):
        await check_entry(json.loads((root / filename).read_bytes()), platform, args.expected_version)


if __name__ == "__main__":
    asyncio.run(main())
