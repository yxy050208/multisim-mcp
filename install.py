"""Install the shared MCP package and write a client connection for each selected EDA."""

from __future__ import annotations

import argparse
from contextlib import nullcontext
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parent
PACKAGE = ROOT / "mcp_server"
sys.path.insert(0, str(PACKAGE))
sys.path.insert(0, str(ROOT / "tools"))

import install_runtime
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
        if status["state"] == "initialized" and "TIMER8" in (status.get("missing") or ()):
            print(f"Multisim templates limited {status['files']}. TIMER8 暂不可用，缺少可核验的 "
                  "LM555CN 授权模板。可将 MULTISIM_MCP_LICENSED_PACK 指向本机授权模板包。",
                  file=sys.stderr)
        elif status["state"] in ("initialized", "deferred"):
            print("Multisim templates", status["state"], status.get("reason", status.get("files")), file=sys.stderr)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):
        print("Multisim template setup deferred until first native use.", file=sys.stderr)


def _local_wheel(python: Path, work: Path) -> Path | None:
    """Stage only backend metadata. Failed builds cannot pollute pip's fallback."""
    direct = work / "direct"
    direct.mkdir()
    try:
        subprocess.run(
            [str(python), "-B", str(ROOT / "tools/install_runtime.py"), "--stream-wheel", str(direct)],
            cwd=PACKAGE, check=True, capture_output=True, timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        wheels = list(direct.glob("multisim_mcp-*-py3-none-any.whl"))
        if len(wheels) == 1:
            return wheels[0]
    except (OSError, subprocess.SubprocessError):
        pass
    print("Using the standard pip build.", file=sys.stderr)
    return None


def _install_local(command: list[str], wheel: Path, same_version: bool) -> None:
    """Avoid a direct_url.json pointing pip freeze at a deleted temporary file."""
    try:
        from packaging.utils import parse_wheel_filename
    except ImportError:  # pip may have created a user site outside this process's sys.path.
        from pip._vendor.packaging.utils import parse_wheel_filename
    name, version, _, _ = parse_wheel_filename(wheel.name)
    digest = sha256(wheel.read_bytes()).hexdigest()
    pinned = wheel.parent / "project.txt"
    pinned.write_text(f"{name}=={version} --hash=sha256:{digest}\n", encoding="ascii")
    # Even if pip has additional find-links configured, only this build is valid.
    options = ["--force-reinstall"] if same_version else []
    subprocess.run([*command, *options, "--no-deps", "--no-index", "--find-links", str(wheel.parent),
                    "--require-hashes", "-r", str(pinned)], check=True,
                   env=dict(os.environ, PIP_FIND_LINKS=wheel.parent.as_uri()))


def install_runtimes(worker: Path | None, geometry: bool) -> None:
    """Check each environment independently. A universal wheel can serve both Python ABIs."""
    extras = ("pcb-geometry",) if geometry else ()
    frontend = Path(sys.executable)
    targets = [(frontend, extras, install_runtime.inspect_runtime(PACKAGE, extras))]
    if worker:
        # The script validates interpreter bitness and version before pip runs.
        result = subprocess.run([str(worker), "-B", str(ROOT / "tools/install_runtime.py")],
                                check=True, stdout=subprocess.PIPE, encoding="utf-8",
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if not worker.samefile(frontend):
            try:
                state = json.loads(result.stdout.splitlines()[-1])
                if not all(type(state[key]) is bool for key in ("ready", "local_build")):
                    raise ValueError("Invalid worker probe")
            except (ValueError, TypeError, KeyError, IndexError):
                raise OSError("Cannot verify the requested Multisim worker interpreter.") from None
            targets.append((worker, (), state))
    pending = [(python, groups, state) for python, groups, state in targets if not state["ready"]]
    if len(pending) < len(targets):
        print(f"Reusing {len(targets) - len(pending)} verified MCP installation(s).", file=sys.stderr)
    if not pending:
        return
    # Only share a wheel built by this invocation. Never install a stale
    # artifact from an existing dist/ directory or the other runtime's deps.
    shared = install_runtime.shared_project(PACKAGE) if len(pending) == 2 else None
    stream = pending[0][2].get("stream") is True and all(state.get("deps_ready") is True
                                                        for _, _, state in pending)
    with tempfile.TemporaryDirectory(prefix="eda-mcp-wheel-") if shared or stream else nullcontext() as tmp:
        source = _local_wheel(pending[0][0], Path(tmp)) if stream else None
        if source is None and shared:
            build_flags = ["--no-build-isolation"] if pending[0][2]["local_build"] else []
            subprocess.run([str(frontend), "-m", "pip", "wheel", "--no-deps", "--wheel-dir",
                            tmp, *build_flags, str(PACKAGE)], check=True)
            wheels = list(Path(tmp).glob("multisim_mcp-*-py3-none-any.whl"))
            if len(wheels) != 1:
                raise OSError("Expected one portable Multisim MCP wheel")
            source = wheels[0]
        for python, groups, state in pending:
            command = [str(python), "-m", "pip", "install"]
            if source is None:
                requirement = str(PACKAGE) + (f"[{','.join(groups)}]" if groups else "")
                build_flags = ["--no-build-isolation"] if state["local_build"] else []
                subprocess.run([*command, *build_flags, requirement], check=True)
                continue
            # Keep pip's configured dependency sources and evaluate markers in
            # each target interpreter. Only the project uses the temporary wheel.
            if shared and state.get("deps_ready") is not True:
                subprocess.run([*command, *install_runtime.requirements(shared, groups)], check=True)
            _install_local(command, source, state.get("same_version") is True)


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
        install_runtimes(worker, "lceda-pro" in selected and sys.maxsize > 2**32)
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
