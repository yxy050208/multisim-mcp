"""Generate a host-native MCP fragment for a source checkout, without editing user settings."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "mcp_server"))
from multisim_mcp.cli import _write_config
from multisim_mcp.connections import CLIENTS as CLI_CLIENTS, add_discovery_option, add_model_options, render_client_config
from multisim_mcp.platform_profiles import PLATFORM_PROFILES

LEGACY = {"chatgpt": "claude-desktop", "deepseek": "claude-desktop"}
CLIENTS = (*CLI_CLIENTS, *LEGACY)


def render_config(client: str, python32: str, repo: str, workdir: str | None, *,
                  frontend: str | None = None, platform: str | None = None,
                  template_dir: str | None = None, on_demand: bool = False,
                  model_provider: str | None = None,
                  model_id: str | None = None, model_base_url: str | None = None) -> str:
    if client not in CLIENTS:
        raise ValueError(f"unsupported client: {client}")
    native = platform in (None, "all", "multisim")
    return render_client_config(
        LEGACY.get(client, client), python_executable=frontend or python32 or sys.executable,
        worker_python=python32 if native else None, platform=platform,
        template_dir=template_dir if native else None, work_dir=workdir if native else None,
        on_demand=on_demand, model_provider=model_provider, model_id=model_id, model_base_url=model_base_url,
        runtime_environment={"PYTHONPATH": str(Path(repo).resolve() / "mcp_server")},
    )


def build_config(client: str, python32: str, repo: str, workdir: str) -> dict:
    """Compatibility helper for JSON consumers. Use render_config for TOML/YAML."""
    return json.loads(render_config(client, python32, repo, workdir))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", required=True, type=str.lower, choices=sorted(CLIENTS))
    add_discovery_option(parser)
    add_model_options(parser)
    parser.add_argument("--python32", default=os.getenv("MULTISIM_MCP_WORKER_PYTHON")
                        or os.getenv("MULTISIM_MCP_PYTHON", ""))
    parser.add_argument("--python", default=sys.executable, help="frontend Python")
    parser.add_argument("--repo", default=str(ROOT))
    parser.add_argument("--platform", choices=("all", *PLATFORM_PROFILES))
    parser.add_argument("--template-dir", default=os.getenv("MULTISIM_MCP_TEMPLATE_DIR"))
    parser.add_argument("--workdir", default=os.getenv("MULTISIM_MCP_WORKDIR"))
    parser.add_argument("--output", required=True)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    try:
        payload = render_config(args.client, args.python32, args.repo, args.workdir,
                                frontend=args.python, platform=args.platform,
                                template_dir=args.template_dir, on_demand=args.on_demand, model_provider=args.model_provider,
                                model_id=args.model_id, model_base_url=args.model_base_url)
        output = Path(args.output).expanduser().resolve()
        if not output.is_file() or output.read_text(encoding="utf-8") != payload:
            _write_config(str(output), payload, args.force)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
