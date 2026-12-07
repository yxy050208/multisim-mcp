"""Export revision-bound KiCad manufacturing artwork and review a specified breakaway variant."""

import json
import math
from pathlib import Path
import shutil

from .board_revisions import digest, kicad_environment, native, save_json
from .kicad_backend import resolve_kicad_cli


def validate_cut_fixture(spec):
    if not isinstance(spec, dict) or set(spec) != {"retain_x_mm", "slot_width_mm", "rails"}:
        raise ValueError("cut_fixture requires retain_x_mm, slot_width_mm and rails")
    cuts, width, rails = spec["retain_x_mm"], spec["slot_width_mm"], spec["rails"]

    def numeric(n):
        return type(n) in (int, float) and math.isfinite(n)

    if not isinstance(cuts, list) or len(cuts) != 2 or not all(map(numeric, cuts)) or cuts[0] >= cuts[1]:
        raise ValueError("retain_x_mm must be two increasing finite coordinates")
    if not numeric(width) or width <= 0 or not isinstance(rails, list) or not rails:
        raise ValueError("Expected a positive slot width and at least one rail")
    names = set()
    for rail in rails:
        if not isinstance(rail, dict) or set(rail) != {"net", "source"}:
            raise ValueError("Each rail requires its net and source [reference, pad]")
        name, source = rail["net"], rail["source"]
        if (
            not isinstance(name, str)
            or not name.strip()
            or name in names
            or not isinstance(source, list)
            or len(source) != 2
            or not all(isinstance(s, str) and s.strip() for s in source)
        ):
            raise ValueError("Expected distinct named rails and physical source pads")
        names.add(name)


def fabrication_files(cli, version, source, folder):
    pcb = folder.parent / source.name
    if not pcb.is_file():
        shutil.copyfile(source, pcb)
        project = source.with_suffix(".kicad_pro")
        if project.is_file():
            shutil.copyfile(project, pcb.with_suffix(".kicad_pro"))
    if digest(source) != digest(pcb):
        raise ValueError("Staged PCB differs from source before plotting")
    env = kicad_environment(folder, version)
    native(
        cli,
        env,
        "pcb",
        "export",
        "gerbers",
        "--layers",
        "F.Cu,B.Cu,Edge.Cuts",
        "--no-protel-ext",
        "-o",
        folder,
        pcb,
    )
    native(
        cli,
        env,
        "pcb",
        "export",
        "drill",
        "--format",
        "excellon",
        "--excellon-separate-th",
        "--excellon-units",
        "mm",
        "--drill-origin",
        "absolute",
        "-o",
        folder,
        pcb,
    )
    files = {}
    for p in folder.glob("*.gbr"):
        head = p.read_text(encoding="utf-8-sig")[:1600]
        for key, signature in (("F.Cu", "Copper,L1,Top"), ("B.Cu", "Copper,L2,Bot"), ("profile", "Profile,")):
            if "TF.FileFunction," + signature in head:
                if key in files:
                    raise ValueError(f"Duplicate artwork for {key}")
                files[key] = p
    files.update(plated=folder / (pcb.stem + "-PTH.drl"), nonplated=folder / (pcb.stem + "-NPTH.drl"))
    if set(files) != {"F.Cu", "B.Cu", "profile", "plated", "nonplated"} or not all(
        p.is_file() for p in files.values()
    ):
        raise ValueError(
            "Cut connectivity requires two identified copper layers, a routed profile and separate drill files"
        )
    return files


def compare_cut(spec, paths, boards, stage, version, board_hashes):
    validate_cut_fixture(spec)
    from .platform_profiles import selected_platform

    result = {"status": "not_run", "fixture": spec, "sides": {}}
    if selected_platform() not in (None, "kicad") or any(
        Path(p).suffix.lower() != ".kicad_pcb" for p in paths
    ):
        return {
            **result,
            "reason": "Local artwork generation requires the KiCad profile and two original KiCad boards",
        }
    try:
        from .copper_artwork import analyse_artwork
    except ImportError:
        return {
            **result,
            "reason": "Install the pcb-geometry Python extra in the MCP frontend to analyse fabrication copper",
        }
    try:
        cli, actual = resolve_kicad_cli(version)
    except FileNotFoundError as exc:
        return {**result, "reason": str(exc)}
    for side, filename, board, expected in zip(("baseline", "candidate"), paths, boards, board_hashes):
        source = Path(filename).resolve(strict=True)
        folder = stage / side / "cut-artwork"
        folder.mkdir()
        try:
            files = fabrication_files(cli, actual, source, folder)
            proof, features = analyse_artwork(files, spec, expected_pins=board.pins)
        except ValueError as exc:
            result["sides"][side] = {"status": "not_run", "reason": str(exc)}
            continue
        if digest(source) != expected:
            raise ValueError("Cut evidence belongs to a changed PCB input")
        proof.update(
            board_sha256=expected,
            kicad_version=actual,
            files={key: {"file": p.name, "sha256": digest(p)} for key, p in files.items()},
        )
        geo = folder / "islands.geojson"
        geo.write_text(json.dumps(features, separators=(",", ":"), allow_nan=False) + "\n", encoding="utf8")
        proof.update(islands={"file": geo.name, "sha256": digest(geo)})
        report = folder / "continuity.json"
        save_json(report, proof)
        result["sides"][side] = {
            "status": "analysed",
            "file": report.relative_to(stage).as_posix(),
            "sha256": digest(report),
            "whole": {r["net"]: r["status"] for r in proof["whole"]},
            "cut": {r["net"]: r["status"] for r in proof["cut"]},
            "cut_open_pads": {
                r["net"]: [[p["ref"], p["pin"], p["xy_mm"]] for p in r["disconnected_pads"]]
                for r in proof["cut"]
                if r["disconnected_pads"]
            },
            "whole_shorts": {r["net"]: r["other_nets"] for r in proof["whole"] if r["other_nets"]},
            "cut_shorts": {r["net"]: r["other_nets"] for r in proof["cut"] if r["other_nets"]},
        }
    if all(side["status"] == "analysed" for side in result["sides"].values()):
        before, after = (result["sides"][s] for s in ("baseline", "candidate"))
        result.update(
            status="compared",
            changed=any(before[k] != after[k] for k in ("cut", "cut_shorts", "cut_open_pads")),
            candidate_passed=all(v == "connected" for v in after["cut"].values()) and not after["cut_shorts"],
        )
    return result
