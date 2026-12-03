"""CLI entry points for engineering project generation, execution and inspection."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .cli_common import _cli_error


def register_engineering_parsers(subparsers: argparse._SubParsersAction) -> None:
    natural = subparsers.add_parser(
        "natural-engineering", help="plan or execute a bounded natural-language RC design"
    )
    source = natural.add_mutually_exclusive_group(required=True)
    source.add_argument("--text", help="natural-language RC requirements")
    source.add_argument("--input", help="UTF-8 text file containing requirements")
    natural.add_argument("--output", required=True, help="new evidence directory")
    natural.add_argument(
        "--execute", action="store_true",
        help="generate native projects, simulate and select component values",
    )
    natural.add_argument(
        "--planner", choices=("rules", "model"), default="rules",
        help="use local rules or a configured model with original-requirement verification",
    )
    natural.add_argument(
        "--provider-config", help="model provider configuration file; requires --planner model",
    )
    natural.add_argument("--provider", help="configured model provider ID; default is the active provider")
    natural.add_argument(
        "--model-timeout", type=float, help="model request timeout in seconds, maximum 120; default 60",
    )
    natural.add_argument("--json", dest="json_command", action="store_true")

    native = subparsers.add_parser(
        "native-project-run", help="preview or execute an engineering request on a new .ms14 copy",
    )
    native.add_argument("--request", required=True, help="structured engineering request JSON")
    native.add_argument("--source", required=True, help="existing .ms14 file")
    native.add_argument("--output", required=True, help="new evidence directory")
    native.add_argument("--set", dest="component_values", action="append", default=[], metavar="REF=VALUE")
    native.add_argument("--execute", action="store_true", help="run Multisim; default is read-only preview")
    native.add_argument("--json", dest="json_command", action="store_true")


def register_inspection_parser(subparsers: argparse._SubParsersAction) -> None:
    inspect = subparsers.add_parser(
        "inspect-project",
        help="build a bounded read-only snapshot of manifest-backed project folders",
    )
    inspect.add_argument("--root", required=True, help="project/workspace directory")
    inspect.add_argument(
        "--max-entries", type=int, default=256,
        help="maximum manifest entries to inspect (default: 256)",
    )
    inspect.add_argument(
        "--max-depth", type=int, default=5,
        help="maximum child-directory depth (default: 5)",
    )
    inspect.add_argument(
        "--no-verify", action="store_true",
        help="load manifests without hashing their referenced artifacts",
    )
    inspect.add_argument(
        "--json", dest="json_command", action="store_true",
        help="emit a stable JSON result envelope",
    )


def _run_natural_engineering(args: argparse.Namespace, json_output: bool) -> int:
    try:
        text = args.text
        if args.input:
            input_path = Path(args.input).expanduser().resolve()
            if not input_path.is_file() or input_path.stat().st_size > 16_000:
                raise ValueError("input must be a UTF-8 file no larger than 16 KB")
            text = input_path.read_text(encoding="utf-8-sig")
        if args.planner == "model":
            from .model_engineering_run import run_model_engineering

            result = run_model_engineering(
                text, args.output, execute=args.execute,
                provider_config_path=args.provider_config, provider=args.provider,
                timeout=args.model_timeout if args.model_timeout is not None else 60.0,
            )
        else:
            if any(value is not None for value in (args.provider_config, args.provider, args.model_timeout)):
                raise ValueError("model options require --planner model")
            from .natural_engineering_run import run_natural_engineering

            result = run_natural_engineering(text, args.output, execute=args.execute)
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        if json_output:
            print(json.dumps(_cli_error("natural-engineering", exc), ensure_ascii=True, indent=2))
        else:
            print(str(exc))
        return 2
    if json_output or result["mode"] == "preview":
        print(json.dumps(result, ensure_ascii=True, indent=2))
    else:
        print(result["verification_status"])
        print(result["report"])
    return 0 if result["success"] else 1


def _run_native_project(args: argparse.Namespace, json_output: bool) -> int:
    try:
        request_path = Path(args.request).expanduser().resolve()
        if not request_path.is_file() or request_path.stat().st_size > 2_000_000:
            raise ValueError("request must be a JSON file no larger than 2 MB")
        request = json.loads(request_path.read_text(encoding="utf-8-sig"))
        parameters = {}
        seen = set()
        for item in args.component_values:
            refdes, separator, value = item.partition("=")
            name = refdes.casefold()
            if not separator or name in seen:
                raise ValueError("--set requires unique REF=VALUE pairs")
            seen.add(name)
            parameters[refdes] = value
        from .native_project_run import run_native_project

        result = run_native_project(
            request, args.source, args.output, parameters=parameters, execute=args.execute,
        )
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        if json_output:
            print(json.dumps(_cli_error("native-project-run", exc), ensure_ascii=True, indent=2))
        else:
            print(str(exc), file=sys.stderr)
        return 2
    if json_output:
        print(json.dumps(result, ensure_ascii=True, indent=2))
    else:
        print(f"{result['mode']}: {result.get('status', 'ready')}")
        print(result["output_dir"])
    return 0 if result["success"] else 1


def _run_inspection(args: argparse.Namespace, json_output: bool) -> int:
    from .project_inspection import inspect_project

    try:
        result = inspect_project(
            args.root, verify=not args.no_verify,
            max_entries=args.max_entries, max_depth=args.max_depth,
        )
        result["command"] = "inspect-project"
    except (OSError, RuntimeError, ValueError) as exc:
        if json_output:
            print(json.dumps(_cli_error("inspect-project", exc), ensure_ascii=False, indent=2))
        else:
            print(f"inspect-project: {exc}", file=sys.stderr)
        return 2
    if json_output:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        summary = result["summary"]
        print(
            f"{summary['manifest_count']} manifests, "
            f"{summary['verified_count']} verified, "
            f"{summary['invalid_count']} invalid"
        )
        if result["limits"]["truncated"]:
            print("snapshot truncated by limits")
        for entry in result["entries"]:
            print(
                f"{entry['path']}\t"
                f"{entry.get('directory_kind', 'invalid')}\t"
                f"{entry.get('state', entry['integrity_status'])}"
            )
    return 0 if result["success"] else 1


COMMANDS = {
    "natural-engineering": _run_natural_engineering,
    "native-project-run": _run_native_project,
    "inspect-project": _run_inspection,
}
