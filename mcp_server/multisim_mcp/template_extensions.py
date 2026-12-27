"""Generate missing carriers from licensed local material; never download assets."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from .extension_models import COUNTER_PINS, SWITCH_MODEL, counter_card
from .multisim_catalog import COMPONENT_DEFINITIONS, XSUB16_TERMINAL_NAMES, component_template_files
from .multisim_templates import restore_timer_cards
from .native_xml import parse_native_xml
from .schematic_builder import _make_variable_subcircuit_templates
from .template_extraction import extract_templates


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write(filename: Path, node: ET.Element) -> None:
    ET.ElementTree(node).write(filename, encoding="utf-8", xml_declaration=True)


class _Local:
    def __init__(self, root: Path):
        self.root = root

    def clone(self, name: str) -> ET.Element:
        return parse_native_xml(self.root / name).getroot()


def _card(element: ET.Element, text: str) -> None:
    component = element.find("CiComponent")
    spice = component.find(".//CiaSpiceTmpltExprt")
    if spice is None:
        raise ValueError("Missing native SPICE template")
    prefix = spice.get("String", "")[:7]
    for item in component.findall(".//CiaCollString/strings/Item"):
        if item.get("Value", "").startswith(prefix) and "%t" in item.get("Value", ""):
            item.set("Value", "&ASC" + text)
    spice.set("String", "&ASC" + text)


def _counter(root: Path, stage: Path) -> None:
    element, symbol, ports = _make_variable_subcircuit_templates(16, _Local(root))
    _card(element, counter_card(XSUB16_TERMINAL_NAMES))
    definition = COMPONENT_DEFINITIONS["CD4017"]
    pins = {node.get("PortID"): node for node in symbol.iter("CIITPinSymbolComp")}
    for (name, number), port, filename in zip(COUNTER_PINS, ports, definition.port_templates, strict=True):
        pin = pins[port.get("CiID")]
        for field, value in (("Name", name), ("Number", str(number))):
            pin.set("Pin" + field, "&ASC" + value)
            for caption in pin.iter("CIITPinSymTextComp" + field):
                caption.set("Output", "&ASC" + value)
        _write(stage / filename, port)
    _write(stage / definition.element_template, element)
    _write(stage / definition.symbol_template, symbol)


def _switch(root: Path, stage: Path) -> None:
    element = _Local(root).clone("mnmos_element.xml")
    _card(element, "s%p %tD %tG %tS %tSUB smdl%p\n.model smdl%p " + SWITCH_MODEL)
    _write(stage / "swb_element.xml", element)


def timer_sources() -> list[Path]:
    candidates = []
    for key in ("MULTISIM_MCP_LICENSED_PACK", "MULTISIM_MCP_TEMPLATE_DIR"):
        if os.environ.get(key):
            candidates.append(Path(os.environ[key]))
    if os.environ.get("LOCALAPPDATA"):
        candidates.append(Path(os.environ["LOCALAPPDATA"]) / "multisim-mcp/course-native-pack")
    return candidates


def _timer(stage: Path) -> str:
    needed = component_template_files(COMPONENT_DEFINITIONS["TIMER8"])
    for source in timer_sources():
        manifest = source / "local-pack-manifest.json"
        if not manifest.is_file():
            continue
        try:
            meta = json.loads(manifest.read_bytes())
            if meta.get("local_only") is not True:
                continue
            for overlay in reversed(meta.get("overlays", [])):
                if overlay["kind"] != "TIMER8" or overlay["identity_token"] != "LM555CN":
                    continue
                digests = {item["path"]: item["sha256"] for item in overlay["files"]}
                files = [*needed] + (["timer8_model.xml"] if "timer8_model.xml" in digests else [])
                if not all(_sha(source / name) == digests.get(name) for name in files):
                    continue
                component = _Local(source).clone("timer8_element.xml")
                values = [n.get("Value", "") for n in component.iter("Item")]
                if "&ASCLM555CN" not in values or not any(x.lower().startswith("&asc.subckt lm555 ") for x in values):
                    continue
                for name in files:
                    shutil.copyfile(source / name, stage / name)
                    if _sha(stage / name) != digests[name]:
                        raise ValueError("LM555CN source changed")
                restore_timer_cards(component)
                _write(stage / "timer8_element.xml", component)
                return "LM555CN"
        except (ValueError, KeyError, OSError, TypeError, AttributeError):
            continue
    raise ValueError(TIMER_SOURCE_UNAVAILABLE)


EXTENSIONS = ("DFF8", "TIMER8", "SWB", "CD4017", "LF356BN")
TIMER_SOURCE_UNAVAILABLE = "缺少可校验的本机 LM555CN 授权模板"


def extension_files(kind: str) -> tuple[str, ...]:
    names = component_template_files(COMPONENT_DEFINITIONS[kind])
    if kind == "SWB":  # shares the existing MOSFET symbol and ports
        return names[:1]
    if kind in ("DFF8", "LF356BN"):
        return (*names, kind.lower() + "_model.xml")
    return names


def extend(root: Path, samples: Path, codec, *, source: Path | None = None) -> dict:
    """Publish only complete missing families. Keep user overrides intact."""
    source = source or root
    records = {}
    for kind in EXTENSIONS:
        owned = extension_files(kind)
        if all((source / name).is_file() for name in owned):
            continue
        try:
            with tempfile.TemporaryDirectory(dir=root, prefix=".extension-") as temp:
                stage = Path(temp)
                if kind == "LF356BN":
                    copy = stage / "sample.ms14"
                    shutil.copyfile(samples / "Analog/PhaseControlledRectifier.ms14", copy)
                    xml = Path(codec.decode(str(copy))["xml"])
                    xml.write_bytes(xml.read_bytes().replace(b"\0", b""))
                    extract_templates(xml, "U1", kind, stage)
                    element = _Local(stage).clone("lf356bn_element.xml")
                    values = [x.get("Value", "") for x in element.iter("Item")]
                    pins = [_Local(stage).clone(name).find("CiPort").get("LocalName")
                            for name in COMPONENT_DEFINITIONS[kind].port_templates]
                    if ("&ASCLF356BN" not in values or not any(".SUBCKT LF256 " in x.upper() for x in values)
                            or pins != ["&ASC"+k for k in ("IN+", "IN-", "VS+", "VS-", "OUT", "BAL1", "BAL2")]):
                        raise ValueError("Expected LF356BN / LF256 and its two unconnected balance pins")
                    model = "LF256"
                elif kind == "DFF8":
                    sample = samples / "QuizShowProject/QuizShowVariants.ms14"
                    copy = stage / "sample.ms14"
                    shutil.copyfile(sample, copy)
                    xml = Path(codec.decode(str(copy))["xml"])
                    xml.write_bytes(xml.read_bytes().replace(b"\0", b""))
                    extract_templates(xml, "U1", kind, stage)
                    element = _Local(stage).clone("dff8_element.xml")
                    if not any(n.get("Value") == "&ASC7474N" for n in element.iter("Item")):
                        raise ValueError("Expected 7474N section A")
                    model = "7474N"
                elif kind == "TIMER8":
                    model = _timer(stage)
                elif kind == "SWB":
                    _switch(source, stage)
                    model = "SPICE-SW"
                else:
                    _counter(source, stage)
                    model = "functional-5V"
                files = list(owned)
                model_file = kind.lower() + "_model.xml"
                if model_file not in owned and (stage / model_file).exists():
                    files.append(model_file)
                if any(not (stage / name).is_file() for name in files):
                    raise ValueError("Incomplete template set")
                if any((source / name).exists() and _sha(source / name) != _sha(stage / name) for name in files):
                    raise ValueError("保留本地自定义模板，未混用不同来源的引脚")
                for name in files:
                    if not (source / name).exists():
                        with (root / name).open("xb") as dest:
                            dest.write((stage / name).read_bytes())
                records[kind] = {"model": model, "sha256": {name: _sha(stage / name) for name in files}}
        except (ValueError, OSError, RuntimeError, ET.ParseError) as exc:
            records[kind] = {"unavailable": str(exc)}
    return records
