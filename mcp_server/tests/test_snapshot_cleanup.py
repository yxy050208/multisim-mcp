"""Regression tests for snapshot cleanup after rejected exports."""

from pathlib import Path
from types import SimpleNamespace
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

    def test_fast_rebuild_removes_stale_topology_diff(self) -> None:
        class FakeCodec:
            def encode(self, xml_path: str, output_path: str) -> dict:
                Path(output_path).write_bytes(b"MS14 fixture")
                return {"path": output_path}

        parsed = SimpleNamespace(
            unsupported=[],
            components=[SimpleNamespace(kind="R")],
        )

        def fake_build(_netlist: str, xml_path: Path, **_kwargs: object) -> dict:
            Path(xml_path).write_text("<xml />", encoding="utf-8")
            return {"layout_validation": {"status": "pass", "findings": []}}

        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "circuit.ms14"
            stale = output.with_name("circuit.topology-diff.json")
            stale.write_text('{"status":"pass"}', encoding="utf-8")
            with patch.object(server, "validate_spice_netlist"), patch.object(
                server, "parse_netlist", return_value=parsed
            ), patch.object(
                server, "_require_schematic_prerequisites"
            ), patch.object(
                server, "build_schematic", side_effect=fake_build
            ), patch.object(server, "codec", FakeCodec()):
                result = server._create_schematic_impl(
                    "V1 in 0 1\nR1 in 0 1k\n.end\n",
                    str(output),
                    None,
                    False,
                    False,
                    None,
                    True,
                    verify=False,
                )

            self.assertFalse(stale.exists())
            self.assertEqual(Path(result["removed_stale_topology_diff"]).resolve(), stale.resolve())



if __name__ == "__main__":
    unittest.main()
