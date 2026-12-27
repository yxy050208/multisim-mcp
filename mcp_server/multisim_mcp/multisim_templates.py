"""Read native Multisim templates and resolve carrier-specific SPICE models."""

from __future__ import annotations

import hashlib
import html
import os
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path

from .multisim_catalog import COMPONENT_DEFINITIONS
from .native_xml import parse_native_xml


TEMPLATE_DIR = Path(__file__).resolve().parent / "templates"
TEMPLATE_PACK_ENV = "MULTISIM_MCP_TEMPLATE_DIR"
TEMPLATE_ONLY_ENV = "MULTISIM_MCP_TEMPLATE_ONLY"


def template_search_paths() -> list[Path]:
    """Return the trusted server-side local-pack overlay and package fallback."""
    paths: list[Path] = []
    override = os.environ.get(TEMPLATE_PACK_ENV)
    if override:
        root = Path(override).expanduser().resolve()
    else:
        from .first_run import managed_pack
        root = managed_pack()
        if root is not None and not (root / "local-pack-manifest.json").is_file():
            root = None
    if root is not None:
        paths.append(root)
        from .template_maintenance import maintain
        overlay = maintain(root).overlay
        if overlay is not None:
            paths.append(overlay)
    local_only = os.environ.get(TEMPLATE_ONLY_ENV, "").strip().lower() in {
        "1", "true", "yes", "on"
    }
    if not (root is not None and local_only):
        paths.append(TEMPLATE_DIR)
    return paths


def start_template_maintenance() -> None:
    """Warm the same lazy lookup used by CLI and builds, off the stdio handshake."""
    from .first_run import managed_pack
    if os.environ.get(TEMPLATE_PACK_ENV) or managed_pack() is not None:
        import threading
        threading.Thread(target=template_search_paths, name="local-template-check", daemon=False).start()


def _validate_template(name: str, root: ET.Element) -> None:
    """Fail loudly on a structurally broken template instead of losing parts.

    Two failure modes were hit in practice and both are silent killers:

    1. The extracted SWB pack stored the bare ``<CiComponent>``/``<CiPort>``
       without the surrounding ``<Item>`` wrapper every other pack uses, so
       ``element_item.find("./CiComponent")`` returned None and the build died
       with ``AttributeError: 'NoneType' object has no attribute 'set'``.
    2. ``sym_swb.xml`` lost its closing ``</Item>``, which only showed up as
       ``ParseError: no element found``.
    """
    if root.tag != "Item":
        raise ValueError(
            f"Template {name} is not wrapped in <Item> (root is <{root.tag}>). "
            "Multisim element/port/symbol templates must be "
            "<Item Class=\"...\"><CiComponent|CiPort .../></Item>."
        )
    inner = list(root)
    if not inner:
        raise ValueError(f"Template {name} has an empty <Item> wrapper.")


def _normalize_inline_model_cards(root: ET.Element) -> None:
    """Put template-embedded ``.model``/``.subckt`` cards on their own line.

    NI's template convention embeds per-instance model cards inside the SPICE
    template string separated by a NEWLINE (``r%p ... \\n.model r%p r(...)``).
    A card glued onto the device line with spaces parses fine in the MCP
    command engine but Multisim's own "Check SPICE Netlist" reads the glued
    ``SW(...)``/``r(...)`` as a function call on the instance card:

        Error: RefDes 's4', element 'ss4': Expected ')' in function sw
        Error: RefDes 's4', element 'ss4': Unexpected ')' found in function ''
        Error: RefDes 's4', element 'ss4': Due to errors, the component 'ss4'
                                           will be omitted from the simulation

    Hit on the v7 boards: swb_element.xml carried ``s%p ... smdl%p .model
    smdl%p SW(...)`` on one line.  Repair it here so any pack (current or
    regenerated) yields GUI-checkable schematics.
    """
    pattern = re.compile(r"(?<=\S)[ \t]+(\.(?:model|subckt)\b)")
    for template in root.iter("CiaSpiceTmpltExprt"):
        text = template.get("String")
        if text and pattern.search(text):
            template.set("String", pattern.sub(r"\n\1", text))


def restore_timer_cards(root: ET.Element) -> None:
    """Repair only the identified legacy LM555 XML attribute with lost newlines."""
    for node in root.iter():
        value = node.get("Value", "")
        body = value.removeprefix("&ASC").strip()
        if "\n" in body or not body.lower().startswith(".subckt lm555 "):
            continue
        if hashlib.sha256(body.encode()).hexdigest() != (
            "709010541bb0083e0d217be558aa8e86524c36a1b194317932963e26bf529352"
        ):
            raise ValueError("LM555 模型缺少换行，无法可靠恢复未知版本。")
        # The hash fixes the grammar. Never split identifiers inside expressions.
        starts = r"rn\d|Ecomp\d|EskipDC2?|\*\*|\.(?:model|ends)|\+|a(?:adc\d|nand\d|dac\d+|inv\d|dlatch|pu1|pd1|slew)|rad\d|rdisb|r\d+|b1|qdis(?= 7 )"
        body = re.sub(rf" +(?=(?:{starts})(?: |$|\*|These))", "\n", body, flags=re.I)
        node.set("Value", "&ASC" + body)


def load_template(name: str) -> ET.Element:
    search_paths = template_search_paths()
    for root in search_paths:
        path = root / name
        if path.is_file():
            parsed = parse_native_xml(path).getroot()
            if name.startswith(("sym_", "swb_", "mnmos", "sw_")):
                _validate_template(name, parsed)
            if name == "timer8_element.xml":
                restore_timer_cards(parsed)
            _normalize_inline_model_cards(parsed)
            return parsed
    searched = ", ".join(str(path / name) for path in search_paths)
    raise FileNotFoundError(
        "Missing local schematic template. Generate a component pack with "
        "tools/bootstrap_local_component_pack.py and set "
        f"{TEMPLATE_PACK_ENV}. Searched: {searched}"
    )


def _model_body(kind: str, model_item: ET.Element) -> tuple[str, str]:
    """Return ``(model_name, body)`` from a carrier's model template.

    The body is a ``.subckt`` (analog macros such as TIMER8) or a ``.MODEL``
    (XSPICE digital carriers such as DFF8) stored in a CiaCString/CiaCollString
    slot of the extracted model template, with HTML entities from the XML.
    """
    for node in model_item.iter():
        value = (node.get("String") or node.get("Value") or "")
        stripped = value.removeprefix("&ASC").lstrip()
        if re.match(r"\.subckt\b", stripped, re.I) or re.match(
            r"\.model\b", stripped, re.I
        ):
            body = html.unescape(stripped).strip()
            parts = body.split()
            if len(parts) < 2:
                raise ValueError(
                    f"{kind} model template has an unnamed {parts[0] if parts else 'empty'} definition"
                )
            return parts[1], body
    raise ValueError(f"{kind} model template contains no .subckt or .MODEL body")


def render_carrier_instance(
    kind: str, refdes: str, nodes: list[str], *, load: Callable[[str], ET.Element]
) -> tuple[str, tuple[str, str] | None]:
    """Render one carrier instance line against its extracted templates.

    Returns ``(instance_line, embed)`` where ``embed`` is an optional
    ``(model_name, body)`` pair the caller must emit once per model name, or
    ``None`` when the template carries its model inline (per-instance subckt).
    Raises when the templates do not match the declared terminals, so a pack
    defect surfaces instead of silently emitting a mis-wired instance.
    """
    definition = COMPONENT_DEFINITIONS[kind]
    element_item = load(definition.element_template)
    template = element_item.find("./CiComponent//CiaSpiceTmpltExprt")
    if template is None:
        raise ValueError(f"{kind} element template has no SPICE template")
    raw = (template.get("String") or "").removeprefix("&ASC")

    stem = re.sub(r"[^A-Za-z0-9_]", "_", refdes) or "inst"
    distinct_names: list[str] = []
    # Carrier pin names may carry the active-low tilde (~1PR, ~1Q), which is
    # part of the token: %t~1PR names the pin, and the conditional form
    # (%t1D?%t:d%t;1D) falls back to an internal d<pin> node when unconnected.
    for name in re.findall(r"%t([~A-Za-z0-9_][A-Za-z0-9_]*)", raw):
        if name not in distinct_names:
            distinct_names.append(name)
    # Section A of 7474N has six digital terminals and implicit supply pins.
    # Do not silently discard a custom power domain or a swapped supply.
    if (kind == "DFF8" and len(nodes) == 8
            and distinct_names == ["1D", "~1PR", "~1CLR", "1CLK", "1Q", "~1Q"]
            and nodes[6].upper() in {"GND", "0"} and nodes[7].upper() == "VCC"
            and any(n.get("Value") == "&ASC7474N" for n in element_item.iter("Item"))):
        nodes = nodes[:6]
    if len(distinct_names) != len(nodes):
        raise ValueError(
            f"{kind} template declares {len(distinct_names)} terminals "
            f"({', '.join(distinct_names)}) but the instance provides {len(nodes)}"
        )
    mapping = dict(zip(distinct_names, nodes))

    def sub_conditional(match: re.Match[str]) -> str:
        return mapping[match.group(1)]

    def sub_plain(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in mapping:
            raise ValueError(
                f"{kind} template references unknown terminal {name!r}"
            )
        return mapping[name]

    out = re.sub(
        r"%t([~A-Za-z0-9_][A-Za-z0-9_]*)\?%t:d%t;\1", sub_conditional, raw
    )
    out = re.sub(r"%t([~A-Za-z0-9_][A-Za-z0-9_]*)", sub_plain, out)
    out = out.replace("%p", stem)

    if "%m" not in out:
        # Inline-model style (e.g. the rated 555 carries instance + .subckt in
        # one string, with the subckt name parametrized by %p).
        return out, None

    try:
        model = load(kind.lower() + "_model.xml")
    except FileNotFoundError:
        if kind != "TIMER8":
            raise
        model = element_item  # LM555CN may carry its macro in CiaCollString.
    model_name, body = _model_body(kind, model)
    out = out.replace("%m", model_name)
    return out, (model_name, body)
