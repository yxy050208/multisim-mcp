"""Run native KiCad connectivity, complete DRC and physical fabrication checks."""
import json

from .board_revisions import native
from .bridge_hardware import IC_PINS, read_board_netlist
from .bridge_fabrication import inspect_fabrication


def verify_board(cli, env, stage, sch, pcb, parts, ic_pins=IC_PINS):
    native(cli, env, "sch", "export", "netlist", "--format", "kicadxml", "-o", stage/"netlist.xml", sch)
    read_board_netlist(stage/"netlist.xml", parts, ic_pins)
    native(cli, env, "sch", "erc", "--format", "json", "--severity-all", "--exit-code-violations", "-o", stage/"erc.json", sch)
    native(cli, env, "pcb", "drc", "--format", "json", "--severity-all", "--all-track-errors",
           "--schematic-parity", "--exit-code-violations", "-o", stage/"drc.json", pcb)
    erc = json.loads((stage/"erc.json").read_text(encoding="utf-8"))
    drc = json.loads((stage/"drc.json").read_text(encoding="utf-8"))
    if ([s["path"] for s in erc["sheets"]] != ["/"] or any(s["violations"] for s in erc["sheets"])
            or any(drc[k] for k in ("violations", "unconnected_items", "schematic_parity"))):
        raise ValueError("Native electrical or layout verification failed")
    native(cli, env, "pcb", "export", "ipc2581", "-o", stage/"fabrication.xml", pcb)
    return inspect_fabrication(stage/"fabrication.xml", parts, ic_pins)
