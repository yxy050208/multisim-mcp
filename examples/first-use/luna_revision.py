"""Locate the C10 pad-net revision in two original Facemo Luna EasyEDA Pro projects."""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys
from time import perf_counter
from zipfile import ZipFile

from mcp import Client
from mcp.client.stdio import StdioServerParameters, stdio_client
from multisim_mcp.lceda_board import metadata, project_documents, project_log

PCB = "da3e49e068f8c8da"
SOURCE_COMMIT = "5b2642744c6ba6d946692fe04550c43c32934b5e"
DIGESTS = ("2a560efa416020286fd603bb190dbd6f75c98b272f1fd24c7f3738bd2b11eea1",
           "cfad5206a66d685f28916ba03853a769651e31e59cf3a2accb7382dd664b27ab")
EXPECTED = {"1": ("GND", "CSI_1.2V"), "2": ("+3V3", "GND")}


def locate(path):
    with ZipFile(path) as archive:
        member = project_log(archive)
    pcb = project_documents(path)["PCB", PCB]
    owners = {v["parentId"] for (kind, _), v in pcb.items()
              if kind == "ATTR" and v.get("key") == "Designator" and v.get("value") == "C10"}
    if len(owners) != 1:
        raise ValueError(f"Expected one C10 on board {PCB}")
    ident = owners.pop()
    inst = pcb["COMPONENT", ident]
    pads = {}
    for (kind, key), item in pcb.items():
        if kind != "PAD_NET" or not key.startswith("["):
            continue
        _, owner, pin, *_ = json.loads(key)
        if owner == ident:
            if str(pin) in pads:
                raise ValueError(f"Ambiguous physical pad {pin}")
            pads[str(pin)] = {"net": item["padNet"], "record_id": key}
    return {"member": member, "pcb_uuid": PCB, "pcb_title": metadata(pcb)["title"],
            "designator": "C10", "component_record_id": ident, "layer_id": inst["layerId"],
            "component_origin_mil": [inst["x"], inst["y"]], "angle_deg": inst["angle"], "pads": pads}


async def run(baseline, candidate, output):
    start = perf_counter()
    sources = (baseline, candidate)
    hashes = tuple(hashlib.sha256(path.read_bytes()).hexdigest() for path in sources)
    if hashes != DIGESTS:
        raise ValueError("Expected the pinned Facemo Luna Rev. A, then Rev. B (see README for hashes)")
    output.mkdir(parents=True, exist_ok=False)
    # The selected connection needs Python and these two archives. Do not expose another EDA CLI.
    path = [str(Path(sys.executable).parent)]
    if os.name == "nt":
        path.append(str(Path(os.environ["SystemRoot"]) / "System32"))
    env = {"PATH": os.pathsep.join(path), "PYTHONNOUSERSITE": "1", "PYTHONUTF8": "1",
           "PYTHONDONTWRITEBYTECODE": "1", "MULTISIM_MCP_PLATFORM": "lceda-pro"}
    params = StdioServerParameters(command=sys.executable, args=["-I", "-m", "multisim_mcp", "serve",
                                               "--platform", "lceda-pro"], env=env)
    async with Client(stdio_client(params)) as client:
        tools = sorted(tool.name for tool in (await client.list_tools()).tools)
        if tools != ["compare_board_revisions", "runtime_status"]:
            raise RuntimeError(f"Unexpected single-platform tool registration: {tools}")
        reply = await client.call_tool("compare_board_revisions", {
            "baseline": str(baseline), "candidate": str(candidate), "output_dir": str(output / "review"),
            "engine_version": "4.1.105", "review": {"lceda_pcb": PCB}})
        if reply.is_error:
            raise RuntimeError(reply.content)
        result = reply.structured_content or json.loads(reply.content[0].text)
        protocol = client.protocol_version
    changes = {row["pin"]: (row["before"], row["after"]) for row in result["delta"]["pin_changes"]
               if row["ref"] == "C10" and row["before_present"] and row["after_present"]}
    locations = [locate(path) for path in sources]
    physical = {pin: tuple(loc["pads"][pin]["net"] for loc in locations) for pin in EXPECTED}
    if changes != EXPECTED or physical != EXPECTED:
        raise RuntimeError(f"Revision diff or native pad mismatch: {changes}, {physical}")
    missing = result["review"]["unassessed_domains"]
    if not {"erc", "drc", "simulation"}.issubset(missing):
        raise RuntimeError(f"Missing native evidence was not disclosed: {missing}")
    record = {"passed": True, "task": "locate C10 physical pad changes", "engineering_seconds": round(perf_counter()-start, 3),
              "source_commit": SOURCE_COMMIT, "source_sha256": hashes, "tools": tools, "protocol": protocol,
              "engine_version": "4.1.105", "method": "local native project file review over MCP", "child_path": path,
              "changes": changes, "baseline": locations[0], "candidate": locations[1],
              "unassessed": result["summary"]["unassessed"], "unassessed_review_domains": missing}
    (output / "result.json").write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(record, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline", "candidate", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    asyncio.run(run(args.baseline.resolve(), args.candidate.resolve(), args.output.resolve()))
