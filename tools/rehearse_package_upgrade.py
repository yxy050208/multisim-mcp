"""Install, upgrade and restore the published package in a dedicated virtual environment."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
from urllib.parse import urlsplit
from urllib.request import url2pathname
import venv
import zipfile


PUBLISHED_VERSION = "1.3.2"
PUBLISHED_WHEEL_SHA256 = "0335a8d1cd96a96e09c0d8caabec9ce60e3a99825a618ee5c5fa710a3fa5eef0"
CHECK = Path(__file__).with_name("check_installed_upgrade.py").resolve()


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def interpreter(environment: Path) -> Path:
    return environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def inventory(python: Path) -> dict[str, str]:
    result = subprocess.check_output([str(python), "-I", "-m", "pip", "list", "--format=json"])
    return {p["name"].lower(): p["version"] for p in json.loads(result)}


def check_origin(python: Path, archive: Path) -> int:
    query = ("import importlib.metadata as m,json; d=m.distribution('multisim-mcp'); "
             "print(json.dumps([d.read_text('direct_url.json'),str(d.locate_file(''))]))")
    origin_text, site = json.loads(subprocess.check_output([str(python), "-I", "-c", query]))
    origin = json.loads(origin_text)
    location = urlsplit(origin["url"])
    assert location.scheme == "file" and location.netloc in ("", "localhost")
    assert Path(url2pathname(location.path)).samefile(archive)
    # Older pip can write an empty archive_info or just the deprecated "hash" field.
    info = origin["archive_info"]
    expected = digest(archive)
    if "sha256" in info.get("hashes", {}):
        assert info["hashes"]["sha256"] == expected
    if info.get("hash", "").startswith("sha256="):
        assert info["hash"] == "sha256=" + expected
    # pip rewrites RECORD to include the console script and its own installation metadata.
    with zipfile.ZipFile(archive) as wheel:
        files = [item for item in wheel.infolist() if not item.is_dir() and not item.filename.endswith(".dist-info/RECORD")]
        assert files
        for item in files:
            assert (Path(site) / item.filename).read_bytes() == wheel.read(item), item.filename
    return len(files)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--dist", required=True, type=Path)
    parser.add_argument("--directory", required=True, type=Path)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--lceda", action="store_true")
    args = parser.parse_args()
    source, dist, root = args.source.resolve(), args.dist.resolve(), args.directory.resolve()
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=source, text=True).strip()
    assert commit == args.commit, (commit, args.commit)
    version = json.loads((source / "server.json").read_bytes())["version"]
    wheel = dist / f"multisim_mcp-{version}-py3-none-any.whl"
    filenames = {wheel.name, f"multisim_mcp-{version}.tar.gz", f"multisim-mcp-dsh-plugin-{version}.tgz"}
    sums = {name: value for value, name in (line.split() for line in (dist / "SHA256SUMS.txt").read_text().splitlines())}
    assert sums.keys() == filenames and all(digest(dist / name) == value for name, value in sums.items())
    root.mkdir(parents=True, exist_ok=False)
    evidence = root / "evidence"
    evidence.mkdir()
    # All package changes stay in new venvs, including removal of candidate-only dependencies.
    env = {k: v for k, v in os.environ.items()
           if k not in {"PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"} and not k.startswith("MULTISIM_MCP_")}
    env.update(PYTHONNOUSERSITE="1", PYTHONUTF8="1", PIP_DISABLE_PIP_VERSION_CHECK="1")

    def run(*command: object) -> None:
        subprocess.run(list(map(str, command)), check=True, cwd=root, env=env)

    environment = root / "universal"
    venv.create(environment, with_pip=True)
    python = interpreter(environment)
    cli = python.with_name("multisim-mcp.exe" if os.name == "nt" else "multisim-mcp")
    published = root / f"multisim_mcp-{PUBLISHED_VERSION}-py3-none-any.whl"
    run(python, "-m", "pip", "download", "--index-url", "https://pypi.org/simple", "--no-deps",
        "--only-binary=:all:", "--dest", root, f"multisim-mcp=={PUBLISHED_VERSION}")
    assert digest(published) == PUBLISHED_WHEEL_SHA256
    original = root / "published.json"
    summary = {"commit": commit, "candidate_version": version, "archives": sums,
               "published_wheel_sha256": digest(published), "python": sys.version.split()[0],
               "platform": sys.platform, "bits": struct.calcsize("P") * 8, "verified_installed_files": {}}
    for stage, archive, expected in (("baseline", published, PUBLISHED_VERSION),
                                    ("candidate", wheel, version), ("rollback", published, PUBLISHED_VERSION)):
        run(python, "-m", "pip", "install", "--upgrade", archive)
        summary["verified_installed_files"][stage] = check_origin(python, archive)
        if stage == "baseline":
            baseline = inventory(python)
            run(cli, "config", "--client", "generic", "--output", original)
            summary["original_config_sha256"] = digest(original)
        if stage == "rollback":
            current = inventory(python)
            added = sorted(current.keys() - baseline.keys())
            if added:
                run(python, "-m", "pip", "uninstall", "-y", *added)
            changed = [f"{name}=={v}" for name, v in baseline.items() if current.get(name) != v]
            if changed:
                run(python, "-m", "pip", "install", *changed)
            assert inventory(python) == baseline
            summary["restored_distributions"] = len(baseline)
        run(python, "-m", "pip", "check")
        run(cli, "config", "--client", "generic", "--output", root / "existing-client.json", "--force")
        for platform, filename in (("all", "eda.json"), ("lceda-pro", "eda-lceda-pro.json")):
            generated = root / ("current-" + filename)
            run(cli, "config", "--client", "generic", "--platform", platform, "--tool-profile", "full",
                "--output", generated, "--force")
            if stage == "baseline":
                (root / filename).write_bytes(generated.read_bytes())
                summary[filename + "_sha256"] = digest(generated)
            assert digest(root / filename) == summary[filename + "_sha256"]
        flags = []
        if args.worker:
            flags.append("--worker")
        run(python, CHECK, root, expected, *flags, "--report", evidence / (stage + ".json"))
        assert digest(original) == summary["original_config_sha256"]
        if stage == "candidate":
            run(python, source / "install.py", "--client", "generic", "--output-dir", root / "connections")
            run(python, CHECK, root, version, "--source-installer")
            run(python, "-m", "pip", "install", "--no-deps", "--force-reinstall", wheel)
            check_origin(python, wheel)
    assert (evidence / "baseline.json").read_bytes() == (evidence / "rollback.json").read_bytes()

    if args.lceda:
        single = root / "easyeda"
        venv.create(single, with_pip=True)
        easyeda = interpreter(single)
        snippets = root / "easyeda-connection"
        run(easyeda, source / "install.py", "lceda-pro", "--client", "generic", "--output-dir", snippets)
        run(easyeda, "-m", "pip", "check")
        run(easyeda, CHECK, snippets, version, "--lceda-installer", "--report", evidence / "easyeda.json")
        # Run manufacturing checks against the installed package, outside the source tree.
        run(easyeda, "-m", "unittest", "discover", "-s", source / "mcp_server/tests", "-p", "test_lceda_f*.py", "-v")
    (evidence / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()
