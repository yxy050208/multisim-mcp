"""Install the shared MCP package and write a client connection for each selected EDA."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parent
PACKAGE = ROOT / "mcp_server"
sys.path.insert(0, str(PACKAGE))

from multisim_mcp.connections import CLIENTS, add_discovery_option, add_model_options, client_extension, render_client_config
from multisim_mcp.platform_profiles import PLATFORM_PROFILES, connection_name, platform_environment


def write_connection(path: Path, content: str, replace: bool) -> None:
    """Publish a complete snippet once and allow identical installs to be repeated."""
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(content.encode("utf-8"))
        if replace:
            os.replace(temporary, path)
            return
        try:
            if os.name == "nt":
                temporary.rename(path)  # On Windows an existing destination is never replaced.
            else:
                os.link(temporary, path)
        except FileExistsError:
            if path.read_text(encoding="utf-8") != content:
                raise FileExistsError(f"Existing connection differs: {path}. Use --force to replace it.") from None
    finally:
        temporary.unlink(missing_ok=True)


def initialize_multisim(worker: Path | None) -> None:
    """Use the newly installed runtime. Missing local prerequisites can be retried on first use."""
    if os.name != "nt" or os.environ.get("MULTISIM_MCP_TEMPLATE_DIR"):
        return
    env = dict(os.environ, MULTISIM_MCP_PLATFORM="multisim", PYTHONUTF8="1")
    if worker:
        env["MULTISIM_MCP_WORKER_PYTHON"] = str(worker)
    try:
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "multisim_mcp.first_run"],
            cwd=ROOT, env=env, capture_output=True, encoding="utf-8",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=110, check=True,
        )
        status = json.loads(proc.stdout)
        if status["state"] in ("initialized", "deferred"):
            print("Multisim templates", status["state"], status.get("reason", status.get("files")), file=sys.stderr)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):
        print("Multisim template setup deferred until first native use.", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    options = ("all", *PLATFORM_PROFILES)
    parser.add_argument("platforms", nargs="*", metavar="PLATFORM",
                        help=f"one or more of {', '.join(options)} (default: all, a single universal connection)")
    parser.add_argument("--client", type=str.lower, choices=CLIENTS, default="claude-desktop",
                        help="client configuration format (default: claude-desktop JSON)")
    add_discovery_option(parser)
    add_model_options(parser)
    parser.add_argument("--output-dir", type=Path, help="directory for generated client snippets")
    parser.add_argument("--force", action="store_true", help="replace conflicting generated snippets")
    parser.add_argument("--worker-python", type=Path, help="also install the Multisim MCP worker in this 32-bit Windows Python")
    args = parser.parse_args(argv)
    selected = dict.fromkeys(args.platforms or ["all"])
    unknown = selected.keys() - set(options)
    if unknown:
        parser.error(f"unknown platform: {', '.join(sorted(unknown))}. Choose from {', '.join(options)}.")
    if args.worker_python and (os.name != "nt" or selected.keys().isdisjoint({"all", "multisim"})):
        parser.error("--worker-python requires a Multisim or universal connection on Windows")
    worker = args.worker_python.resolve() if args.worker_python else None
    directory = args.output_dir or ROOT / ".multisim-mcp" / "connections" / args.client
    extension = client_extension(args.client)
    snippets = {}
    try:
        for platform in selected:
            name = connection_name(platform)
            runtime = platform_environment(platform, os.environ)
            snippets[directory / f"{name}.{extension}"] = render_client_config(
                args.client, server_name=name, python_executable=sys.executable,
                tool_profile="full", platform=platform,
                runtime_environment=runtime, on_demand=args.on_demand, model_provider=args.model_provider,
                model_id=args.model_id, model_base_url=args.model_base_url,
                worker_python=str(worker) if worker and platform in ("all", "multisim") else None,
            )
    except ValueError as exc:
        parser.error(str(exc))
    try:
        for path, content in snippets.items():
            if not args.force and path.exists() and path.read_text(encoding="utf-8") != content:
                raise FileExistsError(f"Existing connection differs: {path}. Use --force to replace it.")
        interpreters = [Path(sys.executable)]
        if worker:
            subprocess.run([str(worker), "-c",
                            "import struct, sys; sys.exit(0 if struct.calcsize('P') == 4 and sys.version_info >= (3, 10) "
                            "else 'The Multisim worker requires 32-bit Python 3.10 or newer.')"], check=True)
            if not worker.samefile(sys.executable):
                interpreters.append(worker)
        for python in interpreters:
            package = str(PACKAGE)
            if python == interpreters[0] and "lceda-pro" in selected and sys.maxsize > 2**32:
                package += "[pcb-geometry]"
            subprocess.run([str(python), "-m", "pip", "install", package], check=True)
        for path, content in snippets.items():
            write_connection(path, content, args.force)
            print(path.resolve())
        if "multisim" in selected or worker is not None:
            initialize_multisim(worker)
    except subprocess.CalledProcessError as exc:
        return exc.returncode
    except (OSError, UnicodeError) as exc:
        parser.exit(1, f"{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
