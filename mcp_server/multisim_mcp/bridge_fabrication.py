"""Check bridge package geometry and physical nets in native manufacturing output."""
import math
import xml.etree.ElementTree as ET

from .bridge_hardware import IC_PINS


# Independent top-view checks for the fabricated copper (row centres, pitch, land).
PACKAGE_LANDS = {"D0014A": (5.40, 1.27, 1.55, .60), "D0008A": (5.40, 1.27, 1.55, .60),
                 "SOIC8_SN": (5.40, 1.27, 1.55, .60), "RU20": (5.725, .65, 1.475, .40),
                 "DBZ0003A": (2.10, .95, 1.30, .60), "DBV0005A": (2.60, .95, 1.10, .60)}


def inspect_fabrication(path, parts, ic_pins=IC_PINS):
    root = ET.parse(path).getroot()
    for element in root.iter():
        element.tag = element.tag.rsplit("}", 1)[-1]
    step = root.find(".//Step")
    standard = root.find(".//DictionaryStandard")
    if standard.get("units") != "MILLIMETER":
        raise ValueError("Expected millimetres in board fabrication export")
    components = {c.get("refDes"): c for c in step.findall("Component")}
    if components.keys() != parts.keys():
        raise ValueError("IPC-2581 component references differ from the native schematic")
    top = step.find("LayerFeature[@layerRef='F.Cu']")
    pads = {}
    for group in top.findall("Set"):
        for land in group.findall("Pad"):
            pin = land.find("PinRef")
            if pin is None:
                continue
            key = (pin.attrib["componentRef"], int(pin.attrib["pin"]))
            if key in pads:
                raise ValueError(f"Repeated physical pad {key}")
            pads[key] = (group.attrib["net"], land)
    pin_nets = {(r, i): net for r,p in parts.items() for i,net in enumerate(p.nets, 1)}
    if {key: value[0] for key,value in pads.items()} != pin_nets:
        raise ValueError("Physical PCB pad nets disagree with the schematic")
    profiles = {}
    for ref, functions in ic_pins.items():
        c = components[ref]
        part = parts[ref]
        pkg_ref = c.attrib["packageRef"]
        pkg = step.find(f"Package[@name='{pkg_ref}']")
        if (c.attrib["layerRef"] != "F.Cu" or pkg_ref.rsplit("_", 1)[0] != part.footprint
                or pkg.get("pinOne") != "1" or c.get("part") != f"MultisimMCP_{part.footprint}_{part.value}"):
            raise ValueError(f"{ref}: wrong top-side package, order code or pin-one designation")
        # Manufacturer land patterns, top view. IPC-2581's positive Y points upwards.
        pin_count = len(functions)
        pkg_pins = {int(pin.attrib["number"]): pin for pin in pkg.findall("Pin")}
        if set(pkg_pins) != set(range(1, pin_count + 1)):
            raise ValueError(f"{ref}: incorrect set of package pads")
        origin = c.find("Location")
        transform = c.find("Xform")
        angle = math.radians(float(transform.get("rotation", 0))) if transform is not None else 0.
        if transform is not None and transform.get("mirror", "false") != "false":
            raise ValueError(f"{ref}: package is mirrored")
        # CSD13380F3 (SLPS593A 7.2), copper extends 50 um past each mask opening.
        asymmetric = part.footprint in {"F3", "DRV0006D", "DD10", "UD16", "BJT23"}
        if part.footprint == "UD16":
            # ADI UD16 top view. Pad 5 is NC, the central pad is PGND.
            seq = (-.75, -.25, .25, .75)
            lands = ([(-1.4, -v, .70, .25) for v in seq]+[(v, -1.4, .25, .70) for v in seq]
                     +[(1.4, v, .70, .25) for v in seq]+[(-v, 1.4, .25, .70) for v in seq]
                     +[(0., 0., 1.45, 1.45)])
            if (functions != ("MODE", "PGOOD", "SW", "SW", "NC", "BOOST", "INTVCC", "VON",
                              "SGND", "RT", "FB", "ITH", "TRACK", "RUN", "VIN", "VIN", "PGND")
                    or part.nets[-1] != "0" or not part.nets[4].startswith("unconnected-")):
                raise ValueError("Invalid LTC3601 QFN pin contract")
        elif part.footprint == "DD10":
            seq = (-1., -.5, 0., .5, 1.)
            lands = ([(-1.425, -v, .70, .25) for v in seq]+[(1.425, v, .70, .25) for v in seq]
                     +[(0., 0., 1.65, 2.38)])
            if (functions != ("IN", "IN", "SHDN", "PWRGD", "IMAX", "REFBYP", "GND", "ADJ", "OUT", "OUT", "GND")
                    or part.nets[-1] != "0" or part.nets[6] != "0"):
                raise ValueError("Invalid adjustable LT3065 DFN pin contract")
        elif part.footprint == "BJT23":
            lands = [(-1.2, .95, 1., .6), (-1.2, -.95, 1., .6), (1.2, 0., 1., .6)]
            if functions != ("B", "E", "C"):
                raise ValueError("Invalid BC817 terminal order")
        elif part.footprint == "DRV0006D":
            # TPS62290, DRV0006D top view. The origin is on the middle pad row.
            lands = [(-.975, .65, .45, .3), (-.975, 0., .45, .3), (-.975, -.65, .45, .3),
                     (.975, -.65, .45, .3), (.975, 0., .45, .3), (.975, .65, .45, .3),
                     (0., 0., 1., 1.6)]
            if functions != ("SW", "MODE", "FB", "EN", "VIN", "GND", "EP") or part.nets[6] != "0":
                raise ValueError(f"{ref}: wrong buck functions or thermal pad")
        elif asymmetric:
            lands = [(-.175, .175, .35, .25), (-.175, -.175, .35, .25), (.225, 0., .25, .60)]
            if pin_count != len(lands) or functions != ("G", "S", "D"):
                raise ValueError(f"{ref}: wrong F3 terminal order")
        else:
            rows, pitch, length, width = PACKAGE_LANDS[part.footprint]
        half = pin_count // 2
        for number, pin in pkg_pins.items():
            if asymmetric:
                x, y, length, width = lands[number-1]
            else:
                left_count = (pin_count + 1) // 2
                left = number <= left_count
                count = left_count if left else half
                # Three-terminal SOT-23 omits the middle pad on the left row.
                spacing = 2*pitch if pin_count == 3 and left else pitch
                x = (-1 if left else 1) * rows / 2
                y = ((count-1)/2 - (number-1 if left else pin_count-number)) * spacing
                if pin_count == 5 and not left:
                    y *= 2
            land = pads[ref, number][1]
            for item, expected in ((pin, (x, y)), (land, (float(origin.get("x")) + x*math.cos(angle)-y*math.sin(angle),
                                                         float(origin.get("y")) + x*math.sin(angle)+y*math.cos(angle)))):
                loc = item.find("Location")
                if any(not math.isclose(float(loc.get(axis)), target, abs_tol=.001)
                       for axis,target in zip(("x", "y"), expected, strict=True)):
                    raise ValueError(f"{ref}.{number}: wrong pad position for the top-view drawing")
                primitive = item.find("StandardPrimitiveRef").attrib["id"]
                rect = standard.find(f"EntryStandard[@id='{primitive}']/RectRound")
                if rect is None or (float(rect.get("width")), float(rect.get("height"))) != (length, width):
                    raise ValueError(f"{ref}.{number}: wrong copper land dimensions")
                if part.footprint in {"D0014A", "D0008A", "DBZ0003A", "DBV0005A"} and not math.isclose(float(rect.get("radius")), .05, abs_tol=.001):
                    raise ValueError(f"{ref}.{number}: wrong TI copper corner radius")
            if pin.get("type") != "SURFACE":
                raise ValueError(f"{ref}.{number}: expected a surface-mount pad")
        if asymmetric:
            profiles[ref] = dict(part=part.value, package=part.footprint, pin_count=pin_count,
                                 xy_width_height_mm=lands)
            continue
        profiles[ref] = {"part": part.value, "package": part.footprint, "pin_count": pin_count,
                         "pitch_mm": pitch, "row_centers_mm": rows, "land_mm": [length, width]}
    if "JP1" in parts:
        c = components["JP1"]
        part = parts["JP1"]
        pkg = step.find(f"Package[@name='{c.attrib['packageRef']}']")
        pins = {p.get("number"): p for p in pkg.findall("Pin")}
        if (c.get("mountType") != "THMT" or pkg.get("pinOne") != "1" or set(pins) != {"1","2","3"}
                or c.get("part") != f"MultisimMCP_{part.footprint}_{part.value}"):
            raise ValueError("JP1: wrong shunt/header assembly in fabrication export")
        for i, net in enumerate(("board_ref","ref_sel","j4_ref")):
            pin = pins[str(i+1)]
            loc = pin.find("Location")
            primitive = pin.find("StandardPrimitiveRef").get("id")
            if (pin.get("type") != "THRU" or pads["JP1",i+1][0] != net
                    or (float(loc.get("x")),float(loc.get("y"))) != (2.54*i, 0.)
                    or not primitive.startswith("RECT_" if i == 0 else "CIRCLE_")):
                raise ValueError(f"JP1.{i+1}: wrong pin order, keyed pad or pitch")
        profiles["JP1"] = {"part": part.value, "package": part.footprint, "pitch_mm": 2.54,
                           "pin_count": 3, "pin_nets": list(part.nets)}
    layers = {layer.attrib["name"] for layer in root.findall(".//Layer") if layer.get("layerFunction") == "CONDUCTOR"}
    if layers != {"F.Cu", "In1.Cu", "In2.Cu", "B.Cu"}:
        raise ValueError(f"Unexpected copper stackup {layers}")
    for name, net in (("In1.Cu", "0"), ("In2.Cu", "v3v3")):
        features = step.find(f"LayerFeature[@layerRef='{name}']")
        planes = {g.get("net") for g in features.findall("Set") if g.find(".//Contour/Polygon") is not None}
        if planes != {net}:
            raise ValueError(f"{name}: expected filled {net} plane, got {planes}")
    return {"components": len(components), "nets": len(set(pin_nets.values())), "pads": len(pads), "packages": profiles}
