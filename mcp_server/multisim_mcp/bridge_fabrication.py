"""Check bridge package geometry and physical nets in native manufacturing output."""
import math
import xml.etree.ElementTree as ET

from .bridge_hardware import IC_PINS


# Independent top-view checks for the fabricated copper (row centres, pitch, land).
PACKAGE_LANDS = {"D0014A": (5.40, 1.27, 1.55, .60), "D0008A": (5.40, 1.27, 1.55, .60),
                 "SOIC8_SN": (5.40, 1.27, 1.55, .60), "RU20": (5.725, .65, 1.475, .40)}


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
        rows, pitch, length, width = PACKAGE_LANDS[part.footprint]
        half = pin_count // 2
        for number, pin in pkg_pins.items():
            left = number <= half
            x = (-1 if left else 1) * rows / 2
            y = ((half-1)/2 - (number-1 if left else pin_count-number)) * pitch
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
                if part.footprint in {"D0014A", "D0008A"} and not math.isclose(float(rect.get("radius")), .05, abs_tol=.001):
                    raise ValueError(f"{ref}.{number}: wrong TI copper corner radius")
            if pin.get("type") != "SURFACE":
                raise ValueError(f"{ref}.{number}: expected a surface-mount pad")
        profiles[ref] = {"part": part.value, "package": part.footprint, "pin_count": pin_count,
                         "pitch_mm": pitch, "row_centers_mm": rows, "land_mm": [length, width]}
    layers = {layer.attrib["name"] for layer in root.findall(".//Layer") if layer.get("layerFunction") == "CONDUCTOR"}
    if layers != {"F.Cu", "In1.Cu", "In2.Cu", "B.Cu"}:
        raise ValueError(f"Unexpected copper stackup {layers}")
    for name, net in (("In1.Cu", "0"), ("In2.Cu", "v3v3")):
        features = step.find(f"LayerFeature[@layerRef='{name}']")
        planes = {g.get("net") for g in features.findall("Set") if g.find(".//Contour/Polygon") is not None}
        if planes != {net}:
            raise ValueError(f"{name}: expected filled {net} plane, got {planes}")
    return {"components": len(components), "nets": len(set(pin_nets.values())), "pads": len(pads), "packages": profiles}
