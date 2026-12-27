r"""Offline install, upgrade and rollback checks for trusted local Multisim MCP wheels.

Run with an existing MCP Python (pip >= 22.3) and optional matching 32-bit runtime:
    python tools/verify_local_upgrade.py --baseline <old.whl> --baseline <stable.whl> \
        --candidate <local.whl> --scratch <scratch> [--worker-python <python>] \
        [--template-dir <licensed-pack>]

Only the application wheel is changed. Third-party dependencies come from the
supplied interpreters. No client files are read. No Multisim activation or
network installation is requested. The isolated environments are disposable.
For older packs without TIMER8, set MULTISIM_MCP_LICENSED_PACK to a local
generated pack with a verified LM555CN source before starting the test.
"""
from __future__ import annotations

import argparse
import asyncio
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from zipfile import ZipFile

from packaging.utils import parse_wheel_filename


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _digest(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _snapshot(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): _digest(p) for p in root.rglob("*") if p.is_file()}


def _copy_pack(template: Path, pack: Path) -> None:
    """Never copy an entire user directory or follow links to unrelated data."""
    _require((template / "local-pack-manifest.json").is_file(), "Expected generated local template pack")
    pack.mkdir()
    for path in [template / "local-pack-manifest.json", *template.glob("*.xml")]:
        _require(path.is_file() and not path.is_symlink(), "Expected regular template files")
        shutil.copyfile(path, pack / path.name)


def _plan(baselines: list[Path], candidate: Path) -> list[tuple[str, Path]]:
    _require(bool(baselines), "At least one baseline is required")
    versions = []
    for path in [*baselines, candidate]:
        name, version, _, _ = parse_wheel_filename(path.name)
        _require(name == "multisim-mcp" and path.is_file(), "Expected a local multisim-mcp wheel")
        versions.append(version)
    _require(sorted(versions) == versions, "Supply wheels in ascending version order")
    # A development wheel and the last release may still carry the same version.
    _require(_digest(baselines[-1]) != _digest(candidate), "Candidate matches the baseline bytes")
    return [("install" if i == 0 else "upgrade", w) for i, w in enumerate(baselines)] + [
        ("candidate", candidate), *(("rollback", w) for w in reversed(baselines))
    ]


def _environment(root: Path) -> dict[str, str]:
    # Never inherit a checkout, worker override, client settings or pip destination.
    keys = ("SYSTEMROOT", "WINDIR", "PATH", "PUBLIC", "COMSPEC", "PATHEXT", "LANG",
            "MULTISIM_MCP_EWD", "MULTISIM_MCP_EWE", "MULTISIM_MCP_LICENSED_PACK",
            "MULTISIM_MCP_SAMPLES_ROOT")
    env = {k: os.environ[k] for k in keys if os.environ.get(k)}
    for name in ("HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "TMP", "TEMP", "TMPDIR"):
        env[name] = str(root)
    env.update(PIP_CONFIG_FILE=os.devnull, PYTHONUTF8="1", PYTHONNOUSERSITE="1",
               PYTHONDONTWRITEBYTECODE="1", MULTISIM_MCP_PACK_HOME=str(root / "packs"),
               MULTISIM_MCP_WORKDIR=str(root / "work"), MULTISIM_MCP_JOB_DIR=str(root / "jobs"),
               MULTISIM_MCP_ARTIFACT_EXPORT_DIR=str(root / "exports"))
    return env


def _run(python: Path, env: dict[str, str], *args: object) -> str:
    command = [str(python), "-I", "-B", "-X", "utf8", *map(str, args)]
    process = subprocess.run(command, cwd=env["TMP"], env=env, capture_output=True,
                             timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if process.returncode:
        raise RuntimeError(process.stderr.decode("utf8", "replace")[-800:])
    return process.stdout.decode("utf8")


class _Runtime:
    """Keep verification imports separate from pip's uninstall search path."""

    def __init__(self, host: Path, directory: Path, env: dict[str, str]):
        self.host = host
        self.env = env
        _run(host, env, "-m", "venv", "--without-pip", directory)
        self.python = directory / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        get_site = ("-c", "import sysconfig;print(sysconfig.get_path('purelib'))")
        self.lib = Path(_run(self.python, env, *get_site).strip()).resolve()
        _require(self.lib.is_relative_to(directory), "pip target outside temporary environment")
        self.deps = _run(host, env, *get_site).strip()

    def install(self, wheel: Path) -> None:
        link = self.lib / "matrix_dependencies.pth"
        link.unlink(missing_ok=True)
        _run(self.host, self.env, "-m", "pip", "--isolated", "--python", self.python,
             "--disable-pip-version-check", "--no-cache-dir", "install", "--no-index",
             "--no-deps", "--no-compile", "--force-reinstall", wheel)
        with ZipFile(wheel) as archive:
            expected = {name: sha256(archive.read(name)).hexdigest()
                        for name in archive.namelist()
                        if name.startswith("multisim_mcp/") and not name.endswith("/")}
        actual = {"multisim_mcp/" + k: v for k, v in _snapshot(self.lib / "multisim_mcp").items()}
        _require(bool(expected) and expected == actual, "Wrong, missing or stale package files")
        link.write_text(f"import site; site.addsitedir({ascii(self.deps)})\n", encoding="ascii")


def _doctor(python: Path, env: dict[str, str], pack: Path | None) -> dict:
    report = json.loads(_run(python, env, "-m", "multisim_mcp", "doctor", "--json", "--lang", "en"))
    _require(report["activation_checked"] is False, "Unexpected Multisim activation")
    check = next(item for item in report["checks"] if item["id"] == "schematic.template_pack")
    paths = [Path(p) for p in check["search_paths"]]
    if pack:
        _require(bool(paths) and paths[0].resolve() == pack, "Original pack lost precedence")
    else:
        _require(check["status"] != "pass", "Unexpected ready templates in empty environment")
    missing = sorted(check["unavailable_kinds"])
    return {"status": check["status"], "missing_count": len(missing),
            "missing": missing if len(missing) <= 8 else None,
            "xml": sum(len(list(path.glob("*.xml"))) for path in paths),
            "maintenance": check["local_pack"].get("maintenance", {})}


def _require_recovered(doctor: dict) -> None:
    if doctor["status"] == "pass":
        return
    missing = ",".join(doctor["missing"] or []) or str(doctor["missing_count"])
    reason = doctor["maintenance"].get("reason")
    message = f"Candidate could not complete licensed template recovery (missing={missing})"
    if reason:
        message += f" {reason}"
    if reason == "timer_source_unavailable":
        message += ". Set MULTISIM_MCP_LICENSED_PACK to a local pack with verified LM555CN."
    raise ValueError(message)


async def _handshake(python: Path, env: dict[str, str], version: str, mode: str) -> dict:
    from mcp import Client
    from mcp.client.stdio import StdioServerParameters, stdio_client

    params = StdioServerParameters(command=str(python), args=["-m", "multisim_mcp.server"],
                                   env=env, cwd=env["TMP"])
    async with Client(stdio_client(params), mode=mode, read_timeout_seconds=60) as client:
        protocol = "2025-11-25" if mode == "legacy" else mode
        _require(client.protocol_version == protocol, "Unexpected protocol")
        tools = sorted(tool.name for tool in (await client.list_tools()).tools)
        _require({"runtime_status", "run_circuit_experiment"} <= set(tools), "Missing MCP tools")
        reply = await client.call_tool("runtime_status", {})
        _require(not reply.is_error, "runtime_status failed")
        info = reply.structured_content or json.loads(reply.content[0].text)
        _require(info["api_contract"]["server_version"] == version, "Wrong server version")
        worker = info.get("worker_version_check", {}).get("status")
        if env.get("MULTISIM_MCP_WORKER_PYTHON"):
            _require(worker == "match" and info.get("python_bits") == 32, "Worker version or architecture mismatch")
        return {"tools": len(tools), "names_sha256": sha256("\n".join(tools).encode()).hexdigest(),
                "ready": info["schematic_templates_ready"], "worker": worker,
                "status_bytes": len(json.dumps(info, ensure_ascii=False, separators=(",", ":")).encode())}


def verify(root: Path, plan: list[tuple[str, Path]], template: Path | None, worker: Path | None) -> list:
    env = _environment(root)
    frontend = _Runtime(Path(sys.executable), root / "frontend", env)
    runtimes = [frontend]
    options = ["--client", "claude-desktop", "--tool-profile", "experiment"]
    if worker:
        runtimes.append(_Runtime(worker.absolute(), root / "worker", env))
        options.extend(("--worker-python", str(runtimes[-1].python)))
    pack = None
    if template:
        pack = root / "original pack"
        _copy_pack(template, pack)
        options.extend(("--template-dir", str(pack)))
    original = _snapshot(pack) if pack else {}
    config = root / "client.json"
    checkpoints = {}
    rows = []
    for step, wheel in plan:
        identity = _digest(wheel)
        version = str(parse_wheel_filename(wheel.name)[1])
        for runtime in runtimes:
            runtime.install(wheel)
        if step == "install":
            body = _run(frontend.python, env, "-m", "multisim_mcp", "config", *options)
            fragment = json.loads(body)
            spec = fragment["mcpServers"]["multisim"]
            _require(Path(spec["command"]) == frontend.python
                     and spec["args"] == ["-m", "multisim_mcp.server"], "Unexpected client command")
            expected = {"MULTISIM_MCP_TOOL_PROFILE": "experiment"}
            if pack:
                expected["MULTISIM_MCP_TEMPLATE_DIR"] = str(pack)
            if worker:
                expected["MULTISIM_MCP_WORKER_PYTHON"] = str(runtimes[-1].python)
            _require(spec["env"] == expected, "Unexpected client environment")
            env.update(expected)
            fragment["preserve_custom_field"] = True
            config.write_bytes(json.dumps(fragment, indent=2).encode() + b"\r\n")
            fingerprint = _digest(config)

        doctor = _doctor(frontend.python, env, pack)
        if step == "candidate" and pack:
            _require_recovered(doctor)
        clients = [asyncio.run(asyncio.wait_for(_handshake(frontend.python, env, version, mode), 90))
                   for mode in ("2026-07-28", "legacy")]
        # PIDs and per-run diagnostic details may change encoded length.
        sizes = [client.pop("status_bytes") for client in clients]
        _require(clients[0] == clients[1], "Protocol results differ")
        if step == "candidate":
            _require(clients[0]["ready"] == (doctor["status"] == "pass"), "Inconsistent template readiness")
        if step == "rollback":
            _require(checkpoints[identity] == (doctor, clients[0]), "Rollback behavior changed")
        else:
            checkpoints[identity] = (doctor, clients[0])
        _require(_digest(config) == fingerprint, "Configuration changed")
        if pack:
            _require(_snapshot(pack) == original, "Original pack changed")
        rows.append(dict(step=step, version=version, sha256=identity, doctor=doctor,
                         client=clients[0], status_bytes=sizes))
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", action="append", required=True, type=Path)
    parser.add_argument("--candidate", required=True, type=Path)
    parser.add_argument("--template-dir", type=Path, help="complete licensed test source, copied to scratch")
    parser.add_argument("--scratch", type=Path, default=os.getenv("EDA_MCP_SCRATCH"))
    parser.add_argument("--worker-python", type=Path)
    args = parser.parse_args(argv)
    try:
        plan = _plan([w.resolve() for w in args.baseline], args.candidate.resolve())
        with tempfile.TemporaryDirectory(dir=args.scratch, prefix="upgrade-") as directory:
            rows = verify(Path(directory).resolve(), plan, args.template_dir, args.worker_python)
    except Exception as exc:
        print(json.dumps({"passed": False, "error": str(exc)}))
        return 1
    print(json.dumps({"passed": True, "protocols": ["2026-07-28", "2025-11-25"],
                      "config_preserved": True, "pack_preserved": True if args.template_dir else None,
                      "steps": rows}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
