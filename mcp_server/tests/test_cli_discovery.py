"""Compatibility contracts for the two standalone discovery commands."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import multisim_mcp
from multisim_mcp.cli import build_parser, main


class DiscoveryCommandTest(unittest.TestCase):
    def test_parser_defaults(self) -> None:
        parser = build_parser()
        self.assertEqual(vars(parser.parse_args(["doctor"])), {
            "command": "doctor", "json_global": False, "json_command": False,
            "lang": "auto", "connect": False, "strict": False,
        })
        self.assertEqual(vars(parser.parse_args(["capabilities"])), {
            "command": "capabilities", "json_global": False, "json_command": False,
            "target_version": None, "profile": None,
        })

    def test_strict_ready_preserves_unicode_and_both_json_flag_positions(self) -> None:
        report = {"summary": "诊断就绪", "full_workflow_ready": True}
        for argv in (["--json", "doctor"], ["doctor", "--json"]):
            with self.subTest(argv=argv):
                out, err = io.StringIO(), io.StringIO()
                with (
                    patch("multisim_mcp.cli_doctor.collect_doctor_report", return_value=report) as collect,
                    redirect_stdout(out), redirect_stderr(err),
                ):
                    code = main([*argv, "--lang", "zh", "--strict"])
                self.assertEqual(code, 0)
                collect.assert_called_once_with("zh", connect=False)
                self.assertEqual(out.getvalue(), json.dumps(report, ensure_ascii=False, indent=2) + "\n")
                self.assertEqual(err.getvalue(), "")

    def test_capabilities_error_uses_the_requested_stream(self) -> None:
        args = ["capabilities", "--target-version", "invalid"]
        for argv, json_error in ((args, False), (["--json", *args], True), ([*args, "--json"], True)):
            with self.subTest(argv=argv):
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = main(argv)
                self.assertEqual(code, 2)
                if json_error:
                    payload = json.loads(out.getvalue())
                    self.assertEqual(payload["command"], "capabilities")
                    self.assertEqual(payload["error"]["code"], "invalid_input")
                    self.assertEqual(err.getvalue(), "")
                else:
                    self.assertEqual(out.getvalue(), "")
                    self.assertTrue(err.getvalue().startswith("capabilities: "))

    def test_invalid_choices_keep_argparse_exit_and_stderr_in_json_mode(self) -> None:
        for argv, option in (
            (["--json", "doctor", "--lang", "invalid"], "--lang"),
            (["capabilities", "--json", "--profile", "invalid"], "--profile"),
        ):
            with self.subTest(argv=argv):
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err), self.assertRaises(SystemExit) as caught:
                    main(argv)
                self.assertEqual(caught.exception.code, 2)
                self.assertEqual(out.getvalue(), "")
                self.assertIn(f"argument {option}: invalid choice", err.getvalue())

    def test_discovery_starts_without_the_workflow_handlers(self) -> None:
        # Use the same package as the parent, even under unittest discovery
        # from a source tree with another version installed in site-packages.
        package_root = str(Path(multisim_mcp.__file__).resolve().parents[1])
        script = """
import sys
sys.path.insert(0, sys.argv[1])
from multisim_mcp.cli import main
code = main(sys.argv[2:])
unexpected = {"multisim_mcp.cli_commands", "multisim_mcp.workbench_api", "multisim_mcp.server"}
if sys.argv[2] == "capabilities":
    unexpected.update({"multisim_mcp.com_worker_client", "multisim_mcp.schematic_builder"})
loaded = unexpected.intersection(sys.modules)
if loaded:
    raise AssertionError(sorted(loaded))
raise SystemExit(code)
"""
        for command in ("doctor", "capabilities"):
            with self.subTest(command=command):
                result = subprocess.run(
                    [sys.executable, "-X", "utf8", "-c", script, package_root, command, "--json"],
                    capture_output=True, timeout=90,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIsInstance(json.loads(result.stdout), dict)
