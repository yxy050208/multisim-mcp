"""Check installed releases through the saved client configuration and both MCP protocols."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from importlib.metadata import version
from pathlib import Path
import struct
import sys

from mcp import Client
from mcp.client.stdio import StdioServerParameters, stdio_client
from multisim_mcp import __version__
from multisim_mcp.tool_profiles import ALL_TOOL_NAMES


def check_same_entry(original: dict, regenerated: dict) -> None:
    # Windows launchers can spell the same interpreter as python.exe or python.EXE.
    def comparable(spec: dict) -> dict:
        return {**spec, "command": os.path.normcase(spec["command"])}

    assert comparable(original) == comparable(regenerated), (original, regenerated)


async def check_entry(spec: dict, platform: str | None, expected_version: str, *,
                      published: bool = False, worker: bool = False) -> list[dict]:
    env = dict(spec.get("env", {}))
    assert env.get("MULTISIM_MCP_PLATFORM") == platform
    assert Path(spec["command"]).samefile(sys.executable)
    if worker:
        assert sys.platform == "win32" and struct.calcsize("P") == 4
        env["MULTISIM_MCP_WORKER_PYTHON"] = sys.executable
    params = StdioServerParameters(**{**spec, "env": env})
    expected_tools = ALL_TOOL_NAMES
    if platform == "lceda-pro":
        # The published 1.3.1 wheel predates per-platform connections.
        from multisim_mcp.platform_profiles import PLATFORM_PROFILES
        expected_tools = PLATFORM_PROFILES[platform].tools

    reports = []
    for mode, protocol in (("auto", "2026-07-28"), ("legacy", "2025-11-25")):
        async with Client(stdio_client(params), mode=mode) as client:
            assert client.protocol_version == protocol, client.protocol_version
            names = sorted(tool.name for tool in (await client.list_tools()).tools)
            assert set(names) == expected_tools and len(names) == len(expected_tools)
            reply = await client.call_tool("runtime_status", {})
            assert not reply.is_error, reply.content
            status = reply.structured_content or json.loads(reply.content[0].text)
            record = {"protocol": protocol, "tools": len(names), "tool_names_sha256":
                      hashlib.sha256("\n".join(names).encode()).hexdigest()}
            if platform == "lceda-pro":
                assert status["platform"] == platform and status["native_runtime"]["file_review_available"]
                assert set(names) == {"runtime_status", "compare_board_revisions"}
            else:
                assert status["api_contract"]["server_version"] == expected_version
                if not published:
                    assert status["worker_version_check"]["frontend_version"] == expected_version
                if worker:
                    assert status["worker_isolated"] and status["worker_pid"] > 0
                    assert status["frontend_python_bits"] == status["python_bits"] == 32
                    assert status["pywin32_available"] and status["multisim_mcp"] == expected_version
                    if not published:
                        assert status["worker_version_check"]["status"] == "match"
                    record["worker_bits"] = status["python_bits"]
                    record["worker_version"] = status["multisim_mcp"]
            reports.append(record)
            print(platform or "original connection", expected_version, protocol, record, flush=True)
    return reports


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("expected_version")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--source-installer", action="store_true")
    mode.add_argument("--lceda-installer", action="store_true")
    mode.add_argument("--published", action="store_true")
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    assert version("multisim-mcp") == __version__ == args.expected_version
    print(f"Installed {__version__} on {sys.platform} Python {sys.version.split()[0]}", flush=True)
    root = args.directory
    if args.source_installer:
        check_same_entry(json.loads((root / "eda.json").read_bytes()),
                         json.loads((root / "connections/eda.json").read_bytes()))
        return
    if args.lceda_installer:
        import gerbonara
        import shapely
        print("Installed geometry dependencies", gerbonara.__file__, shapely.__file__, flush=True)
        assert sorted(p.name for p in root.glob("*.json")) == ["eda-lceda-pro.json"]
        entries = {"lceda-pro": json.loads((root / "eda-lceda-pro.json").read_bytes())}
    else:
        original = json.loads((root / "published.json").read_bytes())
        check_same_entry(original, json.loads((root / "existing-client.json").read_bytes()))
        entries = {None: original}
        if not args.published:
            for platform, filename in (("all", "eda.json"), ("lceda-pro", "eda-lceda-pro.json")):
                entries[platform] = json.loads((root / filename).read_bytes())
    reports = {}
    for platform, spec in entries.items():
        reports[platform or "original"] = await check_entry(spec, platform, args.expected_version,
                                                            published=args.published, worker=args.worker)
    if args.report:
        args.report.write_text(json.dumps(reports, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())
