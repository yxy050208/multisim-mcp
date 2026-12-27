"""Measure real SDK stdio result payloads, without activating an EDA backend.

Run with the project's Python and optional tiktoken installed. Example:
    python tools/measure_mcp_tokens.py --source mcp_server --output after.json
Point --source at an older checkout's mcp_server for an equivalent baseline.
The tokenizer may download its public vocabulary on the first run. No tool
payload is sent to a model. Counts exclude transport, client formatting, and
provider-specific billing rules. Each row is a separate view, not additive.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import sys

from mcp import Client
from mcp.client.stdio import StdioServerParameters, get_default_environment, stdio_client


def serialized(data) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def fingerprint(data) -> str:
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def schema_digest(tools: list) -> str:
    """Fingerprint all tool contracts except prose and auto-generated input labels."""
    contracts = []
    for tool in tools:
        row = tool.model_dump(mode="json", by_alias=True, exclude_none=True)
        row.pop("description", None)
        schema = row["inputSchema"]
        if schema.get("title") == row["name"] + "Arguments":
            schema.pop("title")
        for name, prop in schema.get("properties", {}).items():
            if isinstance(prop, dict) and prop.get("title") == name.replace("_", " ").title():
                prop.pop("title")
        contracts.append(row)
    return fingerprint(contracts)


def measure(encoding, text: str) -> dict:
    return {"tokens": len(encoding.encode_ordinary(text)), "bytes": len(text.encode())}


async def sample(args, encoding, platform: str, on_demand: bool) -> dict:
    env = get_default_environment()
    env.update(PYTHONPATH=str(args.source), PYTHONDONTWRITEBYTECODE="1", PYTHONHASHSEED="1",
               MULTISIM_MCP_PLATFORM=platform, MULTISIM_MCP_TOOL_PROFILE="full",
               MULTISIM_MCP_ON_DEMAND="1" if on_demand else "0")
    server = StdioServerParameters(command=sys.executable, args=["-m", "multisim_mcp.server"],
                                   cwd=args.source, env=env)
    async with Client(stdio_client(server), mode=args.mode) as client:
        tools = await client.list_tools()
        payload = tools.model_dump(mode="json", by_alias=True, exclude_none=True)
        rows = payload["tools"]
        report = {
            "protocol": client.protocol_version,
            "tools": len(rows),
            "names_sha256": fingerprint([row["name"] for row in rows]),
            "contracts_sha256": schema_digest(tools.tools),
            "tools/list": measure(encoding, serialized(payload)),
            "descriptions": measure(encoding, serialized([row.get("description") for row in rows])),
            "calls": {},
        }
        calls = {}
        if on_demand:
            calls["discover_tools"] = {"query": "仿真"}
        elif platform in ("all", "multisim"):
            calls["lookup_component_mapping"] = {
                "backend": "multisim", "part_number": "1N4001GP", "target_version": "14.3",
            }
            if platform == "all":
                calls["component_adapter_catalog"] = {}
        for name, parameters in calls.items():
            result = await client.call_tool(name, parameters)
            if result.is_error:
                raise RuntimeError(f"{name} failed")
            text = result.content[0].text
            parsed = json.loads(text)
            report["calls"][name] = {
                "parameters": parameters, "text": measure(encoding, text),
                "result": measure(encoding, serialized(result.model_dump(
                    mode="json", by_alias=True, exclude_none=True))),
                "text_json_sha256": fingerprint(parsed),
                "structured_sha256": fingerprint(result.structured_content),
            }
    return report


async def main(args) -> None:
    import tiktoken

    if not (args.source / "multisim_mcp" / "server.py").is_file():
        raise ValueError("--source must contain multisim_mcp/server.py")
    encoding = tiktoken.get_encoding(args.encoding)
    report = {
        "encoding": encoding.name, "tiktoken": version("tiktoken"), "mode": args.mode,
        "mcp": version("mcp"), "python": sys.version.split()[0],
        "scope": "SDK stdio result JSON and text separately, excluding transport and billing",
    }
    for platform in ("all", "multisim", "lceda-pro", "on-demand"):
        dynamic = platform == "on-demand"
        report[platform] = await sample(args, encoding, "all" if dynamic else platform, dynamic)
    text = json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf8")
    else:
        print(text)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1] / "mcp_server")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--mode", choices=("2026-07-28", "legacy"), default="2026-07-28")
    parser.add_argument("--encoding", default="o200k_base")
    arguments = parser.parse_args()
    arguments.source = arguments.source.resolve()
    asyncio.run(main(arguments))
