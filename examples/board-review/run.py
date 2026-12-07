"""Run anonymous revision pairs through the installed CLI, without the preparation key."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from multisim_mcp import board_revisions
from multisim_mcp.kicad_backend import resolve_kicad_cli

DOMAINS = ("bom", "pins", "erc", "drc", "simulation")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def check_inputs(ticket, directory):
    pcb = Path(ticket["pcb"])
    if pcb.name != ticket["pcb"] or pcb.suffix != ".kicad_pcb":
        raise ValueError("Expected a KiCad board filename")
    expected = {f"{side}/{pcb.with_suffix(ext).name}" for side in ("before", "after")
                for ext in (".kicad_pro", ".kicad_pcb", ".kicad_sch")}
    if set(ticket["inputs"]) != expected:
        raise ValueError("Incomplete project input manifest")
    for name, sha in ticket["inputs"].items():
        if digest(directory/name) != sha:
            raise ValueError(f"Changed input: {name}")


def prediction(result):
    review, delta = result["review"], result["delta"]
    calls = {"bom": bool(delta["added"] or delta["removed"] or delta["component_changes"]),
             "pins": bool(delta["pin_changes"])}
    for domain in ("erc", "drc"):
        checks = review[domain]
        calls[domain] = bool(checks["added"]) if checks["status"] == "compared" else None
    simulation = review["simulation"]
    calls["simulation"] = simulation["changed"] if simulation["status"] == "compared" else None
    return calls


def run_ticket(ticket, inbox, output, env, version):
    job = ticket["id"]
    directory = inbox/job
    dest = output/job
    dest.mkdir()
    spec = dest/"conditions.json"
    save(spec, {"rules": "kicad", "dc_engine": "kicad-ngspice", "dc_fixture": ticket["dc_fixture"]})
    try:
        check_inputs(ticket, directory)
        command = [sys.executable, "-B", "-m", "multisim_mcp", "board", "compare",
                   str(directory/"before"/ticket["pcb"]), str(directory/"after"/ticket["pcb"]),
                   "--output", str(dest/"review"), "--engine-version", version, "--review", str(spec), "--json"]
        proc = subprocess.run(command, env=env, capture_output=True, timeout=300)
        (dest/"cli.stderr").write_bytes(proc.stderr)
        if proc.returncode:
            (dest/"failure.stdout").write_bytes(proc.stdout)
            raise RuntimeError(f"CLI exit {proc.returncode}: {(proc.stderr or proc.stdout)[-900:].decode('utf-8', 'replace')}")
        path = dest/"review/revision.json"
        calls = prediction(json.loads(path.read_bytes()))
        check_inputs(ticket, directory)
        return {"calls": calls, "report": path.relative_to(output).as_posix(), "report_sha256": digest(path)}
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        return {"calls": dict.fromkeys(DOMAINS), "error": str(exc)}


def run(inbox, output, version, jobs):
    tickets = json.loads((inbox/"tickets.json").read_bytes())
    ids = [t["id"] for t in tickets]
    if sorted(ids) != [f"ECO-{n:02d}" for n in range(1, 13)]:
        raise ValueError("Expected twelve distinct anonymous jobs")
    cli, version = resolve_kicad_cli(version)
    output.mkdir(parents=True, exist_ok=False)
    package = Path(board_revisions.__file__).parent
    modules = sorted({*package.glob("*.py")})
    code = {f"multisim_mcp/{f.name}": digest(f) for f in modules}
    code["run.py"] = digest(Path(__file__))
    index = {"version": version, "cli": str(cli), "cli_sha256": digest(cli), "reviewer_sha256": code,
             "platform": "kicad", "tickets_sha256": digest(inbox/"tickets.json")}
    save(output/"environment.json", index)
    env = {**os.environ, "MULTISIM_MCP_PLATFORM": "kicad", "MULTISIM_MCP_KICAD_CLI": str(cli),
           "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE":"1"}
    for variable in ("MULTISIM_MCP_NGSPICE","MULTISIM_MCP_LTSPICE","MULTISIM_MCP_GNUCAP","MULTISIM_MCP_WORKER_PYTHON"):
        env[variable] = str(output/"no-other-eda-installed")
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = [pool.submit(run_ticket, t, inbox, output, env, version) for t in tickets]
        results = {t["id"]: f.result() for t, f in zip(tickets, futures)}
    path = output/"predictions.json"
    save(path, {"version": version, "tickets_sha256": index["tickets_sha256"],
                "environment_sha256": digest(output/"environment.json"), "jobs": results})
    (output/"predictions.sha256").write_text(digest(path) + "\n", encoding="ascii")
    failures = {key: result.get("error", "incomplete domains") for key, result in results.items()
                if None in result["calls"].values()}
    print(json.dumps({"version":version,"tickets":len(results),"abstentions":failures,"sha256":digest(path)}))
    return 1 if failures else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inbox", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--engine-version", required=True)
    parser.add_argument("--jobs", type=int, default=2, choices=range(1, 9))
    args = parser.parse_args()
    sys.exit(run(args.inbox.resolve(), args.output.resolve(), args.engine_version, args.jobs))
