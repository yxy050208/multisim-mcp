import hashlib
import io
import json
import math
from array import array
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from multisim_mcp.cli import main
from multisim_mcp.sar_bench import analyze_sar_bench
from multisim_mcp.sar_bench_capture import Capture
from multisim_mcp.sar_reference_trace import reference_trace
from multisim_mcp.sar_signal_quality import sine_quality
from tests.test_sar_bench import make_model, put_json, write_tone


def paired(function, rate=20003, frames=8192):
    a, b = array("h"), array("h")
    for i in range(frames):
        left, right = function(i, i/rate)
        a.append(round(2048+left))
        b.append(round(2048+right))
    return Capture(a, b, rate, {"format": "adc12_codes"})


class SarQualityTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.model = make_model(self.root/"model")
        self.manifest = {
            "schema_version": 1, "evidence_kind": "project_board", "board_id": "unit-test-serial",
            "source": "unit-test stimulus", "instrument": "test capture", "captured_at": "2000-01-01",
            "reference_v": 2.48, "temperature_c": 25, "sample_rate_hz": 20003, "captures": [],
            "board_sha256": hashlib.sha256((self.model/"project"/"simultaneous_sar.kicad_pcb").read_bytes()).hexdigest(),
        }
        self.path = self.root/"test.json"

    def analyze(self):
        put_json(self.path, self.manifest)
        return analyze_sar_bench(self.path, self.model)

    def reference(self, coupling="dc", data="0,2.4\n1,2.5\n3,2.6\n"):
        p = self.root/"trace.csv"
        p.write_text("time_s,voltage_v\n"+data, encoding="ascii")
        return {"file": p.name, "board_id": "unit-test-serial", "nominal_v": 2.5, "coupling": coupling,
                "point": "J4.1 to J4.2", "instrument": "unit-test meter", "bandwidth": "test bandwidth",
                "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}

    def test_harmonic_power_noncoherent_and_different_gains(self):
        def signal(i, t):
            x = math.tau*997.43*t
            return (1500*math.sin(x)+15*math.cos(3*x),
                    700*math.cos(x+.7)+14*math.sin(2*x-.2))
        result = sine_quality(paired(signal), 997)
        self.assertAlmostEqual(result["frequency_hz"], 997.43, delta=.002)
        self.assertEqual(result["phase_bins_occupied"], 32)
        for lane, fundamental, spur in (("A",1500,15), ("B",700,14)):
            row = result["channels"][lane]
            self.assertEqual(row["status"], "measured")
            expected_noise = math.sqrt(spur**2/2 + 1/12)
            self.assertAlmostEqual(row["residual_rms_counts"], expected_noise, delta=.05)
            self.assertAlmostEqual(row["sinad_db"], 20*math.log10(fundamental/math.sqrt(2)/expected_noise), delta=.04)
            self.assertAlmostEqual(row["enob_bits"], math.log2(4096/(math.sqrt(12)*expected_noise)), delta=.01)

    def test_amplitude_changes_sinad_at_constant_residual(self):
        def signal(i, t):
            f = math.tau*1001*t
            spur = 20*math.sin(3*f)
            return 1400*math.sin(f)+spur, 700*math.sin(f)+spur
        channels = sine_quality(paired(signal), 1000)["channels"]
        a, b = channels["A"], channels["B"]
        self.assertAlmostEqual(a["sinad_db"]-b["sinad_db"], 20*math.log10(2), delta=.035)
        self.assertAlmostEqual(a["enob_bits"], b["enob_bits"], delta=.008)

    def test_locked_sampling_cannot_claim_full_range_enob(self):
        result = sine_quality(paired(lambda i,t: (1400*math.sin(math.tau*1000*t+.4),
                                                  900*math.cos(math.tau*1000*t)), rate=20000), 1000)
        self.assertGreater(result["max_phase_gap_cycles"], 1/32)
        for lane in result["channels"].values():
            self.assertEqual(lane["status"], "limited_phase_coverage")
            self.assertIsNone(lane["enob_bits"])
            self.assertTrue(math.isfinite(lane["sinad_db"]))

    def test_invalid_pilot_does_not_hide_other_channel(self):
        capture = paired(lambda i,t: (1800*math.sin(math.tau*3000*t), 1000*math.sin(math.tau*999*t)))
        channels = sine_quality(capture, 1000)["channels"]
        self.assertIsNone(channels["A"]["enob_bits"])
        self.assertEqual(channels["B"]["status"], "measured")
        undriven = sine_quality(paired(lambda i,t: (11, 12)), 1000)
        self.assertIsNone(undriven["frequency_hz"])
        self.assertIsNone(undriven["channels"]["B"]["enob_bits"])

    def test_larger_wandering_pilot_does_not_mask_a_stable_waveform(self):
        def source(i, t):
            return (1500*math.sin(math.tau*(990*t+22*t*t)),
                    900*math.cos(math.tau*997.2*t+.11))
        result = sine_quality(paired(source, frames=12001), 997)
        self.assertAlmostEqual(result["frequency_hz"], 997.2, delta=.001)
        self.assertEqual(result["channels"]["B"]["status"], "measured")
        self.assertIsNone(result["channels"]["A"]["enob_bits"])

    def test_drifting_source_keeps_residual_and_withholds_enob(self):
        def chirp(i,t):
            phi = math.tau*(985*t + 30*t*t)
            return 1500*math.sin(phi), 1100*math.sin(phi+.2)
        result = sine_quality(paired(chirp, frames=12001), 1000)
        for lane in result["channels"].values():
            self.assertEqual(lane["status"], "unstable_tone")
            self.assertIsNone(lane["enob_bits"])
            self.assertGreater(lane["residual_rms_counts"], 50)

    def test_noise_counts_and_voltage_scale_from_actual_board(self):
        path = self.root/"raw.csv"
        path.write_text("frame,word_a,word_b\n90,0x07ff,0x1800\n91,0x0801,0x1800\n", encoding="ascii")
        self.manifest["captures"] = [{"role": "dc_noise", "format": "ad7866_words", "file": path.name}]
        result = self.analyze()
        q = result["signal_quality"]
        self.assertEqual(q["scope"], "board_and_fixture")
        self.assertEqual(result["captures"][0]["first_frame"], 90)
        a,b = (q["adc_captures"][0]["channels"][k] for k in "AB")
        self.assertEqual((a["ac_rms_counts"], a["peak_to_peak_counts"], a["mean_code"]), (1,2,2048))
        self.assertAlmostEqual(a["ac_rms_uv"], 2.48e6/4096)
        self.assertEqual((b["status"], b["ac_rms_counts"]), ("no_code_transitions",0))
        self.manifest["evidence_kind"]="public_capture"
        external = self.analyze()["signal_quality"]
        self.assertEqual(external["scope"], "external_measurement")
        self.assertIsNone(external["adc_captures"][0]["channels"]["A"]["ac_rms_uv"])

    def test_legacy_output_and_shared_raw_capture(self):
        spec = write_tone(self.root, "common")
        self.manifest["captures"]=[spec]
        legacy = self.analyze()
        self.assertNotIn("signal_quality", legacy)
        spec["quality"]=True
        extended = self.analyze()
        quality = extended.pop("signal_quality")
        self.assertEqual(quality["adc_captures"][0]["capture_index"], 0)
        legacy.pop("manifest_sha256")
        extended.pop("manifest_sha256")
        self.assertEqual(legacy, extended)
        spec["quality"]="true"
        with self.assertRaisesRegex(ValueError, "quality=true"):
            self.analyze()

    def test_dc_and_ac_reference_observables(self):
        spec = self.reference()
        self.manifest["reference_traces"]=[spec]
        result = self.analyze()
        q = result["signal_quality"]
        self.assertEqual(q["adc_captures"], [])
        d = q["reference_traces"][0]
        self.assertEqual((d["readings"], d["duration_s"], d["dc_mean_v"], d["dc_median_v"]), (3,3,2.5,2.5))
        self.assertEqual(d["interval_s"], {"min":1, "median":1.5, "max":2})
        self.assertAlmostEqual(d["ac_rms_v"], math.sqrt(.02/3))
        self.assertAlmostEqual(d["peak_to_peak_ppm"], 80000)
        self.assertAlmostEqual(d["end_minus_start_ppm"], 80000)
        spec["coupling"]="ac"
        a = self.analyze()["signal_quality"]["reference_traces"][0]
        for key in ("dc_error_ppm", "dc_mean_v", "dc_median_v", "end_minus_start_ppm"):
            self.assertIsNone(a[key])
        self.assertEqual(a["ac_rms_v"], d["ac_rms_v"])
        self.manifest["reference_traces"].append(dict(spec, coupling="dc"))
        with self.assertRaisesRegex(ValueError, "reused"):
            self.analyze()

    def test_reference_identity_original_and_invalid_csv(self):
        spec=self.reference()
        for bad in (dict(spec, board_id="other"), dict(spec, nominal_v=10), dict(spec,sha256="stale"),
                    dict(spec, coupling="unknown"), dict(spec, bandwidth=""),
                    dict(spec, original={"file":"trace.csv","sha256":"stale","url":"https://example.org/trace"})):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                reference_trace(self.root,bad,"unit-test-serial",2.5)
        for data in ("0,NaN\n1,2\n","0,2\n0,3\n","1,2\n0,1\n","0,2\n","0,1,2\n1,2\n",
                     "Inf,2\n2,3\n","0,2\n1,1e309\n","0,1e308\n1,-1e308\n"):
            with self.subTest(data=data), self.assertRaises(ValueError):
                reference_trace(self.root,self.reference(data=data),"unit-test-serial")
        for header in ("time_ms,mV\n0,2\n1,2\n", '"time_s,voltage_v\n'):
            (self.root/"trace.csv").write_text(header)
            with self.subTest(header=header), self.assertRaises(ValueError):
                reference_trace(self.root, {k:v for k,v in spec.items() if k!="sha256"}, "unit-test-serial")

    def test_quality_only_cli_and_existing_timing_gate(self):
        self.manifest["reference_traces"]=[self.reference()]
        self.analyze()
        args=["board","bench",str(self.path),"--simulation",str(self.model),"--json"]
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(args),0)
            self.assertEqual(json.loads(out.getvalue())["timing_1khz"]["board_verdict"],"inconclusive")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main([*args,"--require-pass"]),1)
        self.manifest["reference_traces"][0]["sha256"]="tampered"
        put_json(self.path,self.manifest)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(args),2)

    def test_quality_capture_requirements(self):
        spec = dict(write_tone(self.root,"common", count=500),role="sine")
        self.manifest["captures"]=[spec]
        with self.assertRaisesRegex(ValueError,"64 cycles"):
            self.analyze()
        spec["frequency_hz"] = 20003/2
        with self.assertRaisesRegex(ValueError,"Nyquist"):
            self.analyze()
        self.manifest["captures"]=[]
        self.manifest["reference_traces"]={}
        with self.assertRaisesRegex(ValueError,"must be a list"):
            self.analyze()
