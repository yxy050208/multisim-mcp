"""Command-line access to board design and engineering change review."""
import json
from pathlib import Path
import subprocess
import sys
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from .cli_common import _cli_error


def register_parser(subparsers):
    board = subparsers.add_parser("board", help="generate a board or review BOM and pad changes")
    commands = board.add_subparsers(dest="board_action", required=True)
    design = commands.add_parser("design", help="plan or generate an editable board from requirements")
    design.add_argument("description")
    design.add_argument("--output", help="new directory for the project and native verification reports")
    design.add_argument("--opamp-model", help="TI OPAx192 library for bridge or dual-channel acquisition simulation")
    design.add_argument("--compare-solvers", action="store_true", help="Compare protected reference load steps and crosstalk in ngspice and LTspice")
    design.add_argument("--filter-measurements", type=Path, help="JSON measurements for populating R6 and R7 on the simultaneous SAR board")
    design.add_argument("--digital-timing", action="store_true", help="simulate the digital board using Icarus Verilog")
    capture = commands.add_parser("capture-lceda", help="export an open LCEDA Pro 4.1.105 revision and its native rule results")
    capture.add_argument("--session", required=True)
    capture.add_argument("--pcb", help="native PCB document UUID for a multi-layout project")
    capture.add_argument("--output", required=True, type=Path)
    capture.add_argument("--json", dest="json_command", action="store_true")
    fabrication = commands.add_parser("review-fabrication", help="review a single LCEDA Pro board's manufactured copper and native DRC")
    fabrication.add_argument("project", type=Path)
    fabrication.add_argument("artwork", type=Path, help="original one-click Gerber ZIP with flying-probe data")
    fabrication.add_argument("--contract", required=True, type=Path, help="JSON with rails and physical source pins")
    fabrication.add_argument("--drc", type=Path, help="original native DRC capture or hash-bound release readback")
    fabrication.add_argument("--drc-release", type=Path, help="publisher release index binding the raw native DRC, project and Gerber")
    fabrication.add_argument("--pcb", help="PCB document UUID for multi-layout designs")
    fabrication.add_argument("--output", required=True, type=Path)
    erc = commands.add_parser("import-lceda-erc", help="locate an original LCEDA Pro strict schematic report")
    drc = commands.add_parser("import-lceda-drc", help="locate an original LCEDA Pro PCB report")
    for parser, kind in ((erc, "erc"), (drc, "drc")):
        parser.add_argument("project", help="V3 project archive or exported project reference JSON")
        parser.add_argument("manifest", help=f"lceda-pro-{kind}-source-v1 manifest for the original report")
        parser.add_argument("--pcb", help="expected PCB document UUID")
        parser.add_argument("--output", required=True, type=Path, help="new directory for the original and its locations")
    compare = commands.add_parser("compare", help="compare two board files and check candidate pad/BOM assertions")
    compare.add_argument("baseline")
    compare.add_argument("candidate")
    compare.add_argument("--output", required=True)
    compare.add_argument("--contract", type=Path, help="JSON file with components and/or pins to assert")
    compare.add_argument("--review", type=Path, help="review JSON for rules, layout, cut continuity or simulation, or scope=erc/drc for native reports")
    for side in ("baseline", "candidate"):
        compare.add_argument(f"--{side}-project-root", type=Path,
                             help=f"root containing the {side} KiCad PCB, shared sheets and local libraries")
    compare.add_argument("--fail-on-change", action="store_true", help="exit 1 for detected changes in the review")
    bench = commands.add_parser("bench", help="import same-frame AD7866 captures and compare with a simulated board")
    bench.add_argument("manifest", type=Path, help="capture manifest JSON")
    bench.add_argument("--simulation", required=True, type=Path, help="generated simultaneous SAR project directory")
    bench.add_argument("--include-aligned-frames", action="store_true", help="include each ADC frame and its reference voltage (schema 2)")
    bench.add_argument("--output", type=Path, help="new JSON report file")
    bench.add_argument("--require-pass", action="store_true", help="require a guarded physical-board timing pass")
    bench.add_argument("--json", dest="json_command", action="store_true", help="emit structured JSON")
    kit = commands.add_parser("bench-kit", help="pack an offline ten-capture onboard/J4 bench station")
    kit.add_argument("--output", required=True, type=Path, help="new field kit directory or .zip archive")
    kit.add_argument("--onboard-simulation", required=True, type=Path)
    kit.add_argument("--j4-simulation", required=True, type=Path)
    kit.add_argument("--board-id", help="physical serial, or enter it at first launch")
    kit.add_argument("--adc-format", default="ad7866_words",
                     choices=("ad7866_words", "adc12_codes", "ad7866_vcd", "ad7866_digital_csv"))
    kit.add_argument("--evidence-kind", choices=("project_board", "public_capture", "synthetic"), default="project_board")
    importer = commands.add_parser("bench-import", help="import all ten captures from a prepared field kit")
    importer.add_argument("directory", type=Path)
    for command in (kit, importer):
        command.add_argument("--json", dest="json_command", action="store_true", help="emit structured JSON")
    for command in (design, compare, erc, drc, fabrication):
        command.add_argument("--engine-version", help="exact EDA engine version for this operation")
        command.add_argument("--json", dest="json_command", action="store_true", help="emit structured JSON")


def _quality_summary(quality):
    lines = []
    for capture in quality["adc_captures"]:
        for lane, row in capture["channels"].items():
            label = f"{capture['role']} {lane}"
            if capture["kind"] == "dc_noise":
                lines.append(f"{label} RMS {row['ac_rms_counts']:.4g} counts, {row['peak_to_peak_counts']} counts peak to peak")
            elif row["enob_bits"] is not None:
                lines.append(f"{label} SINAD {row['sinad_db']:.2f} dB, ENOB {row['enob_bits']:.3f} bits")
            else:
                lines.append(f"{label} ENOB unavailable ({row['status']})")
    for row in quality["reference_traces"]:
        lines.append(f"{row['point']} ({row['coupling'].upper()}) AC RMS {row['ac_rms_v']:.5g} V, "
                     f"{row['peak_to_peak_v']:.5g} V peak to peak")
    return lines


def _reference_bench_summary(run):
    mode = run["reference_source"]
    lines = []
    timing = run["timing_1khz"]
    if timing["absolute_interval_ns"] is not None:
        lo, hi = timing["absolute_interval_ns"]
        lines.append(f"{mode} 1 kHz |B-A| [{lo:.3g}, {hi:.3g}] ns, limit {timing['limit_ns']:g} ns, "
                     f"interval {timing['interval_verdict']}, board {timing['board_verdict']}")
    for freq, directions in run["crosstalk"].items():
        for name, row in directions.items():
            if row["status"] == "resolved":
                observed = f"{row['measured_db']:.2f} dB"
            elif row["status"] == "upper_bound":
                observed = f"<= {row['upper_bound_db']:.2f} dB"
            else:
                observed = row["status"]
            engines = row["solvers"]
            lines.append(f"{mode} {freq} Hz {name} {observed}, "
                         f"ngspice {engines['ngspice']['combined_db']:.2f} dB, "
                         f"LTspice {engines['ltspice']['combined_db']:.2f} dB (combined model)")
    return lines


def run(args, json_output):
    try:
        if args.board_action == "design":
            from .functional_board import generate_board

            readings = None
            if args.filter_measurements is not None:
                readings = json.loads(args.filter_measurements.read_text(encoding="utf-8-sig"))
                if not isinstance(readings, dict):
                    raise ValueError("Filter measurements must be a JSON object")
            report = generate_board(args.description, args.output, args.engine_version, args.opamp_model,
                                    args.digital_timing, filter_measurements=readings, compare_solvers=args.compare_solvers)
            passed = report["success"]
            summary = report["status"]
        elif args.board_action == "capture-lceda":
            from .lceda_rules import capture

            report = capture(args.session, args.output, args.pcb)
            passed, summary = True, report["rules"]
        elif args.board_action == "import-lceda-erc":
            from .lceda_erc import import_report

            report = import_report(args.project, args.manifest, args.output, args.pcb, args.engine_version)
            passed = True
            summary = f"Imported {len(report['erc'])} native ERC findings (strict pass: {report['strict_pass']})"
        elif args.board_action == "review-fabrication":
            from .lceda_fabrication import review_fabrication

            contract = json.loads(args.contract.read_text(encoding="utf-8-sig"))
            if not isinstance(contract, dict) or set(contract) != {"rails"}:
                raise ValueError("The fabrication contract must contain rails")
            report = review_fabrication(args.project, args.artwork, contract["rails"], args.output,
                                        drc=args.drc, drc_release=args.drc_release, pcb_id=args.pcb, engine_version=args.engine_version)
            passed = report["status"] == "pass"
            summary = "\n".join([f"Fabrication review {report['status']} ({report['comparison']})",
                                 *(f"{r['net']}: {r['status']}, {r['isolation']}" for r in report["rails"]),
                                 *(i["reason"] + (" " + ", ".join(i["missing"]) if i.get("missing") else "")
                                   for i in report["issues"])])
        elif args.board_action == "import-lceda-drc":
            from .lceda_drc import import_drc
            from .lceda_erc import import_report

            report = import_report(args.project, args.manifest, args.output, args.pcb, args.engine_version, importer=import_drc)
            passed = report["drc"] is not None
            summary = f"{report['scope']}: {len(report['drc'])} findings" if passed else "Native PCB check incomplete"
        elif args.board_action == "bench-kit":
            from .sar_bench_kit import create_bench_kit

            report = create_bench_kit(args.output, args.onboard_simulation, args.j4_simulation, args.board_id,
                                      adc_format=args.adc_format, evidence_kind=args.evidence_kind)
            passed, summary = True, report["status"]
        elif args.board_action == "bench-import":
            from .sar_bench_station import import_session

            report = import_session(args.directory)
            passed = report["timing_1khz"]["board_verdict"] == "pass"
            summary = Path(report["summary"]).read_text(encoding="utf-8")+"\n"+report["result_dir"]
        elif args.board_action == "bench":
            from .sar_bench import analyze_sar_bench

            report = analyze_sar_bench(args.manifest, args.simulation, args.output, include_aligned_frames=args.include_aligned_frames)
            verdict = report["timing_1khz"]["board_verdict"]
            quality = report.get("signal_quality")
            quality_only = quality is not None and not report["crosstalk"]
            passed = verdict == "pass" or (not args.require_pass and (quality_only or verdict == "not_measured"))
            summary = f"1 kHz board timing {verdict}"
            if "configurations" in report:
                summary += " (" + ", ".join(f"{k}={v}" for k, v in report["timing_1khz"]["by_configuration"].items()) + ")"
            if quality:
                lines = [] if quality_only and not args.require_pass else [summary]
                summary = "\n".join([*lines, *_quality_summary(quality)])
            if report["schema_version"] == 2 and not json_output:
                runs = report["configurations"].values() if "configurations" in report else [report]
                summary = "\n".join([summary, *(line for run in runs for line in _reference_bench_summary(run))])
        else:
            from .board_revisions import compare_boards

            contract = json.loads(args.contract.read_text(encoding="utf-8-sig")) if args.contract else None
            review = None
            if args.review:
                from .revision_review import load_review

                review = load_review(args.review)
            if args.fail_on_change and review is None:
                raise ValueError("--fail-on-change requires --review")
            report = compare_boards(args.baseline, args.candidate, args.output, contract, args.engine_version, review=review,
                                    baseline_project_root=args.baseline_project_root, candidate_project_root=args.candidate_project_root)
            if report.get("scope") in ("erc", "drc"):
                passed = True
                kind = report["scope"]
                diff = report["review"][kind]
                summary = (f"Native {kind.upper()} findings: {diff['baseline']} baseline, {diff['candidate']} candidate"
                           if diff["status"] == "compared" else f"Native {kind.upper()} check incomplete")
            else:
                passed = report["contract_passed"] is not False
                summary = ("BOM changes: {0}, added: {1}, removed: {2}, pin changes: {3}".format(
                    *(len(report["delta"][key]) for key in ("component_changes", "added", "removed", "pin_changes"))))
                if report["checks"]:
                    summary += f", contract: {'passed' if passed else 'failed'}"
                scope = report["summary"]
                if scope["mode"] == "file_only":
                    summary += "\nFile comparison covers PCB BOM fields and numbered pad nets."
                summary += "\nUnchecked: " + ", ".join(scope["unassessed"])
                for side, reason in scope["fallback_reasons"].items():
                    summary += f"\n{side}: {reason}"
                parity = scope["schematic_pcb_parity"]
                if parity["status"] == "compared":
                    summary += (f"\nSchematic/PCB parity: {len(parity['added'])} added, "
                                f"{len(parity['resolved'])} resolved, {len(parity['retained'])} retained.")
                    for state in ("added", "resolved"):
                        for row in parity[state]:
                            refs = ", ".join(c["ref"] for c in row["components"])
                            summary += f"\n  {state} {refs} {row['rule']}: {row['description']} ({row['source']})"
            if review is not None:
                checks = report["review"]
                layout = checks.get("layout_geometry", {})
                if layout.get("status") == "compared":
                    summary += "\nLayout (removed/added): " + ", ".join(
                        f"{k} {v['removed']}/{v['added']}" for k,v in layout["counts"].items()) + f" ({layout['file']})"
                cut = checks.get("cut_continuity", {})
                if cut:
                    if cut.get("reason"):
                        summary += f"\nCut continuity: {cut['reason']}"
                    for side, proof in cut["sides"].items():
                        values = ", ".join(f"{net}={status}" for net, status in proof.get("cut", {}).items())
                        summary += f"\n{side} cut continuity: {values or proof.get('reason')} ({proof.get('file','no evidence')})"
                        for net, others in proof.get("cut_shorts", {}).items():
                            summary += f"\n  {net} contacts {', '.join(others)}"
                    passed = passed and cut.get("candidate_passed") is True
                summary += f"\nReview {checks['outcome']}. Changed domains: {', '.join(checks['changed_domains']) or 'none'}"
                if checks["unassessed_domains"]:
                    summary += ". Missing evidence: " + ", ".join(checks["unassessed_domains"])
                passed = passed and checks["complete"] and (not args.fail_on_change or not checks["changed_domains"])
    except (OSError, ValueError, KeyError, ParseError, BadZipFile, RuntimeError, subprocess.SubprocessError) as exc:
        if json_output:
            error = _cli_error("board", exc)
            details = getattr(exc, "details", None)
            if isinstance(details, dict):
                error["error"]["details"] = details
            print(json.dumps(error, ensure_ascii=False, indent=2))
        else:
            print(f"board: {exc}", file=sys.stderr)
        return 2
    if json_output or (args.board_action == "design" and args.output is None):
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(summary)
        if getattr(args, "output", None) and (args.board_action != "design" or report["status"] == "generated"):
            print(Path(args.output).resolve())
    return 0 if passed else 1
