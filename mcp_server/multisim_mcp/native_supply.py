"""Build temporary scalar DC_POWER variants and require native DC readback."""
from __future__ import annotations

import math
from pathlib import Path
import re
import time

from .circuit_task import _Budget, _binding
from .com_worker_client import MultisimWorkerProcess, WorkerMs14Codec
from .gain_acceptance import GainEvidenceError, _finite
from .native_xml import parse_native_xml, write_native_xml


def _invalid():
    raise GainEvidenceError("unsupported_supply", "仅支持具有唯一位号和一致直流参数的 DC_POWER 电源。")


def configure_rails(tree, targets):
    nominal = {}
    for ref, requested in targets.items():
        matches = [el for el in tree.iter("CiComponent") if el.get("LocalName") == "&ASC"+ref]
        if len(matches) != 1:
            _invalid()
        el = matches[0]
        templates = list(el.iter("CiaSpiceTmpltExprt"))
        lists = list(el.iter("CiaParamList"))
        if (len(templates) != 1 or len(lists) != 1
                or el.find(".//strings/Item[@Value='&ASCDC_POWER']") is None):
            _invalid()
        match = re.fullmatch(r"&ASCv%p %t1 %t2 DC ([-+0-9.eE]+)", templates[0].get("String", ""))
        doubles = lists[0].findall("./doubles/Item")
        params = lists[0].findall("./parameters/Item")
        if not match or min(len(doubles), len(params)) < 6:
            _invalid()
        try:
            original = float(match[1])
            if (not math.isfinite(original) or original*requested <= 0 or
                    float(doubles[1].get("Value", "")) != original or
                    float(params[1].get("Value", "").removeprefix("&ASC")) != original or
                    float(doubles[3].get("Value", "")) != 0):
                _invalid()
        except ValueError:
            _invalid()
        nominal[ref] = original
        token = format(requested, ".15g")
        templates[0].set("String", "&ASCv%p %t1 %t2 DC "+token)
        doubles[1].set("Value", token)
        params[1].set("Value", "&ASC"+token)
    return nominal


def variants(path: Path, rails, deadline):
    if not rails:
        return [(path, {})]
    remaining = min(90.0, deadline - time.monotonic())
    if remaining <= 0:
        raise TimeoutError()
    worker = MultisimWorkerProcess(startup_timeout=min(15, remaining))
    try:
        codec = WorkerMs14Codec(_Budget(worker, remaining))
        xml = Path(codec.decode(str(path))["xml"])
        variants = []
        for i, targets in enumerate(rails):
            tree = parse_native_xml(xml)
            nominal = configure_rails(tree, targets)
            if targets == nominal:
                raise GainEvidenceError("duplicate_supply", "电源工况与标称值重复。")
            if not i:
                variants.append((path, nominal))
            dest = path.with_stem(path.stem+f"-rail{i}")
            write_native_xml(tree, dest.with_suffix(".xml"))
            codec.encode(str(dest.with_suffix(".xml")), str(dest))
            variants.append((dest, targets))
        return variants
    finally:
        worker.close()


def read_supplies(client, path, probes, expected, timeout):
    if not probes:
        return {}
    _binding(client.circuit_info(), path)
    names = list(probes.values())
    if not set(names).issubset(client.enum_outputs(0)):
        raise GainEvidenceError("missing_supply_probe", "未找到电源电压探针，请核对电源通道。")
    data = client.run_dc_operating_point(names, timeout, 1, rpc_timeout=timeout+5)
    _binding(client.circuit_info(), path)
    if data.get("timed_out"):
        raise TimeoutError()
    if (data.get("analysis") != "dc" or data.get("ready") is not True or
            data.get("requested_outputs") != names or set(data.get("ready_outputs", [])) != set(names)):
        raise GainEvidenceError("missing_dc", "未取得对应的完整直流工作点。")
    actual = {}
    for ref, name in probes.items():
        block = data["results"][name]
        rows = block["rows"]
        if (block.get("output") != name or block.get("timed_out") or block.get("ready") is False
                or block.get("n_points") != 1 or block.get("sampled_points") != 1
                or len(rows) != 2 or any(len(row) != 1 or not _finite(row[0]) for row in rows)
                or rows[0][0] != 0 or (expected is not None and
                                        not math.isclose(rows[1][0], expected[ref], rel_tol=1e-6))):
            raise GainEvidenceError("supply_mismatch", "供电工作点与请求不符，未计入验收。", component=ref)
        actual[ref] = rows[1][0]
    return actual
