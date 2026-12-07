"""Editable KiCad projects and independent readback through the native CLI."""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from xml.etree import ElementTree as ET

from .eda_backend import BackendCapabilities, BackendDiagnostic, BackendExecution, SchematicRequest, SimulationRequest
from .eda_core import Artifact, ArtifactSet, CircuitDesign, _derived_identifier
from .kicad_schematic import KiCadProject
from .kicad_footprints import PATTERNS
from .kicad_symbols import ICS, LIBRARY, RECORDED_VERSIONS, SYMBOLS


def _cli_candidates():
    override = os.environ.get("MULTISIM_MCP_KICAD_CLI")
    if override:
        yield Path(override)
        return
    installed = shutil.which("kicad-cli")
    if installed:
        yield Path(installed)
    for variable, path in (("LOCALAPPDATA", "multisim-mcp/tools/kicad"), ("ProgramW6432", "KiCad"),
                           ("ProgramFiles", "KiCad")):
        if variable in os.environ:
            root = Path(os.environ[variable]) / path
            versions = [p for p in root.glob("*") if re.fullmatch(r"\d+(\.\d+)*", p.name)]
            for version in sorted(versions, key=lambda p: tuple(map(int, p.name.split("."))), reverse=True):
                yield version / "bin" / "kicad-cli.exe"
    yield Path("/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli")


def resolve_kicad_cli(required_version: str | None = None, *, required_major: int | None = None) -> tuple[Path, str]:
    if required_version is not None and not re.fullmatch(r"(?:9|10)\.\d+\.\d+", required_version):
        raise ValueError("Specify an exact KiCad 9 or 10 release such as 9.0.9")
    if required_version and required_major and int(required_version.split(".")[0]) != required_major:
        raise ValueError(f"This operation requires KiCad {required_major}; requested {required_version}")
    found = []
    for candidate in dict.fromkeys(_cli_candidates()):
        if not candidate.is_file():
            continue
        try:
            result = subprocess.run([str(candidate), "version"], capture_output=True, text=True,
                                    encoding="utf-8", errors="replace", timeout=10, check=True)
        except (OSError, subprocess.SubprocessError) as exc:
            found.append(str(exc))
            continue
        match = re.fullmatch(r"((?:9|10)\.\d+\.\d+)(?:[+~-][^\s]+)?", result.stdout.strip())
        if (match and (required_version is None or match[1] == required_version)
                and (required_major is None or int(match[1].split(".")[0]) == required_major)):
            return candidate.resolve(), match[1]
        found.append(f"{candidate} reported {result.stdout.strip()!r}")
    detail = ", ".join(found) if found else "no executable found"
    raise FileNotFoundError(f"KiCad CLI {required_version or required_major or '9 or 10'} required ({detail}). "
                            "Set MULTISIM_MCP_KICAD_CLI to its executable or use generation-only mode.")


def verify_native_netlist(project: KiCadProject, path: Path) -> dict:
    """Compare names, sheet scopes, values, symbols and physical pin numbers, including ground."""
    document = ET.parse(path).getroot()
    if document.tag != "export" or any(document.find(section) is None for section in ("design", "components", "nets")):
        raise ValueError("KiCad did not return a complete XML netlist")
    problems = []
    sheets = Counter(item.get("name") for item in document.findall("design/sheet"))
    expected_sheets = Counter(i.sheet_path for group in project.instances.values() for i in group)
    if sheets != expected_sheets:
        problems.append("Sheet instance paths or multiplicities differ")
    components = document.findall("components/comp")
    refs = Counter(c.get("ref") for c in components)
    if refs != Counter(project.components.keys()):
        problems.append("Missing, duplicate or unexpected component references")
    for symbol in project.symbols.values():
        if symbol.package or symbol.simulation_only:
            pins = document.findall(f"libparts/libpart[@lib='{LIBRARY}'][@part='{symbol.name}']/pins/pin")
            actual_pins = Counter((pin.get("num"), pin.get("name"), pin.get("type")) for pin in pins)
            if actual_pins != Counter((pin.number, pin.name, pin.electrical) for pin in symbol.pins):
                problems.append(f"{symbol.name}: native pin names, numbers or electrical types differ")
    for component in components:
        ref = component.get("ref")
        expected = project.components.get(ref)
        if expected is None:
            continue
        library = component.find("libsource")
        sheet = component.find("sheetpath")
        if (library is None or library.get("lib") != LIBRARY or library.get("part") != expected["symbol"]
                or component.findtext("value") != expected["value"] or sheet is None
                or sheet.get("names") != expected["source"].rsplit("/", 1)[0] + "/"):
            problems.append(f"{ref}: symbol, value or sheet path differs from {expected['source']}")
        if component.findtext("footprint", "") != expected.get("footprint", ""):
            problems.append(f"{ref}: footprint assignment differs from {expected['source']}")
        if project.symbols[expected["symbol"]].simulation_only:
            properties = {prop.get("name") for prop in component.findall("property")}
            if not {"exclude_from_bom", "exclude_from_board"} <= properties:
                problems.append(f"{ref}: simulation source is included in assembly")
    actual = {}
    for net in document.findall("nets/net"):
        name = net.get("name")
        if not name:
            raise ValueError("KiCad returned an unnamed net")
        name = name if name == "0" or name.startswith("/") else "/" + name
        if name in actual:
            problems.append(f"Duplicate net {name}")
        nodes = [(n.get("ref", ""), n.get("pin", "")) for n in net.findall("node")]
        if len(set(nodes)) != len(nodes):
            problems.append(f"Duplicate endpoint on {name}")
        actual[name] = set(nodes)
    for name in sorted(project.nets.keys() | actual.keys()):
        expected, received = project.nets.get(name, set()), actual.get(name, set())
        if name not in actual or name not in project.nets or expected != received:
            problems.append(f"{name}: missing {sorted(expected - received)[:8]}, "
                            f"unexpected {sorted(received - expected)[:8]}")
    return {"matched": not problems, "sheet_instances": sum(sheets.values()), "components": len(components),
            "nets": len(actual), "pins": sum(map(len, actual.values())), "mismatch_count": len(problems),
            "mismatches": problems[:32]}


def _native_export(cli: Path, version: str, stage: Path, project: KiCadProject,
                   verify: bool, render_pdf: bool) -> dict:
    root = stage / project.files[""]
    config = stage.parent / "config"
    series_config = config / ".".join(version.split(".")[:2])
    series_config.mkdir(parents=True)
    # A fresh KiCad 9 Windows profile can crash during ERC while populating its
    # stock footprint table. This export uses only its own project library.
    for table in ("sym_lib_table", "fp_lib_table"):
        (series_config / table.replace("_", "-")).write_text(f"({table} (version 7))\n", encoding="utf-8")
    env = {**os.environ, "KICAD_CONFIG_HOME": str(config)}

    def run(args: list[str], output: str) -> None:
        target = stage / output
        result = subprocess.run([str(cli), "sch", *args, "-o", str(target), str(root)],
                                capture_output=True, encoding="utf-8", errors="replace", env=env, timeout=120)
        if result.returncode or not target.is_file() or not target.stat().st_size:
            raise RuntimeError(f"KiCad {version} {' '.join(args)} failed ({result.returncode}): "
                               f"{(result.stderr or result.stdout).strip()[:2000]}")

    report = {"engine_version": version, "native_verified": False}
    if verify:
        run(["export", "netlist", "--format", "kicadxml"], "netlist.xml")
        report["topology"] = verify_native_netlist(project, stage / "netlist.xml")
        run(["erc", "--format", "json", "--severity-all"], "erc.json")
        erc = json.loads((stage / "erc.json").read_text(encoding="utf-8"))
        expected = Counter(i.sheet_path for group in project.instances.values() for i in group)
        if (erc["kicad_version"] != version or Counter(s["path"] for s in erc["sheets"]) != expected
                or not {"warning", "error"}.issubset(erc["included_severities"])):
            raise ValueError("Incomplete native KiCad ERC report")
        violations = Counter(v["severity"] for s in erc["sheets"] for v in s["violations"])
        report["erc_violations"] = dict(violations)
        report["native_verified"] = report["topology"]["matched"] and not violations
        packages = sorted({s.package for s in project.symbols.values() if s.package})
        fields = "Reference,Value"
        if packages:
            fields += ",Footprint"
            saved = stage.parent / "native.pretty"
            subprocess.run([str(cli), "fp", "upgrade", "--force", "-o", str(saved),
                            str(stage / "circuit-footprints.pretty")], check=True, capture_output=True,
                           env=env, timeout=120)
            report["footprint_pads"] = {package: PATTERNS[package].verify_resaved(saved / f"{package}.kicad_mod")
                                        for package in packages}
        run(["export", "bom", "--fields", fields, "--labels", fields], "bom.csv")
    if render_pdf:
        run(["export", "pdf"], "schematic.pdf")
    return report


class KiCadBackend:
    backend_id = "kicad"

    def __init__(self, required_version: str | None = None) -> None:
        self.required_version = required_version

    def discover_capabilities(self) -> BackendCapabilities:
        return BackendCapabilities(
            backend_id=self.backend_id, display_name="KiCad editable schematics", operations=("validate", "schematic"),
            analyses=(), platforms=("windows", "linux", "macos"), requires_local_runtime=False,
            supports_editable_schematic=True, supports_vendor_models=False, supports_batch=True,
            engine_versions=RECORDED_VERSIONS, design_schema_versions=(1, 2),
            features=("batch", "editable-schematic", "hierarchical-schematic", "native-netlist-readback",
                      "vector-bus", "hierarchical-vector-bus", "project-footprints",
                      "functional-board-generation", "board-revision-comparison"),
            metadata={"cli_required_for": ["native verification", "PDF preview"],
                      "symbol_kinds": sorted((*SYMBOLS, "IC")), "ic_models": sorted(ICS), "native_format": "20231120",
                      "board_families": ["bridge-sar", "shift-register", "dual-sar", "simultaneous-sar"],
                      "board_revision_inputs": {"direct": ["EAGLE XML", "IPC-2581"], "native": ["KiCad PCB"],
                                                "kicad_10_import": ["Altium PcbDoc", "EasyEDA Standard PCB", "PADS ASCII"]}},
        )

    def validate_design(self, design: CircuitDesign) -> tuple[BackendDiagnostic, ...]:
        try:
            project = KiCadProject(design, "circuit")
            for scope in project.instances:
                project.render_sheet(scope)
        except ValueError as exc:
            return (BackendDiagnostic("error", "kicad-design-unsupported", str(exc)),)
        return ()

    def capabilities_for_version(self, version: str) -> BackendCapabilities:
        profile = self.discover_capabilities()
        if version not in profile.engine_versions:
            try:
                _, detected = resolve_kicad_cli(version)
            except (FileNotFoundError, ValueError):
                return profile
            return replace(profile, engine_versions=(*profile.engine_versions, detected))
        return profile

    def create_schematic(self, request: SchematicRequest) -> BackendExecution:
        if (request.image_path or request.open_after_build or request.include_experimental_probes or request.probe_nets
                or request.overwrite or request.component_positions or request.min_sheet_size or request.require_layout_pass
                or request.component_orientations or request.critical_nets):
            raise ValueError("KiCad export supports new project directories, automatic placement and an optional PDF")
        if not isinstance(request.verify, bool):
            raise ValueError("verify must be a boolean")
        project = KiCadProject(request.design, request.file_stem)
        destination = Path(request.output_directory).expanduser().absolute()
        if os.path.lexists(destination):
            raise FileExistsError(f"KiCad output directory already exists: {destination}")
        runtime = resolve_kicad_cli(self.required_version) if request.verify or request.render_image or self.required_version else None
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".kicad-export-", dir=destination.parent) as temporary:
            stage = Path(temporary) / "project"
            stage.mkdir()
            project.write(stage)
            files = {p.relative_to(stage).as_posix() for p in stage.rglob("*") if p.is_file()}
            report = {"engine_version": None, "native_verified": False}
            if runtime:
                report = _native_export(*runtime, stage, project, request.verify, request.render_image)
            files.add("verification.json")
            if request.verify:
                files.update(("netlist.xml", "erc.json", "bom.csv"))
            if request.render_image:
                files.add("schematic.pdf")
            (stage / "verification.json").write_text(json.dumps(
                {**report, "source_components": project.components}, indent=2, ensure_ascii=False), encoding="utf-8")
            publication = Path(temporary) / "publication"
            publication.mkdir()
            artifacts = []
            key = hashlib.sha256(str(destination).encode("utf-8")).hexdigest()[:12]
            manifest_id = _derived_identifier(request.design.design_id, self.backend_id, "schematic", key)
            for name in sorted(files):
                path = stage / name
                mime = {".pdf": "application/pdf", ".json": "application/json", ".xml": "application/xml",
                        ".csv": "text/csv"}.get(path.suffix, "text/plain")
                kind = {".kicad_sch": "schematic", ".kicad_mod": "footprint"}.get(path.suffix, "file")
                artifacts.append(Artifact(_derived_identifier(manifest_id, name), path.name, kind,
                                          str(destination / name), mime, path.stat().st_size,
                                          hashlib.sha256(path.read_bytes()).hexdigest()))
                target = publication / name
                target.parent.mkdir(exist_ok=True, parents=True)
                path.rename(target)
            manifest = ArtifactSet(manifest_id, request.design.design_id, self.backend_id, tuple(artifacts),
                                   {"output_directory": str(destination)})
            success = not request.verify or report["native_verified"]
            diagnostics = () if success else (BackendDiagnostic("error", "kicad-native-check-failed",
                "KiCad returned connectivity differences or ERC findings. See verification.json and erc.json."),)
            result = BackendExecution(self.backend_id, "schematic", success, manifest, diagnostics, {
                **report, "project": str(destination / (project.name + ".kicad_pro")),
                "sheet_files": len(project.instances), "verification_requested": request.verify})
            if os.path.lexists(destination):
                raise FileExistsError(f"KiCad output directory already exists: {destination}")
            publication.rename(destination)
        return result

    def simulate(self, request: SimulationRequest) -> BackendExecution:
        raise ValueError("KiCad backend supports schematic export and validation")
