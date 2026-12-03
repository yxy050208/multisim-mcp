"""Compatibility and import boundaries for the engineering project CLI."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import multisim_mcp
from multisim_mcp.cli import main
from multisim_mcp.workspace_manifest import write_directory_manifest


class ProjectCliTest(unittest.TestCase):
    def test_read_only_commands_do_not_load_execution_services(self) -> None:
        script = """
import sys
from multisim_mcp.cli import main
code = main(sys.argv[1:])
unexpected = {
    "multisim_mcp.cli_commands", "multisim_mcp.server", "multisim_mcp.workbench_api",
    "multisim_mcp.model_provider", "multisim_mcp.com_worker_client", "multisim_mcp.schematic_builder",
    "multisim_mcp.simulation_approvals",
}
loaded = unexpected.intersection(sys.modules)
if loaded:
    raise AssertionError(sorted(loaded))
raise SystemExit(code)
"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "new-project"
            source = root / "source.ms14"
            source.write_bytes(b"preview hashes the source")
            request = root / "request.json"
            request.write_text(json.dumps({
                "schema_version": 1, "title": "Divider", "application": "test",
                "experiments": [{"type": "op", "outputs": ["V(out)"]}],
            }), encoding="utf-8-sig")
            text = root / "input.txt"
            text.write_text("设计 1 kHz RC 低通，输入 1 V，自动选值", encoding="utf-8-sig")
            write_directory_manifest(root, directory_kind="project", entity_id="preview",
                                     state="planned", artifacts={"input.txt": "requirements"})
            arguments = (
                ["natural-engineering", "--input", str(text), "--output", str(output)],
                ["native-project-run", "--request", str(request), "--source", str(source),
                 "--output", str(output), "--set", "R1=1.6k"],
                ["inspect-project", "--root", tmp],
            )
            for argv in arguments:
                with self.subTest(command=argv[0]):
                    result = subprocess.run(
                        [sys.executable, "-X", "utf8", "-c", script, "--json", *argv],
                        cwd=Path(multisim_mcp.__file__).resolve().parents[1],
                        capture_output=True, timeout=45,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stderr, b"")
                    data = json.loads(result.stdout)
                    self.assertTrue(data["success"])
                    if argv[0] == "inspect-project":
                        self.assertEqual(data["summary"]["verified_count"], 1)
                        self.assertEqual(data["root_manifest"]["approval_provenance_status"], "absent")
                    else:
                        self.assertEqual(data["mode"], "preview")
                        self.assertFalse(data["simulation_started"])
                    self.assertFalse(output.exists())
            self.assertEqual(source.read_bytes(), b"preview hashes the source")

    def test_human_errors_keep_their_original_streams(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = str(Path(tmp) / "missing")
            request = Path(tmp) / "request.json"
            request.write_text("{}", encoding="utf-8")
            cases = (
                (["natural-engineering", "--input", missing, "--output", tmp],
                 "input must be a UTF-8 file no larger than 16 KB\n", ""),
                (["native-project-run", "--source", missing, "--request", str(request),
                  "--output", tmp, "--set", "R1=1000", "--set", "r1=1500"],
                 "", "--set requires unique REF=VALUE pairs\n"),
            )
            for argv, stdout, stderr in cases:
                with self.subTest(command=argv[0]):
                    out, err = io.StringIO(), io.StringIO()
                    with redirect_stdout(out), redirect_stderr(err):
                        self.assertEqual(main(argv), 2)
                    self.assertEqual(out.getvalue(), stdout)
                    self.assertEqual(err.getvalue(), stderr)

    def test_inspection_exposes_hash_failure_and_honors_no_verify(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "中文工程"
            root.mkdir()
            artifact = root / "summary.txt"
            artifact.write_bytes(b"pass")
            write_directory_manifest(root, directory_kind="project", entity_id="example",
                                     state="succeeded", artifacts={"summary.txt": "summary"})
            artifact.write_bytes(b"fail")
            for options, expected_code, invalid in (([], 1, 1), (["--no-verify"], 0, 0)):
                with self.subTest(options=options):
                    out, err = io.StringIO(), io.StringIO()
                    with redirect_stdout(out), redirect_stderr(err):
                        code = main(["inspect-project", "--root", str(root), *options, "--json"])
                    self.assertEqual(code, expected_code)
                    self.assertEqual(err.getvalue(), "")
                    self.assertIn("中文工程", out.getvalue())
                    snapshot = json.loads(out.getvalue())
                    self.assertEqual(snapshot["summary"]["invalid_count"], invalid)
                    self.assertEqual(snapshot["success"], expected_code == 0)
            self.assertEqual(artifact.read_bytes(), b"fail")
