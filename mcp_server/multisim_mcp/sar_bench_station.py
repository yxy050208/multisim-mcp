"""Initialize and import the ten captures from a portable AD7866 bench station."""
import argparse
import csv
from datetime import datetime, timezone
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

from .board_revisions import digest, save_json
from .sar_bench import analyze_sar_bench
from .sar_bench_capture import field_text, finite, read_json
from .sar_reference import SHUNTS


ROLES = {
    "common": ("分配器线 1", "分配器线 2"),
    "common_swapped": ("分配器线 2", "分配器线 1"),
    "drive_a": ("1 kHz 正弦", "1.25 V 安静端"),
    "drive_b": ("1.25 V 安静端", "1 kHz 正弦"),
    "quiet": ("1.25 V 安静端", "1.25 V 安静端"),
}
ADC_FILES = {"ad7866_words": "adc.csv", "adc12_codes": "adc.csv",
             "ad7866_vcd": "logic.vcd", "ad7866_digital_csv": "logic.csv"}
KIT_TYPE = "ad7866-reference-bench"


def kit_config(root):
    if root.is_file() and root.suffix.lower() == ".zip":
        raise ValueError("请先解压 ZIP，再打开解压目录中的台架任务")
    config, _ = read_json(root/"kit.json")
    if config.get("kind") != KIT_TYPE or config.get("version") != 1:
        raise ValueError("Expected a version 1 AD7866 reference bench kit")
    return config


def model_identity(model):
    return {**{k: model[k] for k in ("board_sha256", "assembly_sha256", "netlist_sha256",
                                      "board_report_sha256", "measurements_sha256", "reference_assembly_sha256")},
            "comparison_sha256": model["dual_solver"]["comparison_sha256"]}


def initialize_session(root, board_id):
    root = Path(root).resolve()
    config = kit_config(root)
    serial = field_text({"board_id": board_id}, "board_id")
    if len(serial) > 128 or not serial.isprintable():
        raise ValueError("Use a printable board ID of at most 128 characters")
    if config["evidence_kind"] == "project_board" and config["assembly_board_id"] not in (None, serial):
        raise ValueError("板号与两份仿真的选配装配记录不一致")
    if (root/"session").exists():
        raise FileExistsError(f"已有采集任务，请保留 session 原件或解压一份新包：{root/'session'}")
    plan = {"board_id": serial, "evidence_kind": config["evidence_kind"], "frequency_hz": 1000, "configurations": {}}
    setup = {"board_id": serial, "source": None, "instrument": None, "sample_rate_hz": 20000,
             "probe": {"instrument": None, "bandwidth": None, "clock_reference": None,
                       "max_gap_s": None, "alignment_uncertainty_s": None},
             "calibration": None, "fitted_trim_ohm": {"R6": None, "R7": None}, "configurations": {}}
    checklist = [f"# {serial} · AD7866 实板采集清单" if config["evidence_kind"] == "project_board"
                 else f"# {serial} · AD7866 流程对照清单",
                 "", "每组重新布置激励、启动一次共同触发，将这一组的两个文件放入对应目录。先填写 setup.json。",
                 "", f"仿真滤波器装配 {config['population']}，R6 为 {config['trim_ohm']['R6']} Ω，"
                 f"R7 为 {config['trim_ohm']['R7']} Ω。按实物装配填写 setup.json 中的 fitted_trim_ohm。",
                 "", "| 完成 | JP1 | 采集组 | J2 / A | J3 / B | ADC 与 C11 文件 |",
                 "| --- | --- | --- | --- | --- | --- |"]
    with TemporaryDirectory(dir=root) as tmp:
        stage = Path(tmp)/"session"
        stage.mkdir()
        for mode, shunt in SHUNTS.items():
            setup["configurations"][mode] = {"reference_source": mode, "captured_at": None, "temperature_c": None}
            slots = []
            for role, (a, b) in ROLES.items():
                folder = Path("captures")/mode/role
                (stage/folder).mkdir(parents=True)
                adc = (folder/ADC_FILES[config["adc_format"]]).as_posix()
                c11 = (folder/"c11.csv").as_posix()
                slots.append({"board_id": serial, "reference_source": mode, "role": role, "timeline_id": f"{mode}/{role}", "adc": adc, "c11": c11})
                checklist.append(f"| □ | {mode} {shunt} | {role} | {a} | {b} | `{adc}` · `{c11}` |")
            plan["configurations"][mode] = slots
        save_json(stage/"plan.json", plan)
        save_json(stage/"setup.json", setup)
        (stage/"CHECKLIST.md").write_text("\n".join(checklist)+"\n", encoding="utf-8")
        stage.rename(root/"session")
    return {"status": "awaiting_captures", "board_id": serial, "groups": 10,
            "session": str(root/"session"), "checklist": str(root/"session/CHECKLIST.md")}


def _capture_file(session, value):
    if not isinstance(value, str) or not value.strip() or Path(value).is_absolute():
        raise ValueError("Capture filenames in plan.json must be relative to session")
    path = (session/value).resolve()
    if not path.is_relative_to((session/"captures").resolve()):
        raise ValueError(f"Expected a file under session/captures: {value}")
    return path


class IncompleteKit(ValueError):
    def __init__(self, files, fields):
        self.details = {"missing_files": files, "missing_fields": fields}
        messages = []
        if files:
            messages.append(f"待放入 {len(files)} 个原始文件（相对于 session）\n  " + "\n  ".join(files))
        if fields:
            messages.append("待填 setup.json 字段\n  " + "\n  ".join(fields))
        super().__init__("\n".join(messages))


def _check_inputs(session, config, plan, setup):
    serial = field_text(plan, "board_id")
    if field_text(setup, "board_id") != serial:
        raise ValueError("setup.json 与采集清单的板号不同")
    if (plan.get("evidence_kind") != config["evidence_kind"] or plan.get("frequency_hz") != 1000 or
            (config["evidence_kind"] == "project_board" and config["assembly_board_id"] not in (None, serial))):
        raise ValueError("Board identity, evidence kind or stimulus differs from the kit")
    for data in (plan, setup):
        if not isinstance(data.get("configurations"), dict) or data["configurations"].keys() != SHUNTS.keys():
            raise ValueError("Provide both onboard and j4 configurations")
    missing_fields, missing_files = [], []
    def required(record, key, prefix="", numeric=False):
        if record.get(key) is None or record.get(key) == "":
            missing_fields.append(prefix+key)
        elif numeric:
            finite(record[key], prefix+key)
        else:
            field_text(record, key)
    required(setup, "source")
    required(setup, "instrument")
    required(setup, "sample_rate_hz", numeric=True)
    probe = setup.get("probe")
    if not isinstance(probe, dict):
        raise ValueError("setup.json needs probe settings")
    for key in ("instrument", "bandwidth", "clock_reference", "max_gap_s", "alignment_uncertainty_s"):
        required(probe, key, "probe.", numeric=key.endswith("_s"))
    for mode in SHUNTS:
        settings = setup["configurations"][mode]
        if not isinstance(settings, dict) or settings.get("reference_source") != mode:
            raise ValueError(f"Expected capture settings for JP1 {mode}")
        required(settings, "captured_at", mode+".")
        if settings.get("captured_at"):
            try:
                datetime.fromisoformat(settings["captured_at"].replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError(f"{mode}.captured_at must be an ISO 8601 capture time") from exc
        required(settings, "temperature_c", mode+".", numeric=True)
        slots = plan["configurations"][mode]
        if (not isinstance(slots, list) or len(slots) != len(ROLES) or not all(isinstance(s, dict) for s in slots)
                or {field_text(s, "role") for s in slots} != ROLES.keys()):
            raise ValueError(f"{mode} requires each of the five distinct 1 kHz stimulus groups")
        for slot in slots:
            if slot.get("board_id") != serial or slot.get("reference_source") != mode:
                raise ValueError(f"{mode}/{slot['role']} has a different board ID or JP1 setting")
            field_text(slot, "timeline_id")
            for key in ("adc", "c11"):
                path = _capture_file(session, slot.get(key))
                if not path.is_file() or path.stat().st_size == 0:
                    missing_files.append(slot[key])
    if missing_files or missing_fields:
        raise IncompleteKit(missing_files, missing_fields)


def _snapshot(session, stage, mode, plan, setup, config):
    settings = setup["configurations"][mode]
    identity = {"board_id": plan["board_id"], "reference_source": mode}
    run = {"schema_version": 2, **identity, "evidence_kind": config["evidence_kind"],
           "board_sha256": config["models"][mode]["board_sha256"], "instrument": setup["instrument"],
           "source": setup["source"], "captured_at": settings["captured_at"], "temperature_c": settings["temperature_c"],
           "sample_rate_hz": setup["sample_rate_hz"], "calibration": setup.get("calibration"),
           "captures": [], "reference_traces": []}
    if config["evidence_kind"] == "project_board":
        run["fitted_trim_ohm"] = setup.get("fitted_trim_ohm", {"R6": None, "R7": None})
    for slot in plan["configurations"][mode]:
        role = slot["role"]
        clock = {**identity, "timeline_id": slot["timeline_id"]}
        folder = stage/"raw"/mode/role
        folder.mkdir(parents=True)
        def archive(key, name):
            dest = folder/name
            source = _capture_file(session, slot[key])
            before = source.stat()
            shutil.copyfile(source, dest)
            after = source.stat()
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise ValueError(f"采集文件仍在变化，请在导出完成后重试：{source}")
            return {"file": dest.relative_to(stage).as_posix(), "sha256": digest(dest)}
        run["captures"].append({**clock, **archive("adc", ADC_FILES[config["adc_format"]]), "role": role,
                                "format": config["adc_format"], "frequency_hz": 1000})
        probe = setup["probe"]
        run["reference_traces"].append({**clock, **archive("c11", "c11.csv"),
                  **{k: probe[k] for k in ("instrument", "bandwidth", "clock_reference", "max_gap_s", "alignment_uncertainty_s")},
                  "point": "C11", "pins": ["C11.1", "C11.2"], "coupling": "dc", "nominal_v": 2.5})
    save_json(stage/(mode+".json"), run)


def _export_aligned(stage, report):
    for mode, run in report["configurations"].items():
        folder = stage/"aligned"/mode
        folder.mkdir(parents=True)
        for cap in run["captures"]:
            alignment = cap["reference_alignment"]
            out = folder/(cap["role"]+".csv")
            with out.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream, lineterminator="\n")
                writer.writerow(alignment["columns"])
                writer.writerows(alignment.pop("rows"))
            alignment["csv"] = out.relative_to(stage).as_posix()
            alignment["csv_sha256"] = digest(out)


def summary_text(report):
    reasons = {"guarded_interval": "已计入误差界", "common_capture_reference_outside_spec": "共模采集的 C11 超出规定范围",
               "outside_nominal_frequency_or_pair_rate": "激励频率或帧率偏离规定条件",
               "need_both_cable_orientations_and_calibration": "缺少线缆互换记录或夹具校准"}
    labels = {"pass": "通过", "fail": "超限", "inconclusive": "待定", "not_measured": "实板待测"}
    comparison = {"off_frequency": "频率有别", "different_source": "外部或数字对照",
                  "different_reference_or_temperature": "基准或温度有别", "observed_reference_outside_spec": "实测基准超限",
                  "unconfirmed_nominal_filter_population": "待核对 R6/R7", "different_filter_population": "R6/R7 装配有别"}
    verdict = report["timing_1khz"]["board_verdict"]
    lines = [f"# {report['board_id']} · 1 kHz 台架复测", "",
             f"证据类型 `{report['evidence_kind']}`。两种 JP1 配置的整板 125 ns 判定为 **{labels[verdict]}**（{verdict}）。",
             "", "| 配置 | B 相对 A 的时差 | 绝对时差区间 | 判定 | 同帧 C11 范围 |",
             "| --- | ---: | ---: | --- | ---: |"]
    for mode, run in report["configurations"].items():
        timing = run["timing_1khz"]
        bounds = timing["absolute_interval_ns"]
        interval = f"{bounds[0]:.3f}–{bounds[1]:.3f} ns" if bounds is not None else "待定"
        delay = timing["b_minus_a_ns"]
        signed = f"{delay:+.3f} ns" if delay is not None else "待定"
        voltages = [cap["reference_alignment"]["reference_at_frames_v"] for cap in run["captures"]]
        low, high = min(v["min"] for v in voltages), max(v["max"] for v in voltages)
        lines.append(f"| {mode} | {signed} | {interval} | {labels[timing['board_verdict']]}（{reasons.get(timing['reason'], timing['reason'])}） | {low:.6f}–{high:.6f} V |")
    lines.extend(["", "| 配置 | 方向 | 采集值或上限 | 分辨限 | ngspice | LTspice | 实测减 ng / LT |",
                  "| --- | --- | ---: | ---: | ---: | ---: | ---: |"])
    for mode, run in report["configurations"].items():
        for direction, row in run["crosstalk"]["1000"].items():
            measured = row["measured_db"]
            observed = f"{measured:.2f} dB" if measured is not None else f"≤ {row['upper_bound_db']:.2f} dB"
            ng, lt = (row["solvers"][e] for e in ("ngspice", "ltspice"))
            deltas = [s["measured_minus_combined_db"] for s in (ng, lt)]
            diff = (" / ".join(f"{x:+.2f}" for x in deltas)+" dB" if all(x is not None for x in deltas)
                    else ("—" if row["status"] == "upper_bound" else comparison.get(row["comparison"], row["comparison"])))
            lines.append(f"| {mode} | {direction.replace('_to_', '→')} | {observed} | {row['resolution_db']:.2f} dB | "
                         f"{ng['combined_db']:.2f} dB | {lt['combined_db']:.2f} dB | {diff} |")
    trim = report["bench_kit"]["model_trim_ohm"]
    lines.extend(["", f"仿真装配取 R6 = {trim['R6']} Ω、R7 = {trim['R7']} Ω。"
                  "求解器列包含输入通道和共享基准两条路径。低于分辨限时给出上限。"
                  "每组的 C11 电压与两路同帧码值在 aligned 目录，原件在 raw 目录。", ""])
    return "\n".join(lines)


def import_session(directory):
    root = Path(directory).resolve()
    config = kit_config(root)
    session = root/"session"
    if not session.is_dir():
        raise ValueError("请先启动包内的 bench.py 或 start.cmd，录入这块板的实际板号")
    plan, _ = read_json(session/"plan.json")
    setup, _ = read_json(session/"setup.json")
    _check_inputs(session, config, plan, setup)
    runs = root/"results"
    runs.mkdir(exist_ok=True)
    destination = runs/(datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")+"-"+uuid4().hex[:12])
    with TemporaryDirectory(dir=runs) as tmp:
        stage = Path(tmp)/"run"
        stage.mkdir()
        save_json(stage/"plan.json", plan)
        save_json(stage/"setup.json", setup)
        save_json(stage/"kit.json", config)
        for mode in SHUNTS:
            _snapshot(session, stage, mode, plan, setup, config)
        pair = {"schema_version": 2, "board_id": plan["board_id"], "evidence_kind": config["evidence_kind"],
                "configurations": {m: {"manifest": m+".json", "simulation": m} for m in SHUNTS}}
        save_json(stage/"pair.json", pair)
        report = analyze_sar_bench(stage/"pair.json", root/"models", include_aligned_frames=True)
        for mode, run in report["configurations"].items():
            if model_identity(run["simulation"]) != config["models"][mode]:
                raise ValueError(f"{mode} native model differs from the model selected when packing this kit")
        report["bench_kit"] = {"version": config["version"], "model_population": config["population"],
                               "model_trim_ohm": config["trim_ohm"], "adc_format": config["adc_format"]}
        _export_aligned(stage, report)
        save_json(stage/"report.json", report)
        (stage/"SUMMARY.md").write_text(summary_text(report), encoding="utf-8")
        stage.rename(destination)
    return {"status": "imported", "board_id": plan["board_id"], "evidence_kind": config["evidence_kind"],
            "timing_1khz": report["timing_1khz"], "result_dir": str(destination),
            "summary": str(destination/"SUMMARY.md"), "report": str(destination/"report.json")}


def station_main(root, argv=None):
    parser = argparse.ArgumentParser(description="初始化板号或导入已采齐的十组 ADC 与 C11 数据")
    parser.add_argument("--board-id", help="首次使用时输入实物板号")
    args = parser.parse_args(argv)
    try:
        if not (root/"session").exists():
            serial = args.board_id or input("输入实物板号，然后按回车：")
            result = initialize_session(root, serial)
            print("已生成十组采集清单。", result["checklist"], "\n填写 session/setup.json，采完后再次运行本程序。")
            return 0
        if args.board_id is not None:
            if field_text(read_json(root/"session/plan.json")[0], "board_id") != args.board_id.strip():
                raise ValueError("此包已有另一个板号的任务。请为新板解压一份新包。")
        result = import_session(root)
        print(Path(result["summary"]).read_text(encoding="utf-8"))
        print(result["result_dir"])
        return 0 if result["timing_1khz"]["board_verdict"] == "pass" else 1
    except (OSError, ValueError, KeyError, EOFError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
