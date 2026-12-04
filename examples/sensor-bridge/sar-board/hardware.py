"""Physical bridge fixture shared with the installable board workflow."""
from importlib.util import find_spec
from pathlib import Path
import sys

if find_spec("multisim_mcp") is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "mcp_server"))

from multisim_mcp.bridge_hardware import ADC, IC_PINS, OPA, PROJECT, STEM, Part, board_parts, read_board_netlist, sha256
