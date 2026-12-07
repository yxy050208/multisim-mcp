"""Two-layer X2 copper and plated-drill continuity at artwork scale. Coordinates are Gerber X/Y in mm."""

from collections import Counter, defaultdict, deque
import math

from gerbonara import ExcellonFile, GerberFile
from gerbonara import graphic_objects as go, graphic_primitives as gp
from gerbonara.utils import MM, approximate_arc
import shapely as sh
from shapely.affinity import rotate
from shapely.geometry import GeometryCollection, LineString, Point, Polygon, box, mapping

ARC_ERROR_MM = 0.001
PROFILE_GRID_MM = 0.001


def polygons(shape):
    if shape.geom_type == "Polygon" and not shape.is_empty:
        yield shape
    elif hasattr(shape, "geoms"):
        for part in shape.geoms:
            yield from polygons(part)


def centerline(prim):
    ends = [(prim.x1, prim.y1), (prim.x2, prim.y2)]
    if isinstance(prim, gp.Arc):
        points = list(approximate_arc(prim.cx, prim.cy, *ends[0], *ends[1], prim.clockwise, ARC_ERROR_MM))
        points[0], points[-1] = ends
        return LineString(points)
    return LineString(ends)


def artwork_shape(prim):
    if isinstance(prim, gp.Circle):
        return Point(prim.x, prim.y).buffer(prim.r, quad_segs=64)
    if isinstance(prim, (gp.Line, gp.Arc)):
        return centerline(prim).buffer(prim.width / 2, quad_segs=64)
    if isinstance(prim, gp.Rectangle):
        rect = box(prim.x - prim.w / 2, prim.y - prim.h / 2, prim.x + prim.w / 2, prim.y + prim.h / 2)
        return rotate(rect, prim.rotation, origin=(prim.x, prim.y), use_radians=True)
    poly = prim.to_arc_poly()
    points = poly.approximate_arcs(ARC_ERROR_MM).outline if any(poly.arc_centers) else poly.outline
    if len(points) < 3:
        raise ValueError("Degenerate area in the fabrication artwork")
    # Gerber regions may encode voids using coincident return edges.
    return sh.union_all(list(polygons(sh.make_valid(Polygon(points)))))


def board_profile(path, cuts, slot_width):
    profile = GerberFile.open(path)
    if profile.file_attrs.get(".FileFunction", ())[:1] != ("Profile",):
        raise ValueError("Expected a Gerber board profile")
    return routed_profile(profile, cuts, slot_width)


def routed_profile(profile, cuts=(), slot_width=0):
    """Reconstruct board material from a validated profile layer in its plotted coordinates."""
    edges, walls = [], defaultdict(dict)
    for obj in profile.objects:
        if not isinstance(obj, (go.Line, go.Arc)) or not obj.polarity_dark:
            raise ValueError("Expected positive centreline routes for the board profile")
        prim = obj.as_primitive(MM)
        line = centerline(prim)
        edges.append(line)
        if isinstance(obj, go.Line) and abs(prim.x1 - prim.x2) < PROFILE_GRID_MM:
            x = (prim.x1 + prim.x2) / 2
            span = tuple(sorted(round(y, 3) for y in (prim.y1, prim.y2)))
            for cut in cuts:
                for sign in (-1, 1):
                    if abs(x - cut - sign * slot_width / 2) <= PROFILE_GRID_MM:
                        walls[cut].setdefault(sign, set()).add(span)
    witness = []
    for cut in cuts:
        spans = sorted(walls[cut].get(-1, set()) & walls[cut].get(1, set()))
        if len(spans) < 2:
            raise ValueError(f"Cut at X={cut} mm lacks two corroborating pairs of slot walls")
        witness.append(
            {"x_mm": cut, "wall_x_mm": [cut - slot_width / 2, cut + slot_width / 2], "slot_y_spans_mm": spans}
        )
    counts = Counter(xy for edge in edges for xy in (edge.coords[0], edge.coords[-1]))
    if any(n > 2 for n in counts.values()):
        raise ValueError("Branching endpoints in the fabrication profile")
    endpoints = [Point(xy) for xy, n in counts.items() if n == 1]
    tree = sh.STRtree(endpoints)
    joined = []
    for edge in edges:
        coords = list(edge.coords)
        for end in (0, -1):
            if counts[coords[end]] == 2:
                continue
            neighbours = tree.query(Point(coords[end]), predicate="dwithin", distance=PROFILE_GRID_MM)
            if len(neighbours) != 2:
                raise ValueError("Unpaired or ambiguous endpoints in the fabrication profile")
            coords[end] = min(endpoints[i].coords[0] for i in neighbours)
        joined.append(LineString(coords))
    rings = sh.line_merge(sh.union_all(joined))
    result = GeometryCollection()
    for ring in sh.get_parts(rings):
        if not ring.is_ring:
            raise ValueError("The fabrication profile contains open or branching contours")
        result = result.symmetric_difference(Polygon(ring.coords))
    if result.is_empty or not result.is_valid:
        raise ValueError("Empty or invalid fabrication profile")
    return result, witness


def copper_layer(path, side, pads):
    layer = GerberFile.open(path)
    if layer.file_attrs.get(".FileFunction", ())[:3] != (
        "Copper",
        "L1" if side == "F.Cu" else "L2",
        "Top" if side == "F.Cu" else "Bot",
    ) or layer.file_attrs.get(".FilePolarity", ("Positive",)) != ("Positive",):
        raise ValueError(f"Expected positive two-layer {side} Gerber artwork")
    return render_copper(layer, side, pads)


def render_copper(layer, side, pads=None, *, flashes=None, omit_regions=()):
    """Render polarities in plot order, retaining physical flashes for qualified pad registration."""
    image = GeometryCollection()
    batch = []
    polarity = True
    for index, obj in enumerate(layer.objects):
        if index in omit_regions and isinstance(obj, go.Region):
            continue
        shape = GeometryCollection()
        for prim in obj.to_primitives(MM):
            part = artwork_shape(prim)
            shape = shape.union(part) if prim.polarity_dark == obj.polarity_dark else shape.difference(part)
        if obj.polarity_dark != polarity:
            layer_batch = sh.union_all(batch)
            image = image.union(layer_batch) if polarity else image.difference(layer_batch)
            polarity, batch = obj.polarity_dark, []
        batch.append(shape)
        attrs = obj.attrs if isinstance(obj.attrs, dict) else {}
        if flashes is not None and isinstance(obj, go.Flash) and obj.polarity_dark:
            flash = obj.converted(MM)
            xy = (flash.x, flash.y)
            flashes[xy] = flashes[xy].union(shape) if xy in flashes else shape
        if pads is not None and isinstance(obj, go.Flash) and obj.polarity_dark and attrs.get(".P") and attrs.get(".N"):
            ref, pin = attrs[".P"][:2]
            net = attrs[".N"][0]
            if net and pin:
                flash = obj.converted(MM)
                key = (net, ref, pin, round(flash.x, 6), round(flash.y, 6))
                pads[key][side] = shape
    final = sh.union_all(batch)
    return image.union(final) if polarity else image.difference(final)


def read_drills(path, plated):
    file = ExcellonFile.open(path)
    function = "TF.FileFunction," + ("Plated,1,2,PTH" if plated else "NonPlated,1,2,NPTH")
    if not any(comment.removeprefix("#@!").strip() == function for comment in file.comments):
        raise ValueError("Expected separate through-plated and non-plated L1-L2 drill files")
    return drill_shapes(file, plated)


def drill_shapes(file, plated):
    drills = []
    for obj in file.objects:
        if obj.tool.plated is not None and obj.tool.plated != plated:
            raise ValueError("Drill plating does not match its supplied layer")
        area = sh.union_all([artwork_shape(item) for item in obj.to_primitives(MM)])
        if area.is_empty:
            raise ValueError("Empty drilled hole or slot")
        drills.append(area)
    return drills


def contacts(tree, shapes, conductor):
    return sorted(
        int(i)
        for i in tree.query(conductor, predicate="intersects")
        if shapes[i].intersection(conductor).area > 1e-10
    )


def island_paths(start, links, *, omit_layer=None):
    if start[0] == omit_layer:
        return {}
    paths = {start: None}
    todo = deque([start])
    while todo:
        node = todo.popleft()
        for other, xy in links[node]:
            if other[0] != omit_layer and other not in paths:
                paths[other] = (node, xy)
                todo.append(other)
    return paths


def analyse_state(images, pads, plated, voids, material, rails, cuts, *, witness_layers=()):
    kept = (
        material.intersection(box(cuts[0], material.bounds[1] - 1, cuts[1], material.bounds[3] + 1))
        if cuts
        else material
    )
    islands = {}
    indexes = {}
    for side, image in images.items():
        pieces = list(polygons(image.intersection(kept).difference(voids)))
        pieces.sort(key=lambda g: (*g.bounds, g.area))
        islands[side] = pieces
        indexes[side] = sh.STRtree(pieces)
    links = defaultdict(list)
    for hole in plated:
        if cuts and any(hole.bounds[0] <= x <= hole.bounds[2] for x in cuts):
            raise ValueError("A cut crosses a plated barrel; sidewall continuity needs an explicit model")
        # A plated barrel links layers only where the actual cut copper shares its drilled wall.
        nodes = [
            (side, int(i))
            for side, pieces in islands.items()
            for i in indexes[side].query(hole)
            if pieces[i].intersection(hole.boundary).length > 0.0001
        ]
        point = [round(hole.centroid.x, 6), round(hole.centroid.y, 6)]
        for node in nodes:
            links[node].extend((other, point) for other in nodes if other != node)
    terminals = defaultdict(list)
    net_names = defaultdict(set)
    requested = {r["net"] for r in rails}
    for key, layers in sorted(pads.items()):
        net, ref, pin, x, y = key
        if net in requested and any(
            patch.bounds[0] < edge < patch.bounds[2] for patch in layers.values() for edge in cuts or ()
        ):
            raise ValueError(f"Cut crosses terminal {ref}.{pin}; retained copper needs a partial-pad model")
        if cuts and not cuts[0] <= x <= cuts[1]:
            continue
        nodes = [(s, i) for s, patch in layers.items() for i in contacts(indexes[s], islands[s], patch)]
        terminal = {"ref": ref, "pin": pin, "xy_mm": [x, y]}
        terminals[net].append((terminal, nodes))
        for node in nodes:
            net_names[node].add(net)
    results, features = [], {}

    def label(node):
        return f"{node[0]}/{node[1]}"

    for rail in rails:
        net, source = rail["net"], tuple(rail["source"])
        terms = terminals[net]
        roots = [(t, nodes) for t, nodes in terms if (t["ref"], t["pin"]) == source]
        if not roots or len(terms) < 2 or not all(nodes for _, nodes in terms):
            raise ValueError(f"Missing physical pad or copper contact on {net} at {source}")
        # Use one physical source contact. Duplicate logical pads also have to prove their own connection.
        start = roots[0][1][0]
        paths = island_paths(start, links)
        disjoint, joined = [], []
        for t, nodes in terms:
            end = next((n for n in nodes if n in paths), None)
            if end is None:
                disjoint.append({**t, "islands": [label(n) for n in nodes]})
            else:
                path = [{"island": label(end)}]
                while paths[end] is not None:
                    end, xy = paths[end]
                    path.append({"island": label(end), "through_hole_mm": xy})
                joined.append({**t, "path": path[::-1]})
        boundary = []
        relevant = {n for _, nodes in terms for n in nodes} | set(paths)
        todo = deque(relevant - paths.keys())
        while todo:
            for other, _ in links[todo.popleft()]:
                if other not in relevant:
                    relevant.add(other)
                    todo.append(other)
        for side, i in sorted(relevant):
            node = (side, i)
            polygon = islands[side][i]
            features[label(node)] = polygon
            for x in cuts or ():
                line = LineString([(x, material.bounds[1] - 1), (x, material.bounds[3] + 1)])
                for part in sh.get_parts(polygon.intersection(line)):
                    if part.length > 0:
                        boundary.append(
                            {
                                "island": label(node),
                                "x_mm": x,
                                "y_range_mm": [round(part.bounds[1], 6), round(part.bounds[3], 6)],
                                "source_reachable": node in paths,
                            }
                        )
        shorts = sorted(set().union(*(net_names[n] for n in relevant)) - {net})
        plane_nodes = []
        for side, i in sorted(n for n in paths if n[0] in witness_layers):
            barrels = defaultdict(set)
            for (other_side, _), xy in links[side, i]:
                if other_side != side:
                    barrels[tuple(xy)].add(other_side)
            plane_nodes.append({
                "island": label((side, i)), "area_mm2": islands[side][i].area,
                "barrels": [{"xy_mm": list(xy), "contact_layers": sorted(sides)} for xy, sides in sorted(barrels.items())],
            })
        layer_evidence = {}
        if witness_layers:
            # Remove one film at a time. Direct links between surviving layers of a plated barrel remain.
            removals = {}
            for layer in witness_layers:
                reachable = island_paths(start, links, omit_layer=layer)
                lost = [t for t, nodes in terms if any(n in paths for n in nodes)
                        and not any(n in reachable for n in nodes)]
                removals[layer] = {"connected_pads": len(joined) - len(lost), "lost_pads": lost}
            layer_evidence = {"source_reachable_inner_islands": plane_nodes, "inner_layer_removals": removals}
        results.append(
            {
                "net": net,
                "source": roots[0][0],
                "status": "open" if disjoint else "connected",
                "isolation": "shorted" if shorts else "no_other_labelled_net",
                "other_nets": shorts,
                "retained_pads": len(terms),
                "connected_pads": joined,
                "disconnected_pads": disjoint,
                "cut_contacts": boundary,
                **layer_evidence,
            }
        )
    return results, features


def analyse_artwork(files, fixture, expected_pins=None):
    """Replay the supplied mechanical operation on as-plotted copper without refilling the clipped board."""
    cuts = fixture["retain_x_mm"]
    material, slots = board_profile(files["profile"], cuts, fixture["slot_width_mm"])
    pads = defaultdict(dict)
    images = {side: copper_layer(files[side], side, pads) for side in ("F.Cu", "B.Cu")}
    if expected_pins is not None:
        exported = {(net, ref, pin) for net, ref, pin, x, y in pads}
        required = {r["net"] for r in fixture["rails"]}
        expected = {(net, ref, pin) for (ref, pin), net in expected_pins.items() if net in required}
        if {k for k in exported if k[0] in required} != expected:
            raise ValueError(
                "X2 physical terminal identities disagree with the source PCB on a requested rail"
            )
    plated = read_drills(files["plated"], True)
    voids = sh.union_all(plated + read_drills(files["nonplated"], False))
    whole, _ = analyse_state(images, pads, plated, voids, material, fixture["rails"], None)
    cut, regions = analyse_state(images, pads, plated, voids, material, fixture["rails"], cuts)
    geo = {
        "type": "FeatureCollection",
        "features": [
            {"type": "Feature", "properties": {"island": name}, "geometry": mapping(shape)}
            for name, shape in sorted(regions.items())
        ],
    }
    return {
        "coordinates": "Gerber absolute XY, mm, Y up",
        "slot_witnesses": slots,
        "whole": whole,
        "cut": cut,
        "arc_error_mm": ARC_ERROR_MM,
        "profile_grid_mm": PROFILE_GRID_MM,
    }, geo
