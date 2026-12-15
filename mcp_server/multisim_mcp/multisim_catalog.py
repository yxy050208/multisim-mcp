"""Native component families, port orders, model aliases and local template names."""

from dataclasses import dataclass
from typing import Final


NATIVE_OPAMP_MODELS = {"LM324AJ": "LM158_4", "LF356BN": "LF256"}

# Native carriers whose SPICE template ends in the model placeholder `%m`.
# Each one needs its CiModel object embedded in the generated .ms14, otherwise
# Multisim exports an empty `%m` (see the model handling in build_schematic).
NATIVE_MODEL_CARRIERS = frozenset(
    {"TIMER8", "CD4017", "DFF8", "OPAMP5", *NATIVE_OPAMP_MODELS, "XFG3", "OSC6"}
)


@dataclass(frozen=True)
class ComponentDefinition:
    """Native Multisim template and placement metadata for a SPICE family."""

    kind: str
    element_template: str
    symbol_template: str
    port_templates: tuple[str, ...]
    origin_x: int
    origin_y: int
    origin_step_y: int
    value_unit: str = ""


COMPONENT_DEFINITIONS: dict[str, ComponentDefinition] = {
    "R": ComponentDefinition(
        "R", "r_element.xml", "sym_r.xml", ("r_port1.xml", "r_port2.xml"),
        306, 189, 135, "ohm",
    ),
    # Three-terminal linear potentiometer.  SPICE has no potentiometer element,
    # so the netlist form is the schematic-carrier statement documented in
    # parse_netlist: POT <refdes> <end1> <wiper> <end2> <value> [percent].
    "POT": ComponentDefinition(
        "POT", "pot_element.xml", "sym_pot.xml",
        ("pot_port1.xml", "pot_port2.xml", "pot_port3.xml"),
        306, 189, 135, "ohm",
    ),
    "C": ComponentDefinition(
        "C", "c_element.xml", "sym_c.xml", ("c_port1.xml", "c_port2.xml"),
        306, 324, 135, "F",
    ),
    "L": ComponentDefinition(
        "L", "l_element.xml", "sym_l.xml", ("l_port1.xml", "l_port2.xml"),
        306, 459, 135, "H",
    ),
    "V": ComponentDefinition(
        "V", "v_element.xml", "sym_v.xml", ("v_port1.xml", "v_port2.xml"),
        36, 216, 180, "V",
    ),
    "I": ComponentDefinition(
        "I", "i_element.xml", "sym_i.xml", ("i_port2.xml", "i_port1.xml"),
        36, 369, 180, "A",
    ),
    "E": ComponentDefinition(
        "E", "mnmos_element.xml", "sym_mnmos.xml",
        ("mnmos_port1.xml", "mnmos_port2.xml", "mnmos_port3.xml", "mnmos_port4.xml"),
        270, 657, 180, "V/V",
    ),
    "F": ComponentDefinition(
        "F", "i_element.xml", "sym_i.xml", ("i_port2.xml", "i_port1.xml"),
        36, 657, 180, "A/A",
    ),
    "G": ComponentDefinition(
        "G", "mnmos_element.xml", "sym_mnmos.xml",
        ("mnmos_port1.xml", "mnmos_port2.xml", "mnmos_port3.xml", "mnmos_port4.xml"),
        270, 837, 180, "S",
    ),
    "H": ComponentDefinition(
        "H", "v_element.xml", "sym_v.xml", ("v_port1.xml", "v_port2.xml"),
        36, 837, 180, "ohm",
    ),
    "BV": ComponentDefinition(
        "BV", "v_element.xml", "sym_v.xml", ("v_port1.xml", "v_port2.xml"),
        36, 1017, 180, "expression",
    ),
    "BI": ComponentDefinition(
        "BI", "i_element.xml", "sym_i.xml", ("i_port2.xml", "i_port1.xml"),
        36, 1197, 180, "expression",
    ),
    "T": ComponentDefinition(
        "T", "mnmos_element.xml", "sym_mnmos.xml",
        ("mnmos_port1.xml", "mnmos_port2.xml", "mnmos_port3.xml", "mnmos_port4.xml"),
        270, 1017, 180, "transmission-line",
    ),
    "XSUB2": ComponentDefinition(
        "XSUB2", "r_element.xml", "sym_r.xml", ("r_port1.xml", "r_port2.xml"),
        432, 1017, 180, "subcircuit",
    ),
    "XSUB3": ComponentDefinition(
        "XSUB3", "qnpn_element.xml", "sym_qnpn.xml",
        ("qnpn_port2.xml", "qnpn_port1.xml", "qnpn_port3.xml"),
        432, 1197, 180, "subcircuit",
    ),
    "XSUB4": ComponentDefinition(
        "XSUB4", "mnmos_element.xml", "sym_mnmos.xml",
        ("mnmos_port1.xml", "mnmos_port2.xml", "mnmos_port3.xml", "mnmos_port4.xml"),
        432, 1377, 180, "subcircuit",
    ),
    # Native four-pin header extracted from Multisim's Getting Started sample
    # (value ``HDR1X4``).  This is deliberately a separate family instead of
    # reusing XSUB4: the header has no SPICE model and its pin geometry/order
    # is part of the native connector contract.  The XML files are supplied by
    # the user's local pack; this project never bundles NI database assets.
    "HDR1X4": ComponentDefinition(
        "HDR1X4", "hdr1x4_element.xml", "sym_hdr1x4.xml",
        (
            "hdr1x4_port1.xml",
            "hdr1x4_port2.xml",
            "hdr1x4_port3.xml",
            "hdr1x4_port4.xml",
        ),
        432, 1377, 180, "native-connector",
    ),
    "XSUB5": ComponentDefinition(
        "XSUB5", "opamp5_element.xml", "sym_opamp5.xml",
        (
            "opamp5_port1.xml",
            "opamp5_port2.xml",
            "opamp5_port4.xml",
            "opamp5_port5.xml",
            "opamp5_port3.xml",
        ),
        432, 1557, 180, "subcircuit",
    ),
    "XSUBN": ComponentDefinition(
        "XSUBN", "xsub16_element.xml", "sym_djk7.xml", (),
        432, 1737, 180, "variable-subcircuit",
    ),
    "S": ComponentDefinition(
        "S", "mnmos_element.xml", "sym_mnmos.xml",
        ("mnmos_port1.xml", "mnmos_port2.xml", "mnmos_port3.xml", "mnmos_port4.xml"),
        639, 1017, 180, "switch-model",
    ),
    # SWB = a voltage-controlled SPST switch used by the v7 LED boards.
    #
    # HISTORY / WHY IT IS NOT THE NATIVE NI SYMBOL ANY MORE
    # ----------------------------------------------------
    # The first attempt carried the extracted native
    # VOLTAGE_CONTROLLED_SPST_BOUNCE part (swb_element/sym_swb/swb_port*, whose
    # SPICE template is `x%p ... SWBOUNCE_%p` + a .subckt with an XSPICE
    # triggered_pwl A-device).  Multisim deleted that whole component on
    # re-open, which surfaced as
    #   RuntimeError: Multisim round-trip topology mismatch: S1, S2, S3, ...
    # and, one step earlier, as
    #   Error: RefDes 's1', element 'ss1': Unable to parse parameter name
    # (the MOSFET carrier emitted `s%p %tD %tG %tS %tSUB SWB` plus MOSFET
    # geometry params L/W/AD/AS/PD/PS/NRD/NRS, which a switch card rejects).
    #
    # So the carrier is now built on the mnmos skeleton that v6 proved Multisim
    # accepts, with the SPICE card swapped to a plain voltage-controlled
    # switch:   s%p %tD %tG %tS %tSUB smdl%p
    #           .model smdl%p SW(RON=0.01 ROFF=1e9 VT=3 VH=0.5)
    # Trade-off: it draws as the generic 4-terminal symbol rather than a
    # switch glyph.  Correct simulation beats correct glyph; the glyph can be
    # swapped by hand in the GUI later.
    "SWB": ComponentDefinition(
        "SWB", "swb_element.xml", "sym_mnmos.xml",
        (
            "mnmos_port1.xml",
            "mnmos_port2.xml",
            "mnmos_port3.xml",
            "mnmos_port4.xml",
        ),
        900, 1017, 180, "switch",
    ),
    "JN": ComponentDefinition(
        "JN", "qnpn_element.xml", "sym_qnpn.xml",
        ("qnpn_port2.xml", "qnpn_port1.xml", "qnpn_port3.xml"),
        639, 1197, 180, "JFET-model",
    ),
    "JP": ComponentDefinition(
        "JP", "qpnp_element.xml", "sym_qpnp.xml",
        ("qpnp_port2.xml", "qpnp_port1.xml", "qpnp_port3.xml"),
        639, 1377, 180, "JFET-model",
    ),
    "ZN": ComponentDefinition(
        "ZN", "qnpn_element.xml", "sym_qnpn.xml",
        ("qnpn_port2.xml", "qnpn_port1.xml", "qnpn_port3.xml"),
        639, 1557, 180, "MESFET-model",
    ),
    "ZP": ComponentDefinition(
        "ZP", "qpnp_element.xml", "sym_qpnp.xml",
        ("qpnp_port2.xml", "qpnp_port1.xml", "qpnp_port3.xml"),
        639, 1737, 180, "MESFET-model",
    ),
    "W": ComponentDefinition(
        "W", "r_element.xml", "sym_r.xml", ("r_port1.xml", "r_port2.xml"),
        639, 1917, 180, "switch-model",
    ),
    "K": ComponentDefinition(
        "K", "r_element.xml", "sym_r.xml", (),
        639, 2097, 180, "coupling",
    ),
    "O": ComponentDefinition(
        "O", "mnmos_element.xml", "sym_mnmos.xml",
        ("mnmos_port1.xml", "mnmos_port2.xml", "mnmos_port3.xml", "mnmos_port4.xml"),
        639, 2277, 180, "LTRA-model",
    ),
    "U": ComponentDefinition(
        "U", "qnpn_element.xml", "sym_qnpn.xml",
        ("qnpn_port2.xml", "qnpn_port1.xml", "qnpn_port3.xml"),
        639, 2457, 180, "URC-model",
    ),
    "OSC6": ComponentDefinition(
        "OSC6", "osc6_element.xml", "sym_osc6.xml",
        (
            # User-facing order: A, B, C, D, EXT+, EXT-. Native terminal
            # numbers are laid out as 1,4,2,5,3,6 on the instrument symbol.
            "osc6_port1.xml", "osc6_port4.xml", "osc6_port2.xml",
            "osc6_port5.xml", "osc6_port3.xml", "osc6_port6.xml",
        ),
        1053, 1017, 180, "virtual-instrument",
    ),
    "XFG3": ComponentDefinition(
        "XFG3", "xfg3_element.xml", "sym_xfg3.xml",
        ("xfg3_port1.xml", "xfg3_port2.xml", "xfg3_port3.xml"),
        1053, 1197, 180, "virtual-instrument-source",
    ),
    "DNOT4": ComponentDefinition(
        "DNOT4", "dnot4_element.xml", "sym_dnot4.xml",
        ("dnot4_port1.xml", "dnot4_port2.xml", "dnot4_port3.xml", "dnot4_port4.xml"),
        846, 1017, 180, "digital",
    ),
    "DAND5": ComponentDefinition(
        "DAND5", "dand5_element.xml", "sym_dand5.xml",
        (
            "dand5_port1.xml", "dand5_port2.xml", "dand5_port3.xml",
            "dand5_port4.xml", "dand5_port5.xml",
        ),
        846, 1197, 180, "digital",
    ),
    "DOR5": ComponentDefinition(
        "DOR5", "dor5_element.xml", "sym_dor5.xml",
        (
            "dor5_port1.xml", "dor5_port2.xml", "dor5_port3.xml",
            "dor5_port4.xml", "dor5_port5.xml",
        ),
        846, 1377, 180, "digital",
    ),
    "DNAND5": ComponentDefinition(
        "DNAND5", "dand5_element.xml", "sym_dand5.xml",
        (
            "dand5_port1.xml", "dand5_port2.xml", "dand5_port3.xml",
            "dand5_port4.xml", "dand5_port5.xml",
        ),
        846, 1467, 180, "digital-preview-carrier",
    ),
    "DNOR5": ComponentDefinition(
        "DNOR5", "dor5_element.xml", "sym_dor5.xml",
        (
            "dor5_port1.xml", "dor5_port2.xml", "dor5_port3.xml",
            "dor5_port4.xml", "dor5_port5.xml",
        ),
        846, 1557, 180, "digital-preview-carrier",
    ),
    "DXOR5": ComponentDefinition(
        "DXOR5", "dor5_element.xml", "sym_dor5.xml",
        (
            "dor5_port1.xml", "dor5_port2.xml", "dor5_port3.xml",
            "dor5_port4.xml", "dor5_port5.xml",
        ),
        846, 1647, 180, "digital-preview-carrier",
    ),
    "DXNOR5": ComponentDefinition(
        "DXNOR5", "dor5_element.xml", "sym_dor5.xml",
        (
            "dor5_port1.xml", "dor5_port2.xml", "dor5_port3.xml",
            "dor5_port4.xml", "dor5_port5.xml",
        ),
        846, 1737, 180, "digital-preview-carrier",
    ),
    "DJK7": ComponentDefinition(
        "DJK7", "djk7_element.xml", "sym_djk7.xml",
        (
            "djk7_port2.xml", "djk7_port3.xml", "djk7_port1.xml",
            "djk7_port6.xml", "djk7_port5.xml", "djk7_port4.xml",
            "djk7_port7.xml",
        ),
        846, 1557, 180, "digital",
    ),
    "D": ComponentDefinition(
        "D", "d_element.xml", "sym_d.xml", ("d_port1.xml", "d_port2.xml"),
        540, 189, 135,
    ),
    "QNPN": ComponentDefinition(
        "QNPN", "qnpn_element.xml", "sym_qnpn.xml",
        ("qnpn_port2.xml", "qnpn_port1.xml", "qnpn_port3.xml"),
        540, 324, 180,
    ),
    "QPNP": ComponentDefinition(
        "QPNP", "qpnp_element.xml", "sym_qpnp.xml",
        ("qpnp_port2.xml", "qpnp_port1.xml", "qpnp_port3.xml"),
        540, 504, 180,
    ),
    "MNMOS": ComponentDefinition(
        "MNMOS", "mnmos_element.xml", "sym_mnmos.xml",
        ("mnmos_port1.xml", "mnmos_port2.xml", "mnmos_port3.xml", "mnmos_port4.xml"),
        720, 324, 180,
    ),
    "MPMOS": ComponentDefinition(
        "MPMOS", "mpmos_element.xml", "sym_mpmos.xml",
        ("mpmos_port1.xml", "mpmos_port2.xml", "mpmos_port3.xml", "mpmos_port4.xml"),
        720, 504, 180,
    ),
    "OPAMP5": ComponentDefinition(
        "OPAMP5", "opamp5_element.xml", "sym_opamp5.xml",
        (
            "opamp5_port1.xml",
            "opamp5_port2.xml",
            "opamp5_port4.xml",
            "opamp5_port5.xml",
            "opamp5_port3.xml",
        ),
        432, 657, 180,
    ),
    # Local-only LM324AJ section A. A separate kind prevents a real vendor
    # device from inheriting ideal OPAMP5 semantics.
    #
    # The source netlist contract is semantic order:
    #     1IN+ 1IN- VS+ VS- 1OUT
    # The local carrier's physical pin numbers are 3, 2, 4, 11, 1, so the
    # extracted files must be selected by native pin identity rather than by
    # filename or by the order of the full quad pin table (which lists the
    # supply pins as VS-, VS+).  This keeps ``XU1 ... vcc vss ... LM324AJ``
    # connected to the positive and negative supply pins respectively.
    "LM324AJ": ComponentDefinition(
        "LM324AJ", "lm324aj_element.xml", "sym_lm324aj.xml",
        ("lm324aj_port1.xml", "lm324aj_port2.xml", "lm324aj_port4.xml",
         "lm324aj_port5.xml", "lm324aj_port3.xml"), 432, 657, 180,
    ),
    "LF356BN": ComponentDefinition(
        "LF356BN", "lf356bn_element.xml", "sym_lf356bn.xml",
        tuple(f"lf356bn_port{i}.xml" for i in (3, 4, 6, 7, 5, 1, 2)), 432, 657, 180,
    ),
    # Verified native LM555CN carrier. The files are intentionally supplied
    # by the user-local component pack, not bundled with this open-source
    # project. The order below is the terminal order in the extracted
    # Multisim SPICE template: GND, TRI, OUT, RST, CON, THR, DIS, VCC.
    "TIMER8": ComponentDefinition(
        "TIMER8", "timer8_element.xml", "sym_timer8.xml",
        (
            "timer8_port3.xml", "timer8_port7.xml", "timer8_port4.xml",
            "timer8_port5.xml", "timer8_port1.xml", "timer8_port6.xml",
            "timer8_port2.xml", "timer8_port8.xml",
        ),
        432, 837, 180, "native-timer",
    ),
    # Verified native CD4017BD_5V carrier (CMOS_5V decade Johnson counter).
    # Supplied by the user-local pack, never bundled.  Terminal order in the
    # netlist is: CP0 ~CP1 MR VDD VSS O0 O1 O2 O3 O4 O5 O6 O7 O8 O9 ~O5-9
    "CD4017": ComponentDefinition(
        "CD4017", "cd4017_element.xml", "sym_cd4017.xml",
        (
            "cd4017_port1.xml", "cd4017_port4.xml", "cd4017_port14.xml",
            "cd4017_port15.xml", "cd4017_port16.xml", "cd4017_port2.xml",
            "cd4017_port3.xml", "cd4017_port5.xml", "cd4017_port6.xml",
            "cd4017_port7.xml", "cd4017_port8.xml", "cd4017_port10.xml",
            "cd4017_port11.xml", "cd4017_port12.xml", "cd4017_port13.xml",
            "cd4017_port9.xml",
        ),
        432, 837, 180, "native-counter",
    ),
    # Verified native 7474N single-section carrier. The extracted component
    # exposes the A-section's eight logical pins; the local pack must be
    # derived from the user's licensed QuizShowVariants sample.
    "DFF8": ComponentDefinition(
        "DFF8", "dff8_element.xml", "sym_dff8.xml",
        (
            "dff8_port2.xml", "dff8_port5.xml", "dff8_port4.xml",
            "dff8_port1.xml", "dff8_port3.xml", "dff8_port6.xml",
            "dff8_port7.xml", "dff8_port8.xml",
        ),
        846, 1017, 180, "native-d-flip-flop",
    ),
    "GND": ComponentDefinition(
        "GND", "gnd_element.xml", "sym_gnd.xml", ("gnd_port.xml",),
        234, 594, 135,
    ),
}

DIGITAL_MODEL_KINDS: dict[str, str] = {
    "NOT": "DNOT4",
    "INV": "DNOT4",
    "4069": "DNOT4",
    "4069B": "DNOT4",
    "7404": "DNOT4",
    "74HC04": "DNOT4",
    "AND": "DAND5",
    "AND2": "DAND5",
    "4081": "DAND5",
    "4081B": "DAND5",
    "OR": "DOR5",
    "OR2": "DOR5",
    "4071": "DOR5",
    "4071B": "DOR5",
    "NAND": "DNAND5",
    "NAND2": "DNAND5",
    "NOR": "DNOR5",
    "NOR2": "DNOR5",
    "XOR": "DXOR5",
    "XOR2": "DXOR5",
    "XNOR": "DXNOR5",
    "XNOR2": "DXNOR5",
    "JK": "DJK7",
    "JKFF": "DJK7",
}

DIGITAL_CODE_MODELS: dict[str, str] = {
    "NOT": "d_inverter (rise_delay=1n fall_delay=1n)",
    "INV": "d_inverter (rise_delay=1n fall_delay=1n)",
    "4069": "d_inverter (rise_delay=80n fall_delay=90n)",
    "4069B": "d_inverter (rise_delay=80n fall_delay=90n)",
    "7404": "d_inverter (rise_delay=15n fall_delay=15n)",
    "74HC04": "d_inverter (rise_delay=10n fall_delay=10n)",
    "AND": "d_and (rise_delay=1n fall_delay=1n)",
    "AND2": "d_and (rise_delay=1n fall_delay=1n)",
    "4081": "d_and (rise_delay=90n fall_delay=110n)",
    "4081B": "d_and (rise_delay=90n fall_delay=110n)",
    "OR": "d_or (rise_delay=1n fall_delay=1n)",
    "OR2": "d_or (rise_delay=1n fall_delay=1n)",
    "4071": "d_or (rise_delay=90n fall_delay=115n)",
    "4071B": "d_or (rise_delay=90n fall_delay=115n)",
    "NAND": "d_nand (rise_delay=1n fall_delay=1n)",
    "NAND2": "d_nand (rise_delay=1n fall_delay=1n)",
    "NOR": "d_nor (rise_delay=1n fall_delay=1n)",
    "NOR2": "d_nor (rise_delay=1n fall_delay=1n)",
    "XOR": "d_xor (rise_delay=1n fall_delay=1n)",
    "XOR2": "d_xor (rise_delay=1n fall_delay=1n)",
    "XNOR": "d_xnor (rise_delay=1n fall_delay=1n)",
    "XNOR2": "d_xnor (rise_delay=1n fall_delay=1n)",
    "JK": "d_jkff (clk_delay=1n set_delay=1n reset_delay=1n ic=0 rise_delay=1n fall_delay=1n)",
    "JKFF": "d_jkff (clk_delay=1n set_delay=1n reset_delay=1n ic=0 rise_delay=1n fall_delay=1n)",
}

XSUB16_TERMINAL_NAMES = (
    "R1A", "R2A", "R3A", "R4A", "R5A", "R6A", "R7A", "R8A",
    "R8B", "R7B", "R6B", "R5B", "R4B", "R3B", "R2B", "R1B",
)

NATIVE_MODEL_ALIASES: dict[str, frozenset[str]] = {
    "D": frozenset({"1N4001", "1N4001GP", "D1N4001GP"}),
    "QNPN": frozenset({"2N3904"}),
    "QPNP": frozenset({"2N3906"}),
    "MNMOS": frozenset({"NMOS"}),
    "MPMOS": frozenset({"PMOS"}),
    "OPAMP5": frozenset({"OPAMP5", "IDEALOPAMP"}),
    "TIMER8": frozenset({"TIMER8", "LM555CN", "LM555", "NE555", "HE555"}),
    "DFF8": frozenset({"DFF8", "7474N", "7474", "74LS74N", "74LS74D"}),
    "CD4017": frozenset({"CD4017", "CD4017B", "4017B_5", "4017BD_5V", "4017BD_5V"}),
}


# Component families whose absence makes the documented baseline workflows
# impossible. Optional carriers remain a warning rather than a false failure.
CORE_TEMPLATE_KINDS: Final = frozenset(
    {
        "R", "C", "L", "V", "I", "GND",
        "D", "QNPN", "QPNP", "MNMOS", "MPMOS", "OPAMP5",
        "DNOT4", "DAND5", "DOR5", "DNAND5", "DNOR5", "DXOR5", "DXNOR5", "DJK7",
    }
)


def component_template_files(definition: ComponentDefinition) -> tuple[str, ...]:
    """Return every template file one component family needs to build."""
    return (
        definition.element_template,
        definition.symbol_template,
        *definition.port_templates,
    )
