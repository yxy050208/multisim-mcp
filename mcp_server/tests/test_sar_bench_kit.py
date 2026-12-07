import csv
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from multisim_mcp.board_revisions import digest, save_json
from multisim_mcp.cli import main
from multisim_mcp.sar_bench import analyze_sar_bench
from multisim_mcp.sar_bench_kit import MODEL_FILES, create_bench_kit
from multisim_mcp.sar_bench_station import IncompleteKit, ROLES, import_session, initialize_session
from tests.test_sar_bench import write_tone
from tests.test_sar_bench_timeline import model_for_unit_test


def read(path):
    return json.loads(path.read_bytes())


def fixture_model(path, dual=False):
    # Only the native solvers are substituted. The input, analysis, archive and CLI run normally.
    source = read(path/"reference-assembly.json")["source"]
    assembly = read(path/"filter-assembly.json")
    model = model_for_unit_test(Path(source), dual)
    for key in ("netlist_sha256", "board_report_sha256", "measurements_sha256", "reference_assembly_sha256"):
        model[key] = source+key
    model["assembly_board_id"] = assembly.get("board_id")
    model["trim_ohm"] = {"R6": 243, "R7": 243}
    model["dual_solver"]["comparison_sha256"] = digest(path/"solver-comparison/comparison.json")
    return model


class BenchKitTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.kit = self.root/"station"
        self.session = self.kit/"session"
        self.serial = "板 017"
        self.models = [self.root/m for m in ("onboard", "j4")]
        for model in self.models:
            for name in MODEL_FILES:
                path = model/name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("native evidence fixture", encoding="ascii")
            save_json(model/"reference-assembly.json", {"source": model.name})
            save_json(model/"filter-assembly.json", {"population": "nominal_unselected", "trim_positions": {"A":"R6", "B":"R7"},
                      "channels": {lane: {"trim_ohm": 243} for lane in "AB"}})
        for module in ("sar_bench", "sar_bench_kit"):
            stub = patch(f"multisim_mcp.{module}.simulation_reference", side_effect=fixture_model)
            stub.start()
            self.addCleanup(stub.stop)

    def prepare(self, **options):
        return create_bench_kit(self.kit, *self.models, self.serial, **options)

    def acquire(self, delay=0):
        plan = read(self.session/"plan.json")
        setup = read(self.session/"setup.json")
        rate = 20003
        setup.update(source="fixture generator", instrument="test decoder", sample_rate_hz=rate,
                     probe={"instrument":"test scope","bandwidth":"20 MHz","clock_reference":"common trigger",
                            "alignment_uncertainty_s":1e-8, "max_gap_s": .0001001},
                     calibration={"reference":"test only","fixture_bound_ns":5,"code_bias_reference":"test only","code_bias_bound_ns":3},
                     fitted_trim_ohm={"R6":243,"R7":243})
        for mode, slots in plan["configurations"].items():
            setup["configurations"][mode].update(captured_at="2000-01-01T12:00:00Z",temperature_c=25)
            for i, slot in enumerate(slots):
                role = slot["role"]
                path = self.session/slot["adc"]
                tone = write_tone(self.root, role, delay_ns=delay if mode=="j4" else 0, ratio=.02 if role=="drive_a" else 0,
                                  count=2010, rate=rate, words=True)
                epoch = (0 if mode=="onboard" else 2) + i*.2
                with path.open("w", newline="", encoding="ascii") as out:
                    writer = csv.writer(out)
                    writer.writerow(("frame","time_s","word_a","word_b"))
                    with (self.root/tone["file"]).open() as stream:
                        for j, row in enumerate(csv.DictReader(stream)):
                            writer.writerow((row["frame"],epoch+j/rate,row["word_a"],row["word_b"]))
                with (self.session/slot["c11"]).open("w", newline="", encoding="ascii") as out:
                    writer = csv.writer(out)
                    writer.writerow(("time_s","positive_v","negative_v"))
                    for j in range(-2,2013,2):
                        t = epoch+j/rate
                        writer.writerow((t,2.51+.0001*t,.01))
        save_json(self.session/"setup.json",setup)

    def test_portable_zip_deferred_board_and_empty_acquisition_slots(self):
        archive = self.root/"两种配置.zip"
        info = create_bench_kit(archive, *self.models, adc_format="ad7866_vcd")
        self.assertEqual(info["status"],"awaiting_board_id")
        with ZipFile(archive) as packed:
            self.assertIsNone(packed.testzip())
            self.assertIn("runtime/multisim_mcp/sar_bench_station.py", packed.namelist())
            self.assertNotIn("session/plan.json", packed.namelist())
            packed.extractall(self.kit)
        initialize_session(self.kit,self.serial)
        plan = read(self.session/"plan.json")
        for mode, slots in plan["configurations"].items():
            self.assertEqual([s["role"] for s in slots], list(ROLES))
            for slot in slots:
                self.assertEqual((slot["board_id"],slot["reference_source"]),(self.serial,mode))
                self.assertTrue(slot["adc"].endswith("/logic.vcd"))
                self.assertEqual(list((self.session/slot["adc"]).parent.iterdir()), [])
        with self.assertRaises(FileExistsError):
            initialize_session(self.kit,"replacement")
        with self.assertRaises(FileExistsError):
            create_bench_kit(archive,*self.models)

    def test_cli_collects_all_missing_files_and_unfilled_setup_fields(self):
        self.prepare()
        with redirect_stdout(io.StringIO()) as stdout:
            code = main(["board","bench-import",str(self.kit),"--json"])
        details = json.loads(stdout.getvalue())["error"]["details"]
        self.assertEqual(code,2)
        self.assertEqual(len(details["missing_files"]),20)
        self.assertIn("probe.clock_reference",details["missing_fields"])
        self.assertIn("j4.temperature_c",details["missing_fields"])
        self.assertFalse((self.kit/"results").exists())

    def test_model_binding_plan_identity_and_complete_campaign(self):
        with self.assertRaisesRegex(ValueError,"matching simulated JP1"):
            create_bench_kit(self.kit,*reversed(self.models))
        self.assertFalse(self.kit.exists())
        for m in self.models:
            record=read(m/"filter-assembly.json")
            save_json(m/"filter-assembly.json",{**record,"board_id":"different"})
        with self.assertRaisesRegex(ValueError,"板号"):
            self.prepare()
        self.assertFalse(self.kit.exists())
        self.prepare(evidence_kind="synthetic")
        plan=read(self.session/"plan.json")
        setup=read(self.session/"setup.json")
        save_json(self.session/"setup.json",{**setup,"board_id":"different"})
        with self.assertRaisesRegex(ValueError,"板号不同"):
            import_session(self.kit)
        save_json(self.session/"setup.json",setup)
        slots=plan["configurations"]["j4"]
        slots[0]["board_id"]="different"
        save_json(self.session/"plan.json",plan)
        with self.assertRaisesRegex(ValueError,"board ID or JP1"):
            import_session(self.kit)
        slots.pop()
        save_json(self.session/"plan.json",plan)
        with self.assertRaisesRegex(ValueError,"five distinct"):
            import_session(self.kit)

    def test_one_click_archives_both_directions_and_preserves_retries(self):
        self.prepare()
        self.acquire(delay=250)
        with redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(main(["board","bench-import",str(self.kit),"--json"]),1)
        result=json.loads(stdout.getvalue())
        self.assertEqual(result["timing_1khz"]["by_configuration"],{"onboard":"pass","j4":"fail"})
        out=Path(result["result_dir"])
        report=read(out/"report.json")
        self.assertEqual(len(list((out/"raw").rglob("*.csv"))),20)
        self.assertEqual(len(list((out/"aligned").rglob("*.csv"))),10)
        for mode,run in report["configurations"].items():
            self.assertEqual(run["identity"]["reference_v_source"],"frame_weighted_C11")
            self.assertAlmostEqual(run["identity"]["reference_v"],2.5,delta=.001)
            for cap in run["captures"]:
                aligned=cap["reference_alignment"]
                file=out/aligned["csv"]
                self.assertEqual(digest(file),aligned["csv_sha256"])
                with file.open() as f:
                    rows=list(csv.DictReader(f))
                self.assertEqual(len(rows),2010)
                self.assertEqual(rows[0]["frame"],"40000")
                self.assertAlmostEqual(float(rows[0]["reference_v"]),2.5+.0001*float(rows[0]["time_s"]))
            directions=run["crosstalk"]["1000"]
            self.assertEqual(directions["A_to_B"]["status"],"resolved")
            self.assertEqual(directions["B_to_A"]["status"],"upper_bound")
            for solver in ("ngspice","ltspice"):
                self.assertIsNotNone(directions["A_to_B"]["solvers"][solver]["measured_minus_combined_db"])
                self.assertIsNone(directions["B_to_A"]["solvers"][solver]["measured_minus_combined_db"])
        (self.session/"captures/onboard/common/adc.csv").unlink()
        with self.assertRaises(IncompleteKit):
            import_session(self.kit)
        archived, = (self.kit / "results").iterdir()
        self.assertTrue(archived.samefile(out))
        replay=analyze_sar_bench(out/"pair.json",self.kit/"models")
        self.assertEqual(report["timing_1khz"],replay["timing_1khz"])
        self.acquire()
        with redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(main(["board","bench-import",str(self.kit),"--json"]),0)
        self.assertNotEqual(result["result_dir"], json.loads(stdout.getvalue())["result_dir"])
        self.assertEqual(read(out/"report.json"), report)

    def test_missing_calibration_unconfirmed_trim_and_changed_native_evidence(self):
        self.prepare()
        self.acquire()
        setup=read(self.session/"setup.json")
        setup.update(calibration=None,fitted_trim_ohm={"R6":None,"R7":None})
        save_json(self.session/"setup.json",setup)
        r=import_session(self.kit)
        self.assertEqual(r["timing_1khz"]["board_verdict"],"inconclusive")
        d=read(Path(r["report"]))["configurations"]["onboard"]["crosstalk"]["1000"]["A_to_B"]
        self.assertEqual(d["comparison"],"unconfirmed_nominal_filter_population")
        self.assertIsNone(d["solvers"]["ngspice"]["measured_minus_combined_db"])
        setup["fitted_trim_ohm"]["R6"]=280
        save_json(self.session/"setup.json",setup)
        r=import_session(self.kit)
        d=read(Path(r["report"]))["configurations"]["j4"]["crosstalk"]["1000"]["A_to_B"]
        self.assertEqual(d["comparison"],"different_filter_population")
        (self.kit/"models/j4/solver-comparison/comparison.json").write_text("replacement fixture", encoding="ascii")
        with self.assertRaisesRegex(ValueError, "model differs"):
            import_session(self.kit)
        self.assertEqual(len(list((self.kit/"results").iterdir())),2)
