"""Pack a relocatable field station using the verified inputs of the two native models."""
from importlib import metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from .board_revisions import save_json
from .dual_acquisition import reference_root
from .sar_bench import simulation_reference
from .sar_bench_capture import read_json
from .sar_bench_pair import common_board
from .sar_bench_station import ADC_FILES, KIT_TYPE, initialize_session, model_identity


# Files actually consumed by simulation_reference(dual=True). The board and raw AC
# traces are checked again on the acquisition machine with no EDA runtime present.
MODEL_FILES = (
    "board-report.json", "filter-assembly.json", "reference-assembly.json", "netlist.xml",
    "project/simultaneous_sar.kicad_pcb", "analog/measurements.json",
    "analog/ac-0-2pf/sweep.tsv", "analog/ac-1-2pf/sweep.tsv", "solver-comparison/comparison.json",
    *(f"solver-comparison/{case}/{file}" for case in ("a-to-b", "b-to-a", "ref-ac")
      for file in ("case.cir", "ngspice.raw", "case.raw")),
)

LAUNCHER = '''from pathlib import Path
import sys

if sys.version_info < (3, 10):
    raise SystemExit("Python 3.10 or newer is required")
for stream in (sys.stdout, sys.stderr):
    if not stream.isatty():
        stream.reconfigure(encoding="utf-8", errors="backslashreplace")
root = Path(__file__).resolve().parent
sys.path.insert(0, str(root / "runtime"))
from multisim_mcp.sar_bench_station import station_main

if __name__ == "__main__":
    raise SystemExit(station_main(root))
'''

WINDOWS = '''@echo off
setlocal
where py.exe >nul 2>nul
if errorlevel 1 goto python
py -3 -I -B -S "%~dp0bench.py"
goto result
:python
python -I -B -S "%~dp0bench.py"
:result
set "BENCH_RESULT=%ERRORLEVEL%"
if /I not "%~1"=="--no-pause" pause
exit /b %BENCH_RESULT%
'''


def _pack_runtime(stage):
    # Resolve precisely the first-party imports of the field runner in a clean interpreter.
    # The bench analyzer loads the pair, timeline and model readers lazily.
    package = Path(__file__).resolve().parent
    probe = """import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from multisim_mcp import sar_bench_station, sar_bench_pair, sar_bench_model, sar_bench_timeline
pkg = Path(sys.argv[1]) / "multisim_mcp"
print(json.dumps(sorted(str(Path(m.__file__).relative_to(pkg)) for n,m in sys.modules.items()
                        if n == "multisim_mcp" or n.startswith("multisim_mcp."))))
"""
    result = subprocess.run([sys.executable, "-I", "-B", "-S", "-c", probe, str(package.parent)],
                            check=True, capture_output=True, text=True, timeout=60)
    runtime = stage/"runtime"/"multisim_mcp"
    for name in json.loads(result.stdout):
        dest = runtime/name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(package/name, dest)
    asset = runtime/"simultaneous_reference"/"protected"/"design.json"
    asset.parent.mkdir(parents=True)
    shutil.copyfile(reference_root("simultaneous-sar", True)/"design.json", asset)
    license_file = package.parent/"LICENSE"
    if not license_file.is_file():
        dist = next(d for d in metadata.distributions(path=[str(package.parent)])
                    if d.metadata["Name"].lower() == "multisim-mcp")
        license_file = next(dist.locate_file(f) for f in dist.files if f.as_posix().endswith(".dist-info/licenses/LICENSE"))
    shutil.copyfile(license_file, stage/"LICENSE")


def create_bench_kit(output, onboard_simulation, j4_simulation, board_id=None, *,
                     adc_format="ad7866_words", evidence_kind="project_board"):
    if adc_format not in ADC_FILES or evidence_kind not in ("project_board", "public_capture", "synthetic"):
        raise ValueError("Unsupported ADC format or evidence kind")
    dest = Path(output).resolve()
    if dest.exists():
        raise FileExistsError(f"Choose a new field kit directory: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp)/"kit"
        stage.mkdir()
        models = {}
        for mode, source in (("onboard", onboard_simulation), ("j4", j4_simulation)):
            target = stage/"models"/mode
            for name in MODEL_FILES:
                file = target/name
                file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(Path(source)/name, file)
            models[mode] = simulation_reference(target, dual=True)
            if models[mode]["reference_source"] != mode:
                raise ValueError(f"{mode} requires the matching simulated JP1 configuration")
        common = common_board(models["onboard"], models["j4"])
        assembly, _ = read_json(stage/"models/onboard/filter-assembly.json")
        config = {"kind": KIT_TYPE, "version": 1, "adc_format": adc_format, "evidence_kind": evidence_kind,
                  "common_pcb_sha256": common, "assembly_board_id": models["onboard"]["assembly_board_id"],
                  "population": assembly["population"],
                  "trim_ohm": {ref: assembly["channels"][lane]["trim_ohm"] for lane, ref in assembly["trim_positions"].items()},
                  "models": {mode: model_identity(model) for mode, model in models.items()}}
        save_json(stage/"kit.json", config)
        if board_id is not None:
            initialize_session(stage, board_id)
        _pack_runtime(stage)
        shutil.copyfile(Path(__file__).parent/"bench_station"/"README.md", stage/"README.md")
        (stage/"bench.py").write_text(LAUNCHER, encoding="utf-8", newline="\n")
        (stage/"start.cmd").write_text(WINDOWS, encoding="ascii", newline="\r\n")
        if dest.suffix.lower() == ".zip":
            archive = Path(shutil.make_archive(str(Path(tmp)/"station"), "zip", root_dir=stage))
            if os.name == "nt":
                archive.rename(dest)  # Windows refuses to replace an existing file.
            else:
                os.link(archive, dest)
        else:
            stage.rename(dest)
    return {"status": "awaiting_board_id" if board_id is None else "awaiting_captures", "output": str(dest),
            "groups": 10, "board_id": board_id.strip() if board_id is not None else None, "evidence_kind": evidence_kind,
            "assembly_board_id": config["assembly_board_id"], "trim_ohm": config["trim_ohm"]}
