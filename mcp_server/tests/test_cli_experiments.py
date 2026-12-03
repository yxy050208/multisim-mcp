"""Regression tests for the CLI experiment entrypoints."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import multisim_mcp
from multisim_mcp.cli import main
from tests.test_handoff_execution import _payload


class ExperimentCliTest(unittest.TestCase):
    def test_preparing_experiments_does_not_import_execution_services(self) -> None:
        script = """
import sys
from multisim_mcp.cli import main
code = main(sys.argv[1:])
unexpected = {
    "multisim_mcp.cli_commands", "multisim_mcp.server", "multisim_mcp.workbench_api",
    "multisim_mcp.model_provider", "multisim_mcp.com_worker_client",
}
loaded = unexpected.intersection(sys.modules)
if loaded:
    raise AssertionError(sorted(loaded))
raise SystemExit(code)
"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            handoff = root / "handoff.json"
            handoff.write_text(json.dumps(_payload()), encoding="utf-8")
            evidence = root / "evidence.json"
            evidence.write_text("{}", encoding="utf-8")
            cases = (
                (["course-demo", "--output", str(root / "bundle"), "--component-evidence", str(evidence)], 0),
                (["execute-handoff", "--handoff", str(handoff), "--root", tmp], 0),
                (["behavioral-reference", "--netlist", str(root / "missing.cir"),
                  "--commands", str(root / "missing.txt"), "--output", tmp], 2),
            )
            for argv, code in cases:
                with self.subTest(command=argv[0]):
                    result = subprocess.run(
                        [sys.executable, "-X", "utf8", "-c", script, "--json", *argv],
                        cwd=Path(multisim_mcp.__file__).resolve().parents[1],
                        capture_output=True, timeout=45,
                    )
                    self.assertEqual(result.returncode, code, result.stderr)
                    self.assertEqual(json.loads(result.stdout)["command"], argv[0])
            self.assertFalse((root / "experiments").exists())

    def test_failed_course_run_preserves_bounded_json_and_exit_one(self) -> None:
        execution = {
            "success": False,
            "error": {"message": "实验失败"},
            "simulation": {"success": False, "rows": [[1, 2]], "log": "simulation.log"},
        }
        out, err = io.StringIO(), io.StringIO()
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("multisim_mcp.server.run_verified_circuit_experiment", return_value=execution),
            redirect_stdout(out), redirect_stderr(err),
        ):
            code = main(["course-demo", "--run", "--output", tmp, "--json"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out.getvalue())["experiment"], {
            "success": False, "error": execution["error"],
            "simulation": {"success": False, "log": "simulation.log"},
        })
        self.assertIn("实验失败", out.getvalue())
        self.assertEqual(err.getvalue(), "")

    def test_confirmed_queue_submission_prints_job_identity(self) -> None:
        out = io.StringIO()
        job = {"success": True, "job_id": "job-1", "status_uri": "job://1"}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload = _payload()
            handoff = root / "handoff.json"
            handoff.write_text(json.dumps(payload), encoding="utf-8")
            with (
                patch("multisim_mcp.server.create_schematic_from_netlist", return_value={"success": True}),
                patch("multisim_mcp.server.submit_circuit_experiment", return_value=job) as submit,
                redirect_stdout(out),
            ):
                code = main(["execute-handoff", "--handoff", str(handoff), "--root", tmp,
                             "--confirm", "--submit", "--job-timeout", "720", "--heartbeat-timeout", "60"])
            self.assertEqual(out.getvalue().splitlines(), [
                "execute", str(root.resolve() / payload["output_dir"]), "succeeded",
                "simulation_started=False", "job-1", "job://1",
            ])
        self.assertEqual(code, 0)
        self.assertEqual(submit.call_args.kwargs["job_timeout"], 720)
        self.assertEqual(submit.call_args.kwargs["heartbeat_timeout"], 60)
