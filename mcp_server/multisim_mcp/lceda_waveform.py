"""Compare same-condition LCEDA CSV waveforms on their exported sampling grid."""
import csv
from contextlib import ExitStack
from itertools import zip_longest
import json
import shutil

from .board_revisions import digest
from .lceda_board import VERSION, is_v3_project, project_documents
from .platform_profiles import selected_platform
from .revision_dc import finite
from .revision_review import SIDES, text


def measurement(record, side, axis_unit, signal_unit):
    contract = record.get("conditions")
    if not isinstance(contract, dict):
        raise ValueError(f"{side} waveform requires structured conditions")
    for key in ("analysis", "solver", "solver_version", "stimulus", "load", "probe", "axis_unit", "signal_unit"):
        text(contract, key)
    units = {"transient": ("s", "ms", "us", "µs", "ns", "ps"), "ac": ("Hz", "kHz", "MHz", "GHz")}
    if contract["axis_unit"] != axis_unit or contract["signal_unit"] != signal_unit:
        raise ValueError(f"{side} waveform units differ from the comparison contract")
    if axis_unit not in units.get(contract["analysis"], ()):
        raise ValueError(f"{side} axis unit does not match the time or frequency analysis")
    return contract


def compare_waveforms(spec, files, board_hashes, stage, pcb_id=None):
    if selected_platform() not in (None, "lceda-pro") or not all(is_v3_project(f) for f in files):
        raise ValueError("LCEDA waveform comparison requires the corresponding EasyEDA Pro V3 project pair")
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
            documents = {uid for kind, uid in project_documents(project) if kind == "PCB"}
            pcb = record.get("pcb_document") or (next(iter(documents)) if len(documents) == 1 else None)
            if pcb_id is not None and record.get("pcb_document") != pcb_id:
                raise ValueError(f"{side} waveform PCB document differs from the selected board")
            if not isinstance(pcb, str) or pcb not in documents:
                raise ValueError(f"{side} waveform PCB document is absent or ambiguous")
            condition = None
            if "conditions" in record:
                condition = measurement(record, side, axis_unit, unit)
                text(record, "source")
            conditions.append(condition)
            dst = stage/side/"waveform.csv"
            shutil.copyfile(text(record, "file"), dst)
            csv_hash = digest(dst)
            if csv_hash != text(record, "sha256"):
                raise ValueError(f"{side} waveform hash mismatch")
            origins[side] = {"file": f"{side}/waveform.csv", "sha256": csv_hash, "board_sha256": expected,
                             "pcb_document": pcb, "version": VERSION, "source": record.get("source")}
            stream = stack.enter_context(dst.open(encoding="utf-8-sig", newline=""))
            reader = csv.DictReader(stream, delimiter=delimiter)
            headers = reader.fieldnames or []
            if headers.count(axis) != 1 or headers.count(signal) != 1:
                raise ValueError(f"Missing or ambiguous waveform columns in {side}")
            readers.append(reader)
        if origins["baseline"]["pcb_document"] != origins["candidate"]["pcb_document"]:
            raise ValueError("Waveforms identify different PCB documents")
        label = spec["baseline"].get("test_condition")
        if label != spec["candidate"].get("test_condition"):
            raise ValueError("Waveform test conditions differ")
        if conditions == [None, None]:
            return {"status": "not_run", "changed": None, "method": "supplied_lceda_csv", "sources": origins,
                    "reason": "Both CSVs require per-export conditions including solver and version, stimulus, load, probe and units"}
        if None in conditions:
            raise ValueError("Both waveforms require per-export conditions")
        left_conditions, right_conditions = conditions
        for key in sorted(left_conditions.keys() | right_conditions.keys()):
            if (key not in left_conditions or key not in right_conditions or
                    json.dumps(left_conditions[key], sort_keys=True, allow_nan=False) !=
                    json.dumps(right_conditions[key], sort_keys=True, allow_nan=False)):
                raise ValueError(f"Waveform conditions differ: {key}")
        for pair in zip_longest(*readers):
            if None in pair:
                raise ValueError("Waveforms have different sample counts")
            if any(None in row for row in pair):
                raise ValueError("Waveform row has more values than its header")
            if any(not isinstance(r.get(k), str) or not r[k].strip() for r in pair for k in (axis, signal)):
                raise ValueError("Missing waveform sample value")
            x, y = (finite(float(r[axis]), axis) for r in pair)
            if x != y or (previous is not None and x <= previous):
                raise ValueError("Waveforms require identical strictly increasing sample axes")
            previous = x
            left, right = (finite(float(r[signal]), signal) for r in pair)
            delta = finite(right - left, "waveform delta")
            if worst is None or abs(delta) > abs(worst["delta"]):
                worst = {"axis_value": x, "baseline": left, "candidate": right, "delta": delta}
            count += 1
    if not count:
        raise ValueError("Waveforms contain no data")
    return {"status": "compared", "method": "supplied_lceda_csv", "test_condition": label, "conditions": left_conditions,
            "axis": axis, "axis_unit": axis_unit, "signal": signal, "unit": unit, "samples": count,
            "worst": worst, "absolute_tolerance": limit, "changed": abs(worst["delta"]) > limit, "sources": origins}
