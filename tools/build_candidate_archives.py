"""Build checksummed release archives from a clean checkout of the requested commit."""

from __future__ import annotations

import argparse
import copy
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile


def normalize_sdist(path: Path, epoch: int) -> None:
    """Remove checkout and wall-clock timestamps while preserving all member data."""
    temporary = path.with_suffix(".partial")
    with tarfile.open(path, "r:gz") as source, temporary.open("wb") as output:
        with gzip.GzipFile(filename="", fileobj=output, mode="wb", mtime=epoch, compresslevel=9) as compressed:
            with tarfile.open(fileobj=compressed, mode="w|", format=tarfile.PAX_FORMAT) as target:
                for member in sorted(source.getmembers(), key=lambda item: item.name):
                    if not (member.isdir() or member.isfile()):
                        raise ValueError(f"Unexpected source distribution member: {member.name}")
                    info = copy.copy(member)
                    info.uid = info.gid = 0
                    info.uname = info.gname = ""
                    info.mtime = epoch
                    info.pax_headers = {k: v for k, v in member.pax_headers.items()
                                        if k not in {"atime", "ctime", "mtime", "uid", "gid", "uname", "gname"}}
                    target.addfile(info, source.extractfile(member) if member.isfile() else None)
    temporary.replace(path)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--commit", required=True)
    args = parser.parse_args()
    source = args.source.resolve()
    output = args.output.resolve()
    if output.is_relative_to(source):
        raise ValueError("Keep archives outside the checkout")
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise ValueError(f"Expected an empty output directory: {output}")

    def git(*options: str) -> str:
        return subprocess.check_output(["git", *options], cwd=source, text=True).strip()

    commit = git("rev-parse", "HEAD")
    if commit != args.commit or git("status", "--porcelain", "--ignored", "--untracked-files=all"):
        raise ValueError(f"Expected a clean checkout of {args.commit}, found {commit}")
    epoch = int(git("show", "-s", "--format=%ct", "HEAD"))
    version = json.loads((source / "server.json").read_bytes())["version"]
    env = {**os.environ, "SOURCE_DATE_EPOCH": str(epoch), "PYTHONHASHSEED": "0", "TZ": "UTC",
           "PYTHONPATH": "", "PYTHONDONTWRITEBYTECODE": "1", "PIP_NO_INDEX": "1", "npm_config_offline": "true"}

    def run(*command: object) -> None:
        subprocess.run(list(map(str, command)), cwd=source, env=env, check=True)

    run(sys.executable, "tools/release_audit.py", "--json")
    run(sys.executable, "-m", "build", "--no-isolation", "--outdir", output, source / "mcp_server")
    sdist, = output.glob("*.tar.gz")
    normalize_sdist(sdist, epoch)
    run(sys.executable, "tools/check_mcp_package.py", "--dist", output, "--version", version)
    run(sys.executable, "tools/check_dsh_plugin_release.py", "--expected-version", version, "--json")
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if not npm:
        raise RuntimeError("npm is required to build the DSH bundle")
    pack = subprocess.check_output([npm, "pack", "--ignore-scripts", "--offline", "--json", "--pack-destination", str(output)],
                                   cwd=source / "integrations/deepseek-harness", env=env)
    pack_record = output.parent / "npm-pack.json"
    pack_record.write_bytes(pack)
    run(sys.executable, "tools/check_npm_pack_result.py", pack_record, "--expected-version", version)
    archives = sorted(output.iterdir())
    if len(archives) != 3:
        raise ValueError(f"Unexpected release files: {archives}")
    manifest = "".join(f"{hashlib.sha256(item.read_bytes()).hexdigest()}  {item.name}\n" for item in archives)
    (output / "SHA256SUMS.txt").write_text(manifest, encoding="ascii", newline="\n")
    print(f"Release source {commit}\n{manifest}", flush=True)


if __name__ == "__main__":
    main()
