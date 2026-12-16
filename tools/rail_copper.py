"""Board-specific copper path bounds for native C1/C2 IPC-2581 exports."""
from __future__ import annotations

import heapq
import math
import xml.etree.ElementTree as ET

from rail_return import corridor, mutual, partial, _xy

# Supply net, source, sink, return start and end, reference test current in mA.
PORTS = {
    "host": ("v5", "J1.1", "U5.1", "U5.11", "J1.2", 300),
    "precharge": ("v5", "J1.1", "Q2.3", "C6.1", "J1.2", 300),
    "bus": ("bus", "U5.9", "U4.15", "U4.17", "U5.11", 150),
    "storage": ("bus", "C6.2", "U4.16", "U4.17", "C6.1", 150),
    "switch": ("sw", "U4.3", "L1.1", "C7.2", "U4.17", 150),
    "bulk": ("vbuck", "L1.2", "C7.1", "C7.2", "U4.17", 150),
    "damping": ("vbuck", "C7.1", "R9.2", "U3.2", "C7.2", 120),
    "ldo": ("vin", "R9.1", "U3.1", "U3.2", "C1.2", 120),
    "driver": ("v3v3", "U3.5", "U1.8", "U1.4", "U3.2", 5),
    "adc": ("v3v3", "U3.5", "U2.8", "U2.4", "U3.2", 5),
    "pulse": ("v3v3", "U3.5", "R7.1", "Q1.2", "U3.2", 100),
}
DEPTH = {"F.Cu": 0., "In1.Cu": -.518333, "In2.Cu": -1.036666, "B.Cu": -1.554999}


def channel(points, a, b):
    # Bound one continuous 0.4 mm strip. Never bridge a plane void.
    if corridor(points, a, b, .2):
        return [a, b]
    x, y = b[0]-a[0], b[1]-a[1]
    for offset in (1, -1, 2, -2, 4, -4, 8, -8):
        s = offset/math.hypot(x, y)
        mid = a[0]+x/2-y*s, a[1]+y/2+x*s
        if corridor(points, a, mid, .2) and corridor(points, mid, b, .2):
            return [a, mid, b]
    raise ValueError("unresolved plane corridor")


def graph(root, net):
    pins, lines, taps, edges = {}, [], {}, {}

    def connect(a, b, w):
        if a != b:
            for u, v in ((a, b), (b, a)):
                edges.setdefault(u, {})[v] = min(w, edges.get(u, {}).get(v, w))

    inner = {"0": "In1.Cu", "v3v3": "In2.Cu"}.get(net)
    groups = root.findall(f".//LayerFeature[@layerRef='{inner}']/Set[@net='{net}']")
    if inner:
        shapes = [q for g in groups for q in g.findall(".//Contour")]
        if (len(shapes) != 1 or [e.tag for e in shapes[0]] != ["Polygon"]
                or any(x.tag not in ("PolyBegin", "PolyStepSegment") for x in shapes[0][0])):
            raise ValueError("missing or unsupported plane")
        polygon = [_xy(x) for x in shapes[0][0]]
        pads = {_xy(pad.find("Location")) for g in groups for pad in g.findall("Pad")}
    for side in ("F.Cu", "B.Cu"):
        z = DEPTH[side]
        for g in root.findall(f".//LayerFeature[@layerRef='{side}']/Set[@net='{net}']"):
            if not z:
                for pad in g.findall("Pad"):
                    pin = pad.find("PinRef")
                    if pin is not None:
                        key = pin.attrib["componentRef"]+"."+pin.attrib["pin"]
                        if key in pins:
                            raise ValueError("duplicate terminal")
                        pins[key] = (*_xy(pad.find("Location")), z)
            for line in g.findall(".//Line"):
                w = float(line.find("LineDesc").attrib["lineWidth"])
                if not .1 <= w <= 1:
                    raise ValueError("unsupported trace width")
                a, b = (*_xy(line, "start"), z), (*_xy(line, "end"), z)
                if a != b:
                    lines.append((a, b, w))
    for h in root.findall(f".//LayerFeature[@layerRef='F.Cu_B.Cu']/Set[@net='{net}']/Hole"):
        xy = _xy(h)
        diameter = float(h.attrib["diameter"])
        if (h.get("platingStatus"), diameter) not in (("VIA", .3), ("PLATED", 1.)):
            raise ValueError("unverified plating")
        if inner:
            if xy not in pads:
                raise ValueError("missing plane annulus")
            taps[(*xy, 0.)] = (*xy, DEPTH[inner])
            connect((*xy, 0.), taps[(*xy, 0.)], diameter)
        else:
            connect((*xy, 0.), (*xy, DEPTH["B.Cu"]), diameter)
    # Split collinear tracks at branch points and via centres, collapsing duplicates.
    nodes = set(edges) | set(pins.values()) | {x for a, b, _ in lines for x in (a, b)}
    for a, b, w in lines:
        length = math.dist(a, b)
        hits = sorted((math.dist(a, x), x) for x in nodes if x[2] == a[2]
                      and abs(math.dist(a, x)+math.dist(b, x)-length) < 1e-7)
        for (_, u), (_, v) in zip(hits, hits[1:]):
            connect(u, v, w)

    def walk(first, last):
        for pad in (first, last):
            if pad is not None and pad not in pins:
                raise ValueError("Missing routed pad "+pad)

        def terminal(name):
            start = pins[name]
            stack, seen = [(0., start, [])], set()
            while stack:
                cost, u, path = heapq.heappop(stack)
                if u in seen:
                    continue
                seen.add(u)
                if inner and u in taps:
                    return path+[(u, taps[u], edges[u][taps[u]])], taps[u]
                if not inner and u == pins[last]:
                    return path, u
                for v, w in edges.get(u, {}).items():
                    heapq.heappush(stack, (cost+math.dist(u, v)/w, v, path+[(u, v, w)]))
            raise ValueError("missing routed path "+name)

        lead, a = terminal(first)
        if not inner or last is None:
            return lead
        trail, b = terminal(last)
        if a == b:
            return lead[:-1]+[(y, x, w) for x, y, w in reversed(trail[:-1])]
        points = channel(polygon, a[:2], b[:2])
        middle = [((*x, a[2]), (*y, a[2]), .4) for x, y in zip(points, points[1:])]
        return lead+middle+[(y, x, w) for x, y, w in reversed(trail)]
    return walk

def metrics(feed, back, current):
    legs = feed+back
    if not feed or not back:
        raise ValueError("missing copper")
    resistance = 0.
    inductance = 0.
    vias = 0
    for i, (a, b, w) in enumerate(legs):
        via = a[2] != b[2]
        vias += int(via)
        area = math.pi*.020*(w+.020) if via else w*.035
        resistance += .01724*(1+.00393*45)*math.dist(a, b)/area
        inductance += partial(a, b, w/2 if via else .2235*(w+.035))
        inductance += 2*sum(mutual(legs[i], prev) for prev in legs[:i])
    if inductance <= 0 or not math.isfinite(inductance+resistance):
        raise ValueError("invalid loop")
    return dict(mohm_65=resistance, nh=inductance, vias=vias, test_ma=current,
                mutual_nh=sum(mutual(x, y) for x in feed for y in back),
                drop_mv=current*resistance/1000, feed=feed, back=back)


def extract_board(path):
    root = ET.parse(path)
    for x in root.iter():
        x.tag = x.tag.split("}")[-1]
    layers = [(x.get("layerOrGroupRef"), float(x.attrib["thickness"])) for x in root.findall(".//StackupLayer")]
    expected = [("F.Cu", .035), ("DIELECTRIC_1", .483333), ("In1.Cu", .035),
                ("DIELECTRIC_2", .483333), ("In2.Cu", .035), ("DIELECTRIC_3", .483333), ("B.Cu", .035)]
    if (root.find(".//DictionaryStandard").get("units") != "MILLIMETER"
            or not any(layers[i:i+7] == expected for i in range(len(layers)))
            or any(not root.findall(f".//LayerFeature[@layerRef='{layer}']") for layer in DEPTH)):
        raise ValueError("unsupported C2 stackup")
    paths, missing, graphs = {}, {}, {}
    for label, (net, a, b, c, e, ma) in PORTS.items():
        try:
            for n in ("0", net):
                if n not in graphs:
                    graphs[n] = graph(root, n)
            route = metrics(graphs[net](a, b), graphs["0"](c, e), ma)
            paths[label] = dict(route, pins=[a, b, c, e], net=net)
        except (ValueError, KeyError) as exc:
            missing[label] = str(exc)
    return dict(paths=paths, unverified=missing, plating_um=20, plane_strip_mm=.4,
                model="individual partial paths, not a summed series network")
