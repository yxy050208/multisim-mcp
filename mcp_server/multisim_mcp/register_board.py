"""Select the smallest qualified HC595/HC165 board that meets the requested bus width."""
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import unicodedata

from .board_assets import REGISTER_FILES, copy_project
from .board_revisions import digest, save_json
from .kicad_backend import resolve_kicad_cli


FAMILY = r"移位寄存器|shift[ -]registers?\b"


def is_register_request(text):
    if re.search(FAMILY, text, re.I):
        return True
    write = re.search(r"串行(?:写入|输入)|串入|serial (?:data )?(?:write|input)", text, re.I)
    read = re.search(r"串行读回|serial read\s?back", text, re.I)
    return bool(write and read)


def plan_registers(description):
    text = unicodedata.normalize("NFKC", description).casefold()
    if not is_register_request(text):
        raise ValueError("Specify one shift-register board")
    text = re.sub(FAMILY, " ", text)
    widths = list(re.finditer(r"(至少\s*|at least\s+)?(\d+)\s*(?:位|路|[- ]?bits?\b)", text))
    if len(widths) > 1:
        raise ValueError("Specify one bus width")
    requested, minimum = 8, False
    if widths:
        match = widths[0]
        requested, minimum = int(match[2]), bool(match[1])
        if requested <= 0:
            raise ValueError("Bus width must be positive")
        text = text[:match.start()] + " " + text[match.end():]
    text = re.sub(r"生成|设计|制作|请|一块|一个|总线|电路板|电路|板|支持|串行|串入|写入|读回|并行|转换成|转为|数据|锁存|输出|输入|以及|后|可|将|和|的|带", " ", text)
    text = re.sub(r"\b(?:generate|design|make|a|an|the|board|pcb|bus|with|serial|write|read\s?back|and|parallel|data|inputs?|outputs?|latched|latch|to)\b", " ", text)
    if re.sub(r"[\s,;，、。.:]+", "", text):
        raise ValueError(f"Unsupported or ambiguous shift-register requirement: {text.strip()}")
    choices = [width for width in (8, 16) if (width >= requested if minimum else width == requested)]
    return {"requirements": {"family": "shift-register", "width_bits": requested, "minimum_width": minimum,
                             "specified_fields": ["width_bits"] if widths else []},
            "objective": "fewest register ICs satisfying the bus width", "feasible": len(choices),
            "candidates": [{"width_bits": w, "register_ics": w//4, "write_part": "SN74HC595DWR",
                            "read_part": "SN74HC165DBR"} for w in choices]}


def reference_dir():
    bundled = Path(__file__).resolve().parent / "register_reference" / "shift-register-board"
    return bundled if bundled.is_dir() else Path(__file__).resolve().parents[2] / "examples/kicad/shift-register-board"


def run_example(script, *args):
    completed = subprocess.run([sys.executable, "-I", script, *args], capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=360)
    if completed.returncode:
        raise ValueError(f"{script.name} failed: {(completed.stderr or completed.stdout).strip()[-2000:]}")


def generate_registers(description, output_dir, engine_version, digital_timing):
    plan = plan_registers(description)
    result = {"schema_version": 1, "description": description, "success": bool(plan["feasible"]),
              "status": "planned" if plan["feasible"] else "infeasible", "plan": plan}
    if not result["success"] or output_dir is None:
        return result
    dest = Path(output_dir).resolve()
    if dest.exists():
        raise FileExistsError(dest)
    cli, version = resolve_kicad_cli(engine_version)
    width = plan["candidates"][0]["width_bits"]
    ref = reference_dir()
    stem = "registers" if width == 8 else "registers16"
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent, prefix=".register-board-") as tmp:
        stage = Path(tmp) / "result"
        project = stage / "project"
        copy_project(ref / "project", project, REGISTER_FILES[width])
        reports = stage / "native"
        run_example(ref/"verify_board.py", reports, "--width", str(width), "--kicad-cli", cli, "--project", project)
        verified = json.loads((reports/"board-result.json").read_text(encoding="utf-8"))
        if verified["pcb_sha256"] != digest(project/(stem+".kicad_pcb")) or verified["kicad_version"] != version:
            raise ValueError("Board verification refers to another project or engine")
        verified["digital_timing"] = "not-run"
        if digital_timing:
            swapped = ["--swapped-netlist", reports/"swapped.xml"] if width == 16 else []
            run_example(ref/"simulate.py", reports/"netlist.xml", stage/"timing", "--width", str(width), *swapped)
            verified.update(digital_timing="passed", measurements="timing/timing-result.json")
        result.update(status="generated", output_dir=str(dest), project="project/"+stem+".kicad_pro", verification=verified)
        save_json(stage/"board-report.json", result)
        stage.rename(dest)
    return result
