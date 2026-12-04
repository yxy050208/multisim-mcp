"""Verify four separately sourced PCB designs and a deliberate component/pin ECO."""
import argparse
from pathlib import Path
from xml.etree import ElementTree as ET

from multisim_mcp.board_revisions import compare_boards, digest, kicad_environment, native, save_json
from multisim_mcp.kicad_backend import resolve_kicad_cli


# Input names are short local aliases. The pinned originals are linked in EDA_COMPATIBILITY.md.
# Counts include named but disconnected pads; duplicate copper lands with one number represent one pin.
SAMPLES = (
    ("hifive.PcbDoc", "f3289722b2f5095fc76052acc8f2bd4f11cb2dc7b222607ea3d816d077f90da4",
     "altium", (116, 436, 367, 78), "U1", "FE310-G002", "21", "GND"),
    ("watch.json", "2c0a487e208d696cb7e97067cbc74c8c0b8bbeeaa7cc12c2bdd3a24004e9f379",
     "auto", (70, 381, 231, 55), "C18", "1uF", "2", "GND"),
    ("pads.asc", "09b87767be85d235f3f54f0ca9f6dc3849259e7d6556f83058ec2fda4469d439",
     "pads", (2, 15, 3, 1), "U17", "TRANSDUCER_CURRENT_ACDC_HMSR-30-SMS_SMD", "14", "DGND"),
    ("adafruit.brd", "01a40afc7aa2036c314f13f97608803270cc6a1aa06d7f1975aa6fd632bf4205",
     None, (24, 48, 42, 7), "R1", "10K", "2", "SDA"),
)


def verify(directory, output, version):
    cli, version = resolve_kicad_cli(version, required_major=10)
    for filename, checksum, *_ in SAMPLES:
        if digest(directory/filename) != checksum:
            raise ValueError(f"Source revision differs for {filename}")
    output.mkdir(parents=True, exist_ok=False)
    env = kicad_environment(output, version)
    summary = {}
    for filename, _, importer, counts, ref, value, pin, net in SAMPLES:
        baseline = directory/filename
        candidate = baseline
        if importer:
            candidate = output/(baseline.stem+".kicad_pcb")
            native(cli, env, "pcb", "import", "--format", importer, "-o", candidate, baseline)
        contract = {"components": [{"ref": ref, "value": value}], "pins": [{"ref": ref, "pin": pin, "net": net}]}
        result = compare_boards(baseline, candidate, output/("review-"+baseline.stem), contract, version)
        measured = tuple(result["baseline"][k] for k in ("components", "named_pins", "connected_pins", "nets"))
        if result["has_changes"] or not result["contract_passed"] or measured != counts:
            raise ValueError(f"Physical pin/BOM regression in {filename}")
        summary[filename] = {"counts": measured, "contract_passed": True, "format": result["baseline"]["format"]}
    eagle = directory/"adafruit.brd"
    tree = ET.parse(eagle)
    board = tree.find("./drawing/board")
    resistor = board.find("elements/element[@name='R1']")
    old = board.find("signals/signal[@name='SDA']/contactref[@element='R1'][@pad='2']")
    new = board.find("signals/signal[@name='SCL']/contactref[@element='R1'][@pad='3']")
    resistor.set("value", "4.99k")
    old.set("pad", "3")
    new.set("pad", "2")
    changed = output/"adafruit-eco.brd"
    tree.write(changed, encoding="utf-8", xml_declaration=True)
    expected = {"components": [{"ref": "R1", "value": "10K"}],
                "pins": [{"ref": "R1", "pin": "2", "net": "SDA"}, {"ref": "R1", "pin": "3", "net": "SCL"}]}
    negative = compare_boards(eagle, changed, output/"deliberate-eco", expected)
    pins = [(d["ref"], d["pin"], d["before"], d["after"]) for d in negative["delta"]["pin_changes"]]
    changes = negative["delta"]["component_changes"]
    if (pins != [("R1", "2", "SDA", "SCL"), ("R1", "3", "SCL", "SDA")]
            or changes != [{"ref": "R1", "field": "value", "before": "10K", "after": "4.99k"}]
            or any(c["pass"] for c in negative["checks"])):
        raise ValueError("Failed to identify the deliberate component and pad changes")
    save_json(output/"verification.json", {"kicad": version, "sources": summary, "detected_eco": negative["delta"]})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path)
    parser.add_argument("output", type=Path, help="new directory")
    parser.add_argument("--engine-version", default="10.0.8")
    args = parser.parse_args()
    verify(args.inputs.resolve(), args.output.resolve(), args.engine_version)
