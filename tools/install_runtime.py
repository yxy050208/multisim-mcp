"""Conservative source-install reuse checks. Usable before project dependencies exist."""
from __future__ import annotations

from base64 import urlsafe_b64encode
from collections.abc import Iterable
import csv
from hashlib import sha256
from importlib import metadata
from importlib.machinery import PathFinder
import json
import os
from pathlib import Path
from runpy import run_path
import sys
import sysconfig


def _config(package: Path) -> dict:
    try:
        import tomllib
    except ImportError:  # Python 3.10 without an extra project dependency
        from pip._vendor import tomli as tomllib

    with (package / "pyproject.toml").open("rb") as stream:
        return tomllib.load(stream)


def dependencies_ready(requirements: Iterable[str], extras: tuple[str, ...] = ()) -> bool:
    """Resolve active markers, requested extras and transitive version constraints locally."""
    try:
        from packaging.requirements import Requirement
        from packaging.specifiers import SpecifierSet
        from packaging.utils import canonicalize_name

        pending = [(item, extras) for item in requirements]
        visited = set()
        installed = {}
        while pending:
            text, active = pending.pop()
            req = Requirement(text)
            if req.marker and not any(req.marker.evaluate({"extra": value}) for value in ("", *active)):
                continue
            name = canonicalize_name(req.name)
            if name not in installed:
                dist = metadata.distribution(name)
                installed[name] = dist, dist.metadata
            dist, info = installed[name]
            if req.url or not req.specifier.contains(info["Version"], prereleases=True):
                return False
            key = (name, frozenset(req.extras))
            if key in visited:
                continue
            visited.add(key)
            if not SpecifierSet(info.get("Requires-Python", "")).contains(
                    ".".join(map(str, sys.version_info[:3])), prereleases=True):
                return False
            if not key[1].issubset(info.get_all("Provides-Extra", [])):
                return False
            children = info.get_all("Requires-Dist") or dist.requires or ()
            pending.extend((child, tuple(req.extras)) for child in children)
        return True
    except (ImportError, OSError, TypeError, ValueError, KeyError, AttributeError):
        return False


def _inputs(package: Path, config: dict) -> dict[str, Path]:
    """Mirror the Python sources, declared package data and board assets from setup.py."""
    root = package / "multisim_mcp"
    # Only modules in discovered packages belong in the wheel. The two
    # scripts in register_reference are included separately as board data.
    modules = list(root.rglob("*.py"))
    packages = {p.parent for p in modules if p.name == "__init__.py"}
    paths = {p.relative_to(package).as_posix(): p for p in modules
             if all(parent in packages for parent in p.parents if parent.is_relative_to(root))}
    for pattern in config["tool"]["setuptools"]["package-data"]["multisim_mcp"]:
        for path in root.glob(pattern):
            paths[path.relative_to(package).as_posix()] = path
    references = run_path(str(root / "board_assets.py"))["packaged_references"]
    for relative, source in references(package.parent / "examples"):
        packaged = root / relative
        paths["multisim_mcp/" + relative] = packaged if packaged.is_file() else source
    return paths


def _can_stream(package: Path, config: dict) -> bool:
    """Restrict the local shortcut to the audited pure-Python build recipe."""
    # A new package layout, custom setup hook or build option must first pass
    # the full standard-wheel comparison in test_source_install_cache.
    if (package / "setup.cfg").exists() or any(os.environ.get(key) for key in (
            "PIP_CONFIG_SETTINGS", "PIP_BUILD_CONSTRAINT", "PIP_REQUIRE_HASHES", "PIP_CONSTRAINT",
            "PIP_PREFIX", "PIP_ROOT", "PIP_USER", "PIP_FORCE_REINSTALL")):
        return False
    if ((os.environ.get("PIP_TARGET") or os.environ.get("PIP_IGNORE_INSTALLED"))
            and os.environ.get("PIP_NO_DEPS", "").lower() not in {"true", "1", "yes", "on"}):
        return False
    project = {k: v for k, v in config["project"].items() if k != "version"}
    recipe = json.dumps({**config, "project": project}, sort_keys=True)
    setup = (package / "setup.py").read_text(encoding="utf8")
    return sha256((setup + recipe).encode()).hexdigest() == (
        "bf293df07c0aad438c9c346c72fc28a3ff5b31dd20743775e8e5564f664c5e6f")


def shared_project(package: Path) -> dict | None:
    """Only split out dependencies for the audited static project and ordinary pip installs."""
    try:
        config = _config(package)
        if not os.environ.get("PIP_NO_DEPS") and _can_stream(package, config):
            return config["project"]
    except (ImportError, OSError, TypeError, ValueError, KeyError):
        pass
    return None


def requirements(project: dict, extras: tuple[str, ...]) -> list[str]:
    needed = list(project["dependencies"])
    for group in extras:
        needed.extend(project["optional-dependencies"][group])
    return needed


def _stream_wheel(package: Path, directory: Path) -> None:
    """Use the build backend's metadata and wheel writer without two staging copies."""
    from setuptools import Distribution
    from setuptools.build_meta import prepare_metadata_for_build_wheel
    from setuptools.command.bdist_wheel import bdist_wheel
    from wheel.wheelfile import WheelFile

    config = _config(package)
    if not _can_stream(package, config):
        raise ValueError("Use standard pip build for this configuration")
    inputs = _inputs(package, config)
    if "multisim_mcp/__init__.py" not in inputs:
        raise ValueError("Missing package root")
    info = directory / prepare_metadata_for_build_wheel(str(directory))
    project = config["project"]
    dist = metadata.Distribution.at(info)
    if (dist.version != project["version"] or dist.metadata["Name"] != project["name"]
            or not _metadata_matches(dist, project)):
        raise ValueError("Unexpected dependencies or entry points")
    builder = bdist_wheel(Distribution({"name": project["name"], "version": project["version"]}))
    builder.ensure_finalized()
    if builder.get_tag() != ("py3", "none", "any") or info.name != builder.wheel_dist_name + ".dist-info":
        raise ValueError("Expected a universal wheel")
    builder.write_wheelfile(str(info))
    with WheelFile(str(directory / (builder.wheel_dist_name + "-py3-none-any.whl")), "w") as wheel:
        for name, source in sorted(inputs.items()):
            wheel.write(str(source), name)
        for source in sorted(info.rglob("*")):
            if source.is_file():
                wheel.write(str(source), source.relative_to(directory).as_posix())


def _search_path(package: Path) -> list[str]:
    # install.py adds its source directory for generating snippets. The client
    # runs the interpreter outside the checkout and must find a real install.
    return [p for p in sys.path if p and Path(p).resolve() != package]


def _metadata_matches(dist: metadata.Distribution, project: dict) -> bool:
    from packaging.requirements import Requirement
    scripts = {e.name: e.value for e in dist.entry_points if e.group == "console_scripts"}
    expected_deps = list(project["dependencies"])
    for group, requirements in project.get("optional-dependencies", {}).items():
        expected_deps.extend(f'{req}; extra == "{group}"' for req in requirements)
    return (scripts == project["scripts"] and
            set(map(Requirement, expected_deps)) == set(map(Requirement, dist.requires or ())))


def _installed(package: Path, config: dict, extras: tuple[str, ...]) -> bool:
    """Match the interpreter's actual import location, script and installed bytes."""
    if any(os.environ.get(key) for key in ("PIP_FORCE_REINSTALL", "PIP_IGNORE_INSTALLED",
                                           "PIP_PREFIX", "PIP_ROOT", "PIP_USER", "PIP_CONSTRAINT")):
        return False
    search = _search_path(package)
    dist = next(metadata.distributions(name="multisim-mcp", path=search))
    project = config["project"]
    if dist.version != project["version"] or any(
            extra not in project.get("optional-dependencies", {}) for extra in extras):
        return False
    root = Path(dist.locate_file("")).resolve()
    target = os.environ.get("PIP_TARGET")
    if target and Path(target).resolve() != root:
        return False
    spec = PathFinder.find_spec("multisim_mcp", search)
    if not spec or Path(spec.origin).resolve() != root / "multisim_mcp/__init__.py":
        return False
    if not _metadata_matches(dist, project) or not dependencies_ready(dist.requires or (), extras):
        return False
    # Python 3.13 filters missing paths out of Distribution.files. In particular
    # the launcher's staging path disappears after a pip --target install.
    records = {name: digest for name, digest, _ in csv.reader(dist.read_text("RECORD").splitlines())
               if not name.endswith(".pyc")}
    expected = _inputs(package, config)
    if set(expected) != {k for k in records if k.startswith("multisim_mcp/")}:
        return False
    script = "multisim-mcp.exe" if os.name == "nt" else "multisim-mcp"
    info = f"multisim_mcp-{dist.version}.dist-info/"
    if info + "RECORD" not in records or not any(Path(k).name == script for k in records):
        return False
    for name, digest in records.items():
        path = root / name
        if name == info + "RECORD":
            # Re-evaluate the build when its instructions or metadata changed.
            if any((package / source).stat().st_mtime_ns > path.stat().st_mtime_ns
                   for source in ("setup.py", "pyproject.toml", "README.md", "LICENSE")):
                return False
            continue
        if path.name == script:
            if target:  # pip --target retains RECORD paths relative to its staging area.
                path = root / "bin" / script
            elif path.resolve() != Path(sysconfig.get_path("scripts")).resolve() / script:
                return False
            if not os.access(path, os.X_OK):
                return False
        elif name not in expected and not (name.startswith(info) and ".." not in Path(name).parts):
            return False
        data = path.read_bytes()
        # A relocated environment can have a byte-perfect but stale launcher.
        # Both pip's Windows launcher and its POSIX wrapper embed this path.
        if path.name == script and sys.executable.encode("utf-8") not in data:
            return False
        if "sha256=" + urlsafe_b64encode(sha256(data).digest()).rstrip(b"=").decode() != digest:
            return False
        if name in expected and data != expected[name].read_bytes():
            return False
    return True


def inspect_runtime(package: Path, extras: tuple[str, ...] = ()) -> dict[str, bool]:
    """Any uncertainty keeps the normal pip dependency resolution and build path."""
    ready = local_build = same_version = deps_ready = stream = False
    try:
        config = _config(package)
        project = config["project"]
        dist = next(metadata.distributions(name="multisim-mcp", path=_search_path(package)), None)
        same_version = dist is not None and dist.version == project["version"]
        ready = same_version and _installed(package, config, extras)
        if not ready:
            local_build = dependencies_ready(config["build-system"]["requires"])
            stream = local_build and _can_stream(package, config)
        if not ready and (same_version or stream):
            deps_ready = dependencies_ready(requirements(project, extras))
    except (ImportError, OSError, StopIteration, TypeError, ValueError, KeyError, AttributeError, csv.Error):
        pass
    return {"ready": ready, "local_build": local_build, "same_version": same_version,
            "deps_ready": deps_ready, "stream": stream}


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--stream-wheel":
        _stream_wheel(Path.cwd(), Path(sys.argv[2]))
        sys.exit(0)
    if sys.maxsize > 2**32 or sys.version_info < (3, 10):
        sys.exit("The Multisim worker requires 32-bit Python 3.10 or newer.")
    print(json.dumps(inspect_runtime(Path(__file__).resolve().parents[1] / "mcp_server")))
