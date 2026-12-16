"""Bounded partial-inductance estimate for the B0 LDO feed and In1 return."""
from __future__ import annotations

import math
import xml.etree.ElementTree as ET


def partial(a, b, radius):
    """Regularized straight filament self term, mm to nH."""
    length = math.dist(a, b)
    return .2*(length*math.asinh(length/radius) - math.hypot(length, radius) + radius)


def mutual(first, second, step=.12):
    """Signed Neumann integral. Integrate the second filament analytically."""
    a, b, _ = first
    c, d, _ = second
    length = math.dist(c, d)
    u = tuple((y-x)/length for x, y in zip(c, d))
    n = math.ceil(math.dist(a, b)/step)
    dl = tuple((y-x)/n for x, y in zip(a, b))
    dot = sum(x*y for x, y in zip(u, dl))
    if not dot:
        return 0.
    total = 0.
    for i in range(n):
        r = tuple(x+(i+.5)*z-y for x, y, z in zip(a, c, dl))
        t = sum(x*y for x, y in zip(u, r))
        h = math.hypot(*(x-t*y for x, y in zip(r, u)))
        if h < 1e-8:
            if 0 <= t <= length:
                raise ValueError("Overlapping filaments")
            total += abs(math.log(abs((length-t)/t)))
        else:
            total += math.asinh((length-t)/h)+math.asinh(t/h)
    return .1*dot*total


def _xy(element, prefix=""):
    return tuple(float(element.attrib[prefix+k]) for k in ("XY" if prefix else "xy"))


def _front(root, net):
    pins, tracks = {}, {}
    for group in root.findall(f".//LayerFeature[@layerRef='F.Cu']/Set[@net='{net}']"):
        for pad in group.findall("Pad"):
            pin = pad.find("PinRef")
            if pin is not None:
                key = pin.attrib["componentRef"]+"."+pin.attrib["pin"]
                if key in pins:
                    raise ValueError("Ambiguous pad")
                pins[key] = _xy(pad.find("Location"))
        for line in group.findall(".//Line"):
            a, b = _xy(line, "start"), _xy(line, "end")
            w = float(line.find("LineDesc").attrib["lineWidth"])
            if not .1 <= w <= 1 or a == b or b in tracks.get(a, {}):
                raise ValueError("Invalid copper")
            tracks.setdefault(a, {})[b] = w
            tracks.setdefault(b, {})[a] = w
    return pins, tracks


def _path(graph, start, finish):
    queue, paths = [start], {start: []}
    for x in queue:
        for y, w in graph.get(x, {}).items():
            if y not in paths:
                queue.append(y)
                paths[y] = paths[x]+[(x, y, w)]
    if finish not in paths or sum(len(graph[x]) for x in paths) != 2*(len(paths)-1):
        raise ValueError("Missing or ambiguous path")
    return paths[finish]


def corridor(points, a, b, radius=.5):
    """Test one straight return corridor in an IPC polygon with retraced hole seams."""
    from collections import Counter
    if a == b or len(points) < 3:
        return False
    edges = Counter((x, y) for x, y in zip(points, points[1:]+points[:1]) if x != y)
    if any(n != 1 for n in edges.values()):
        return False

    def cross(x, y, z):
        return (y[0]-x[0])*(z[1]-x[1])-(y[1]-x[1])*(z[0]-x[0])

    def distance(p, x, y):
        dx, dy = y[0]-x[0], y[1]-x[1]
        t = ((p[0]-x[0])*dx+(p[1]-x[1])*dy)/(dx*dx+dy*dy)
        t = max(0., min(1., t))
        return math.dist(p, (x[0]+t*dx, x[1]+t*dy))

    inside = False
    for x, y in edges:
        if (y, x) in edges:
            continue
        if (cross(a, b, x)*cross(a, b, y) < 0 and cross(x, y, a)*cross(x, y, b) < 0
                or min(distance(a, x, y), distance(b, x, y), distance(x, a, b), distance(y, a, b)) < radius):
            return False
        if (x[1] > a[1]) != (y[1] > a[1]) and cross(x, y, a)*(y[1]-x[1]) > 0:
            inside = not inside
    return inside


def extract(path, feed):
    # Restrict this analysis to native, DRC-clean B0 exports.
    root = ET.parse(path)
    for element in root.iter():
        element.tag = element.tag.split("}")[-1]
    stack = [(x.get("layerOrGroupRef"), float(x.attrib["thickness"]))
             for x in root.findall(".//StackupLayer")]
    j = next((i for i, (name, _) in enumerate(stack) if name == "F.Cu"), None)
    if j is None or [name for name, _ in stack[j:j+3]] != ["F.Cu", "DIELECTRIC_1", "In1.Cu"]:
        raise ValueError("Missing stackup")
    copper, gap, plane = (value for _, value in stack[j:j+3])
    if copper != .035 or plane != .035 or not .05 <= gap <= 1:
        raise ValueError("Unknown stackup")
    depth = gap+copper
    groups = root.findall(".//LayerFeature[@layerRef='In1.Cu']/Set[@net='0']")
    shapes = [p for g in groups for p in g.findall(".//Contour")]
    if len(shapes) != 1 or [x.tag for x in shapes[0]] != ["Polygon"]:
        raise ValueError("Unknown ground plane")
    poly = shapes[0][0]
    if any(x.tag not in ("PolyBegin", "PolyStepSegment") for x in poly):
        raise ValueError("Unsupported boundary")
    # IPC joins voids to the outline by a cut line.
    points = [_xy(x) for x in poly]
    if len(points) < 4 or any(not math.isfinite(v) for point in points for v in point):
        raise ValueError("Invalid plane boundary")
    pins, lines = _front(root, "0")
    plane_pads = {_xy(pad.find("Location")) for g in groups for pad in g.findall("Pad")}
    holes = {}
    for group in root.findall(".//LayerFeature[@layerRef='F.Cu_B.Cu']/Set[@net='0']"):
        for hole in group.findall("Hole"):
            if hole.get("platingStatus") == "VIA" and hole.get("diameter") is not None:
                holes[_xy(hole)] = float(hole.get("diameter"))
    def access(pin):
        pad = pins[pin]
        if len(lines[pad]) != 1:
            raise ValueError("Ambiguous ground tap")
        via, width = next(iter(lines[pad].items()))
        if holes.get(via) != .30 or via not in plane_pads or len(lines[via]) != 1:
            raise ValueError("Missing ground via")
        return pad, via, width
    u, a, wa = access("U3.2")
    c, b, wb = access("C7.2")
    if not corridor(points, a, b):
        raise ValueError("Interrupted 1 mm ground corridor")
    pos, tracks = _front(root, "vbuck")
    start = _path(tracks, pos["C7.1"], pos["R9.2"])
    outward = [((*x, 0.), (*y, 0.), w) for x, y, w in start+feed["segments"]]
    back = [((*u, 0.), (*a, 0.), wa), ((*a, 0.), (*a, -depth), .3),
            ((*a, -depth), (*b, -depth), 1.), ((*b, -depth), (*b, 0.), .3),
            ((*b, 0.), (*c, 0.), wb)]
    legs = outward+back
    via_indices = {len(outward)+1, len(outward)+3}
    # 20 um plating is an assumption. Width of the plane corridor is 1 mm.
    rho = .01724*(1+.00393*(feed["temperature_c"]-20))
    resistances, self_terms = [], []
    for i, (x, y, w) in enumerate(legs):
        via = i in via_indices
        area = math.pi*.020*(w+.020) if via else w*copper
        resistances.append(rho*math.dist(x, y)/area)
        self_terms.append(partial(x, y, w/2 if via else .2235*(w+copper)))
    signed = sum(mutual(one, two) for one in outward for two in back)
    internal = sum(mutual(leg, prev) for group in (outward, back)
                   for i, leg in enumerate(group) for prev in group[:i])
    total = sum(self_terms)+2*(internal+signed)
    if not 0 < total <= 100 or not 0 < sum(resistances) <= 300:
        raise ValueError("Loop outside fixture bounds")
    return dict(vias=[a, b], depth_mm=depth, hole_mm=.3, plating_um=20,
                via_pair_mohm=sum(resistances[i] for i in via_indices),
                via_pair_self_nh=sum(self_terms[i] for i in via_indices),
                forward_mohm=sum(resistances[:len(outward)]), return_mohm=sum(resistances[len(outward):]),
                mutual_nh=signed, uncoupled_nh=sum(self_terms)+2*internal,
                pi=impedance(sum(resistances), total),
                loop_nh=total, loop_mohm=sum(resistances), forward=outward, ground=back)


def impedance(mohm, nh):
    """LDO input port, ideal source, 220 mOhm damping and ideal 2.2 uF local bypass."""
    c = 2.2e-6
    r = .22+mohm/1000
    l = nh*1e-9
    def point(f):
        jw = 2j*math.pi*f
        branch = r+jw*l
        transfer = 1/(1+branch*jw*c)
        return dict(hz=f, z_mohm=1000*abs(branch*transfer), transfer=abs(transfer))
    peak = max((point(10**(3+i/100)) for i in range(401)), key=lambda x: x["z_mohm"])
    return dict(span_hz=[1000, 10000000], peak=peak, switching=point(2e6),
                estimated_dc_drop_mv_at_100ma=100*r, ideal_lc_hz=1/(2*math.pi*math.sqrt(l*c)))


def prepare(output, majors):
    """Re-export a B0 geometry proxy, never present it as a populated LTC3601 board."""
    import json
    from verify_buck_sar import EXAMPLES, prepare as build
    from multisim_mcp.closed_buck import validate

    original = json.loads((EXAMPLES/"rail-sar-buck.json").read_bytes())
    closed = json.loads((EXAMPLES/"rail-sar-closed.json").read_bytes())
    validate(closed)
    locked = dict(original, architecture=dict(original["architecture"], upper_ohm=[57600],
                                              damping_ohm=[.22], filter_id=["standard"],
                                              ldos=["TLV73333PDBVR"]))
    cases = build(original, locked, output, majors)
    results = {}
    for name, case in cases.items():
        folder = output/name
        readings = [extract(folder/f"kicad{v}"/"fabrication.xml", case["feed"]) for v in majors]
        if not readings or any(x != readings[0] for x in readings):
            raise ValueError("Inconsistent native return geometry")
        results[name] = readings[0]
    after = results["after"]
    loop = dict(nh=round(after["loop_nh"], 6), mohm=round(after["loop_mohm"], 6))
    closed.update(loop=loop, architecture=dict(closed["architecture"], path_nh=loop["nh"], path_mohm=loop["mohm"]))
    validate(closed)
    results.update(scope="B0 copper proxy only; LTC3601 and limiter not placed", kicad=majors)
    for name, data in (("loop.json", results), ("closed-input.json", closed)):
        (output/name).write_text(json.dumps(data, indent=2, allow_nan=False), encoding="utf8")
    return loop


if __name__ == "__main__":
    import argparse
    from pathlib import Path
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--major", nargs="+", type=int, choices=[9, 10], required=True)
    args = parser.parse_args()
    print(prepare(args.output, sorted(set(args.major))))
