"""Run one KiCad version against the original schematic, PCB and project rules in a scratch project."""
import json
import os
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory

from .board_revisions import digest, native
from .kicad_backend import resolve_kicad_cli
from .kicad_records import document, properties


def stage_project(pcb, dest):
    root = pcb.parent
    hashes = {}

    def copy(path):
        path = path.resolve(strict=True)
        if not path.is_relative_to(root):
            raise ValueError("A project dependency is outside the board directory; supply native evidence for this layout")
        rel = path.relative_to(root)
        (dest/rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, dest/rel)
        hashes[rel.as_posix()] = digest(dest/rel)

    def dependency(value, directory):
        value = value.replace("${KIPRJMOD}", str(root))
        return directory/value

    copy(pcb)
    for suffix in (".kicad_pro", ".kicad_dru"):
        if pcb.with_suffix(suffix).is_file():
            copy(pcb.with_suffix(suffix))
    pending = [pcb.with_suffix(".kicad_sch")]
    while pending:
        path = pending.pop().resolve()
        if path.is_relative_to(root) and path.relative_to(root).as_posix() in hashes:
            continue
        copy(path)
        schematic = document(path.read_text(encoding="utf-8-sig"), "kicad_sch")
        for sheet in schematic.children("sheet"):
            fields = {key.casefold(): rec for key, rec in properties(sheet).items()}
            pending.append(dependency(fields["sheetfile"].values(3)[2], path.parent))
    for table, kind in (("sym-lib-table", "sym_lib_table"), ("fp-lib-table", "fp_lib_table")):
        path = root/table
        if not path.is_file():
            continue
        copy(path)
        for lib in document(path.read_text(encoding="utf-8-sig"), kind).children("lib"):
            uri = next(lib.children("uri")).values(2)[1]
            # Global library locations remain available through the operator's own KiCad environment.
            if "://" in uri or ("${" in uri and "${KIPRJMOD}" not in uri):
                continue
            local = dependency(uri, root)
            if local.resolve().is_relative_to(root) and local.exists():
                if local.is_dir():
                    for module in local.glob("*.kicad_mod"):
                        copy(module)
                else:
                    copy(local)
    return hashes


def findings(data, name):
    if data.get("$schema", "").rsplit("/", 1)[-1] != f"{name}.v1.json":
        raise ValueError(f"Unexpected KiCad {name} JSON format")
    groups = ([(s["path"], s["violations"]) for s in data["sheets"]] if name == "erc" else
              [(key, data[key]) for key in ("violations", "unconnected_items", "schematic_parity")])
    if not groups:
        raise ValueError(f"Incomplete KiCad {name} report")
    rows = []
    for section, issues in groups:
        for issue in issues:
            if issue.get("excluded") or issue["severity"] not in ("error", "warning"):
                continue
            objects = []
            for item in issue["items"]:
                label = item["description"]
                uid = item.get("uuid")
                pin = re.search(r"\bPin\s+([^\s\[]+)", label) if name == "erc" else None
                objects.append((uid + (":pin=" + pin[1] if pin else "")) if uid and uid.strip("0-") else label)
            rows.append({"section": section, "rule": issue["type"], "severity": issue["severity"],
                         "objects": sorted(objects) or [issue["description"]]})
    return rows


def native_evidence(path, dest, version):
    pcb = Path(path).resolve(strict=True)
    if pcb.suffix.lower() != ".kicad_pcb":
        raise ValueError("Native rule runs require a .kicad_pcb with its matching .kicad_sch")
    cli, version = resolve_kicad_cli(version)
    with TemporaryDirectory(prefix="eda-eco-") as tmp:
        project = Path(tmp)
        inputs = stage_project(pcb, project)
        file = project/pcb.name
        data = {"schema": "eda-review-evidence-v1", "board_sha256": inputs[pcb.name],
                "engine": "KiCad", "version": version, "scope": "error+warning; DRC includes copper, unrouted and schematic parity",
                "inputs_sha256": inputs, "reports_sha256": {}}
        for name, command, source, options in (
            ("erc", "sch", file.with_suffix(".kicad_sch"), []),
            ("drc", "pcb", file, ["--schematic-parity", "--all-track-errors"]),
        ):
            target = dest/(name + ".json")
            native(cli, {**os.environ, "LC_ALL": "C", "LANG": "C"}, command, name, "--format", "json",
                   "--severity-error", "--severity-warning", *options, "-o", target, source)
            raw = json.loads(target.read_bytes())
            if raw["kicad_version"] != version or set(raw["included_severities"]) != {"error","warning"}:
                raise ValueError(f"Unexpected {name} engine or severity settings")
            data["reports_sha256"][name] = digest(target)
            data[name] = findings(raw, name)
    return data
