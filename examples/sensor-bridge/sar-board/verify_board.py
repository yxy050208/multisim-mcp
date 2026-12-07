"""Verify the routed bridge, physical top-view pad map and negative controls in native KiCad."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory

from hardware import PROJECT, STEM, read_board_netlist, sha256
from multisim_mcp.bridge_fabrication import inspect_fabrication


def verify(cli, out):
    out.mkdir(parents=True)
    version = subprocess.check_output([cli, "version"], text=True, timeout=15).strip()
    series = ".".join(version.split(".")[:2])
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        proj = work / STEM
        shutil.copytree(PROJECT, proj)
        sch, board = (proj/(STEM+ext) for ext in (".kicad_sch", ".kicad_pcb"))
        config = work/"config"/series
        config.mkdir(parents=True)
        for kind in ("fp", "sym"):
            (config/f"{kind}-lib-table").write_text(f"({kind}_lib_table (version 7))\n", encoding="ascii")
        env = {**os.environ, "KICAD_CONFIG_HOME": str(config.parent), "LC_ALL": "C"}

        def run(*args, expected=0):
            proc = subprocess.run([cli, *args], env=env, timeout=120)
            if proc.returncode != expected:
                raise RuntimeError(f"{args[:2]} exited {proc.returncode}, expected {expected}")

        def drc(name, expected=0, refill=False):
            run("pcb", "drc", "--format", "json", "--severity-all", "--all-track-errors",
                "--schematic-parity", "--exit-code-violations", *(["--refill-zones"] if refill else []),
                "-o", out/name, board, expected=expected)
            return json.loads((out/name).read_text(encoding="utf-8"))

        run("sch", "export", "netlist", "--format", "kicadxml", "-o", out/"netlist.xml", sch)
        parts = read_board_netlist(out/"netlist.xml")
        run("sch", "erc", "--format", "json", "--severity-all", "--exit-code-violations", "-o", out/"erc.json", sch)
        erc = json.loads((out/"erc.json").read_text(encoding="utf-8"))
        if ([sheet["path"] for sheet in erc["sheets"]] != ["/"] or any(sheet["violations"] for sheet in erc["sheets"])
                or erc["kicad_version"] != version):
            raise ValueError("Incomplete or nonempty ERC report")
        reports = [drc("drc.json")]
        if int(version.split(".")[0]) >= 10:
            reports.append(drc("refilled-drc.json", refill=True))
        for good in reports:
            if good["kicad_version"] != version or any(good[k] for k in ("violations", "unconnected_items", "schematic_parity")):
                raise ValueError("Incomplete or nonempty DRC report")
        run("pcb", "export", "ipc2581", "-o", out/"fabrication.xml", board)
        result = inspect_fabrication(out/"fabrication.xml", parts)

        # Change only the ADC-end clock and data labels on the disposable schematic.
        source = sch.read_text(encoding="utf-8")
        swapped = source
        for a,b in (("sclk","SPI_SWAP"), ("dout","sclk"), ("SPI_SWAP","dout")):
            swapped = swapped.replace(f'(global_label "{a}"', f'(global_label "{b}"', 1)
        sch.write_text(swapped, encoding="utf-8")
        run("sch", "export", "netlist", "--format", "kicadxml", "-o", out/"crossed.xml", sch)
        try:
            read_board_netlist(out/"crossed.xml")
        except ValueError as exc:
            if str(exc) != "Wrong physical pin connections: U2.6, U2.7":
                raise
        else:
            raise ValueError("Pin audit missed the ADC clock/data swap")
        crossed = drc("crossed-drc.json", expected=5)["schematic_parity"]
        if len(crossed) != 2 or any(v["type"] != "net_conflict" for v in crossed):
            raise ValueError("Native schematic parity missed the two crossed nets")
        sch.write_text(source, encoding="utf-8")

        source = board.read_text(encoding="utf-8")
        net_id = re.search(r'\(net (\d+) "ain"\)', source).group(1)
        segment = next(m for m in re.finditer(r'(?ms)^\t\(segment\n.*?^\t\)\n', source) if f"(net {net_id})" in m[0])
        board.write_text(source[:segment.start()] + source[segment.end():], encoding="utf-8")
        unconnected = drc("open-drc.json", expected=5)["unconnected_items"]
        if not any("ain" in item["description"] for problem in unconnected for item in problem["items"]):
            raise ValueError("Native DRC missed the ADC input open circuit")

    result.update({"kicad_version": version, "erc_violations": 0, "drc_violations": 0,
                   "unconnected_items": 0, "schematic_parity_issues": 0,
                   "crossed_adc_pins_detected": [6, 7], "adc_input_open_detected": True,
                   "source_sha256": {p.relative_to(PROJECT).as_posix(): sha256(p) for p in sorted(PROJECT.rglob("*"))
                                     if p.is_file() and (p.suffix.startswith(".kicad_") or p.name.endswith("-lib-table"))
                                     and p.suffix != ".kicad_prl"},
                   "export_sha256": {n: sha256(out/n) for n in ("netlist.xml", "fabrication.xml", "erc.json", "drc.json")}})
    (out/"board-result.json").write_text(json.dumps(result, indent=2)+"\n", encoding="utf-8")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new directory for native reports")
    parser.add_argument("--kicad-cli", default="kicad-cli")
    args = parser.parse_args()
    verify(args.kicad_cli, args.output.resolve())
