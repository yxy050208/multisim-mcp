"""Assembly and SPICE connections for the protected AD7866 board."""
import re


PIN_FUNCTIONS = {"D1": ("A1", "K2", "K1_A2"), "D2": ("A1", "K2", "K1_A2"),
                 "U3": ("VIN", "VOUT", "GND"), "U4": ("OUT", "V-", "+IN", "-IN", "V+")}
SHUNTS = {"onboard": "SHUNT_1-2", "j4": "SHUNT_2-3"}
VOLTAGE = r"(?:2\.50*[\s-]*(?:v(?:olt)?s?|伏(?:特)?)\s*)?"
REFERENCE = r"(?:(?:电压)?基准(?:电压)?|参考(?:电压)?|\breference\b)"
ONBOARD = rf"{VOLTAGE}(?:板载|on[\s-]?board)\s*{VOLTAGE}{REFERENCE}"
EXTERNAL = rf"{VOLTAGE}(?:j4\s*(?:外[接部]|external)?\s*|(?:外[接部]|external)\s*(?:j4\s*)?){VOLTAGE}{REFERENCE}(?:\s*(?:on\s+|at\s+)?j4)?"
FEATURES = r"输入保护|基准缓冲器?|缓冲器|input protection|protected inputs?|(?:reference )?buffer(?:ed)?"
SPLIT_BASE = {"R1": "R8", "R2": "R9"}


def parse_reference(text):
    # Consume complete reference clauses before the generic board vocabulary.
    named_ref = re.search(r"\bref3125(?:aidbzr)?\b", text, re.ASCII)
    named_buffer = re.search(r"\bopa192(?:idbvr)?\b|\bbas70-04(?:,215)?\b", text, re.ASCII)
    text = re.sub(r"\b(?:ref3125(?:aidbzr)?|opa192(?:idbvr)?|bas70-04(?:,215)?)\b", " ", text, flags=re.ASCII)
    modes = [mode for mode, pattern in (("onboard", ONBOARD), ("j4", EXTERNAL)) if re.search(pattern, text)]
    if len(modes) == 2:
        raise ValueError("Select one reference source, onboard or J4")
    protected = modes or named_ref or named_buffer or re.search(FEATURES, text)
    if not protected:
        return text, None
    text = re.sub(rf"{ONBOARD}|{EXTERNAL}|{FEATURES}", " ", text)
    text = re.sub(r"带有?|配置|搭载", " ", text)
    return text, modes[0] if modes else ("onboard" if named_ref else "j4")


def reference_assembly(source):
    return {"source": source, "voltage_v": 2.5, "selector": "JP1", "shunt": SHUNTS[source],
            "short_pins": [1, 2] if source == "onboard" else [2, 3],
            "selector_pin_nets": ["board_ref", "ref_sel", "j4_ref"],
            "onboard_part": "REF3125AIDBZR", "buffer_part": "OPA192IDBVR",
            "load_pins": ["U2.2", "U2.9"], "clamps": ["D1", "D2"],
            "instructions": "With power off fit exactly one shunt. For J4 apply 2.5 V at pin 1, ground at pin 2."}


def split_base(overrides):
    """Translate a measured series sum into a nominal split for representative waveforms."""
    result = dict(overrides)
    for tail, entry in SPLIT_BASE.items():
        if tail in overrides:
            total = float(overrides[tail])
            result[entry] = str(total * 1100 / 9760)
            result[tail] = str(total * 8660 / 9760)
    return result


def reference_lines(parts):
    j4, u3, u4, selector = (parts[r].nets for r in ("J4", "U3", "U4", "JP1"))
    pin = {SHUNTS["onboard"]: 0, SHUNTS["j4"]: 2}[parts["JP1"].value]
    # REF3125 nominal operating-point port, 1 ohm external fixture, one fitted shunt.
    return [f"Vboard vref_int {u3[2]} 2.5", f"Rboard vref_int {u3[1]} 0.05",
             f"Vj4 vref_ext {j4[1]} 2.5", f"Rj4 vref_ext {j4[0]} 1",
             f"Rshunt {selector[pin]} {selector[1]} 20m",
             " ".join(("Xbuf", *(u4[i] for i in (2,3,4,1,0)), "OPAx192"))]


def clamp_lines(parts):
    """Nominal BAS70 junction approximation for 25 C input analyses."""
    lines = [".model clamp70 D(Is=10n N=1.05 Rs=5 Cjo=2p Vj=0.4 M=0.4)"]
    for ref in ("D1", "D2"):
        ground, rail, node = parts[ref].nets
        lines.extend([f"{ref}lo {ground} {node} clamp70", f"{ref}hi {node} {rail} clamp70"])
    return lines
