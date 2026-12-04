"""Generate alternating and simultaneous single-ended SAR acquisition boards."""
from dataclasses import replace
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unicodedata

from .analog_board_checks import verify_board
from .board_assets import DUAL_FILES, PROTECTED_FILES, SIMULTANEOUS_FILES, copy_project
from .board_revisions import digest, kicad_environment, save_json
from .bridge_hardware import Part
from .kicad_backend import resolve_kicad_cli
from .kicad_records import replace_values
from .sar_reference import PIN_FUNCTIONS, parse_reference, reference_assembly
from .sar_filter_matching import NOMINAL_TRIM, PHASE_LIMIT_NS, assembly, verify_filter_bom


PINS = {"U1": ("OUTA", "-INA", "+INA", "V-", "+INB", "-INB", "OUTB", "V+"),
        "U2": ("~{CS}/SHDN", "CH0", "CH1", "VSS", "DIN", "DOUT", "CLK", "VDD/VREF")}
SIMULTANEOUS_PINS = {"U1": PINS["U1"],
                     "U2": ("REF_SELECT", "DCAPB", "AGND", "VB2", "VB1", "VA2", "VA1", "AGND", "DCAPA", "VREF",
                            "RANGE", "AVDD", "DVDD", "DGND", "DOUTA", "DOUTB", "VDRIVE", "SCLK", "~{CS}", "A0")}
ADC_CLOCK_HZ = 20_000_000
PAIR_RATE_HZ = 20_000
APERTURE_BUDGET_PS = 1000
SIMULTANEOUS = r"同步|同时|\b(?:simultaneous(?:ly)?|synchronous)\b"
CHANNELS = r"双通道|两通道|两路|双路|2\s*(?:路|通道)|(?:dual|two|2)[ -]channels?\b"


def is_dual_request(description):
    text = unicodedata.normalize("NFKC", description).casefold()
    return bool(re.search(CHANNELS, text) and re.search(r"采集|采样|轮询|adc|sar|mcp3202|ad7866|acquisition|sampling|sample", text))


def requirements(description):
    text = unicodedata.normalize("NFKC", description).casefold()
    if not is_dual_request(text):
        raise ValueError("Specify a dual-channel acquisition board")
    text, source = parse_reference(text)
    text = re.sub(CHANNELS, " ", text)
    simultaneous = re.search(SIMULTANEOUS, text) is not None or "ad7866bruz" in text
    if source and not simultaneous:
        raise ValueError("Selectable buffered reference requires a simultaneous AD7866 board")
    if simultaneous:
        text = re.sub(SIMULTANEOUS, " ", text)
        adc = "ad7866bruz"
    else:
        text = re.sub(r"交替|轮询|\b(?:alternating|polling)\b", " ", text)
        adc = "mcp3202-bi/sn"
    text = re.sub(rf"(?<![a-z0-9])(?:opa2192id|{adc})(?![a-z0-9])", " ", text)
    text = re.sub(r"12\s*位|串行|单端|采集|采样|电压|传感器|信号|电路板|电路|板|生成|设计|一块|使用|采用|运放|请|和|的|与|用", " ", text)
    text = re.sub(r"\b(?:12[- ]?bit|sar|adc|spi|analog|voltage|sensor|single[- ]ended|acquisition|sampling|sample|board|with|using|generate|design|a|and)\b", " ", text)
    if re.sub(r"[\s,，。.;、+]+", "", text):
        raise ValueError(f"Unsupported dual-channel requirement: {text.strip()}")
    if simultaneous:
        reference = ({"reference_source": source, "buffered_reference_v": 2.5, "input_protection": "BAS70-04"}
                     if source else {"external_reference_v": 2.5})
        return {"family": "simultaneous-sar", "channels": 2, "mode": "simultaneous single-ended",
                "opamp": "OPA2192ID", "adc": "AD7866BRUZ", "rails_v": [5., 3.3], **reference,
                "input_range_v": [0., 2.5], "clock_hz": ADC_CLOCK_HZ, "clocks_per_pair": 16,
                "per_channel_sps": PAIR_RATE_HZ, "pairs_per_second": PAIR_RATE_HZ, "trigger": "falling CS",
                "aperture_matching_spec_ps": 200, "board_aperture_budget_ps": APERTURE_BUDGET_PS,
                "selected_filter_phase_limit_ns_at_1khz": PHASE_LIMIT_NS}
    return {"family": "dual-sar", "channels": 2, "mode": "alternating single-ended",
            "opamp": "OPA2192ID", "adc": "MCP3202-BI/SN", "rails_v": [5.0, 3.3],
            "input_range_v": [0.25, 3.05], "clock_hz": 500000, "total_frame_rate_hz": 20000,
            "per_channel_sps": 10000, "acquisition_us": 3.0, "sampling_error_limit_lsb": 0.5}


def reference_root(family="dual-sar", protected=False):
    bundle, folder = {"dual-sar": ("dual_reference", "dual-acquisition"),
                      "simultaneous-sar": ("simultaneous_reference", "simultaneous-acquisition")}[family]
    local = Path(__file__).resolve().parent / bundle
    root = local if local.is_dir() else Path(__file__).resolve().parents[2] / "examples" / folder
    return root / "protected" if protected else root


def expected_parts(family="dual-sar", protected=False):
    source = json.loads((reference_root(family, protected)/"design.json").read_text(encoding="utf-8"))
    return {c["refdes"]: Part(c.get("value", c.get("model")), tuple(c["nodes"]), c["annotations"]["footprint"])
            for c in source["components"]}


def generate_dual(description, output_dir, engine_version, model, filter_measurements=None, compare_solvers=False):
    spec = requirements(description)
    family = spec["family"]
    simultaneous = family == "simultaneous-sar"
    source = spec.get("reference_source")
    if compare_solvers and not (source and output_dir is not None and model is not None):
        raise ValueError("Solver comparison requires a protected simultaneous board, output directory and OPAx192 model")
    if filter_measurements is not None and not simultaneous:
        raise ValueError("Filter measurements apply to the simultaneous SAR board")
    assembly_record = assembly(filter_measurements) if simultaneous else None
    input_filter = "9.76k + selected E96 trim / 10nF per channel" if simultaneous else "1k / 100nF per channel"
    result = {"schema_version": 1, "success": True, "description": description, "status": "planned",
              "plan": {"requirements": spec, "feasible": 1,
                       "candidates": [{"input_filter": input_filter, "adc_drive": "47 ohm / 1nF per channel"}]}}
    if simultaneous:
        result["plan"]["filter_assembly"] = assembly_record
    if source:
        result["plan"]["candidates"][0]["input_filter"] = "1.10k / BAS70-04 / selected trim + 8.66k / 10nF per channel"
        assembly_record.pop("base_part_number")
        assembly_record["base_parts"] = {"R1": "ERA6AEB8661V", "R2": "ERA6AEB8661V",
                                         "R8": "ERA6AEB1101V", "R9": "ERA6AEB1101V"}
        assembly_record["base_measurement"] = "Measure the unpowered fixed series pair separately from the clamp and trim"
        result["plan"]["reference_assembly"] = reference_assembly(source)
    if output_dir is None:
        return result
    stem = family.replace("-", "_")
    files, pins = (SIMULTANEOUS_FILES, SIMULTANEOUS_PINS) if simultaneous else (DUAL_FILES, PINS)
    if source:
        files, pins = PROTECTED_FILES, {**SIMULTANEOUS_PINS, **PIN_FUNCTIONS}
    dest = Path(output_dir).resolve()
    if dest.exists():
        raise FileExistsError(dest)
    cli, version = resolve_kicad_cli(engine_version)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent, prefix=".dual-sar-") as tmp:
        work = Path(tmp)
        stage = work/"result"
        project = stage/"project"
        copy_project(reference_root(family, bool(source))/"project", project, files)
        sch, pcb = project/f"{stem}.kicad_sch", project/f"{stem}.kicad_pcb"
        parts = expected_parts(family, bool(source))
        if simultaneous:
            edits = {}
            for label, ref in assembly_record["trim_positions"].items():
                value = str(assembly_record["channels"][label]["trim_ohm"])
                if value != str(NOMINAL_TRIM):
                    edits[ref] = (str(NOMINAL_TRIM), value)
                    parts[ref] = replace(parts[ref], value=value)
            if source:
                ref_record = result["plan"]["reference_assembly"]
                if source == "j4":
                    edits["JP1"] = (parts["JP1"].value, ref_record["shunt"])
                    parts["JP1"] = replace(parts["JP1"], value=ref_record["shunt"])
                save_json(stage/"reference-assembly.json", ref_record)
            if edits:
                for path in (sch, pcb):
                    updated = replace_values(path.read_text(encoding="utf-8"), path.suffix[1:], edits)
                    path.write_text(updated, encoding="utf-8", newline="\n")
            save_json(stage/"filter-assembly.json", assembly_record)
        physical = verify_board(cli, kicad_environment(work, version), stage, sch, pcb, parts, pins)
        if simultaneous:
            verify_filter_bom(stage/"netlist.xml", assembly_record)
        verified = {"kicad_version": version, "erc": "passed", "drc": "passed", "schematic_parity": "passed",
                    "physical": physical, "board_sha256": digest(pcb), "analog": "not-run"}
        if model is not None:
            if simultaneous:
                from .simultaneous_sampling import simulate
            else:
                from .dual_sampling import simulate
            from .ngspice_backend import resolve_ngspice_executable

            args = (stage/"netlist.xml", stage/"analog", Path(model), str(resolve_ngspice_executable()))
            metrics = simulate(*args, expected=parts, assembly_record=assembly_record) if simultaneous else simulate(*args)
            verified.update(analog="passed", measurements="analog/measurements.json", acquisition=metrics["summary"])
        if compare_solvers:
            from .sar_reference_validation import compare_native
            compare_native(stage/"netlist.xml", parts, Path(model), stage/"solver-comparison", assembly_record)
            verified["solver_comparison"] = "solver-comparison/comparison.json"
        (project/f"{stem}.kicad_prl").unlink(missing_ok=True)
        result.update(status="generated", output_dir=str(dest), project=f"project/{stem}.kicad_pro", verification=verified)
        save_json(stage/"board-report.json", result)
        stage.rename(dest)
    return result
