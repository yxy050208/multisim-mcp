"""Measure the populated bridge and MCP3201 acquisition network in native ngspice."""
import argparse
import os
from pathlib import Path

from multisim_mcp.bridge_acquisition import simulate


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("netlist", type=Path)
    parser.add_argument("output", type=Path, help="new directory for decks, logs and measurements")
    parser.add_argument("--opamp-model", type=Path, required=True)
    parser.add_argument("--ngspice", default=os.environ.get("MULTISIM_MCP_NGSPICE") or "ngspice")
    args = parser.parse_args()
    simulate(args.netlist, args.output.resolve(), args.opamp_model, args.ngspice)
