"""Regression tests for snapshot cleanup after rejected exports."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from multisim_mcp import server


class SnapshotCleanupTest(unittest.TestCase):
    def test_invalid_utf8_export_is_cleaned_for_retry(self) -> None:
        class FakeClient:
            def report_netlist(self, path: str, probes_flag: bool, fmt: int) -> dict:
                Path(path).write_bytes(b"\xff\xfeinvalid")
                return {"path": path}

        with tempfile.TemporaryDirectory() as tmp, patch.object(
            server, "client", FakeClient()
        ):
            with self.assertRaisesRegex(
                ValueError, "Multisim netlist export is not UTF-8 text"
            ):
                server.snapshot_open_circuit(tmp)

            self.assertEqual(list(Path(tmp).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
