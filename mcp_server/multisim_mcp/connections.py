"""Compose independent host, model and local EDA choices into a connection."""
from __future__ import annotations

import argparse
import re
import sys

from .client_profiles import CLIENT_ALIASES, HOSTS, render_host, resolve_host
from .platform_profiles import build_launch, connection_name
from .provider_config import MODEL_PROVIDERS, model_reference
from .tool_discovery import DISCOVERY_ENV


# Historical --client hunyuan is shorthand for a host/model pair, not a transport.
_PRESETS = {"hunyuan": ("qwen-code", "hunyuan"), "混元": ("qwen-code", "hunyuan")}
CLIENTS = (*HOSTS, *CLIENT_ALIASES, *_PRESETS)
AGENT_CLIENTS = tuple(name for name, profile in HOSTS.items() if profile.compact) + ("hunyuan",)
_SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def add_discovery_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--on-demand", action="store_true",
                        help="load tools via discover_tools on clients that refresh tools/list")


def add_model_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--model-provider", choices=MODEL_PROVIDERS,
                        help="optional model for a host with model configuration support")
    parser.add_argument("--model-id", help="model identifier for --model-provider")
    parser.add_argument("--model-base-url", help="explicit API base for --model-provider")


def connection_host(client: str) -> str:
    return resolve_host(_PRESETS.get(client, (client, None))[0])


def client_extension(client: str) -> str:
    host = connection_host(client)
    kind = HOSTS[host].format
    return "json" if kind == "bare" else kind


def render_client_config(
    client: str,
    server_name: str | None = None,
    python_executable: str | None = None,
    worker_python: str | None = None,
    template_dir: str | None = None,
    work_dir: str | None = None,
    tool_profile: str | None = None,
    artifact_export_dir: str | None = None,
    runtime_environment: dict[str, str] | None = None,
    platform: str | None = None,
    *,
    on_demand: bool = False,
    model_provider: str | None = None,
    model_id: str | None = None,
    model_base_url: str | None = None,
) -> str:
    """Combine host and platform without requiring a model for MCP."""
    name, preset = _PRESETS.get(client, (client, None))
    host = resolve_host(name)
    if preset and model_provider and model_provider != preset:
        raise ValueError("Conflicting provider for hunyuan. Use --client qwen-code to select another model.")
    provider = model_provider or preset
    if not provider and (model_id is not None or model_base_url is not None):
        raise ValueError("--model-id and --model-base-url require --model-provider")
    model = model_reference(provider, model_id, model_base_url) if provider else None
    if server_name is None:
        server_name = connection_name(platform)
    if not _SERVER_NAME_RE.fullmatch(server_name):
        raise ValueError("server name may contain only letters, digits, dot, underscore, and hyphen")
    launch = build_launch(platform, HOSTS[host].compact, python_executable or sys.executable,
                          worker_python, template_dir, work_dir, tool_profile,
                          artifact_export_dir, runtime_environment)
    if on_demand:
        launch.setdefault("env", {})[DISCOVERY_ENV] = "1"
    return render_host(host, server_name, launch, model)
