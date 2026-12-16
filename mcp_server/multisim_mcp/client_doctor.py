"""Read a host fragment as data and probe only the current trusted MCP package."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys

from .client_profiles import HOSTS
from .connections import connection_host
from .platform_profiles import PLATFORM_ENV, PLATFORM_PROFILES, connection_name
from .tool_discovery import DISCOVERY_ENV, ToolWindow, enabled
from .tool_profiles import PROFILE_TOOL_NAMES, TOOL_PROFILE_ENV, normalize_tool_profile


_MESSAGES = {
    "ok": ("配置匹配，本地 MCP 握手通过。宿主调用与 EDA 执行尚未验证。", "Config matches and local MCP passed. Host calls and EDA execution unverified."),
    "missing": ("未找到配置，请检查安装入口或用 --config 指定文件。", "Config missing. Check installation or specify --config."),
    "explicit": ("请用 --config 指定导出的连接片段。", "Provide an exported fragment with --config."),
    "invalid": ("配置格式不正确、键重复或文件过大，请重新生成。", "Invalid, duplicate or oversized config. Regenerate the fragment."),
    "unsupported": ("该格式无法在当前环境读取。可用 JSON 或 Python 3.11+ 的 TOML。", "Use JSON or TOML on Python 3.11+."),
    "absent": ("未找到 EDA 服务，请合并生成的连接片段。", "EDA entry absent. Merge the generated fragment."),
    "ambiguous": ("存在多个 EDA 连接，请用 --name 选择。", "Multiple EDA entries. Select one with --name."),
    "disabled": ("此连接已禁用，请在宿主中确认。", "Server disabled in the host configuration."),
    "launch": ("启动方式与本项目的 stdio 配置不符，请对照 config 输出。", "Launch differs from generated stdio config."),
    "python": ("配置指向其他解释器或源码目录，未执行该路径。请在对应环境重新生成配置。", "Different interpreter or package path. Regenerate in the intended environment."),
    "scope": ("平台或工具范围不匹配，请核对 --platform 和 --tool-profile。", "Check the platform and tool profile."),
    "secret": ("服务环境含凭据字段，请将密钥移到宿主模型设置。", "Move credentials from the server environment to host model settings."),
    "timeout": ("本地 MCP 探测超时，未重试。", "Local MCP timed out. No retry."),
    "probe": ("当前环境的 MCP 握手或工具清单校验失败，请核对安装。", "Local MCP handshake or tool-list check failed. Check the installation."),
}


def default_path(host: str) -> Path | None:
    home = Path.home()
    paths = {"qwen-code": home / ".qwen/settings.json", "workbuddy": home / ".workbuddy/mcp.json",
             "grok-ui": home / ".cursor/mcp.json", "claude-code": home / ".claude.json",
             "codex": home / ".codex/config.toml"}
    if os.name == "nt" and os.getenv("APPDATA"):
        paths["claude-desktop"] = Path(os.environ["APPDATA"]) / "Claude/claude_desktop_config.json"
    return paths.get(host)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _read(path: Path, kind: str) -> dict:
    if not path.is_file():
        raise FileNotFoundError
    with path.open("rb") as stream:
        data = stream.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise ValueError("too large")
    text = data.decode("utf-8-sig")
    if kind == "toml":
        import tomllib
        return tomllib.loads(text)
    if kind == "yaml":
        raise NotImplementedError
    return json.loads(text, object_pairs_hook=_unique)


def inspect_config(host: str, path: Path | None, name: str | None) -> tuple[str, dict]:
    """Never import, launch, or copy environment values from a client file."""
    if path is None:
        return "explicit", {}
    kind = HOSTS[host].format
    try:
        data = _read(path, kind)
    except FileNotFoundError:
        return "missing", {}
    except (ImportError, NotImplementedError):
        return "unsupported", {}
    except (ValueError, OSError, RecursionError):
        return "invalid", {}
    if not isinstance(data, dict):
        return "invalid", {}
    if kind == "bare":
        spec = data
    else:
        servers = data.get("mcp_servers" if kind == "toml" else "mcpServers", {})
        if not isinstance(servers, dict):
            return "invalid", {}
        candidates = [key for key, item in servers.items()
                      if key in ("eda", "multisim") or key.startswith("eda-")
                      or isinstance(item, dict) and item.get("args") == ["-m", "multisim_mcp.server"]]
        if name is None and len(candidates) > 1:
            return "ambiguous", {}
        name = name if name is not None else next(iter(candidates), None)
        if name not in servers:
            return "absent", {}
        spec = servers[name]
    if not isinstance(spec, dict):
        return "invalid", {}
    if spec.get("disabled") is True or spec.get("enabled") is False:
        return "disabled", {}
    if (spec.get("type", "stdio") != "stdio" or "url" in spec
            or spec.get("args") != ["-m", "multisim_mcp.server"]):
        return "launch", {}
    env = spec.get("env", {})
    if not isinstance(env, dict) or any(not isinstance(v, str) for v in env.values()):
        return "invalid", {}
    if any(key.upper().endswith(("API_KEY", "TOKEN", "PASSWORD", "SECRET")) for key in env):
        return "secret", {}
    command = spec.get("command")
    source = str(Path(__file__).resolve().parent.parent)
    if (not isinstance(command, str) or os.path.normcase(command) != os.path.normcase(sys.executable)
            or os.path.normcase(env.get("PYTHONPATH", source)) != os.path.normcase(source)):
        return "python", {}
    platform = env.get(PLATFORM_ENV, "all")
    if platform not in ("all", *PLATFORM_PROFILES):
        return "scope", {}
    if name in {connection_name(key) for key in ("all", *PLATFORM_PROFILES)} and name != connection_name(platform):
        return "scope", {}
    try:
        profile = normalize_tool_profile(env.get(TOOL_PROFILE_ENV))
        dynamic = enabled(env.get(DISCOVERY_ENV))
    except ValueError:
        return "scope", {}
    return "ok", {"platform": platform, "profile": profile, "on_demand": dynamic}


async def probe(platform: str, profile: str, on_demand: bool) -> dict:
    from mcp import Client
    from mcp.client.stdio import StdioServerParameters, get_default_environment, stdio_client

    names = PROFILE_TOOL_NAMES[profile]
    if platform != "all":
        names = names & PLATFORM_PROFILES[platform].tools
    window = ToolWindow(names, on_demand)
    env = get_default_environment()
    env.update({PLATFORM_ENV: platform, TOOL_PROFILE_ENV: profile, DISCOVERY_ENV: str(int(on_demand))})
    # Isolated mode ignores PYTHON* and cwd. Only the installed or current source package is added.
    root = str(Path(__file__).resolve().parent.parent)
    code = "import sys;sys.path.insert(0,sys.argv[1]);from multisim_mcp.server import main;main()"
    params = StdioServerParameters(command=sys.executable, args=["-I", "-B", "-c", code, root], env=env)
    async with Client(stdio_client(params), read_timeout_seconds=10) as client:
        first = (await client.list_tools()).tools
        if {tool.name for tool in first} != window.visible or len(first) != len(window.visible):
            raise RuntimeError("unexpected tool list")
        if window.active:
            result = await client.call_tool("discover_tools", {"query": "*"})
            window.search("*")
            if result.is_error or {t.name for t in (await client.list_tools()).tools} != window.visible:
                raise RuntimeError("refresh failed")
        return {"protocol": client.protocol_version, "initial_count": len(first),
                "eligible_count": len(names), "refresh_checked": window.active}


def diagnose(client: str, path: Path | None, name: str | None, language: str) -> dict:
    host = connection_host(client)
    status, settings = inspect_config(host, path if path is not None else default_path(host), name)
    report = {"client": host, "config": status, "host_call": "unverified", "eda": "unverified",
              "local_mcp": "not_run", **settings}
    if status == "ok":
        try:
            report.update(asyncio.run(asyncio.wait_for(probe(**settings), timeout=20)))
            report["local_mcp"] = "ok"
        except (TimeoutError, asyncio.TimeoutError):
            status = report["local_mcp"] = "timeout"
        except Exception:
            status = report["local_mcp"] = "probe"
    report.update(success=status == "ok", message=_MESSAGES[status][0 if language == "zh" else 1])
    return report
