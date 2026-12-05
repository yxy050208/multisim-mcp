"""Provenance, native JSON pointers and format dispatch for public schematic reports."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from multisim_mcp.board_revisions import compare_boards, digest, save_json
from multisim_mcp.lceda_board import VERSION
from multisim_mcp.lceda_erc import SCHEMA, import_report
from tests.test_lceda_review import archive, rules


class PublishedErcTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.ref = self.root/"project_ref.json"
        save_json(self.ref, {"projectUuid": "project", "pcbUuid": "pcb", "schUuid": "sch",
                             "pages": {"Power": "p1", "Control": "p2"}})
        self.primitive = {"sheet": "p1", "primitiveId": "w1", "name": "VREF"}
        self.warning = {"strictPass": False, "verbose": [{"children": [{"type": "warn", "rule": "SHOWDANDLING",
                        "primitives": [self.primitive, {"sheet": "p1", "primitiveId": "w2"}]}]}]}
        self.clean = {"strictPass": True, "verbose": []}

    def manifest(self, name, raw, *, project=None, **metadata):
        project = self.ref if project is None else project
        report = self.root/(name+"-original.json")
        report.write_bytes((json.dumps(raw, indent=3)+"\r\n").encode("utf-8-sig"))
        path = self.root/(name+".json")
        save_json(path, {"schema": SCHEMA, "version": VERSION, "board_sha256": digest(project),
                         "pcb_document": "pcb", "schematic_document": "sch", "pages": ["p1"],
                         "report": report.name, "report_sha256": digest(report), **metadata})
        return path

    def test_import_preserves_original_bytes_and_each_primitive_pointer(self):
        manifest = self.manifest("published", self.warning)
        out = self.root/"import"
        record = import_report(self.ref, manifest, out)
        self.assertFalse(record["strict_pass"])
        self.assertFalse(record["whole_schematic"])
        self.assertIsNone(record["drc"])
        raw = out/record["native_report"]["file"]
        self.assertEqual(raw.read_bytes(), (self.root/"published-original.json").read_bytes())
        self.assertEqual(digest(raw), record["native_report"]["sha256"])
        self.assertEqual((out/"erc-manifest.json").read_bytes(), manifest.read_bytes())
        location = record["erc"][0]["location"]
        self.assertEqual(location["pointer"], "/verbose/0/children/0")
        for pointer, expected in zip(location["primitive_pointers"], location["primitives"], strict=True):
            data = json.loads(raw.read_bytes())
            for token in pointer.split("/")[1:]:
                data = data[int(token)] if isinstance(data, list) else data[token]
            self.assertEqual(data, expected)
        with self.assertRaises(FileExistsError):
            import_report(self.ref, manifest, out)

    def test_clean_and_warning_compare_only_requested_scope(self):
        clean = self.manifest("clean", self.clean)
        warning = self.manifest("warning", self.warning)
        review = {"scope": "erc", "rules": {"baseline": str(clean), "candidate": str(warning)}}
        record = compare_boards(self.ref, self.ref, self.root/"comparison", review=review)
        self.assertEqual(record["review"]["assessed_domains"], ["erc"])
        self.assertTrue(record["review"]["complete"])
        self.assertTrue(record["baseline"]["strict_pass"])
        change = record["review"]["erc"]["added"][0]
        self.assertEqual(change["objects"], ["p1/w1", "p1/w2"])
        self.assertEqual(change["locations"][0]["file"], "native-erc.json")
        for extra in ("dc_fixture", "sessions"):
            with self.assertRaisesRegex(ValueError, "scope=erc"):
                compare_boards(self.ref, self.ref, self.root/"invalid", review={**review, extra: {}})

    def test_rejects_wrong_revision_scope_and_changed_original_even_if_clean(self):
        for index, (overrides, reason) in enumerate([
            ({"board_sha256": "0"*64}, "another board"),
            ({"pcb_document": "other"}, "PCB"),
            ({"schematic_document": "other"}, "schematic"),
            ({"pages": ["wrong"]}, "page coverage"),
            ({"pages": ["p1", "p1"]}, "Duplicate"),
            ({"pages": []}, "nonempty"),
            ({"report_sha256": "0"*64}, "report SHA"),
            ({"version": "4.1.104"}, "4.1.105"),
        ]):
            with self.subTest(overrides=overrides):
                manifest = self.manifest(str(index), self.clean, **overrides)
                with self.assertRaisesRegex(ValueError, reason):
                    import_report(self.ref, manifest, self.root/"bad")
                self.assertFalse((self.root/"bad").exists())

    def test_rejects_foreign_primitive_and_missing_raw_evidence(self):
        for item in ({"primitiveId": "w", "sheet": "p2"}, {"primitiveId": "w"}, None):
            raw = {"strictPass": False, "verbose": [{"type": "error", "rule": "R", "primitives": [item]}]}
            with self.assertRaisesRegex(ValueError, "page|sheet|primitive"):
                import_report(self.ref, self.manifest("foreign", raw), self.root/"bad")
        for raw in ({}, {"strictPass": False, "verbose": []}, {"strictPass": True, "verbose": {}}):
            with self.assertRaises(ValueError):
                import_report(self.ref, self.manifest("invalid", raw), self.root/"bad")
        self.assertFalse((self.root/"bad").exists())

    def test_rejects_two_individually_valid_but_different_pages(self):
        one = self.manifest("one", self.clean)
        two = self.manifest("two", self.clean, pages=["p2"])
        with self.assertRaisesRegex(ValueError, "different boards, schematics or pages"):
            compare_boards(self.ref, self.ref, self.root/"bad", review={
                "scope": "erc", "rules": {"baseline": str(one), "candidate": str(two)}})
        self.assertFalse((self.root/"bad").exists())

    def test_v3_contents_drive_board_and_full_native_erc_review(self):
        before, after = self.root/"old.EPRO", self.root/"new.epro2"
        archive(before)
        archive(after, "10k")
        a = self.manifest("before", self.clean, project=before)
        b = self.manifest("after", self.warning, project=after)
        review = {"rules": {"baseline": str(a), "candidate": str(b)}, "lceda_pcb": "pcb"}
        result = compare_boards(before, after, self.root/"full", review=review, engine_version=VERSION)
        self.assertEqual(result["baseline"]["format"], "EasyEDA Pro V3")
        self.assertEqual(result["review"]["erc"]["candidate"], 1)
        self.assertEqual(result["review"]["unassessed_domains"], ["drc", "simulation"])
        alias = self.root/"copy.zip"
        alias.write_bytes(after.read_bytes())
        self.assertFalse(compare_boards(alias, after, self.root/"aliased")["has_changes"])

    def test_existing_native_capture_and_waveform_review_accept_mixed_extensions(self):
        before, after = self.root/"v1.epro", self.root/"v2.epro2"
        archive(before)
        archive(after, "10k")
        waveform = {"axis": "time", "axis_unit": "s", "signal": "out", "signal_unit": "V",
                    "absolute_tolerance": 0.01}
        files = {}
        for i, (side, project) in enumerate((("baseline", before), ("candidate", after))):
            raw = self.root/(side+"-rules.json")
            save_json(raw, rules(project, bool(i)))
            files[side] = str(raw)
            trace = self.root/(side+".csv")
            trace.write_text(f"time,out\n0,0\n1,{i}\n", encoding="utf8")
            waveform[side] = {"file": str(trace), "version": VERSION, "test_condition": "same step",
                              "source": "test export", "conditions": {"analysis": "transient", "stimulus": "1 V step",
                              "load": "10k", "probe": "out to GND", "axis_unit": "s", "signal_unit": "V",
                              "solver": "fixture", "solver_version": "1"},
                              "sha256": digest(trace), "board_sha256": digest(project), "pcb_document": "pcb"}
        data = compare_boards(before, after, self.root/"full", review={
            "rules": files, "lceda_pcb": "pcb", "lceda_waveforms": waveform})["review"]
        self.assertTrue(data["complete"])
        self.assertEqual(data["simulation"]["worst"]["delta"], 1.0)
        self.assertEqual(data["erc"]["added"][0]["locations"][0]["pointer"], "/erc/violations/0")

    def test_partial_scope_does_not_clear_a_whole_schematic(self):
        from multisim_mcp.lceda_erc import import_erc

        path = self.manifest("partial", self.clean)
        with self.assertRaisesRegex(ValueError, "every schematic page"):
            import_erc(path, self.ref, self.root, whole=True)
        self.assertFalse((self.root/"evidence.json").exists())

    def test_native_capture_schematic_owner_is_ambiguous_across_unbound_layouts(self):
        from multisim_mcp.lceda_board import schematic_pages

        docs = {("PCB", "a"): {}, ("PCB", "b"): {}, ("SCH", "sch"): {}}
        with self.assertRaisesRegex(ValueError, "selected board"):
            schematic_pages(docs, "a", "sch")

    def test_legacy_corrupt_and_ambiguous_containers_fail_without_committing_output(self):
        good = self.root/"good.epro2"
        archive(good)
        for name, members in (("old.epro", {"project.json": "{}"}),
                              ("ambiguous.epro2", {"project2.json": "{}", "a.epru": "", "b.epru": ""}),
                              ("invalid.epro", {"project2.json": "[]", "a.epru": ""}),
                              ("empty.epro2", {"project2.json": "{}", "a.epru": ""})):
            with self.subTest(name=name):
                bad = self.root/name
                with ZipFile(bad, "w") as z:
                    for member, data in members.items():
                        z.writestr(member, data)
                with self.assertRaisesRegex(ValueError, "EasyEDA Pro"):
                    compare_boards(bad, good, self.root/"bad")
        (self.root/"broken.epro").write_bytes(b"SQLite format 3\0")
        with self.assertRaisesRegex(ValueError, "V3 ZIP"):
            compare_boards(self.root/"broken.epro", good, self.root/"bad")
        self.assertFalse((self.root/"bad").exists())
