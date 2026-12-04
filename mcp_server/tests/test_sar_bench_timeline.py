import csv
import io
import math
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from multisim_mcp.cli import main
from multisim_mcp.sar_bench import analyze_sar_bench
from multisim_mcp.sar_bench_capture import read_capture
from multisim_mcp.sar_bench_timeline import ReferenceTimelines
from tests.test_sar_bench import put_json, write_tone
from tests.test_sar_logic_capture import WORDS, digital_csv, vcd, waveform


class SynchronizedReferenceTest(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.identity = {"board_id": "test-serial", "timeline_id": "single-trigger", "reference_source": "onboard"}
        self.spec = {**self.identity, "file": "ref.csv", "point": "Vref", "pins": ["C11.1", "C11.2"],
                     "instrument": "scope fixture", "coupling": "dc", "bandwidth": "20 MHz", "nominal_v": 2.5,
                     "clock_reference": "shared CS trigger", "alignment_uncertainty_s": .000002, "max_gap_s": .000101}
        self.ref = self.root/"ref.csv"
        self.ref.write_text("time_s,positive_v,negative_v\n-.00005,2.54,.05\n.00005,2.57,.06\n"
                            ".00015,2.60,.07\n.00025,2.63,.08\n", encoding="ascii")
        self.adc = self.root/"adc.csv"
        self.adc.write_text("frame,time_s,word_a,word_b\n303,0,0x800,0x1801\n304,.00005,0x802,0x1803\n"
                            "305,.00010,0x804,0x1805\n306,.00015,0x806,0x1807\n", encoding="ascii")
        self.adc_spec = {**self.identity, "file": self.adc.name, "format": "ad7866_words"}

    def capture(self, **override):
        return read_capture(self.root, {**self.adc_spec, **override}, 20000, synchronized=True)

    def timeline(self, **override):
        return ReferenceTimelines(self.root, [{**self.spec, **override}], "test-serial", "onboard",
                                  "project_board", 2.5, True)

    def test_difference_and_selected_window_keep_frame_numbers_and_clock(self):
        timeline = self.timeline()
        result = timeline.bind(self.capture(start=1, count=2), self.adc_spec)
        self.assertEqual((1, 1), (result["exact_frames"], result["interpolated_frames"]))
        self.assertEqual([304, .00005, 2050, 2051], result["rows"][0][:-1])
        self.assertEqual([305, .00010, 2052, 2053], result["rows"][1][:-1])
        self.assertAlmostEqual(2.51, result["rows"][0][-1])
        self.assertAlmostEqual(2.52, result["rows"][1][-1])
        self.assertEqual(timeline.summaries()[0]["sha256"], result["reference_sha256"])
        self.assertTrue(result["within_reference_spec"])
        with self.assertRaisesRegex(ValueError, "Overlapping"):
            timeline.bind(self.capture(start=2), self.adc_spec)
        self.ref.write_text("time_s,voltage_v\n-.00005,2.49\n.00005,2.51\n.00015,2.53\n.00025,2.55\n",
                            encoding="ascii")
        single = self.timeline().bind(self.capture(start=1, count=2), self.adc_spec)
        self.assertAlmostEqual(single["rows"][1][-1], 2.52)

    def test_rejects_wrong_identity_polarity_unbounded_gap_and_extrapolation(self):
        for key, value in (("board_id","other"), ("reference_source","j4"), ("pins",["C11.2","C11.1"]),
                           ("coupling","ac"), ("clock_reference"," "), ("alignment_uncertainty_s",0),
                           ("sha256","incorrect")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.timeline(**{key:value})
        for key, value in (("timeline_id","unrelated"), ("reference_source","j4"), ("board_id","other")):
            with self.subTest(adc=key), self.assertRaises(ValueError):
                self.timeline().bind(self.capture(), {**self.adc_spec, key:value})
        for override, msg in (({"max_gap_s": .00009}, "drop-out"), ({"alignment_uncertainty_s": .00006}, "coverage")):
            with self.assertRaisesRegex(ValueError, msg):
                self.timeline(**override).bind(self.capture(), self.adc_spec)
        with self.assertRaisesRegex(ValueError, "corresponding ADC"):
            self.timeline().summaries()

    def test_csv_requires_valid_recorded_hardware_times(self):
        src = self.adc.read_text()
        for old, new in ((".00005", "nan"), (".00010", ".00005"), (".00015", ".00025"), (".00005", ".000049")):
            self.adc.write_text(src.replace(old, new), encoding="ascii")
            with self.subTest(new=new), self.assertRaisesRegex(ValueError, "frame time"):
                self.capture(start=2, count=1)
        self.adc.write_text("frame,word_a,word_b\n0,123,4300\n", encoding="ascii")
        with self.assertRaisesRegex(ValueError, "hardware time"):
            self.capture()

    def test_native_logic_uses_falling_cs_with_both_lanes_for_each_selected_frame(self):
        starts = [100, 50105, 100099, 150110]
        for encoding, data in (("ad7866_digital_csv", digital_csv(waveform(starts=starts))),
                               ("ad7866_vcd", vcd(waveform(starts=starts)))):
            with self.subTest(encoding=encoding):
                file = self.root/encoding
                file.write_text(data, encoding="ascii")
                cap = self.capture(file=file.name, format=encoding, start=1, count=2)
                self.assertEqual(list(cap.times), [starts[i]/1e9 for i in (1, 2)])
                rows = self.timeline().bind(cap, self.adc_spec)["rows"]
                self.assertEqual([r[2:4] for r in rows], [[a, b&4095] for a,b in WORDS[1:3]])


def model_for_unit_test(path, dual=False):
    mode = Path(path).name
    predictions = {"1000": {k: {"input_path_db": -120, "combined_db": -115, "any_phase_bound_db": -113}
                            for k in ("A_to_B", "B_to_A")}}
    return {"reference_source": mode, "assembly_board_id": "unit", "assembly_sha256": "selected-filter",
            "board_sha256": "pcb-"+mode, "reference_v": 2.5, "temperature_c": 25,
            "coupling_db": {k: {"1000": -120} for k in "AB"},
            "dual_solver": {"common_pcb_sha256": "one-board",
                            "engines": {e: {"version": "fixture", "predictions": predictions} for e in ("ngspice", "ltspice")}}}


class PairedReferenceTest(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.path = self.root/"pair.json"
        put_json(self.path, {"schema_version": 2, "board_id": "unit", "configurations":
                 {mode: {"manifest": mode+".json", "simulation": mode} for mode in ("onboard", "j4")}})
        p = patch("multisim_mcp.sar_bench.simulation_reference", side_effect=model_for_unit_test)
        p.start()
        self.addCleanup(p.stop)
        self.ref = self.root/"continuous.csv"
        self.ref.write_text("time_s,voltage_v\n-1,2.499\n6,2.501\n", encoding="ascii")

    def run_record(self, mode, offset, delay=0):
        folder = self.root/mode
        folder.mkdir(exist_ok=True)
        identity = {"board_id": "unit", "timeline_id": "continuous", "reference_source": mode}
        captures = []
        rate = 20003
        for i, role in enumerate(("common", "common_swapped", "drive_a", "drive_b", "quiet")):
            raw = write_tone(folder, role, delay_ns=delay, ratio=.03 if role == "drive_a" else 0,
                             count=2000, rate=rate, words=True)
            path = folder/raw["file"]
            lines = path.read_text().splitlines()
            with path.open("w", newline="", encoding="ascii") as f:
                out = csv.writer(f)
                out.writerow(("frame", "time_s", "word_a", "word_b"))
                for j, (frame, a, b) in enumerate(csv.reader(lines[1:])):
                    out.writerow((frame, offset+i*.25+j/rate, a, b))
            captures.append({**identity, **raw, "file": f"{mode}/{path.name}"})
        ref = {**identity, "file": self.ref.name, "instrument": "interpolator unit test", "point": "C11",
               "pins": ["C11.1", "C11.2"], "coupling": "dc", "bandwidth": "test DC ramp", "nominal_v": 2.5,
               "clock_reference": "continuous test clock", "alignment_uncertainty_s": 1e-8, "max_gap_s": 7.1}
        return {"schema_version": 2, "board_id": "unit", "evidence_kind": "project_board", "instrument": "unit-test",
                "source": "mock only", "reference_source": mode, "captured_at": "2000-01-01T00:00:00Z",
                "board_sha256": "pcb-"+mode, "temperature_c": 25, "reference_v": 2.4998, "sample_rate_hz": rate,
                "calibration": {"reference": "unit-test", "fixture_bound_ns": 10, "code_bias_bound_ns": 5,
                                "code_bias_reference": "test fixture"}, "reference_traces": [ref], "captures": captures}

    def records(self, delay=0, offset=3):
        self.onboard = self.run_record("onboard", 0)
        self.j4 = self.run_record("j4", offset, delay)
        self.store()

    def store(self):
        for m in (self.onboard, self.j4):
            put_json(self.root/(m["reference_source"]+".json"), m)

    def analyze(self):
        return analyze_sar_bench(self.path, self.root)

    def test_pair_verdicts_and_directional_resolution_gates(self):
        for lag, verdict in ((0,"pass"), (125,"inconclusive"), (250,"fail")):
            self.records(lag)
            report = self.analyze()
            self.assertEqual(verdict, report["timing_1khz"]["board_verdict"])
            for run in report["configurations"].values():
                directions = run["crosstalk"]["1000"]
                drive, quiet = directions["A_to_B"], directions["B_to_A"]
                self.assertAlmostEqual(20*math.log10(.03), drive["measured_db"], delta=.05)
                self.assertEqual(quiet["status"], "upper_bound")
                for e in ("ngspice", "ltspice"):
                    self.assertAlmostEqual(drive["measured_db"]+115, drive["solvers"][e]["measured_minus_combined_db"])
                    self.assertIsNone(quiet["solvers"][e]["measured_minus_combined_db"])
                    self.assertTrue(quiet["solvers"][e]["model_below_resolution"])

    def test_pair_identity_epochs_and_qualified_reference(self):
        self.records()
        self.j4["board_id"] = "other"
        self.store()
        with self.assertRaisesRegex(ValueError, "same board ID"):
            self.analyze()
        self.records(offset=.05)
        with self.assertRaisesRegex(ValueError, "overlapping times"):
            self.analyze()
        self.records()
        self.j4["captures"][0]["file"] = self.onboard["captures"][0]["file"]
        self.j4["captures"][0]["timeline_id"] = "renamed"
        self.j4["reference_traces"][0]["timeline_id"] = "renamed"
        for cap in self.j4["captures"]:
            cap["timeline_id"] = "renamed"
        self.store()
        with self.assertRaisesRegex(ValueError, "shared reference recording"):
            self.analyze()
        self.records()
        self.ref.write_text("time_s,voltage_v\n-1,0.2\n6,0.21\n", encoding="ascii")
        data = self.analyze()
        self.assertEqual("inconclusive", data["timing_1khz"]["board_verdict"])
        sample = data["configurations"]["j4"]
        self.assertEqual("pass", sample["timing_1khz"]["interval_verdict"])
        self.assertEqual("observed_reference_outside_spec", sample["crosstalk"]["1000"]["A_to_B"]["comparison"])

    def test_cli_external_control_cannot_pass_physical_gate(self):
        import json
        self.records()
        for record in (self.onboard, self.j4):
            record["evidence_kind"] = "public_capture"
        self.store()
        for extra, code in (([], 0), (["--require-pass"], 1)):
            with redirect_stdout(io.StringIO()) as stream:
                rc = main(["board","bench",str(self.path),"--simulation",str(self.root),"--json",*extra])
            self.assertEqual(code, rc)
            data = json.loads(stream.getvalue())
            self.assertEqual("not_measured", data["timing_1khz"]["board_verdict"])
            self.assertIsNone(data["configurations"]["onboard"]["crosstalk"]["1000"]["A_to_B"]
                              ["solvers"]["ltspice"]["measured_minus_combined_db"])
        with redirect_stdout(io.StringIO()) as stream:
            self.assertEqual(0, main(["board","bench",str(self.path),"--simulation",str(self.root)]))
        self.assertIn("j4 1000 Hz B_to_A <=", stream.getvalue())
        self.assertIn("ngspice -115.00 dB, LTspice -115.00 dB", stream.getvalue())
        with self.assertRaisesRegex(ValueError, "generic description"):
            analyze_sar_bench(self.path, self.root, reference_source="j4")
