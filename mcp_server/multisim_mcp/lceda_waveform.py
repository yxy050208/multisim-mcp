"""Compare same-condition LCEDA CSV waveforms on their exported sampling grid."""
import csv
from contextlib import ExitStack
from itertools import zip_longest
from pathlib import Path
import shutil

from .board_revisions import digest
from .lceda_board import VERSION, project_documents
from .platform_profiles import selected_platform
from .revision_dc import finite
from .revision_review import SIDES, text


def compare_waveforms(spec, files, board_hashes, stage, pcb_id=None):
    if selected_platform() not in (None, "lceda-pro") or any(Path(f).suffix.lower() != ".epro2" for f in files):
        raise ValueError("LCEDA waveform comparison requires the corresponding .epro2 pair")
    if not isinstance(spec, dict):
        raise ValueError("Expected an LCEDA waveform contract")
    axis, signal = text(spec, "axis"), text(spec, "signal")
    unit, axis_unit = text(spec, "signal_unit"), text(spec, "axis_unit")
    limit = finite(spec.get("absolute_tolerance"), "absolute_tolerance")
    if axis == signal or limit < 0:
        raise ValueError("Invalid waveform columns or tolerance")
    previous, worst, count = None, None, 0
    origins, conditions = {}, []
    delimiter = spec.get("delimiter", ",")
    if delimiter not in (",", ";", "\t"):
        raise ValueError("Expected a comma, tab or semicolon CSV separator")
    with ExitStack() as stack:
        readers = []
        for side, expected, project in zip(SIDES, board_hashes, files):
            record = spec.get(side)
            if not isinstance(record, dict) or record.get("board_sha256") != expected or record.get("version") != VERSION:
                raise ValueError(f"{side} waveform revision or version mismatch")
            if pcb_id is not None and record.get("pcb_document") != pcb_id:
                raise ValueError(f"{side} waveform PCB document differs from the selected board")
            if "pcb_document" in record and ("PCB", record["pcb_document"]) not in project_documents(project):
                raise ValueError(f"{side} waveform PCB document is absent")
            conditions.append(text(record, "test_condition"))
            dst = stage/side/"waveform.csv"
            shutil.copyfile(text(record, "file"), dst)
            if digest(dst) != text(record, "sha256"):
                raise ValueError(f"{side} waveform hash mismatch")
            origins[side] = {"file": f"{side}/waveform.csv", "sha256": digest(dst), "board_sha256": expected}
            stream = stack.enter_context(dst.open(encoding="utf-8-sig", newline=""))
            reader = csv.DictReader(stream, delimiter=delimiter)
            headers = reader.fieldnames or []
            if headers.count(axis) != 1 or headers.count(signal) != 1:
                raise ValueError(f"Missing or ambiguous waveform columns in {side}")
            readers.append(reader)
        if conditions[0] != conditions[1]:
            raise ValueError("Waveform test conditions differ")
        for pair in zip_longest(*readers):
            if None in pair:
                raise ValueError("Waveforms have different sample counts")
            if any(not isinstance(r.get(k), str) or not r[k].strip() for r in pair for k in (axis, signal)):
                raise ValueError("Missing waveform sample value")
            x, y = (finite(float(r[axis]), axis) for r in pair)
            if x != y or (previous is not None and x <= previous):
                raise ValueError("Waveforms require identical strictly increasing sample axes")
            previous = x
            left, right = (finite(float(r[signal]), signal) for r in pair)
            delta = right - left
            if worst is None or abs(delta) > abs(worst["delta"]):
                worst = {"axis_value": x, "baseline": left, "candidate": right, "delta": delta}
            count += 1
    if not count:
        raise ValueError("Waveforms contain no data")
    return {"status": "compared", "method": "supplied_lceda_csv", "test_condition": conditions[0],
            "axis": axis, "axis_unit": axis_unit, "signal": signal, "unit": unit, "samples": count,
            "worst": worst, "absolute_tolerance": limit, "changed": abs(worst["delta"]) > limit, "sources": origins}
