"""CLI arguments and read-only engineering discovery for ``capabilities``."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .cli_common import _cli_error
from .tool_profiles import TOOL_PROFILES, selected_tool_profile, tool_profile_status


def register_parser(subparsers: argparse._SubParsersAction) -> None:
    capabilities = subparsers.add_parser(
        "capabilities",
        help="read bounded engineering capabilities without starting EDA or calling a model",
    )
    capabilities.add_argument(
        "--target-version", help="exact Multisim version, or the backend version for a part lookup"
    )
    capabilities.add_argument("--sourcing", default=argparse.SUPPRESS,
                              help="screen a local BOM request JSON without starting an EDA")
    capabilities.add_argument("--part-number", default=argparse.SUPPRESS,
                              help="look up a part in the versioned component index")
    capabilities.add_argument("--backend", default=argparse.SUPPRESS,
                              help="EDA backend for --part-number, e.g. multisim, kicad or ngspice")
    capabilities.add_argument(
        "--profile", choices=TOOL_PROFILES, help="tool profile; defaults to the server environment"
    )
    capabilities.add_argument("--json", dest="json_command", action="store_true")


def run(args: argparse.Namespace, json_output: bool) -> int:
    from .api_contract import build_capabilities

    try:
        part_number = getattr(args, "part_number", None)
        backend = getattr(args, "backend", None)
        if getattr(args, "sourcing", None) is not None:
            from .part_sourcing import review_bom

            if any(v is not None for v in (part_number, backend, args.target_version, args.profile)):
                raise ValueError("Use --sourcing separately from part or profile lookup")
            result = review_bom(json.loads(Path(args.sourcing).read_text(encoding="utf-8-sig")))
        elif part_number is not None or backend is not None:
            from .engineering_capabilities import lookup_component_mapping

            if not all((part_number, backend, args.target_version)):
                raise ValueError("A part lookup requires --part-number, --backend and --target-version")
            result = lookup_component_mapping(part_number, backend, args.target_version)
        else:
            result = build_capabilities(
                server_version=__version__,
                tool_profile=tool_profile_status(args.profile or selected_tool_profile()),
                target_version=args.target_version,
            )
    except (OSError, ValueError) as exc:
        if json_output:
            print(json.dumps(_cli_error("capabilities", exc), ensure_ascii=True, indent=2))
        else:
            print(f"capabilities: {exc}", file=sys.stderr)
        return 2
    # ASCII escapes preserve Unicode names through Windows ANSI-codepage
    # pipes as well as UTF-8 clients. Discovery performs no runtime probe.
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 0
