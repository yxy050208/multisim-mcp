"""Physical net contract for the bridge board, including its external strain gauge."""

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import xml.etree.ElementTree as ET


def reference_files():
    bundled = Path(__file__).resolve().parent / "board_reference"
    if (bundled/"design.json").is_file():
        return bundled/"design.json", bundled/"project"
    source = Path(__file__).resolve().parents[2]/"examples"/"sensor-bridge"
    return source/"design.json", source/"sar-board"/"project"


BRIDGE_DESIGN, PROJECT = reference_files()
STEM = "bridge_sar"
OPA = "OPA4192ID"
ADC = "MCP3201-CI/SN"
# Each tuple follows the ascending physical pin numbers in the manufacturer top view.
IC_PINS = {
    "U1": ("OUTA", "-INA", "+INA", "V+", "+INB", "-INB", "OUTB",
           "OUTC", "-INC", "+INC", "V-", "+IND", "-IND", "OUTD"),
    "U2": ("VREF", "IN+", "IN-", "VSS", "~{CS}/SHDN", "DOUT", "CLK", "VDD"),
}


@dataclass(frozen=True)
class Part:
    value: str
    nets: tuple[str, ...]
    footprint: str = "Chip_0805"


def board_parts():
    """Map the existing bridge to board references; J2 brings the active arm off-board."""
    bridge = json.loads(BRIDGE_DESIGN.read_text(encoding="utf-8"))
    modules = {module["name"]: module for module in bridge["modules"]}
    refs = {"XREF": ("R1", "R2"), "XGAUGE": ("J2", "R3"), "XREAD": ("R4", "R5", "R6", "C1")}
    parts = {}
    for comp in bridge["components"]:
        if comp["kind"] != "X":
            continue
        module = modules[comp["model"]]
        ports = dict(zip(module["ports"], comp["nodes"], strict=True))
        for ref, device in zip(refs[comp["refdes"]], module["components"], strict=True):
            nets = tuple(ports.get(pin, pin) for pin in device["nodes"])
            if ref == "J2":
                parts[ref] = Part("Gauge", nets, "Gauge_1x02_P2.54")
            else:
                parts[ref] = Part(device["value"], nets)
    parts.update({
        "J1": Part("Host", ("exc", "0", "v3v3", "0", "cs_n", "sclk", "dout", "0"), "Host_1x08_P2.54"),
        "U1": Part(OPA, ("buf_p", "fb_p", "adc_p", "exc", "adc_n", "fb_n", "buf_n",
                         "afe_out", "inv", "noninv", "0", "mid", "bias", "bias"), "D0014A"),
        "U2": Part(ADC, ("v3v3", "ain", "0", "0", "cs_n", "dout", "sclk", "v3v3"), "SOIC8_SN"),
        "R7": Part("10k", ("buf_p", "fb_p")), "R8": Part("10k", ("buf_n", "fb_n")),
        "R9": Part("200", ("fb_p", "fb_n")), "R10": Part("10k", ("buf_n", "inv")),
        "R11": Part("10k", ("afe_out", "inv")), "R12": Part("10k", ("buf_p", "noninv")),
        "R13": Part("10k", ("noninv", "bias")), "R14": Part("10k", ("v3v3", "mid")),
        "R15": Part("10k", ("mid", "0")), "R16": Part("47", ("afe_out", "ain")),
        "R17": Part("100k", ("afe_out", "0")), "R18": Part("47k", ("v3v3", "cs_n")),
        "C2": Part("100n", ("mid", "0")), "C3": Part("100n", ("exc", "0")),
        "C4": Part("1u", ("exc", "0")), "C5": Part("100n", ("v3v3", "0")),
        "C6": Part("1u", ("v3v3", "0")), "C7": Part("1n", ("ain", "0")),
    })
    return parts


def read_board_netlist(path, expected=None, ic_pins=IC_PINS):
    """Require the exact physical pins, pin functions, values and package identities."""
    root = ET.parse(path).getroot()
    expected = board_parts() if expected is None else expected
    comps = root.findall("components/comp")
    if len(comps) != len(expected) or {c.get("ref") for c in comps} != expected.keys():
        raise ValueError("Unexpected or missing board components")
    pins = {}
    for net in root.findall("nets/net"):
        name = net.attrib["name"].removeprefix("/")
        for node in net.findall("node"):
            ref, pin = node.attrib["ref"], int(node.attrib["pin"])
            if (ref, pin) in pins:
                raise ValueError(f"Repeated board pin {ref}.{pin}")
            pins[ref, pin] = name
            if ref in ic_pins:
                if not 1 <= pin <= len(ic_pins[ref]):
                    raise ValueError(f"Unexpected IC pin {ref}.{pin}")
                function = ic_pins[ref][pin - 1]
                # KiCad 10 appends the physical number to the per-net function.
                if node.get("pinfunction") not in (function, f"{function}_{pin}"):
                    raise ValueError(f"Wrong datasheet function at {ref}.{pin}")
    wanted = {(ref, pin): net for ref, part in expected.items() for pin, net in enumerate(part.nets, 1)}
    if wanted != pins:
        bad = sorted(f"{r}.{p}" for r, p in wanted.keys() | pins.keys() if wanted.get((r, p)) != pins.get((r, p)))
        raise ValueError(f"Wrong physical pin connections: {', '.join(bad)}")
    actual = {}
    for comp in comps:
        ref = comp.attrib["ref"]
        if ref in ic_pins:
            source = comp.find("libsource")
            lib = root.find(f"libparts/libpart[@lib='{source.get('lib')}'][@part='{source.get('part')}']")
            signature = {p.attrib["num"]: p.attrib["name"] for p in lib.findall("pins/pin")}
            if signature != {str(i): f for i, f in enumerate(ic_pins[ref], 1)}:
                raise ValueError(f"{ref}: wrong library pin functions")
        footprint = comp.findtext("footprint")
        if footprint != "MultisimMCP:" + expected[ref].footprint or comp.findtext("value") != expected[ref].value:
            raise ValueError(f"{ref}: wrong component value or footprint")
        actual[ref] = Part(comp.findtext("value"), tuple(pins[ref, i] for i in range(1, len(expected[ref].nets) + 1)),
                           footprint.split(":", 1)[1])
    return actual


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
