import hashlib
import io
import json
import shutil
import struct
import subprocess
import unittest
from contextlib import redirect_stdout
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from multisim_mcp.cli import main
from multisim_mcp.sar_bench import analyze_sar_bench
from multisim_mcp.sar_bench_capture import read_capture
from multisim_mcp.sar_logic_capture import LogicCaptureError
from tests.test_sar_bench import make_model, put_json


WORDS = [(0x0001, 0x1ffe), (0x0800, 0x17ff), (0x05a3, 0x1c69), (0x0fed, 0x1123)]
NAMES = ("CS", "SCLK", "DOUTA", "DOUTB")


def waveform(words=WORDS, starts=None, clocks=None):
    """Independent 20-MHz stimulus. Times are in ns; each DOUT changes 12 ns after launch."""
    rows = [(0, "11zz")]
    for i, (a, b) in enumerate(words):
        t = 100 + 50000 * i if starts is None else starts[i]
        rows.extend([(t, "01zz"), (t + 12, f"01{a >> 15}{b >> 15}")])
        bits = f"{a:016b}", f"{b:016b}"
        pulses = (clocks or {}).get(i, 16)
        for k in range(pulses):
            edge = t + 40 + 50 * k
            bit = min(k, 15)
            after = min(k + 1, 15)
            rows.extend([(edge, "00" + bits[0][bit] + bits[1][bit]),
                         (edge + 12, "00" + bits[0][after] + bits[1][after]),
                         (edge + 25, "01" + bits[0][after] + bits[1][after])])
        rows.append((t + 40 + 50 * pulses, "11zz"))
    return rows


def digital_csv(rows, offset=0):
    return "Time [s],CS,SCLK,DOUTA,DOUTB\n" + "".join(
        f"{(Decimal(ns) + offset).scaleb(-9):f}," + ",".join(state) + "\n" for ns, state in rows)


def vcd(rows, extra=""):
    # Multi-character identifiers, punctuation, unselected bus and multiline directives.
    ids = ("a!", '"', "#", "$")
    header = "$timescale\n10 ps\n$end\n$scope module top $end\n"
    for ident, name in zip(ids, NAMES):
        header += f"$var wire 1 {ident} {name} $end\n"
    header += "$var wire 8 v payload [7:0] $end\n" + extra + "$upscope $end\n$enddefinitions $end\n"
    lines = [header]
    previous = "????"
    for ns, state in rows:
        lines.append(f"#{ns * 100} b00001111 v")
        # Changing the statement order at a timestamp must not change the sample.
        for i in reversed(range(4)):
            if previous[i] != state[i]:
                lines.append(state[i] + ids[i])
        previous = state
    return "\n".join(lines) + "\n"


class LogicCaptureTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)

    def store(self, kind, contents, **spec):
        file = "digital." + kind
        (self.root / file).write_text(contents, encoding="utf-8-sig")
        return dict(file=file, format="ad7866_vcd" if kind == "vcd" else "ad7866_digital_csv", **spec)

    def inputs(self, rows):
        return [self.store("csv", digital_csv(rows)), self.store("vcd", vcd(rows))]

    def failure(self, rows, frame, stamp_ns, reason, **window):
        expected = Decimal(stamp_ns).scaleb(-9)
        for spec in self.inputs(rows):
            with self.subTest(kind=spec["format"], reason=reason), self.assertRaises(LogicCaptureError) as error:
                read_capture(self.root, dict(spec, **window), 20000)
            d = error.exception.details
            self.assertEqual((d["reason"], d["frame"], d["file"]), (reason, frame, spec["file"]))
            self.assertEqual(Decimal(d["time_s"]), expected)

    def test_exact_codes_timestamps_hashes_and_windows(self):
        rows = waveform(WORDS + [(1 << k, 0x1fff ^ (1 << k)) for k in range(12)])
        expected = [(a, b & 4095) for a, b in WORDS[1:3]]
        payload = b"".join(struct.pack("<hh", *pair) for pair in expected)
        for spec in self.inputs(rows):
            capture = read_capture(self.root, dict(spec, start=1, count=2), 20000)
            self.assertEqual(list(zip(capture.a, capture.b)), expected)
            self.assertEqual(capture.info["paired_counts_sha256"], hashlib.sha256(payload).hexdigest())
            self.assertEqual(capture.info["sha256"], hashlib.sha256((self.root/spec["file"]).read_bytes()).hexdigest())
            trace = capture.info["logic_trace"]
            self.assertEqual((trace["total_frames"], trace["observed_frame_rate_hz"]), (16, 20000))
            self.assertEqual((trace["first_frame_time_s"], trace["last_frame_time_s"]), ("0.0000501", "0.0001001"))
            self.assertEqual((capture.info["first_frame"], capture.info["last_frame"]), (1, 2))
            self.assertEqual(trace["min_frame_interval_s"], trace["max_frame_interval_s"])
            all_codes = read_capture(self.root, spec, 20000)
            for k, (a, b) in enumerate(zip(all_codes.a[4:], all_codes.b[4:])):
                self.assertEqual((a, b), (1 << k, 0xfff ^ (1 << k)))

    def test_clock_count_and_partial_eof_outside_window(self):
        for pulses, location in ((15, 100100 + 40 + 750), (17, 100100 + 40 + 800)):
            self.failure(waveform(clocks={2: pulses}), 2, location, "clock_count", count=1)
        rows = waveform()[:-1]
        self.failure(rows, 3, rows[-1][0], "partial_end", count=1)
        self.failure(waveform()[1:], 0, 100, "partial_start")

    def test_swapped_lanes_range_and_channel_status(self):
        for pair, reason in (((0x1c69, 0x05a3), "swapped_lanes"), ((0x45a3, 0x5c69), "wrong_status"),
                             ((0x25a3, 0x3c69), "wrong_status"), ((0x85a3, 0x9c69), "wrong_status")):
            self.failure(waveform(WORDS[:2] + [pair] + WORDS[3:]), 2, 100290, reason)
        rows = waveform(WORDS[:2] + [(0x1c69, 0x05a3)])
        self.failure([(t, "00xx" if t == 100340 else s) for t, s in rows], 2, 100290, "swapped_lanes")

    def test_frame_period_tolerance_and_dropped_frame(self):
        for spec in self.inputs(waveform(starts=[100, 50050, 100100, 150100])):
            trace = read_capture(self.root, spec, 20000).info["logic_trace"]
            self.assertEqual(trace["min_frame_interval_s"], .00004995)
            self.assertEqual(trace["max_frame_interval_s"], .00005005)
        for stamp in (100049, 100151, 150100):
            self.failure(waveform(starts=[100, 50100, stamp, stamp+50000]), 2, stamp, "frame_interval")

    def test_ambiguous_data_and_clock_transitions(self):
        rows = waveform()
        for stamp, state, reason in ((50140, "00x0", "unknown_data"), (50140, "0010", "ambiguous_edge"),
                                     (50140, "0x00", "unknown_clock"), (50140, "x000", "unknown_cs"),
                                     (50100, "00zz", "clock_at_select"), (50940, "10zz", "ambiguous_edge")):
            data = [(t, state if t == stamp else levels) for t, levels in rows]
            self.failure(data, 1, stamp, reason)

    def test_saleae_terminal_no_data_and_gaps(self):
        rows = waveform()
        for spec in self.inputs(rows + [(160000, "xxxx")]):
            self.assertEqual(len(read_capture(self.root, spec, 20000).a), 4)
        interrupted = sorted(rows + [(95000, "xxxx"), (95200, "11zz")])
        self.failure(interrupted, 2, 95000, "capture_gap")
        data = vcd(rows).replace("#10010000 b00001111 v", "#9500000 $dumpoff $end\n#9600000 $dumpon 1a! 1\" $end\n#10010000 b00001111 v")
        with self.assertRaisesRegex(LogicCaptureError, "capture_gap at frame 2"):
            read_capture(self.root, self.store("vcd", data), 20000)

    def test_csv_time_origin_precision_and_probe_mapping(self):
        for offset in (Decimal("-50000"), Decimal("1796372853000000000.000001")):
            raw = digital_csv(waveform(), offset).replace("Time [s],CS,SCLK,DOUTA,DOUTB", "time_s,C0,C1,C2,C3")
            signals = dict(zip(("cs", "sclk", "douta", "doutb"), ("C0", "C1", "C2", "C3")))
            cap = read_capture(self.root, self.store("csv", raw, signals=signals), 20000)
            self.assertEqual(Decimal(cap.info["logic_trace"]["first_frame_time_s"]), (offset + 100).scaleb(-9))
            self.assertEqual(cap.info["logic_trace"]["observed_frame_rate_hz"], 20000)
        bad = digital_csv(waveform()).replace("0.000000000,", "0.0000000000000001,")
        with self.assertRaisesRegex(ValueError, "resolution"):
            read_capture(self.root, self.store("csv", bad), 20000)

    def test_vcd_scopes_timescales_and_aliases(self):
        extra = "$scope module other $end\n$var wire 1 q CS $end\n$upscope $end\n"
        raw = vcd(waveform(), extra)
        spec = self.store("vcd", raw)
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            read_capture(self.root, spec, 20000)
        cap = read_capture(self.root, dict(spec, signals={"cs": "top.CS"}), 20000)
        self.assertEqual(cap.info["logic_trace"]["signals"]["cs"], "top.CS")
        snapshot = vcd(waveform()).replace("#14000 b00001111 v", '#14000 $dumpall 1" $end b00001111 v')
        self.assertEqual(len(read_capture(self.root, self.store("vcd", snapshot), 20000).a), 4)
        for old, new, message in (("10 ps", "3ns", "timescale"), ("1 # DOUTA", "2 # DOUTA", "one-bit"),
                                  ("1 # DOUTA", '1 " DOUTA', "distinct"), ("#10000 ", "#10000 0a! 1a! ", "Conflicting")):
            with self.assertRaisesRegex(ValueError, message):
                read_capture(self.root, self.store("vcd", vcd(waveform()).replace(old,new)), 20000)

    def test_csv_header_and_state_validation(self):
        raw = digital_csv(waveform())
        for old, new, message in (("SCLK", "CS", "column"), ("Time [s]", "time_ms", "column"),
                                  ("0.000000100,", "NaN,", "Invalid time"), ("0.000000140,", "0.000000001,", "Out-of-order"),
                                  ("0.000000140,", "0.000000112,", "conflicting"), (",1,1,z,z", ",1,1,2,z", "Expected 0")):
            with self.assertRaisesRegex(ValueError, message):
                read_capture(self.root, self.store("csv", raw.replace(old, new, 1)), 20000)
        for mapping in ({"cs":"SCLK"}, {"nonexistent":"Ch7"}, {"cs":7}):
            with self.assertRaisesRegex(ValueError, "probe"):
                read_capture(self.root, self.store("csv", raw, signals=mapping), 20000)

    def test_hash_rails_and_window_validation(self):
        for spec in self.inputs(waveform()):
            for params, message in (({"sha256":"0"*64}, "SHA-256"), ({"start":4}, "incomplete"), ({"count":5}, "incomplete")):
                with self.assertRaisesRegex(ValueError, message):
                    read_capture(self.root, dict(spec, **params), 20000)
        for spec in self.inputs(waveform([(0x0000, 0x1ffe)])):
            with self.assertRaisesRegex(ValueError, "rail"):
                read_capture(self.root, spec, 20000)

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "Icarus Verilog is unavailable")
    def test_native_icarus_vcd_and_csv(self):
        example = Path(__file__).resolve().parents[2] / "examples/simultaneous-acquisition/logic_control.v"
        subprocess.run(["iverilog", "-g2012", "-s", "logic_control", "-o", "control.vvp", str(example)],
                       cwd=self.root, check=True, capture_output=True, timeout=30)
        subprocess.run(["vvp", "control.vvp"], cwd=self.root, check=True, capture_output=True, timeout=30)
        for fmt, file in (("ad7866_vcd", "digital.vcd"), ("ad7866_digital_csv", "digital.csv")):
            cap = read_capture(self.root, {"format":fmt, "file":file}, 20000)
            self.assertEqual(list(zip(cap.a, cap.b)), [(a, b & 0xfff) for a, b in WORDS])

    def test_bench_and_cli_preserve_measurements_and_localize_fault(self):
        model = make_model(self.root/"model")
        manifest = {"schema_version":1, "board_id":"digital-control", "evidence_kind":"synthetic",
                    "source":"known words", "instrument":"four probes", "sample_rate_hz":20000}
        path = self.root/"manifest.json"
        (self.root/"words.csv").write_text("frame,word_a,word_b\n" + "".join(
            f"{i},{a},{b}\n" for i,(a,b) in enumerate(WORDS)), encoding="ascii")
        checks = [{"file":"words.csv", "format":"ad7866_words"}, *self.inputs(waveform())]
        results = []
        for spec in checks:
            put_json(path, dict(manifest, captures=[dict(spec, role="dc_noise")]))
            results.append(analyze_sar_bench(path, model))
        original = results[0]
        self.assertNotIn("logic_trace", original["captures"][0])
        for report in results[1:]:
            for key in ("signal_quality", "timing_1khz", "crosstalk"):
                self.assertEqual(report[key], original[key])
            self.assertEqual(report["captures"][0]["paired_counts_sha256"], original["captures"][0]["paired_counts_sha256"])
        output = self.root/"result.json"
        spec = self.inputs(waveform(clocks={2:15}))[1]
        put_json(path, dict(manifest, captures=[dict(spec, role="dc_noise")]))
        with redirect_stdout(io.StringIO()) as stdout:
            rc = main(["board", "bench", str(path), "--simulation", str(model), "--json", "--output", str(output)])
        self.assertEqual(rc, 2)
        error = json.loads(stdout.getvalue())["error"]
        self.assertEqual(error["code"], "invalid_input")
        self.assertEqual(error["details"], {"reason":"clock_count","frame":2,"time_s":"0.00010089","file":"digital.vcd"})
        self.assertFalse(output.exists())
