"""Build a user-local Multisim component template pack from licensed samples.

This tool does not grant redistribution rights. It is intended to let each user
derive interoperability templates from their own Multisim installation instead
of downloading extracted NI assets from this project.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp_server"))

from multisim_mcp.local_pack import (
    EXTRACTIONS, PROBE_SAMPLE, RLC_SAMPLE, Extraction, build_pack, repair_extensions,
)
from multisim_mcp.template_maintenance import samples_root as default_samples_root


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--samples-root",
        type=Path,
        default=default_samples_root(),
    )
    parser.add_argument("--output", type=Path, required=True)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--force", action="store_true")
    modes.add_argument("--repair-extensions", action="store_true")
    args = parser.parse_args()
    if args.repair_extensions:
        print(json.dumps(repair_extensions(args.samples_root, args.output), indent=2, ensure_ascii=False))
    else:
        print(json.dumps(build_pack(args.samples_root, args.output, args.force), indent=2))


if __name__ == "__main__":
    main()
