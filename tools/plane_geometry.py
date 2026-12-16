"""Read C2/C3/C4/C5/C6/C7/C8/C9/C10 traces and two inner planes from checked KiCad IPC-2581."""
from __future__ import annotations

import math
import xml.etree.ElementTree as ET

from rail_copper import graph, metrics, DEPTH
from rail_return import _xy, corridor, partial


def _leg(a, b, w):
    length = math.dist(a, b)
    via = a[2] != b[2]
    area = math.pi*.020*(w+.020) if via else w*.035
    return dict(mm=length, mohm=.01724*length/area, nh=partial(a, b, w/2 if via else .2235*(w+.035)))


def _series(legs):
    return {k: sum(e[k] for e in legs) for k in ("mm", "mohm", "nh")}


def _mesh(root, pitch, pins):
    edges, plates = [], []
    points = {(i, j): (94+i*pitch, -30-j*pitch)
              for i in range(1+54//pitch) for j in range(1+68//pitch)}
    for net, layer, prefix in (("0", "In1.Cu", "g"), ("v3v3", "In2.Cu", "p")):
        shapes = root.findall(f".//LayerFeature[@layerRef='{layer}']/Set[@net='{net}']//Contour")
        if len(shapes) != 1 or [x.tag for x in shapes[0]] != ["Polygon"]:
            raise ValueError("Missing plane")
        poly = [_xy(x) for x in shapes[0][0]]
        seen = set()

        def node(ij):
            return f"{prefix}{ij[0]}_{ij[1]}"

        for (i, j), a in points.items():
            for other in ((i+1, j), (i, j+1)):
                if other in points and corridor(poly, a, points[other], .08):
                    edges.append((node((i, j)), node(other), 1.))
                    seen.update(((i, j), other))
        if net == "0":
            lower = seen
        else:
            plates = [(f"g{i}_{j}", f"p{i}_{j}") for i, j in sorted(lower & seen)]
        handled = set()
        for x, pin in pins.items():
            if pin["net"] != net or pin["node"] in handled:
                continue
            handled.add(pin["node"])
            a = tuple(pin["xy"])
            near = sorted(seen, key=lambda idx: (math.dist(a, points[idx]), idx))
            taps = 0
            for ij in near:
                distance = math.dist(a, points[ij])
                if distance > 1.6*pitch:
                    break
                if corridor(poly, a, points[ij], .08):
                    edges.append((pin["node"], node(ij), max(.15, distance/(pitch*.5))))
                    taps += 1
                    if taps == 3:
                        break
            if taps < 1:
                raise ValueError("Isolated mesh terminal "+x)
    # A disconnected group must not disappear behind a floating SPICE node.
    for prefix in ("g", "p"):
        vertices = {v for a, b, _ in edges for v in (a, b) if v.startswith(prefix)}
        todo = [min(vertices)]
        visited = set()
        while todo:
            n = todo.pop()
            if n not in visited:
                visited.add(n)
                todo.extend(b if n == a else a for a, b, _ in edges if n in (a, b))
        if visited != vertices:
            raise ValueError("Disconnected plane mesh")
    return dict(edges=edges, plates=plates, pitch_mm=pitch)


def read(path, version, pitch=8):
    root = ET.parse(path)
    for x in root.iter():
        x.tag = x.tag.split("}")[-1]
    units = root.find(".//DictionaryStandard")
    if (version not in ("C2", "C3", "C4", "C5", "C6", "C7", "C8", "C9", "C10") or pitch not in (6, 8)
            or units is None or units.get("units") != "MILLIMETER"):
        raise ValueError("Unexpected distributed fixture")
    stack = [(x.get("layerOrGroupRef"), float(x.attrib["thickness"])) for x in root.findall(".//StackupLayer")]
    expected = [("F.Cu", .035), ("DIELECTRIC_1", .483333), ("In1.Cu", .035),
                ("DIELECTRIC_2", .483333), ("In2.Cu", .035), ("DIELECTRIC_3", .483333), ("B.Cu", .035)]
    if not any(stack[i:i+7] == expected for i in range(len(stack))):
        raise ValueError("Unknown stackup")
    gnd, power = graph(root, "0"), graph(root, "v3v3")
    pins, taps, stubs = {}, {}, []
    for net, walk, names in [
        ("v3v3", power, ["U3.5", "C2.2", "U1.8", "C3.2",
                         *(["C21.1"] if version in ("C8", "C9", "C10") else ["U2.8", "C4.2"]), "R7.1", "R6.1"]
         + (["C12.2"] if version != "C2" else [])
         + (["C13.1", "R21.1"] if version in ("C4", "C5", "C6", "C7", "C8", "C9", "C10") else [])
         + (["C15.1"] if version in ("C5", "C6", "C7", "C8", "C9", "C10") else [])
         + (["R24.1", "C16.2"] if version in ("C9", "C10") else
            ["U6.5", "C16.2"] if version in ("C6", "C7", "C8") else [])
         + (["C17.1", "C18.1"] if version in ("C7", "C8", "C9", "C10") else [])),
        ("0", gnd, ["U3.2", "C2.1", "U1.4", "C3.1", "U2.4", "C4.1", "Q1.2", "R6.2"]
         + (["C12.1"] if version != "C2" else [])
         + (["C13.2", "C14.2"] if version in ("C4", "C5", "C6", "C7", "C8", "C9", "C10") else [])
         + (["C15.2"] if version in ("C5", "C6", "C7", "C8", "C9", "C10") else [])
         + (["U6.3", "C16.1"] if version in ("C6", "C7", "C8", "C9", "C10") else [])
         + (["U7.4", "C19.2", "C20.1", "C21.2"] if version in ("C8", "C9", "C10") else [])
         + (["C17.2", "C18.2"] if version in ("C7", "C8", "C9", "C10") else [])),
    ]:
        vertices = {}
        prefix = "g" if net == "0" else "p"
        for name in names:
            path = walk(name, None)
            end = path[-1][1]
            for a, b, w in path:
                for v in (a, b):
                    vertices.setdefault(v, prefix+"t"+str(len(vertices)))
                key = tuple(sorted([vertices[a], vertices[b]]))
                if key not in taps:
                    taps[key] = True
                    stubs.append((key[0], key[1], _leg(a, b, w)))
            pins[name] = dict(node=vertices[end], xy=end[:2], pad=vertices[path[0][0]], net=net)
    feed = power("U3.5", "R7.1")
    back = gnd("Q1.2", "U3.2")
    if version in ("C5", "C6", "C7", "C8", "C9", "C10"):
        host = metrics(graph(root, "v5")("J1.1", "R22.1")+graph(root, "filter")("R22.2", "L2.1")
                       +graph(root, "bus")("L2.2", "U4.15"), gnd("U4.17", "J1.2"), 300)
    else:
        host = metrics(graph(root, "v5")("J1.1", "U5.1"), gnd("U5.11", "J1.2"), 300)
    first = "L3.2" if version in ("C6", "C7", "C8", "C9", "C10") else "R7.2"
    drain = _series([_leg(*x) for x in graph(root, "drain")(first, "Q1.3")])
    supply = None
    if version in ("C5", "C6", "C7", "C8", "C9", "C10"):
        supply = metrics(graph(root, "vbuck")("L1.2", "R9.2")+graph(root, "vin")("R9.1", "U3.1"),
                         gnd("U3.2", "U4.17"), 120)
    elif version != "C2":
        supply = metrics(graph(root, "bus")("U5.9", "R9.2")+graph(root, "vin")("R9.1", "U3.1"),
                         gnd("U3.2", "U5.11"), 120)
    result = dict(revision=version, pins=pins, stubs=stubs, host=host, supply=supply, drain=drain,
                pulse=metrics(feed, back, 100), mesh=_mesh(root, pitch, pins))

    if version in ("C4", "C5", "C6", "C7", "C8", "C9", "C10"):
        # Drop the common tail when two pads use the same plane tap.
        def branch(walk, first, last):
            a, b = walk(first, None), walk(last, None)
            if a[-1] != b[-1]:
                return walk(first, last)
            while a and b and a[-1] == b[-1]:
                a.pop()
                b.pop()
            return a+[(v, u, w) for u, v, w in reversed(b)]

        middle = graph(root, "damp")("R21.2", "C14.1")
        result.update(bank=metrics(branch(power, "C13.1", "R7.1"), branch(gnd, "Q1.2", "C13.2"), 100),
                      damping=metrics(branch(power, "U3.5", "R21.1")+middle,
                                      branch(gnd, "C14.2", "U3.2"), 100),
                      damper_link=_series([_leg(*x) for x in middle]),
                      gate=_series([_leg(*x) for x in graph(root, "gate")("R5.1", "Q1.1")]))
    if version in ("C6", "C7", "C8", "C9", "C10"):
        result["series"] = _series([_leg(*x) for x in graph(root, "series")("R7.2", "L3.1")])
        result["buffer"] = _series([_leg(*x) for x in graph(root, "buf")("U6.4", "L4.2" if version in ("C7", "C8", "C9", "C10") else "R5.2")])
        if version in ("C7", "C8", "C9", "C10"):
            result["gseries"] = _series([_leg(*x) for x in graph(root, "gseries")("L4.1", "R5.2")])
            result["ldo_loops"] = {
                ref: metrics(branch(power, "U3.5", ref+".1"), branch(gnd, ref+".2", "U3.2"), 120)
                for ref in ("C17", "C18")}
        result["bypass"] = metrics(branch(power, "C16.2", "R24.1" if version in ("C9", "C10") else "U6.5"), branch(gnd, "U6.3", "C16.1"), 35)
    if version in ("C8", "C9", "C10"):
        # ADC supply has no plane tap. Include each series leg only once.
        pins["C4.2"] = dict(pad="refcap", net="vref")
        pins["U2.8"] = dict(pad="refadc", net="vref")
        result["reference"] = [
            _series([_leg(*x) for x in graph(root, net)(start, end)])
            for net, start, end in (("v5", "J1.1", "R23.2"), ("vrefin", "R23.1", "C19.1"),
                                    ("vrefin", "C19.1", "U7.2"),
                                    ("vref", "U7.6", "C20.2"), ("vref", "C20.2", "C4.2"),
                                    ("vref", "C4.2", "U2.8"))]
    if version in ("C9", "C10"):
        pins["U6.5"] = dict(net="drv", pad="drvcc")
        result["drive_feed"] = _series([_leg(*x) for x in graph(root, "drv")("R24.2", "U6.5")])
        result["ramp"] = _series([_leg(*x) for x in graph(root, "ramp")("R25.1", "C22.2")])
    return result
