"""Compile bounded board-level requirements into an editable, verified bridge variant."""
from __future__ import annotations

from dataclasses import replace
import json
import math
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unicodedata

from .board_assets import BRIDGE_FILES, copy_project
from .board_revisions import board_delta, digest, kicad_board, kicad_environment, native, save_json
from .bridge_fabrication import inspect_fabrication
from .bridge_hardware import ADC, OPA, PROJECT, STEM, board_parts, read_board_netlist
from .kicad_backend import resolve_kicad_cli
from .kicad_records import replace_values
from .preferred_values import generate_preferred_values, parse_spice_scalar


NUMBER = r"(\d+(?:\.\d+)?)"
GAP = r"\s*(?:为约|为|是|取|of|is|=|:)?\s*"
NYQUIST = 10_000.
BAND_TOL = .05
GAIN_TOL = .025


def parse_bridge(text):
    if not isinstance(text, str) or not 1 <= len(text.strip()) <= 1000:
        raise ValueError("Provide a board description of 1–1000 characters")
    rest = unicodedata.normalize("NFKC", text).casefold()
    rest = rest.replace("千赫兹", "khz").replace("千赫", "khz").replace("赫兹", "hz").replace("分贝", "db")
    named = re.search(r"电桥|\bbridge\b", rest)
    acquisition = re.search(r"应变片|strain[ -]gauge", rest) and re.search(r"采集|采样|adc|acquisition|sample", rest)
    if not (named or acquisition):
        raise ValueError("Specify a strain-gauge acquisition or a serial write/readback board")
    spec = {"family": "bridge-sar", "nominal_gauge_ohm": 350, "bandwidth_hz": 700.,
            "differential_gain": 101., "min_attenuation_db_at_10khz": 0., "opamp": OPA, "adc": ADC}
    specified = []
    def take(field, pattern, convert):
        nonlocal rest
        matches = list(re.finditer(pattern, rest, re.I))
        if len(matches) > 1:
            raise ValueError(f"Ambiguous repeated requirement: {field}")
        if matches:
            m = matches[0]
            spec[field] = convert(*m.groups())
            specified.append(field)
            rest = rest[:m.start()] + " " + rest[m.end():]

    take("min_attenuation_db_at_10khz",
         r"(?:在\s*|at\s+)?10\s*khz\s*(?:处|的)?\s*(?:衰减|attenuation)\s*(?:至少|不低于|>=|≥|at least)?\s*"
         + NUMBER + r"\s*db", float)
    take("bandwidth_hz", r"(?:带宽|截止频率|bandwidth|cutoff(?: frequency)?)" + GAP + NUMBER + r"\s*([k]?)hz",
         lambda n,k: float(n)*(1000 if k else 1))
    if "bandwidth_hz" not in specified:
        take("bandwidth_hz", NUMBER + r"\s*(k?)hz\s*(?:带宽|bandwidth)", lambda n,k: float(n)*(1000 if k else 1))
    take("differential_gain", r"(?:差分增益|增益|放大|(?:differential\s+)?gain)" + GAP + NUMBER + r"\s*(?:v/v|倍|x)?", float)
    take("nominal_gauge_ohm", NUMBER + r"\s*(?:ω|ohms?|欧姆|欧)", float)
    take("adc", r"(?:adc\s*(?:用|采用|=|选用)?\s*)?(mcp32[0-9a-z/-]+)", str.upper)
    take("opamp", r"(?:运放\s*(?:用|采用|=|选用)?\s*)?(opa[0-9a-z/-]+)", str.upper)
    if spec["nominal_gauge_ohm"] != 350:
        raise ValueError("This bridge design requires a nominal 350 ohm external gauge")
    if spec["adc"] not in (ADC, "MCP3201-BI/SN") or spec["opamp"] not in (OPA, "OPA4192IDR"):
        raise ValueError("Requested part is not pin- and model-compatible with this bridge")
    if not (0 < spec["bandwidth_hz"] < NYQUIST and 1 < spec["differential_gain"] <= 1000
            and 0 <= spec["min_attenuation_db_at_10khz"] <= 200):
        raise ValueError("Bandwidth, gain or attenuation is outside the supported specification")
    # Only discard grammatical words, punctuation and verified, fixed properties of this family.
    rest = re.sub(r"12\s*(?:位|[- ]?bits?)|(?:惠斯(?:通|登))?电桥|应变片|应变|传感器|传感|前端|采集|采样|电压|信号|电路板|电路|板|生成|设计|制作|一块|一个|并且|以及|要求|使用|采用|选用|优化|给我|请|将|的|和|用", " ", rest)
    rest = re.sub(r"\b(?:generate|design|make|sample|a|an|the|with|and|using|for|wheatstone|sensor|strain[ -]gauge|strain|bridge|board|acquisition|frontend|front[- ]end|spi|adc|pcb)\b", " ", rest)
    if re.sub(r"[\s,;，、。.:]+", "", rest):
        raise ValueError(f"Unsupported or ambiguous board requirement: {rest.strip()}")
    spec["specified_fields"] = specified
    return spec


def optimize_bridge(spec):
    target_hz, target_gain = spec["bandwidth_hz"], spec["differential_gain"]
    # The shorted supplies put the two 350-ohm half-bridges in series with the sense resistors.
    resistance = 1 / (1/2350 + 1/100_000)
    diff = [(2.5 - 5*350/(rg+350))*100_000/(102_175 + 350*rg/(350+rg)) for rg in (346.5,353.5)]
    resistors = [(v, 1+20_000/float(parse_spice_scalar(v))) for v in generate_preferred_values("E96", "68", "20k")]
    feasible = []
    rejected = dict(bandwidth=0, gain=0, swing=0, attenuation=0)
    searched = 0
    for cv in generate_preferred_values("E24", "33n", "470n"):
        fc = 1/(2*math.pi*resistance*float(parse_spice_scalar(cv)))
        atten = 10*math.log10(1+(NYQUIST/fc)**2)
        for rv,gain in resistors:
            searched += 1
            swing = [1.65+gain*d for d in diff]
            limits = {"bandwidth": abs(fc/target_hz-1) <= BAND_TOL, "gain": abs(gain/target_gain-1) <= GAIN_TOL,
                      "swing": .1 <= swing[0] and swing[1] <= 3.2, "attenuation": atten >= spec["min_attenuation_db_at_10khz"]}
            for key,ok in limits.items():
                if not ok:
                    rejected[key] += 1
            if all(limits.values()):
                score = abs(fc/target_hz-1)/BAND_TOL + abs(gain/target_gain-1)/GAIN_TOL
                feasible.append((score, {"C1": cv, "R9": rv, "bandwidth_hz": fc, "gain": gain,
                                         "attenuation_db_at_10khz": atten, "adc_range_v": swing}))
    feasible.sort(key=lambda item: item[0])
    return {"requirements": spec, "objective": "minimize the sum of normalized bandwidth and gain errors",
            "searched": searched, "feasible": len(feasible), "rejected_by_limit": rejected,
            "candidates": [v for _,v in feasible[:3]], "bandwidth_tolerance": BAND_TOL, "gain_tolerance": GAIN_TOL}


def render_variant(project, selected, spec):
    expected = board_parts()
    changes = {"C1": selected["C1"], "R9": selected["R9"], "U1": spec["opamp"], "U2": spec["adc"]}
    edits = {ref: (expected[ref].value, value) for ref,value in changes.items() if expected[ref].value != value}
    for ref,value in changes.items():
        expected[ref] = replace(expected[ref], value=value)
    # Preserve the vetted copper routes, hierarchy identifiers and all unaffected design text.
    pcb = project/(STEM+".kicad_pcb")
    pcb.write_text(replace_values(pcb.read_text(encoding="utf-8"), "kicad_pcb", edits), encoding="utf-8", newline="\n")
    for filename in (STEM+".kicad_sch", "circuit-symbols.kicad_sym"):
        path = project/filename
        src = path.read_text(encoding="utf-8")
        if filename.endswith(".kicad_sch"):
            src = replace_values(src, "kicad_sch", {k:v for k,v in edits.items() if k.startswith(("R", "C"))})
        for old,new in ((ADC, spec["adc"]), (ADC.replace("/", "_"), spec["adc"].replace("/", "_")), (OPA, spec["opamp"])):
            src = src.replace(old, new)
        path.write_text(src, encoding="utf-8", newline="\n")
    return expected, edits


def generate_board(description, output_dir=None, engine_version=None, opamp_model=None, digital_timing=False):
    from .register_board import is_register_request, generate_registers

    if not isinstance(description, str) or not 1 <= len(description.strip()) <= 1000:
        raise ValueError("Provide a board description of 1–1000 characters")
    if is_register_request(unicodedata.normalize("NFKC", description)):
        if opamp_model is not None:
            raise ValueError("An op-amp model applies to a bridge design")
        return generate_registers(description, output_dir, engine_version, digital_timing)
    if digital_timing:
        raise ValueError("Digital timing applies to a shift-register board")
    spec = parse_bridge(description)
    plan = optimize_bridge(spec)
    result = {"schema_version": 1, "description": description, "success": bool(plan["feasible"]),
              "status": "planned" if plan["feasible"] else "infeasible", "plan": plan}
    if not result["success"] or output_dir is None:
        return result
    dest = Path(output_dir).resolve()
    if dest.exists():
        raise FileExistsError(dest)
    cli, version = resolve_kicad_cli(engine_version)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent, prefix=".functional-board-") as tmp:
        work = Path(tmp)
        stage = work/"result"
        project = stage/"project"
        copy_project(PROJECT, project, BRIDGE_FILES)
        parts, edits = render_variant(project, plan["candidates"][0], spec)
        env = kicad_environment(work, version)
        sch, pcb = project/(STEM+".kicad_sch"), project/(STEM+".kicad_pcb")
        native(cli, env, "sch", "export", "netlist", "--format", "kicadxml", "-o", stage/"netlist.xml", sch)
        read_board_netlist(stage/"netlist.xml", parts)
        native(cli, env, "sch", "erc", "--format", "json", "--severity-all", "--exit-code-violations", "-o", stage/"erc.json", sch)
        native(cli, env, "pcb", "drc", "--format", "json", "--severity-all", "--all-track-errors",
               "--schematic-parity", "--exit-code-violations", "-o", stage/"drc.json", pcb)
        erc = json.loads((stage/"erc.json").read_text(encoding="utf-8"))
        drc = json.loads((stage/"drc.json").read_text(encoding="utf-8"))
        if ([s["path"] for s in erc["sheets"]] != ["/"] or any(s["violations"] for s in erc["sheets"])
                or any(drc[k] for k in ("violations", "unconnected_items", "schematic_parity"))):
            raise ValueError("Native electrical or layout verification failed")
        native(cli, env, "pcb", "export", "ipc2581", "-o", stage/"fabrication.xml", pcb)
        physical = inspect_fabrication(stage/"fabrication.xml", parts)
        delta = board_delta(kicad_board(PROJECT/pcb.name), kicad_board(pcb))
        expected_delta = [{"ref": r, "field": "value", "before": a, "after": b} for r,(a,b) in sorted(edits.items())]
        if delta != {"added": [], "removed": [], "component_changes": expected_delta, "pin_changes": []}:
            raise ValueError("The generated board has additional component or pin changes")
        verification = {"kicad_version": version, "erc": "passed", "drc": "passed", "schematic_parity": "passed",
                        "physical": physical, "analog": "not-run", "board_sha256": digest(pcb)}
        if opamp_model is not None:
            from .bridge_acquisition import simulate
            from .ngspice_backend import resolve_ngspice_executable

            measured = simulate(stage/"netlist.xml", stage/"analog",
                                Path(opamp_model), str(resolve_ngspice_executable()), expected=parts,
                                target_hz=spec["bandwidth_hz"], target_gain=spec["differential_gain"],
                                tolerance=BAND_TOL, attenuation_db=spec["min_attenuation_db_at_10khz"])
            verification.update({"analog": "passed", "measured_ac": measured["ac"], "measurements": "analog/measurements.json"})
        (project/(STEM+".kicad_prl")).unlink(missing_ok=True)
        result.update({"status": "generated", "output_dir": str(dest), "project": "project/"+STEM+".kicad_pro",
                       "verification": verification, "delta": delta})
        save_json(stage/"board-report.json", result)
        stage.rename(dest)
    return result
