"""Host formats. This module knows neither EDA platforms nor model vendors."""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any

from .connection_contract import ModelReference

_HARNESS_SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


@dataclass(frozen=True)
class ClientProfile:
    format: str = "json"
    stdio_type: bool = False
    timeout_ms: int | None = None
    accepts_model: bool = False
    compact: bool = True


HOSTS = {
    "claude-desktop": ClientProfile(compact=False),
    "codex": ClientProfile("toml", compact=False),
    "deepseek-harness": ClientProfile("yaml", compact=False),
    "generic": ClientProfile("bare", compact=False),
    "qwen-code": ClientProfile(timeout_ms=120000, accepts_model=True),
    "claude-code": ClientProfile(stdio_type=True),
    "grok": ClientProfile("toml"),
    "grok-ui": ClientProfile(),
    "workbuddy": ClientProfile(stdio_type=True, timeout_ms=120000),
    "cc-switch": ClientProfile(stdio_type=True),
}
CLIENT_ALIASES = {
    "qwen": "qwen-code", "qwencode": "qwen-code",
    "claudecode": "claude-code", "clawcode": "claude-code",
    "gork": "grok", "grok-build": "grok", "workbody": "workbuddy",
    "ccswitch": "cc-switch",
}


def resolve_host(name: str) -> str:
    host = CLIENT_ALIASES.get(name, name)
    if host not in HOSTS:
        raise ValueError(f"unsupported client: {name}")
    return host


def _toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _render_deepseek_harness_config(
    server_name: str, spec: dict[str, Any]
) -> str:
    """Render a Cordis insert patch for the official Harness MCP client."""
    if not _HARNESS_SERVER_NAME_RE.fullmatch(server_name):
        raise ValueError(
            "DeepSeek Harness server name must be 1-32 characters and contain "
            "only letters, digits, underscore, and hyphen"
        )

    # JSON string literals are valid YAML scalars and avoid path escaping bugs on
    # Windows. Keep this fragment dependency-free so it works in the 32-bit host.
    lines = [
        "- insert:",
        f"    - id: {_toml_string(f'mcp-{server_name}')}",
        '      name: "@deepseek-ai/dsh-mcp-client"',
        "      config:",
        f"        serverName: {_toml_string(server_name)}",
        '        transport: "stdio"',
        f"        command: {_toml_string(spec['command'])}",
        "        args:",
    ]
    lines.extend(f"          - {_toml_string(item)}" for item in spec["args"])
    if spec.get("env"):
        lines.append("        env:")
        lines.extend(
            f"          {key}: {_toml_string(value)}"
            for key, value in sorted(spec["env"].items())
        )
    lines.extend(
        [
            "        failOnStartupError: true",
            "        toolCallTimeoutMs: 120000",
            "        reconnect:",
            "          enabled: true",
            "          initialDelayMs: 500",
            "          maxDelayMs: 30000",
            "          maxAttempts: 10",
        ]
    )
    return "\n".join(lines) + "\n"


def render_host(client: str, server_name: str, launch: dict[str, Any],
                model: ModelReference | None = None) -> str:
    profile = HOSTS[client]
    if model is not None and not profile.accepts_model:
        raise ValueError(f"{client} manages models outside the MCP fragment")
    spec = dict(launch)
    if profile.format == "yaml":
        return _render_deepseek_harness_config(server_name, spec)
    if profile.format == "toml":
        # Dotted names must refer to one server, not a hierarchy of TOML tables.
        name = _toml_string(server_name) if "." in server_name else server_name
        lines = [
            f"[mcp_servers.{name}]",
            f"command = {_toml_string(spec['command'])}",
            "args = [" + ", ".join(_toml_string(item) for item in spec["args"]) + "]",
        ]
        if client == "grok":
            lines.extend(["startup_timeout_sec = 30", "tool_timeout_sec = 120"])
        if spec.get("env"):
            lines.append("")
            lines.append(f"[mcp_servers.{name}.env]")
            lines.extend(
                f"{key} = {_toml_string(value)}"
                for key, value in sorted(spec["env"].items())
            )
        return "\n".join(lines) + "\n"
    payload: dict[str, Any]
    if profile.format == "json":
        if profile.stdio_type:
            spec["type"] = "stdio"
        if profile.timeout_ms:
            spec["timeout"] = profile.timeout_ms
        payload = {"mcpServers": {server_name: spec}}
        if model is not None:
            payload["security"] = {"auth": {"selectedType": "openai"}}
            payload["model"] = {"name": model.model_id}
            entry = {"id": model.model_id, "baseUrl": model.base_url}
            if model.key_env:
                entry["envKey"] = model.key_env
            payload["modelProviders"] = {"openai": [entry]}
    else:
        payload = spec
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
