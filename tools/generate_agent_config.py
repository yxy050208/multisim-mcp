"""Generate a host-native MCP fragment for a source checkout, without editing user settings."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import struct
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "mcp_server"))
from multisim_mcp.connections import (
    CLIENTS as CLI_CLIENTS, add_discovery_option, add_model_options, client_extension, render_client_config,
)
from multisim_mcp.platform_profiles import PLATFORM_PROFILES

LEGACY = {"chatgpt": "claude-desktop", "deepseek": "claude-desktop"}
CLIENTS = (*CLI_CLIENTS, *LEGACY)
INSTALL_CLIENTS = ("qwen", "chatgpt", "clawcode", "workbody", "deepseek", "qwen-code", "claude-code",
                   "workbuddy", "grok", "grok-ui", "cc-switch", "hunyuan")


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
        runtime_environment={
            "PYTHONPATH": str(Path(repo).resolve() / "mcp_server"),
            **{key: os.environ[key] for key in (
                "MULTISIM_MCP_TEMPLATE_AUTO_REPAIR", "MULTISIM_MCP_SAMPLES_ROOT", "MULTISIM_MCP_LICENSED_PACK",
                "MULTISIM_MCP_PACK_HOME", "MULTISIM_MCP_EWD", "MULTISIM_MCP_EWE",
            ) if os.environ.get(key)},
        },
    )


def build_config(client: str, python32: str, repo: str, workdir: str) -> dict:
    """Compatibility helper for JSON consumers. Use render_config for TOML/YAML."""
    return json.loads(render_config(client, python32, repo, workdir))


def _publish(directory: Path, fragments: dict[str, bytes], *, force: bool, keep_existing: bool) -> list[str]:
    """Stage the full batch on the destination volume. Never clobber a newly created file."""
    directory.mkdir(parents=True, exist_ok=True)
    preserved = []
    pending = {}
    originals = {}
    for name, payload in fragments.items():
        path = directory / name
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError(f"Expected a regular configuration file: {path}")
        if path.is_file():
            original = path.read_bytes()
            if original.replace(b"\r\n", b"\n") == payload:
                continue
            if not force:
                if not keep_existing:
                    raise FileExistsError(f"output already exists; pass --force to replace it: {path}")
                preserved.append(name)
                continue
            originals[path] = original
        pending[path] = payload

    if not pending:
        return preserved
    stage = Path(tempfile.mkdtemp(prefix=".eda-config-", dir=directory))
    published = []
    failed = []
    try:
        for path, payload in pending.items():
            (stage / path.name).write_bytes(payload)
            if path in originals:
                (stage / (path.name + ".bak")).write_bytes(originals[path])
                if os.name != "nt":
                    shutil.copymode(path, stage / path.name)
                    shutil.copymode(path, stage / (path.name + ".bak"))
        for path in pending:
            staged = stage / path.name
            identity = staged.stat()
            if path in originals:
                if path.is_symlink() or path.read_bytes() != originals[path]:
                    raise OSError(f"Configuration changed during installation: {path}")
                os.replace(staged, path)
            elif os.name == "nt":
                staged.rename(path)  # On Windows rename fails if the destination already exists.
            else:
                os.link(staged, path)
            published.append((path, identity))
    except BaseException:
        for path, identity in reversed(published):
            try:
                if not os.path.samestat(identity, path.lstat()) or path.read_bytes() != pending[path]:
                    failed.append(path.name)
                elif path in originals:
                    os.replace(stage / (path.name + ".bak"), path)
                else:
                    path.unlink()
            except OSError:
                failed.append(path.name)
        if failed:
            raise OSError(f"Rollback incomplete for {', '.join(failed)}. Recovery files kept in {stage}")
        raise
    finally:
        if not failed:
            shutil.rmtree(stage)
    return preserved


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", required=True, type=str.lower, choices=sorted((*CLIENTS, "all")))
    add_discovery_option(parser)
    add_model_options(parser)
    parser.add_argument("--python32", default=os.getenv("MULTISIM_MCP_WORKER_PYTHON")
                        or os.getenv("MULTISIM_MCP_PYTHON", ""))
    parser.add_argument("--python", default=sys.executable, help="frontend Python")
    parser.add_argument("--repo", default=str(ROOT))
    parser.add_argument("--platform", choices=("all", *PLATFORM_PROFILES))
    parser.add_argument("--template-dir", default=os.getenv("MULTISIM_MCP_TEMPLATE_DIR"))
    parser.add_argument("--workdir", default=os.getenv("MULTISIM_MCP_WORKDIR"))
    output = parser.add_mutually_exclusive_group(required=True)
    output.add_argument("--output", type=Path, help="single fragment, reject conflicts unless --force")
    output.add_argument("--output-dir", type=Path, help="keep existing custom fragments unless --force")
    parser.add_argument("--require-python32", action="store_true", help="check the running worker interpreter")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    bits = struct.calcsize("P") * 8
    if args.require_python32 and bits != 32:
        parser.exit(2, f"Python32 must be 32-bit; detected {bits}\n")
    if args.client == "all" and args.output:
        parser.error("--client all requires --output-dir")
    clients = INSTALL_CLIENTS if args.client == "all" else (args.client,)
    try:
        output = args.output.expanduser().absolute() if args.output else None
        directory = output.parent if output else args.output_dir.expanduser().resolve()
        fragments = {}
        for client in clients:
            ext = client_extension(LEGACY.get(client, client))
            name = output.name if output else f"{client}.{ext}"
            fragments[name] = render_config(
                client, args.python32, args.repo, args.workdir, frontend=args.python, platform=args.platform,
                template_dir=args.template_dir, on_demand=args.on_demand, model_provider=args.model_provider,
                model_id=args.model_id, model_base_url=args.model_base_url,
            ).encode("utf-8")
        kept = _publish(directory, fragments, force=args.force, keep_existing=output is None)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"Configuration failed: {exc}\n")
    print(output or f"MCP configurations in {directory}")
    if kept:
        print(f"Kept existing custom files: {', '.join(kept)}. Replace only with -Force (Python: --force).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
