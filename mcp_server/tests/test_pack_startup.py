"""Batch extraction and deadline-aware native initialization."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from multisim_mcp import local_pack as pack, template_extraction as extraction
from multisim_mcp.circuit_task import _Budget
from tests.test_extractor_animation_symbol import _fixture


class PackStartupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.samples = self.root / "samples"
        for sample in {pack.PROBE_SAMPLE, *(item.sample for item in pack.EXTRACTIONS)}:
            path = self.samples / sample
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_text(sample, encoding="utf8")

    def test_shared_tree_and_unchanged_input(self):
        source = self.root / "input.xml"
        original = _fixture("CIITAnimationSymbolComp").encode("utf8") + b"\x00"
        source.write_bytes(original)
        with patch.object(extraction, "parse_native_xml", wraps=extraction.parse_native_xml) as parse:
            files = extraction.extract_sample_templates(source, [("U1", "A"), ("U1", "B")], self.root)
            parse.assert_called_once_with(source)
        self.assertEqual(len(files), 8)
        self.assertEqual((self.root / "a_element.xml").read_bytes(), (self.root / "b_element.xml").read_bytes())
        self.assertEqual(source.read_bytes(), original)

    def test_decode_once_despite_duplicate_basenames(self):
        other = self.samples / "second" / Path(pack.RLC_SAMPLE).name
        other.parent.mkdir()
        other.write_text("second", encoding="utf8")
        items = (*pack.EXTRACTIONS, pack.Extraction("second/" + other.name, "R1", "ALIAS"))
        codec = Mock()
        codec.decode.side_effect = lambda name: {"xml": name}
        with (patch.object(pack, "EXTRACTIONS", items), patch.object(pack, "extract_sample_templates") as extract,
              patch.object(pack, "extract_probe_templates")):
            rlc, _ = pack._extract_samples(self.samples, self.root, self.root, codec)
        paths = [Path(c.args[0]) for c in codec.decode.call_args_list]
        self.assertEqual(len(paths), len({i.sample for i in items}) + 1)
        self.assertEqual(len(set(paths)), len(paths))
        self.assertEqual(extract.call_count, len(paths) - 1)
        self.assertEqual(rlc.read_text(encoding="utf8"), pack.RLC_SAMPLE)
        self.assertEqual(extract.call_args.args[0].read_text(encoding="utf8"), "second")

    def test_timeout_stops_before_activation(self):
        worker, codec = Mock(), Mock()
        codec.decode.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            pack.build_pack(self.samples, self.root / "out", False, decoder=codec, worker=worker)
        worker.call.assert_not_called()
        self.assertFalse((self.root / "out/local-pack-manifest.json").exists())

    def test_first_build_obeys_task_budget(self):
        worker, codec = Mock(), Mock()
        codec.decode.side_effect = lambda name: {"xml": name}

        def shell(target, method, path, *, rpc_timeout):
            self.assertEqual((target, method), ("system", "prepare_template_shell"))
            self.assertTrue(0 < rpc_timeout <= 5)
            Path(path).write_bytes(b"blank")
            return {"version": "Multisim 14.3"}

        worker.call.side_effect = shell
        with (patch.object(pack, "_extract_samples", return_value=(self.root, [])),
              patch.object(pack, "extract_structural_templates"), patch.object(pack, "extend", return_value={})):
            pack.build_pack(self.samples, self.root / "out", False, decoder=codec, worker=_Budget(worker, 5))
        worker.call.assert_called_once()
        worker.close.assert_not_called()
        worker.diagnostics.assert_not_called()
