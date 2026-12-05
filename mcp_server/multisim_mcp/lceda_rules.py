"""Capture and normalize revision-bound rule reports from the local LCEDA Pro editor."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from .board_revisions import digest, save_json
from .lceda_board import VERSION, project_documents, schematic_pages

ENGINE = "LCEDA Pro"
SCOPE = "one board; strict schematic electrical rules and full PCB checkDetailed"
RAW_SCHEMA = "lceda-pro-native-rules-v1"


def executable():
    command = os.environ.get("MULTISIM_MCP_LCEDA_CLI") or shutil.which("lceda-pro") or shutil.which("easyeda-pro")
    if not command:
        raise FileNotFoundError("Set MULTISIM_MCP_LCEDA_CLI to the LCEDA Pro 4.1.105 executable")
    banner = subprocess.run([command, "--help"], capture_output=True, timeout=20, check=True).stdout.decode("utf-8-sig")
    version = re.search(r"(?:JLCEDA|EasyEDA|LCEDA)\s+Pro\s+(\d+\.\d+\.\d+)(?:[.\s]|$)", banner, re.I)
    if not version or version[1] != VERSION:
        raise ValueError(f"Expected LCEDA Pro {VERSION}; found {banner.splitlines()[:1]}")
    return command


def native(command, *arguments, code=None):
    args = [command, *arguments]
    if code is not None:
        args.extend(["--code-file", "-", "--timeout", "150000"])
    run = subprocess.run(args, input=code, text=True, encoding="utf-8", errors="replace",
                         capture_output=True, timeout=170)
    try:
        envelope = json.loads(run.stdout.lstrip("\ufeff"))
    except ValueError as exc:
        raise ValueError(f"LCEDA Pro did not return JSON: {run.stderr[-500:]}") from exc
    if run.returncode or envelope.get("ok") is not True:
        raise ValueError(f"LCEDA Pro {arguments[0]} failed: {envelope.get('error', run.stderr[-500:])}")
    return envelope["value"]


def probe():
    try:
        cli = executable()
        doctor = native(cli, "doctor")
        return {"available": True, "executable": str(cli), "version": VERSION,
                "bridge_connected": doctor.get("connected") is True,
                "bridge_version": doctor.get("bridgeVersion"), "file_review_available": True}
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return {"available": False, "version_required": VERSION, "file_review_available": True, "reason": str(exc)}


def text(value, description):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Invalid native {description}")
    return value


def erc_findings(entry, *, source="native-rules.json", root="/erc/violations", pages=None, require_sheet=False):
    if entry is None:
        return None
    report, passed = entry["violations"], entry["passed"]
    if not isinstance(report, list) or not isinstance(passed, bool):
        raise ValueError("Invalid native schematic report")
    result = []
    def visit(node, pointer):
        if not isinstance(node, dict):
            raise ValueError("Unknown native schematic finding")
        if "primitives" not in node and isinstance(node.get("children"), list) and node["children"]:
            for i, child in enumerate(node["children"]):
                visit(child, f"{pointer}/children/{i}")
            return
        typ = node.get("type")
        if typ not in ("warn", "warning", "fatalError", "error"):
            raise ValueError("Unknown native schematic severity")
        primitives = node.get("primitives")
        if not isinstance(primitives, list) or not primitives:
            raise ValueError("Native electrical finding lacks locatable objects")
        ids = []
        for item in primitives:
            if not isinstance(item, dict):
                raise ValueError("Invalid native schematic primitive")
            ident = text(item.get("primitiveId"), "primitive ID")
            sheet = item.get("sheet")
            if require_sheet or sheet is not None:
                sheet = text(sheet, "primitive sheet")
                if pages is not None and sheet not in pages:
                    raise ValueError(f"Native ERC primitive {ident} belongs to another page: {sheet}")
            ids.append(f"{sheet or entry['document']}/{ident}")
        result.append({"section": "schematic", "rule": text(node.get("rule"), "ERC rule"),
                       "severity": "warning" if typ in ("warning", "warn") else "error", "objects": sorted(ids),
                       "location": {"file": source, "pointer": pointer, "document": entry["document"],
                                    "primitives": primitives, "net": node.get("net"),
                                    "primitive_pointers": [f"{pointer}/primitives/{i}" for i in range(len(primitives))]}})
    for i, node in enumerate(report):
        visit(node, f"{root}/{i}")
    if passed != (not result):
        raise ValueError("Native schematic gate disagrees with its details")
    return result


def drc_findings(entry):
    if entry is None:
        return None
    if entry.get("error", {}).get("code") == "INCOMPLETE_RESULT":
        return None
    report = entry["result"]
    if report["state"] in ("checking", "notChecked", "incomplete") or report["failedItems"]:
        return None
    items = report["violations"]
    if (report["state"] not in ("passed", "failed") or not isinstance(items, list)
            or report["totalCount"] != len(items) or (report["state"] == "passed") != (not items)):
        raise ValueError("Inconsistent native PCB report")
    rows = []
    for i, item in enumerate(items):
        loc = {"file": "native-rules.json", "pointer": f"/drc/result/violations/{i}",
               "document": entry["document"], "position_mil": item["position"], "layer_ids": item["layerIds"],
               "native_id": item.get("globalIndex"), "description": item.get("explanation")}
        ids = [text(item["obj1"], "PCB object")]
        if item.get("obj2"):
            ids.append(text(item["obj2"], "PCB object"))
        rule = text(item.get("errorType"), "DRC type")
        if item.get("ruleName"):
            rule += "/" + text(item["ruleName"], "DRC rule")
        rows.append({"section": "pcb", "rule": rule,
                     "severity": "error", "objects": sorted(ids), "location": loc})
    return rows


def normalize(raw, board_path, pcb_id=None):
    if (raw.get("schema") != RAW_SCHEMA or raw.get("version") != VERSION or raw.get("scope") != SCOPE
            or raw.get("board_sha256") != digest(board_path)):
        raise ValueError("Native LCEDA rules do not match this board, version or check scope")
    documents = project_documents(board_path)
    pcbs = {uid for kind, uid in documents if kind == "PCB"}
    target = pcb_id or (next(iter(pcbs)) if len(pcbs) == 1 else None)
    if target not in pcbs or (raw["drc"] is not None and raw["drc"].get("document") != target):
        raise ValueError("Native report PCB document differs from the selected PCB")
    pages = None
    if raw["erc"] is not None:
        schematic = raw["erc"].get("document")
        pages = schematic_pages(documents, target, schematic)
        recorded = raw["erc"].get("pages")
        if (not isinstance(recorded, list) or not pages or len(recorded) != len(pages)
                or not all(isinstance(page, str) for page in recorded) or set(recorded) != pages):
            raise ValueError("Native schematic page coverage differs from the project")
    return {"schema": "eda-review-evidence-v1", "engine": ENGINE, "version": VERSION, "scope": SCOPE,
            "board_sha256": raw["board_sha256"], "erc": erc_findings(raw["erc"], pages=pages), "drc": drc_findings(raw["drc"])}


_ARCHIVE = """
const f = await eda.sys_FileManager.getProjectFile('revision.epro2', undefined, 'epro2');
if (!f || !f.size) throw new Error('No project archive');
return await new Promise((resolve,reject) => {
    const r = new FileReader(); r.onerror = reject;
    r.onload = () => resolve(r.result.split(',')[1]); r.readAsDataURL(f);
});
"""

_RULES = """
const boards = await eda.dmt_Board.getAllBoardsInfo();
const pcbs = await eda.dmt_Pcb.getAllPcbsInfo();
const id = __CLI__.args?.pcb;
const pcb = id ? pcbs.find(p => p.uuid === id) : (pcbs.length === 1 ? pcbs[0] : null);
if (!pcb) throw new Error('Select a PCB document UUID');
const schematics = await eda.dmt_Schematic.getAllSchematicsInfo();
const linked = boards.find(b => b.pcb?.uuid === pcb.uuid)?.schematic;
const sch = linked || (schematics.length === 1 ? schematics[0] : null);
if (!sch?.page?.length) throw new Error('The schematic for this PCB is ambiguous');
const pages = sch.page;
const open = async (id) => {
    const tab = await eda.dmt_EditorControl.openDocument(id);
    if (!tab || !(await eda.dmt_EditorControl.waitForDocumentReady(tab, 30000)))
        throw new Error('Document did not become ready: ' + id);
};
await open(pages[0].uuid);
const passed = await eda.sch_Drc.check(true, false, false);
const violations = await eda.sch_Drc.check(true, false, true);
await open(pcb.uuid);
const drc = {document:pcb.uuid};
try {
    drc.result = await eda.pcb_Drc.checkDetailed();
} catch (e) {
    if (e?.code !== 'INCOMPLETE_RESULT') throw e;
    drc.error = {code:e.code, message:e.message, details:e.details};
}
return {erc:{document:sch.uuid, pages:pages.map(p=>p.uuid),passed,violations}, drc};
"""


def archive_contents(path):
    """Compare exported contents independently of ZIP container timestamps."""
    with ZipFile(path) as z:
        return {name: hashlib.sha256(z.read(name)).hexdigest() for name in z.namelist() if not name.endswith("/")}


def capture(session, directory, pcb_id=None):
    """Export both the exact design and the raw rules from an already opened editor session."""
    dest = Path(directory).resolve()
    if dest.exists():
        raise FileExistsError(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    cli = executable()
    doctor = native(cli, "doctor")
    if not doctor.get("connected") or doctor.get("versionMatch") is not True:
        raise ValueError("Open the project in the registered LCEDA Pro 4.1.105 editor first")
    with TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp)/"capture"
        stage.mkdir()
        def invoke(code):
            return native(cli, "invoke", "--session", str(session), "--args", json.dumps({"pcb": pcb_id}), code=code)
        board = stage/"project.epro2"
        board.write_bytes(base64.b64decode(invoke(_ARCHIVE), validate=True))
        raw = invoke(_RULES)
        check = Path(tmp)/"end.epro2"
        check.write_bytes(base64.b64decode(invoke(_ARCHIVE), validate=True))
        if archive_contents(board) != archive_contents(check):
            raise ValueError("Project contents changed during native rule capture")
        raw.update(schema=RAW_SCHEMA, board_sha256=digest(board), version=VERSION, scope=SCOPE,
                   bridge_version=doctor.get("bridgeVersion"))
        normalize(raw, board, pcb_id)
        save_json(stage/"native-rules.json", raw)
        stage.rename(dest)
    return {"board": str(dest/"project.epro2"), "rules": str(dest/"native-rules.json"), "version": VERSION}
