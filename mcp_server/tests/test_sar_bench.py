import hashlib
import io
import json
import math
from pathlib import Path
import struct
import tempfile
import unittest
import wave
from contextlib import redirect_stdout

from multisim_mcp.board_revisions import digest
from multisim_mcp.bridge_acquisition import TI_MODEL_SHA256
from multisim_mcp.cli import main
from multisim_mcp.sar_bench import analyze_sar_bench, simulation_reference
from multisim_mcp.sar_bench_capture import read_capture


def put_json(path, obj):
    path.write_text(json.dumps(obj), encoding="utf-8")


def make_model(root):
    """A tiny independent native-output fixture for hash and waveform contract tests."""
    (root/"project").mkdir(parents=True)
    pcb = root/"project"/"simultaneous_sar.kicad_pcb"
    pcb.write_text("unit test PCB", encoding="utf-8")
    net = root/"netlist.xml"
    net.write_text("<export/>", encoding="ascii")
    assembly = {"board_id": "unit-test-serial"}
    put_json(root/"filter-assembly.json", assembly)
    put_json(root/"board-report.json", {
        "plan": {"requirements": {"family": "simultaneous-sar", "adc": "AD7866BRUZ"}, "filter_assembly": assembly},
        "verification": {"analog": "passed", "kicad_version": "test", "board_sha256": digest(pcb)}})
    traces, rows = {}, []
    for i, lane in enumerate("AB"):
        name = f"ac-{i}-2pf/sweep.tsv"
        file = root/"analog"/name
        file.parent.mkdir(parents=True)
        file.write_text("frequency drive victim\n1000 1 0.000001\n10000 1 0.00001\n", encoding="ascii")
        traces[name] = digest(file)
        rows.append({"driven": lane, "coupling_db": {"1000": -120.0, "10000": -100.0}})
    put_json(root/"analog"/"measurements.json", {"engine": "ngspice-test-fixture", "netlist_sha256": digest(net),
             "model_sha256": TI_MODEL_SHA256, "assumed_interchannel_pf": 2, "waveform_sha256": traces,
             "temperature_c": 25, "external_reference_v": 2.5, "pairs_per_second": 20000, "crosstalk": rows,
             "input_filter": {"loaded_phase_bound_ns": {"1000": 114}}})
    return root


def write_tone(root, role, delay_ns=0, ratio=0, rate=20003, frequency=1000, count=8000, words=False):
    phase = {"common": .27, "common_swapped": 1.11, "drive_a": .83, "drive_b": 2.14, "quiet": 0}[role]
    lag = math.tau*frequency*delay_ns/1e9
    stem = f"{role}-{frequency}-{delay_ns:g}"
    file = root/(stem+".csv")
    with file.open("w", encoding="ascii", newline="") as stream:
        stream.write("frame,word_a,word_b\n" if words else "frame,code_a,code_b\n")
        for i in range(count):
            theta = math.tau*frequency*i/rate + phase
            a, b = 2032, 2094
            if role.startswith("common"):
                a += 1700*math.cos(theta)
                b += 1580*math.cos(theta-lag)
            elif role == "drive_a":
                a += 1700*math.cos(theta)
                b += ratio*1700*math.cos(theta+.28)
            elif role == "drive_b":
                b += 1580*math.cos(theta)
                a += ratio*1580*math.cos(theta-.37)
            a, b = round(a), round(b)
            if words:
                stream.write(f"{i+40000},0x{a:04x},{4096+b}\n")
            else:
                stream.write(f"{i+40000},{a},{b}\n")
    return {"file": file.name, "format": "ad7866_words" if words else "adc12_codes", "role": role}


class SarBenchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.model = make_model(self.root/"model")
        self.path = self.root/"manifest.json"
        self.manifest = {
            "schema_version": 1, "evidence_kind": "synthetic", "board_id": "unit-test-serial", "source": "unit tests",
            "instrument": "analytical control", "sample_rate_hz": 20003, "captures": [],
            "calibration": {"reference": "injected control", "fixture_bound_ns": 3,
                            "code_bias_reference": "synthetic sensitivity test only", "code_bias_bound_ns": 4.5}}

    def analyze(self, out=None):
        put_json(self.path, self.manifest)
        return analyze_sar_bench(self.path, self.model, out)

    def board_identity(self):
        self.manifest.update(evidence_kind="project_board", temperature_c=25, reference_v=2.5,
                             captured_at="2000-01-01T12:00:00Z",
                             board_sha256=digest(self.model/"project"/"simultaneous_sar.kicad_pcb"))

    def common(self, delay, cable=35):
        self.manifest["captures"] = [
            write_tone(self.root, "common", delay+cable, words=True),
            write_tone(self.root, "common_swapped", delay-cable)]

    def test_signed_timing_cable_swap_and_three_guarded_outcomes(self):
        for known, expected in ((-55, "pass"), (125, "inconclusive"), (220, "fail")):
            with self.subTest(delay=known):
                self.common(known)
                t = self.analyze()["timing_1khz"]
                self.assertAlmostEqual(t["b_minus_a_ns"], known, delta=10)
                self.assertAlmostEqual(t["estimated_cable_contribution_ns"], 35, delta=10)
                self.assertEqual(t["interval_verdict"], expected)
                self.assertEqual(t["board_verdict"], "not_measured")
                self.assertTrue(t["within_1hz_of_1khz"])
                self.assertGreater(t["guard_ns"], t["code_bound_used_ns"])
        self.common(499990, cable=170)
        self.assertGreater(abs(self.analyze()["timing_1khz"]["b_minus_a_ns"]), 499000)

    def test_physical_identity_resolution_floor_and_comparable_conditions(self):
        self.common(0)
        self.board_identity()
        self.manifest["captures"].extend([write_tone(self.root, "drive_a", ratio=.01),
                                         write_tone(self.root, "drive_b", ratio=.004),
                                         write_tone(self.root, "quiet")])
        r = self.analyze(self.root/"report.json")
        self.assertEqual(r, json.loads((self.root/"report.json").read_bytes()))
        self.assertEqual(r["timing_1khz"]["board_verdict"], "pass")
        for d, db in (("A_to_B", -40), ("B_to_A", 20*math.log10(.004))):
            row = r["crosstalk"]["1000"][d]
            self.assertEqual(row["status"], "resolved")
            self.assertAlmostEqual(row["measured_db"], db, delta=.45)
            self.assertAlmostEqual(row["measured_minus_simulated_db"], db+120, delta=.45)
            self.assertLess(row["lower_bound_db"], db)
            self.assertGreater(row["upper_bound_db"], db)
        del self.manifest["calibration"]["code_bias_bound_ns"]
        t = self.analyze()["timing_1khz"]
        self.assertEqual(t["code_bound_used_ns"], t["worst_rounding_ns"])
        self.assertEqual(t["board_verdict"], "inconclusive")
        self.manifest["temperature_c"] = 45
        row = self.analyze()["crosstalk"]["1000"]["A_to_B"]
        self.assertAlmostEqual(row["measured_minus_simulated_db"], 80, delta=.45)
        self.assertEqual(row["comparison"], "different_reference_or_temperature")
        self.manifest["board_id"] = "another-board"
        with self.assertRaisesRegex(ValueError, "revision"):
            self.analyze()

    def test_missing_calibration_or_swapped_data_and_negative_guard(self):
        self.common(0)
        self.board_identity()
        cal = self.manifest.pop("calibration")
        self.assertEqual(self.analyze()["timing_1khz"]["board_verdict"], "inconclusive")
        self.manifest["calibration"] = dict(cal, fixture_bound_ns=0)
        with self.assertRaisesRegex(ValueError, "positive"):
            self.analyze()
        self.manifest["calibration"] = dict(cal, code_bias_reference="")
        with self.assertRaisesRegex(ValueError, "code_bias_reference"):
            self.analyze()
        self.manifest["calibration"] = cal
        self.manifest["captures"].pop()
        self.assertEqual(self.analyze()["timing_1khz"]["board_verdict"], "inconclusive")

    def test_directional_upper_bound_and_missing_control(self):
        self.manifest["captures"] = [write_tone(self.root, "drive_a", ratio=1e-7)]
        r = self.analyze()
        self.assertEqual(r["crosstalk"]["1000"]["A_to_B"]["status"], "missing_quiet_control")
        self.assertEqual(r["crosstalk"]["1000"]["B_to_A"]["status"], "missing_drive")
        self.manifest["captures"].append(write_tone(self.root, "quiet"))
        row = self.analyze()["crosstalk"]["1000"]["A_to_B"]
        self.assertEqual(row["status"], "upper_bound")
        self.assertIsNone(row["measured_db"])
        self.assertIsNone(row["measured_minus_simulated_db"])
        self.assertGreater(row["upper_bound_db"], row["simulated_db"])
        self.assertEqual(self.analyze()["timing_1khz"]["reason"], "missing_common_capture")

    def test_nyquist_and_separate_high_rate_crosstalk(self):
        specs = [write_tone(self.root, role, rate=80000, frequency=10000, ratio=.04) for role in ("drive_b", "quiet")]
        self.manifest["captures"] = [dict(s, frequency_hz=10000, sample_rate_hz=20000) for s in specs]
        with self.assertRaisesRegex(ValueError, "Nyquist"):
            self.analyze()
        for s in self.manifest["captures"]:
            s["sample_rate_hz"] = 80000
        row = self.analyze()["crosstalk"]["10000"]["B_to_A"]
        self.assertAlmostEqual(row["measured_db"], 20*math.log10(.04), delta=.3)
        self.assertEqual(row["simulated_db"], -100)

    def test_off_frequency_and_bad_stimulus(self):
        self.board_identity()
        self.manifest["captures"] = [write_tone(self.root, "common", frequency=980)]
        self.assertEqual(self.analyze()["timing_1khz"]["reason"], "outside_nominal_frequency_or_pair_rate")
        self.manifest["captures"] = [write_tone(self.root, "common", frequency=870)]
        with self.assertRaisesRegex(ValueError, "outside the nominal"):
            self.analyze()
        self.manifest["captures"] = [write_tone(self.root, "common", count=200)]
        with self.assertRaisesRegex(ValueError, "64 tone cycles"):
            self.analyze()
        self.manifest["captures"] = [dict(write_tone(self.root, "quiet"), role="common")]
        with self.assertRaisesRegex(ValueError, "Insufficient crossings"):
            self.analyze()

    def test_cli_statuses_and_existing_output(self):
        self.common(0)
        self.analyze()
        args = ["board", "bench", str(self.path), "--simulation", str(self.model), "--json"]
        out = self.root/"report.json"
        with redirect_stdout(io.StringIO()) as log:
            self.assertEqual(main([*args, "--output", str(out)]), 0)
            self.assertEqual(json.loads(log.getvalue())["evidence_kind"], "synthetic")
        first = out.read_bytes()
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main([*args, "--require-pass"]), 1)
            self.assertEqual(main([*args, "--output", str(out)]), 2)
            self.board_identity()
            put_json(self.path, self.manifest)
            self.assertEqual(main([*args, "--require-pass"]), 0)
            self.common(220)
            put_json(self.path, self.manifest)
            self.assertEqual(main(args), 1)
        self.assertEqual(out.read_bytes(), first)

    def test_existing_mcp_board_entry_accepts_retest_or_generation(self):
        try:
            from multisim_mcp.server import generate_functional_board
        except ModuleNotFoundError as exc:
            if exc.name == "mcp" or str(exc.name).startswith("mcp."):
                self.skipTest("MCP SDK not installed")
            raise
        self.common(0)
        expected = self.analyze()
        description = "dual-channel simultaneous sampling board"
        self.assertEqual(generate_functional_board(description)["status"], "planned")
        request = {"bench_manifest": str(self.path), "simulation_dir": str(self.model)}
        self.assertEqual(generate_functional_board(description, **request), expected)
        with self.assertRaisesRegex(ValueError, "requires bench_manifest"):
            generate_functional_board(description, bench_manifest=str(self.path))
        with self.assertRaisesRegex(ValueError, "existing simulation"):
            generate_functional_board(description, output_dir=str(self.root/"other"), **request)
        with self.assertRaisesRegex(ValueError, "simultaneous"):
            generate_functional_board("dual-channel sampling board", **request)

    def test_original_pins_and_duplicate_windows(self):
        self.common(0)
        first = self.manifest["captures"][0]
        first["original"] = {"file": first["file"], "url": "https://example.org/capture", "sha256": "0"*64}
        with self.assertRaisesRegex(ValueError, "Original source SHA"):
            self.analyze()
        first["original"]["sha256"] = digest(self.root/first["file"])
        self.manifest["captures"][1] = dict(first, role="common_swapped")
        with self.assertRaisesRegex(ValueError, "Identical paired samples"):
            self.analyze()
        first["count"] = 4000
        self.manifest["captures"][1].update(start=2000, count=4000)
        with self.assertRaisesRegex(ValueError, "Overlapping"):
            self.analyze()

    def test_native_provenance_and_waveform_values(self):
        model = simulation_reference(self.model)
        self.assertEqual(model["coupling_db"]["B"]["1000"], -120.)
        path = self.model/"analog"/"measurements.json"
        m = json.loads(path.read_bytes())
        m["crosstalk"][0]["coupling_db"]["1000"] = -100
        put_json(path, m)
        with self.assertRaisesRegex(ValueError, "disagrees"):
            simulation_reference(self.model)
        m["crosstalk"][0]["coupling_db"]["1000"] = -120
        put_json(path, m)
        (self.model/"analog"/"ac-1-2pf"/"sweep.tsv").write_bytes(b"different")
        with self.assertRaisesRegex(ValueError, "sweep SHA"):
            simulation_reference(self.model)
        put_json(self.model/"board-report.json", {})
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            simulation_reference(self.model)

    def test_csv_frame_integrity_status_bits_hash_and_range(self):
        f = self.root/"raw.csv"
        header = "frame,word_a,word_b\n"
        spec = {"file": f.name, "format": "ad7866_words"}
        f.write_text(header+"500,0x0800,6145\n501,2049,0x1802\n", encoding="ascii")
        cap = read_capture(self.root, {**spec, "start": 1, "count": 1}, 20000)
        self.assertEqual((cap.info["first_frame"], list(cap.a), list(cap.b)), (501,[2049],[2050]))
        self.assertEqual(cap.info["paired_counts_sha256"], hashlib.sha256(struct.pack("<hh",2049,2050)).hexdigest())
        with self.assertRaisesRegex(ValueError, "SHA"):
            read_capture(self.root, dict(spec, sha256="bad"), 20000)
        for row in ("501,2048,6144\n501,2049,6144", "501,2048,6144\n500,2049,6144",
                    "501,2048,6144\n503,2049,6144", "501,0x0800,0x0800", "501,0x2800,6144",
                    "501,0x4800,6144", "501,0x8800,6144", "501,0,6144", "501,2048,8191", "501,2.1,6144"):
            with self.subTest(row=row), self.assertRaises(ValueError):
                f.write_text(header+row+"\n", encoding="ascii")
                read_capture(self.root, spec, 20000)
        spec["format"] = "adc12_codes"
        f.write_text("frame,code_a,code_b\n500,710,5000\n", encoding="ascii")
        with self.assertRaisesRegex(ValueError, "outside"):
            read_capture(self.root, spec, 20000)

    def test_wav_interleaving_rate_and_physical_encoding(self):
        f = self.root/"stereo.wav"
        with wave.open(str(f), "wb") as stream:
            stream.setparams((2,2,44100,0,"NONE",""))
            stream.writeframes(struct.pack("<hhhh",-123,456,500,-600))
        spec = {"file": f.name, "format": "pcm16_wav", "role": "common"}
        cap = read_capture(self.root, spec, 44100)
        self.assertEqual(list(zip(cap.a,cap.b)), [(-123,456),(500,-600)])
        with self.assertRaisesRegex(ValueError, "declared paired sample rate"):
            read_capture(self.root, spec, 22050)
        self.manifest.update(sample_rate_hz=44100, captures=[spec])
        self.board_identity()
        with self.assertRaisesRegex(ValueError, "original AD7866"):
            self.analyze()
