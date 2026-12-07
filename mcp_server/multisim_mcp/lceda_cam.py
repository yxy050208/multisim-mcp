"""Register one-click LCEDA Pro CAM exports to native pads and holes before measuring copper."""

from collections import defaultdict
import hashlib
import json
import math
from pathlib import Path
import re
from statistics import median
from zipfile import ZipFile

from gerbonara import ExcellonFile, GerberFile, graphic_objects as go
from gerbonara.utils import MM
import shapely as sh
from shapely.geometry import LineString, MultiPoint, Point, Polygon, box

from .copper_artwork import analyse_state, artwork_shape, drill_shapes, render_copper, routed_profile
from .lceda_board import VERSION
from .lceda_fabrication_project import EvidenceGap, MIL, TOL_MM, mm, number

MEMBERS = {
    "F.Cu": "Gerber_TopLayer.GTL",
    "B.Cu": "Gerber_BottomLayer.GBL",
    "profile": "Gerber_BoardOutlineLayer.GKO",
    "pth": "Drill_PTH_Through.DRL",
    "npth": "Drill_NPTH_Through.DRL",
    "probe": "FlyingProbeTesting.json",
}
VIA_FILE = "Drill_PTH_Through_Via.DRL"
INNER_MEMBERS = {"In1.Cu": "Gerber_InnerLayer1.G1", "In2.Cu": "Gerber_InnerLayer2.G2"}


def read_members(archive, scratch, inner_members=None, *, require_npth=True):
    files, hashes, missing = {}, {}, []
    expected = {**MEMBERS, **(inner_members or {})}
    with ZipFile(archive) as z:
        names = defaultdict(list)
        for info in z.infolist():
            if not info.is_dir():
                names[Path(info.filename).name.casefold()].append(info)
        allowed = {n.casefold() for n in expected.values()}
        unexpected = [n for n in names if n not in allowed and re.search(r"(?:inner.*\.(?:gbr|ger)|\.g[p]?\d+)$", n)]
        if unexpected:
            raise EvidenceGap("unsupported_stack", "Manufacturing copper files differ from the native stack", extra=unexpected)
        unknown_drills = sorted(n for n in names if n.endswith(".drl") and n not in allowed | {VIA_FILE.casefold()})
        if unknown_drills:
            raise EvidenceGap("unsupported_drill", "Additional drill spans or backdrills require a separate barrel model",
                              extra=unknown_drills)
        for role, name in {**expected, "via_subset": VIA_FILE}.items():
            found = names[name.casefold()]
            if not found and (role == "via_subset" or (role == "npth" and not require_npth)):
                continue
            if not found:
                missing.append(f"{role} ({name})")
                continue
            if len(found) != 1:
                raise EvidenceGap("ambiguous_member", f"Multiple manufacturing files match {name}")
            body = z.read(found[0])
            files[role] = scratch / name
            files[role].write_bytes(body)
            hashes[role] = {"member": found[0].filename, "sha256": hashlib.sha256(body).hexdigest()}
    if missing:
        raise EvidenceGap(
            "missing_manufacturing_files", "Required manufacturing evidence is absent", missing=missing
        )
    return files, hashes


def gerber(path, layer, expected_copper_ids=None):
    head = path.read_bytes()[:2500].decode("ascii", errors="replace")
    if (
        not re.search(r"^G04 EasyEDA Pro v" + re.escape(VERSION) + r",", head, re.M)
        or not re.search(r"^G04 Layer: " + layer + r"\*\r?$", head, re.M)
        or "Scale: 100 percent, Rotated: No, Reflected: No*" not in head
        or not re.search(r"%MO(?:MM|IN)\*%", head)
        or not re.search(r"%FSLA[X]\d\dY\d\d\*%", head)
    ):
        raise EvidenceGap(
            "gerber_header",
            f"Unverified layer, 4.1.105 version, units, absolute format or transform: {path.name}",
        )
    parsed = GerberFile.open(path)
    if expected_copper_ids:
        config = re.search(r"^G04 Layer Configs: ([\d, ]+)\*\r?$", head, re.M)
        ids = [] if not config else [int(n) for n in config[1].split(",")]
        copper = [n for n in ids if n in (1, 2) or 15 <= n <= 46]
        if len(copper) != len(expected_copper_ids) or set(copper) != set(expected_copper_ids):
            raise EvidenceGap("gerber_stack", f"Exported copper selection differs from the native stack: {path.name}",
                              expected=expected_copper_ids, found=copper)
    if "IPNEG" in head or parsed.file_attrs.get(".FilePolarity", ("Positive",)) != ("Positive",):
        raise EvidenceGap("gerber_polarity", f"Negative film is unsupported: {path.name}")
    return parsed, "mm" if "%MOMM*%" in head else "inch"


def drill_file(path, plated, name):
    head = path.read_bytes()[:2100].decode("ascii", errors="replace").splitlines()
    typ = "PLATED" if plated else "NON_PLATED"
    unit = next((s.split(",")[0] for s in head if re.fullmatch(r"(?:METRIC|INCH),(?:LZ|TZ),0+\.0+", s)), None)
    if (
        (";TYPE=" + typ) not in head
        or (";Layer: " + name) not in head
        or unit is None
        or not any(s.startswith((f";EasyEDA Pro v{VERSION},", f";EasyEDA Pro Client v{VERSION},")) for s in head)
    ):
        raise EvidenceGap(
            "drill_header", f"Unverified plating, drill role, units or editor version: {path.name}"
        )
    file = ExcellonFile.open(path)
    if any(not isinstance(obj, (go.Flash, go.Line)) for obj in file.objects):
        raise EvidenceGap("unsupported_drill", "Only circular drills and straight through slots are qualified")
    return drill_shapes(file, plated), "mm" if unit == "METRIC" else "inch"


class PositionIndex:
    def __init__(self, points):
        self.points = list(points)
        self.tree = sh.STRtree([Point(p) for p in self.points])

    def match(self, point):
        found = self.tree.query(Point(point), predicate="dwithin", distance=TOL_MM)
        if len(found) != 1:
            raise EvidenceGap(
                "coordinate_registration",
                "No unique physical object at the expected location",
                xy_mm=point,
                matches=len(found),
            )
        index = int(found[0])
        return index, math.dist(point, self.points[index])


def probe_rows(path, model):
    doc = json.loads(path.read_bytes())
    units = {"mil": MIL, "mm": 1.0, "inch": 25.4}
    unit = doc.get("lengthUnit")
    if unit not in units:
        raise EvidenceGap("probe_units", "Missing or unsupported flying-probe coordinate unit")
    table = doc.get("pins", {})
    fields = table.get("fields", [])
    required = {"PIN_NAME", "PIN_X", "PIN_Y", "NET_NAME", "PIN_TYPE", "LAYER", "HOLE_SIZE", "HOLE_LEN"}
    if not required <= set(fields) or len(set(fields)) != len(fields):
        raise EvidenceGap(
            "probe_fields", "Missing or ambiguous flying-probe fields", missing=sorted(required - set(fields))
        )
    names = {ref + "_" + pin: (ref, pin) for ref, pin in model["pads"]}
    if len(names) != len(model["pads"]):
        raise EvidenceGap("ambiguous_pin", "Flying-probe terminal names collide in this project")
    rows = defaultdict(set)
    count = 0
    for raw in table.get("rows", []):
        if not isinstance(raw, list) or len(raw) != len(fields):
            raise EvidenceGap("probe_fields", "Malformed flying-probe row")
        row = dict(zip(fields, raw))
        terminal = names.get(row["PIN_NAME"])
        if terminal is None and row["PIN_TYPE"] == "TP":
            split = re.fullmatch(r"TPJLC\d+_(.+)", str(row["PIN_NAME"]))
            if split and ("@board", split[1]) in model["pads"]:
                terminal = ("@board", split[1])
        if terminal is None:
            raise EvidenceGap("probe_identity", f"Unknown flying-probe terminal {row['PIN_NAME']!r}")
        factor = units[unit]
        point = (number(row["PIN_X"]) * factor, number(row["PIN_Y"]) * factor)
        if row["LAYER"] not in ("T", "B") or row["PIN_TYPE"] not in ("DIP", "SMD", "TP"):
            raise EvidenceGap("probe_layer", "Unqualified probe terminal type or side")
        net = row["NET_NAME"]
        if net is not None and not isinstance(net, str):
            raise EvidenceGap("probe_fields", "Invalid flying-probe net label")
        rows[terminal].add(
            (
                point,
                (net or "").strip(),
                row["LAYER"],
                row["PIN_TYPE"],
                number(row["HOLE_SIZE"]) * factor,
                number(row["HOLE_LEN"]) * factor,
            )
        )
        count += 1
    # Determine just a translation. Independent pad/flash and drill tests must uphold it.
    pairs = [
        (positions[0][0], next(iter(rows[key]))[0])
        for key, positions in model["pads"].items()
        if len(positions) == 1 and len(rows[key]) == 1
    ]
    if len(pairs) < 3 or MultiPoint([s for s, _ in pairs]).convex_hull.area <= TOL_MM**2:
        raise EvidenceGap("coordinate_registration", "Need at least three non-collinear common pad centres")
    shift = tuple(median(b[i] - a[i] for a, b in pairs) for i in (0, 1))
    maxres = max(math.dist((a[0] + shift[0], a[1] + shift[1]), b) for a, b in pairs)
    if maxres > TOL_MM:
        raise EvidenceGap(
            "coordinate_registration", "Native and flying-probe XY disagree", max_residual_mm=maxres
        )
    return (
        rows,
        shift,
        {
            "probe_unit": unit,
            "source_unit": "mil",
            "native_canvas_origin_mm": model["origin_mm"],
            "source_to_probe_translation_mm": shift,
            "axes": "X right, Y up",
            "named_registration_pads": len(pairs),
            "native_to_probe_max_mm": maxres,
            "probe_rows": count,
            "tolerance_mm": TOL_MM,
        },
    )


def match_drills(expected, shapes, shift, label):
    if len(expected) != len(shapes):
        raise EvidenceGap(
            "drill_inventory",
            f"{label} hole count differs from project",
            source=len(expected),
            manufacture=len(shapes),
        )
    index = PositionIndex([(s.centroid.x, s.centroid.y) for s in shapes])
    seen = set()
    xy_max = dia_max = slot_max = 0.0
    slot_count = 0
    for x, y, d, *slot in expected:
        i, res = index.match((x + shift[0], y + shift[1]))
        if slot:
            height, angle = slot
            a = math.radians(angle + (90 if height > d else 0))
            span = abs(d - height) / 2
            dx, dy = span * math.cos(a), span * math.sin(a)
            cx, cy = x + shift[0], y + shift[1]
            expected_slot = LineString([(cx-dx, cy-dy), (cx+dx, cy+dy)]).buffer(min(d, height)/2, quad_segs=64)
            err = expected_slot.boundary.hausdorff_distance(shapes[i].boundary)
            slot_max = max(slot_max, err)
            slot_count += 1
        else:
            bounds = shapes[i].bounds
            err = max(abs(bounds[2] - bounds[0] - d), abs(bounds[3] - bounds[1] - d))
            dia_max = max(dia_max, err)
        if i in seen or err > TOL_MM:
            raise EvidenceGap(
                "drill_inventory",
                f"Repeated or wrong-size {label} drill",
                xy_mm=(x + shift[0], y + shift[1]),
                diameter_residual_mm=err,
            )
        seen.add(i)
        xy_max = max(xy_max, res)
    return {"count": len(seen), "straight_slots": slot_count, "max_xy_residual_mm": xy_max,
            "max_slot_boundary_residual_mm": slot_max, "max_diameter_residual_mm": dia_max}


def probe_slash_aliases(pins, rows):
    """Accept a slash spelling only with a unique native source and two labelled physical terminals."""
    candidates, witnesses = defaultdict(set), defaultdict(set)
    for key, net in pins.items():
        if not net or "/" not in net:
            continue
        alias = re.sub(r"_*/+", "_", net)
        candidates[alias].add(net)
        if any(row[1] == alias for row in rows.get(key, ())):
            witnesses[alias].add(key)
    native_names = set(pins.values())
    return {alias: next(iter(nets)) for alias, nets in candidates.items()
            if len(nets) == 1 and alias not in native_names and len(witnesses[alias]) >= 2}


def register_pads(model, rows, shift, flashes, plated):
    issues, aliases, reverse = defaultdict(list), defaultdict(set), defaultdict(set)
    native_names = set(model["pins"].values())
    slash_aliases = probe_slash_aliases(model["pins"], rows)
    indexes = {s: PositionIndex(f) for s, f in flashes.items()}
    hole_index = PositionIndex([(s.centroid.x, s.centroid.y) for s in plated])
    pads = {}
    flash_error = 0.0
    seen = set()
    unassigned = []
    for key, locations in model["pads"].items():
        ref, pin = key
        net = model["pins"][key]
        expected = {(round(x + shift[0], 8), round(y + shift[1], 8), side) for (x, y), side in locations}
        matched = set()
        for point, name, face, kind, hole_d, hole_l in rows[key]:
            choices = [p for p in expected if math.dist(p[:2], point) <= TOL_MM]
            if len(choices) != 1:
                raise EvidenceGap(
                    "coordinate_registration", f"No unique native pad for {ref}.{pin}", xy_mm=point
                )
            loc = choices[0]
            if loc in matched:
                raise EvidenceGap("probe_identity", f"Conflicting flying-probe records for {ref}.{pin}")
            matched.add(loc)
            seen.add((key, loc))
            generated_alias = name not in native_names and re.fullmatch(r"NET_\d+", name)
            if net and name != net and not generated_alias and slash_aliases.get(name) != net:
                issues[net].append(f"{ref}.{pin}: missing or conflicting manufacturing net name")
            if not net:
                unassigned.append({"ref": ref, "pin": pin, "xy_mm": point, "probe_name": name,
                                   "status": "unassessed", "reason": "Native pad has no assigned net"})
                if name in native_names:
                    issues[name].append(f"{ref}.{pin}: native net absent for a labelled manufacturing pad")
            if name:
                aliases[name].add(net)
                reverse[net].add(name)
            sides = ("F.Cu", "B.Cu") if kind == "DIP" else (("F.Cu",) if face == "T" else ("B.Cu",))
            if loc[2] != (12 if kind == "DIP" else (1 if face == "T" else 2)):
                raise EvidenceGap("probe_layer", f"Project and probe pad layers differ for {ref}.{pin}")
            if kind == "DIP":
                hi, _ = hole_index.match(point)
                bb = plated[hi].bounds
                actual_sizes = sorted((bb[2] - bb[0], bb[3] - bb[1]))
                if abs(hole_d - hole_l) > TOL_MM:
                    rect = list(plated[hi].minimum_rotated_rectangle.exterior.coords)
                    actual_sizes = sorted((math.dist(rect[0], rect[1]), math.dist(rect[1], rect[2])))
                if max(abs(a-b) for a, b in zip(actual_sizes, sorted((hole_d, hole_l)))) > TOL_MM:
                    raise EvidenceGap(
                        "probe_drill", f"Flying-probe and plated drill sizes differ at {ref}.{pin}"
                    )
            identity = (net or f"<NC {ref}.{pin}>", ref, pin, round(point[0], 6), round(point[1], 6))
            patches = {}
            for side in sides:
                i, error = indexes[side].match(point)
                flash_error = max(error, flash_error)
                patches[side] = flashes[side][indexes[side].points[i]]
            pads[identity] = patches
        if matched != expected:
            issues[net].append(f"{ref}.{pin}: physical terminal absent from flying-probe table")
    for alias, nets in aliases.items():
        if len(nets) > 1:
            for net in nets:
                issues[net].append(f"Ambiguous manufacturing alias {alias}")
    for net, names in reverse.items():
        if net and len(names) > 1:
            issues[net].append("Multiple manufacturing names for one project net")
    for net in model["free_nets"]:
        issues[net].append("Named standalone pad lacks a component/pin flying-probe registration")
    return (
        pads,
        issues,
        {
            "unique_registered_pads": len(seen),
            "unassigned_native_terminals": unassigned,
            "max_probe_to_flash_mm": flash_error,
            "net_aliases": {k: next(iter(v)) for k, v in aliases.items() if None not in v and len(v) == 1},
        },
    )


def straight_polygon(path, shift):
    if not isinstance(path, list) or len(path) < 9 or path[2] != "L":
        return None
    seq = path[:2] + path[3:]
    if (
        len(seq) % 2
        or not all(type(v) in (int, float) and math.isfinite(v) for v in seq)
        or seq[:2] != seq[-2:]
    ):
        return None
    poly = Polygon([(x * MIL + shift[0], y * MIL + shift[1]) for x, y in zip(seq[::2], seq[1::2])])
    return poly if poly.is_valid and poly.area > 0 else None


def outline_polygon(path, shift):
    if not isinstance(path, list) or not path or path[0] != "R":
        return straight_polygon(path, shift)
    if len(path) != 7:
        return None
    x, y, w, h, angle, radius = (number(v) for v in path[1:])
    if angle != 0 or min(w, h) <= 0 or not 0 <= radius < min(w, h)/2:
        return None
    x, y = x * MIL + shift[0], y * MIL + shift[1]
    w, h, radius = w * MIL, h * MIL, radius * MIL
    rect = box(x + radius, y - h + radius, x + w - radius, y - radius)
    return rect.buffer(radius, quad_segs=64) if radius else rect


def plotted_bridges(model, gerbers, shift):
    bridges = []
    omitted = defaultdict(set)
    for fill in model["bridges"]:
        nets = fill["nets"]
        path = fill["path"]
        if (
            fill["layer"] not in (1, 2)
            or not isinstance(nets, list)
            or len(set(nets)) < 2
            or not isinstance(path, list)
            or len(path) != 1
            or not isinstance(path[0], list)
            or len(path[0]) < 9
            or path[0][2] != "L"
        ):
            raise EvidenceGap("bridge_geometry", "Unqualified source net-tie shape", native_id=fill["id"])
        poly = straight_polygon(path[0], shift)
        if poly is None:
            raise EvidenceGap(
                "bridge_geometry",
                "Net-tie boundary must be a closed straight-sided polygon",
                native_id=fill["id"],
            )
        side = "F.Cu" if fill["layer"] == 1 else "B.Cu"
        matches = []
        for i, obj in enumerate(gerbers[side].objects):
            if isinstance(obj, go.Region) and obj.polarity_dark:
                region = sh.union_all([artwork_shape(p) for p in obj.to_primitives(MM)])
                if poly.hausdorff_distance(region) <= TOL_MM:
                    matches.append(i)
        if len(matches) != 1 or matches[0] in omitted[side]:
            raise EvidenceGap(
                "bridge_geometry", "No unique corresponding Gerber net-tie region", native_id=fill["id"]
            )
        omitted[side].add(matches[0])
        bridges.append(
            {
                "native_id": fill["id"],
                "nets": nets,
                "layer": side,
                "gerber_object_index": matches[0],
                "center_mm": [poly.centroid.x, poly.centroid.y],
            }
        )
    return bridges, omitted


def inner_transits(path, inner_layers):
    """Pair the incoming and outgoing barrels along the same inner copper island."""
    transits = []
    for before, middle, after in zip(path, path[1:], path[2:]):
        if middle["island"].split("/", 1)[0] not in inner_layers:
            continue
        entry, exit_xy = before["through_hole_mm"], middle["through_hole_mm"]
        if entry == exit_xy:
            continue
        transits.append({
            "island": middle["island"],
            "entry": {"from_island": before["island"], "xy_mm": entry, **before["barrel"]},
            "exit": {"to_island": after["island"], "xy_mm": exit_xy, **middle["barrel"]},
        })
    return transits


def analyse_cam(archive, scratch, model, rails):
    stack = model["stack"]
    inner = {s["layer"]: INNER_MEMBERS[s["layer"]] for s in stack if s["layer"] in INNER_MEMBERS}
    files, members = read_members(archive, scratch, inner, require_npth=bool(model["holes"][False]))
    gerbers = {}
    units = {}
    flashes = {"F.Cu": {}, "B.Cu": {}}
    images = {}
    headers = {"F.Cu": "TopLayer", "B.Cu": "BottomLayer", "In1.Cu": "InnerLayer1", "In2.Cu": "InnerLayer2"}
    for s in stack:
        key = s["layer"]
        gerbers[key], units[key] = gerber(files[key], headers[key], [v["id"] for v in stack] if inner else None)
    gerbers["profile"], units["profile"] = gerber(files["profile"], "BoardOutlineLayer")
    material, _ = routed_profile(gerbers["profile"])
    rows, shift, registration = probe_rows(files["probe"], model)
    outlines = [outline_polygon(p, shift) for p in model["outline"]]
    if not outlines or any(p is None for p in outlines):
        raise EvidenceGap("outline_registration", "Need a registered native closed polygon or rounded rectangle")
    native_outline = outlines[0]
    for ring in outlines[1:]:
        native_outline = native_outline.symmetric_difference(ring)
    error = native_outline.boundary.hausdorff_distance(material.boundary)
    if not math.isfinite(error) or error > TOL_MM:
        raise EvidenceGap("outline_registration", "Native outline and Gerber profile disagree", residual_mm=error)
    registration["outline_boundary_error_mm"] = error
    holes = {}
    counts = {}
    for plated, role, name in ((True, "pth", "PTH_Through"), (False, "npth", "NPTH_Through")):
        if role == "npth" and role not in files:
            holes[False] = []
            counts[role] = {"count": 0, "straight_slots": 0, "evidence": "Native NPTH inventory empty; file absent"}
            continue
        holes[plated], units[role] = drill_file(files[role], plated, name)
        counts[role] = match_drills(model["holes"][plated], holes[plated], shift, role)
    if "via_subset" in files:
        via, units["via_subset"] = drill_file(files["via_subset"], True, "PTH_Through_Via")
        counts["via_subset"] = match_drills(model["vias"], via, shift, "via subset")
    for s in stack:
        side = s["layer"]
        images[side] = render_copper(gerbers[side], side, flashes=flashes.get(side))
    pads, issues, pad_stats = register_pads(model, rows, shift, flashes, holes[True])
    bridges, omitted = plotted_bridges(model, gerbers, shift)
    for rail in rails:
        net = rail["net"]
        source = tuple(rail["source"])
        if model["pins"].get(source) != net or sum(p[0] == net for p in pads) < 2:
            issues[net].append("Missing source or fewer than two registered terminals on requested rail")
    measured = [r for r in rails if not issues.get(r["net"])]
    # Unregistered labels cannot identify the far side of a suspected short. All copper remains in the graph.
    pads = {key: contacts for key, contacts in pads.items() if not issues.get(model["pins"][key[1:3]])}
    unknown_names = {key[0] for key in pads if not model["pins"][key[1:3]]}
    voids = sh.union_all(holes[True] + holes[False])
    findings, _ = analyse_state(images, pads, holes[True], voids, material, measured, None, witness_layers=inner)
    if inner:
        outer = {s: images[s] for s in ("F.Cu", "B.Cu")}
        surface_only, _ = analyse_state(outer, pads, holes[True], voids, material, measured, None)
        index = PositionIndex([(s.centroid.x, s.centroid.y) for s in holes[True]])
        vias = {}
        for (x, y, _), via in zip(model["vias"], model["via_names"]):
            i, _ = index.match((x + shift[0], y + shift[1]))
            vias[tuple(round(v, 6) for v in index.points[i])] = via
        for f, o in zip(findings, surface_only):
            unconnected = {(p["ref"], p["pin"], *p["xy_mm"]) for p in o["disconnected_pads"]}
            required = []
            for t in f["connected_pads"]:
                t["requires_inner_copper"] = (t["ref"], t["pin"], *t["xy_mm"]) in unconnected
                if t["requires_inner_copper"]:
                    required.append({"ref": t["ref"], "pin": t["pin"], "xy_mm": t["xy_mm"]})
                for step in t["path"]:
                    if "through_hole_mm" in step:
                        via = vias.get(tuple(step["through_hole_mm"]))
                        step["barrel"] = {"kind": "via", **via} if via else {"kind": "plated_through_hole"}
                t["inner_transits"] = inner_transits(t["path"], inner)
            for node in f["source_reachable_inner_islands"]:
                for entry in node["barrels"]:
                    via = vias.get(tuple(entry["xy_mm"]))
                    entry["barrel"] = {"kind": "via", **via} if via else {"kind": "plated_through_hole"}
            f["outer_only_connected_pads"] = len(o["connected_pads"])
            f["inner_required_pads"] = required
    residual = {}
    if omitted:
        isolated = dict(images)
        for side, indices in omitted.items():
            isolated[side] = render_copper(gerbers[side], side, omit_regions=indices)
        control, _ = analyse_state(isolated, pads, holes[True], voids, material, measured, None)
        residual = {r["net"]: r for r in control}
        for bridge in bridges:
            affected = [r for r in measured if r["net"] in bridge["nets"]]
            if not affected:
                continue
            side = bridge["layer"]
            without_others = {
                **isolated,
                side: render_copper(
                    gerbers[side], side, omit_regions=omitted[side] - {bridge["gerber_object_index"]}
                ),
            }
            control, _ = analyse_state(without_others, pads, holes[True], voids, material, affected, None)
            bridge["single_bridge_contacts"] = {r["net"]: r["other_nets"] for r in control}
            for row in control:
                net = row["net"]
                old = set(residual[net]["other_nets"])
                if set(row["other_nets"]) - old != set(bridge["nets"]) - {net} - old:
                    issues[net].append(
                        "Replaying this bridge alone does not confirm its declared nets: "
                        + bridge["native_id"]
                    )
    for f in findings:
        net = f["net"]
        allowed = {net}
        # A chain of physically registered net ties can join more than two logical nets.
        for _ in bridges:
            for br in bridges:
                if allowed.intersection(br["nets"]):
                    allowed.update(br["nets"])
        surviving = set(residual.get(net, f)["other_nets"])
        observed = set(f["other_nets"])
        f["unidentified_contacts"] = sorted(observed & unknown_names)
        surviving -= unknown_names
        observed -= unknown_names
        f["declared_bridge_contacts"] = sorted((observed & allowed) - surviving)
        f["unexpected_contacts"] = sorted((observed - allowed) | surviving)
        f["isolation"] = (
            "unexpected_contact"
            if f["unexpected_contacts"]
            else (
                "unassessed"
                if any(issues.values()) or f["unidentified_contacts"]
                else "declared_bridges_only" if observed else "isolated_from_other_labelled_nets"
            )
        )
        f["continuity_without_bridges"] = residual.get(net, f)["status"]
    issues_out = [
        {"code": "net_labels", "net": net, "reason": "; ".join(sorted(set(msg)))}
        for net, msg in issues.items()
        if msg
    ]
    measured_names = {r["net"] for r in measured}
    findings.extend(
        {
            "net": r["net"],
            "source": r["source"],
            "status": "unassessed",
            "isolation": "unassessed",
            "reasons": issues[r["net"]],
        }
        for r in rails
        if r["net"] not in measured_names
    )
    return {
        "copper_stack": stack,
        "registration": {
            **registration,
            **pad_stats,
            "file_units": units,
            "board_bounds_mm": list(material.bounds),
        },
        "drills": counts,
        "standalone_pads": model["standalone"],
        "standalone_net_assignment": {
            "status": "unassessed" if model["standalone"].get("unassigned") else "no_unassigned_pads",
            "unassigned_count": model["standalone"].get("unassigned", 0),
            "scope": "Network membership of standalone pads without a native net. Their copper and holes remain in the graph.",
        },
        "bridges": bridges,
        "members": members,
        "rails": findings,
        "issues": issues_out,
    }
