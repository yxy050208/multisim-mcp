"""Verify a bounded dual-opamp project and re-simulate a separate candidate."""
from __future__ import annotations

import argparse
from copy import deepcopy
from decimal import Decimal
import json
import math
import os
from pathlib import Path
import time

from . import ti_dual as ti
from .part_sourcing import review_bom


def _numbers(obj, bounds):
    if not isinstance(obj, dict) or obj.keys() != bounds.keys():
        raise ValueError(f"请核对字段 {sorted(bounds)}。")
    for key, (low, high) in bounds.items():
        if type(obj[key]) not in (float, int) or not low <= obj[key] <= high:
            raise ValueError(f"{key} 超出允许范围。")


def _validate(project):
    if (not isinstance(project, dict) or project.get("kind") != "dual-opamp-v1"
            or project.keys() != {"kind", "circuit", "targets", "sourcing", "rf_options_ohm"}):
        raise ValueError("需要 dual-opamp-v1 工程。")
    c = project["circuit"]
    _numbers(c, dict(vdd_v=(1.8, 5.5), vin_min_v=(0, 5.5), vin_max_v=(0, 5.5),
                     rg_ohm=(100, 1e6), rf_ohm=(100, 1e6), load_ohm=(100, 1e6)))
    if not c["vin_min_v"] + .01 <= c["vin_max_v"] <= c["vdd_v"]:
        raise ValueError("请核对输入范围与电源。")
    _numbers(project["targets"], dict(gain=(1, 100), min_bandwidth_hz=(10, 1e7),
                                      max_gain_error_pct=(0, 30), max_dc_error_mv=(0, 500)))
    options = project["rf_options_ohm"]
    if not isinstance(options, list) or len(options) > 3:
        raise ValueError("最多提供三个反馈电阻备选值。")
    for value in options:
        _numbers({"rf_ohm": value}, {"rf_ohm": (100, 1e6)})
    sourcing = project["sourcing"]
    if not isinstance(sourcing, dict) or "models" in sourcing or sourcing.get("require_model"):
        raise ValueError("此复核仅使用本机指定版本的 TI 双运放模型。")
    screens = review_bom(dict(sourcing, detail=True))
    if list(screens["candidates"]) != ["U1"]:
        raise ValueError("只支持一个双运放封装 U1。")
    if any(row["mpn"] not in ti.MODELS for row in screens["candidates"]["U1"]):
        raise ValueError("当前仅支持 TLV9002IDR 与 TLV9062IDR。")
    return screens["candidates"]["U1"]


def _copy(project, mpn, rf):
    copy = deepcopy(project)
    item = copy["sourcing"]["items"][0]
    parts = [item["mpn"], *item.get("alternates", [])]
    item.update(mpn=mpn, alternates=[part for part in parts if part != mpn])
    c = copy["circuit"]
    values = dict.fromkeys([c["rf_ohm"], *copy["rf_options_ohm"]])
    c["rf_ohm"] = rf
    copy["rf_options_ohm"] = [v for v in values if v != rf]
    return copy


def _price(project):
    request = deepcopy(project["sourcing"])
    item = request["items"][0]
    item["alternates"] = []
    if "quotes" in request:
        request["quotes"] = {p: v for p, v in request["quotes"].items() if p == item["mpn"]}
    return review_bom(request)


def assess(dc, ac, targets):
    gain = ac[0][1]
    if gain <= 0:
        raise ti.Unverified("invalid_ac_reference")
    threshold = gain / math.sqrt(2)
    bracket = next(((f, g) for (f, a), (g, b) in zip(ac, ac[1:]) if a > threshold >= b), None)
    gain_error = 100*abs(gain/targets["gain"]-1)
    dc_error = 1000*max(abs(y-x*targets["gain"]) for x, y in dc)
    failed = []
    if gain_error > targets["max_gain_error_pct"]:
        failed.append("gain")
    if dc_error > targets["max_dc_error_mv"]:
        failed.append("dc_transfer")
    if bracket and bracket[1] < targets["min_bandwidth_hz"]:
        failed.append("bandwidth")
    # Require a measured passband sample at or above the requested bandwidth.
    unresolved = bool(bracket and bracket[0] < targets["min_bandwidth_hz"] <= bracket[1])
    return dict(gain=gain, gain_error_pct=gain_error, max_dc_error_mv=dc_error,
                bandwidth_floor_hz=bracket[0] if bracket else ac[-1][0],
                bandwidth_ceiling_hz=bracket[1] if bracket else None,
                output_range_v=[min(y for _, y in dc), max(y for _, y in dc)],
                failed=failed, unresolved=["bandwidth_between_samples"] if unresolved else [])


def _evaluate(project, root, exe, deadline):
    item = project["sourcing"]["items"][0]
    mpn = item["mpn"]
    row = dict(mpn=mpn, rf_ohm=project["circuit"]["rf_ohm"], price=_price(project))
    try:
        model = ti.load_model(mpn, root)
        dc, ac, recovered = ti.measure(exe, deadline, mpn, model, project["circuit"])
        row.update(assess(dc, ac, project["targets"]), dc=dc, ac=ac, recovered=recovered)
    except ti.Unverified as exc:
        row.update(unresolved=[str(exc)], failed=[])
    return row


def _brief(row):
    return {k: (round(v, 8) if isinstance(v, float) else v)
            for k, v in row.items() if k not in ("dc", "ac", "price")}


def _eligible(row):
    return not row["failed"] and not row["unresolved"] and row["price"]["status"] == "screened"


def _search(project, screens, root, exe, deadline, report):
    rows = report["trials"] = []
    c = project["circuit"]
    original = screens[0]["mpn"]
    best = None
    for screen in screens:
        mpn = screen["mpn"]
        if screen["failed"] or screen["unknown"]:
            if mpn == original:
                raise ti.Unverified("source_pin_or_rating_check")
            continue
        for rf in dict.fromkeys([c["rf_ohm"], *project["rf_options_ohm"]]):
            ti.remaining(deadline)
            candidate = _copy(project, mpn, rf)
            row = _evaluate(candidate, root, exe, deadline)
            rows.append(row)
            if len(rows) == 1 and "dc" not in row:
                raise ti.Unverified(row["unresolved"][0])
            if _eligible(row):
                rank = (Decimal(row["price"]["total"]), mpn != original, rf != c["rf_ohm"], row["gain_error_pct"])
                if best is None or rank < best[0]:
                    best = rank, row, candidate
    if not best:
        uncertain = any(row["unresolved"] or row["price"]["status"] == "unresolved" for row in rows)
        raise ti.Unverified("incomplete_evidence" if uncertain else "no_feasible_candidate")
    _, selected, copy = best
    # Serialize before revalidation so the delivered project can be replayed.
    payload = json.dumps(copy, ensure_ascii=True, indent=2, allow_nan=False) + "\n"
    restored = json.loads(payload)
    _validate(restored)
    replay = report["replay"] = _evaluate(restored, root, exe, deadline)
    if not _eligible(replay) or replay["price"] != selected["price"]:
        raise ti.Unverified("replay_failed")
    for key in ("dc", "ac"):
        if len(selected[key]) != len(replay[key]) or any(
            a[0] != b[0] or not math.isclose(a[1], b[1], rel_tol=1e-4, abs_tol=1e-6)
            for a, b in zip(selected[key], replay[key])
        ):
            raise ti.Unverified("replay_drift")
    return payload


def verify(project, output_dir, *, timeout=120, engine_version=None, models=None):
    screens = _validate(project)
    _numbers({"timeout": timeout}, {"timeout": (1, 300)})
    if not isinstance(output_dir, str) or not output_dir.strip():
        raise ValueError("请指定新的输出目录。")
    target = Path(output_dir).expanduser()
    if target.is_symlink():
        raise ValueError("不能向链接写入复核副本。")
    target = target.resolve()
    approved = os.getenv("MULTISIM_MCP_ARTIFACT_EXPORT_DIR")
    if approved and not target.is_relative_to(Path(approved).expanduser().resolve()):
        raise ValueError("输出目录超出允许的导出范围。")
    target.mkdir(parents=True, exist_ok=False)
    root = models or os.getenv("MULTISIM_MCP_TI_MODELS")
    deadline = time.monotonic() + timeout
    report = dict(source=project, candidates=screens, section_pads=ti.PADS, scope="dc_ac_27C",
                  models={mpn: dict(name=name, sha256=digest, url="https://www.ti.com/lit/zip/"+doc)
                          for mpn, (name, doc, digest) in ti.MODELS.items()})
    result = dict(success=False, verdict="unverified", output_dir=str(target), purchase_approved=False)
    payload = None
    try:
        exe, version = ti.solver(deadline, engine_version)
        result.update(ngspice=version)
        payload = _search(project, screens, root, exe, deadline, report)
        row = report["replay"]
        result.update(success=True, verdict="verified", selected=_brief(row),
                      total=row["price"]["total"], currency=row["price"]["currency"],
                      project=str(target / "verified-project.json"))
    except ti.Unverified as exc:
        result.update(reason=str(exc))
        if str(exc) == "no_feasible_candidate":
            result["verdict"] = "rejected"
    result["scope"] = report["scope"]
    if report.get("trials"):
        result["incomplete_trials"] = sum(bool(row["unresolved"] or row["price"]["status"] == "unresolved")
                                          for row in report["trials"])
        result.update(baseline=_brief(report["trials"][0]), evaluated=len(report["trials"]))
    with (target / "evidence.json").open("x", encoding="utf8") as stream:
        json.dump(dict(report, result=result), stream, ensure_ascii=True, allow_nan=False)
    if payload is not None:
        with (target / "verified-project.json").open("x", encoding="utf8") as stream:
            stream.write(payload)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="Verify a dual-opamp-v1 project with local TI models")
    parser.add_argument("project", type=Path)
    parser.add_argument("output_dir")
    parser.add_argument("--models", help="local TI ZIP or LIB directory")
    args = parser.parse_args(argv)
    try:
        project = json.loads(args.project.read_text(encoding="utf-8-sig"))
        result = verify(project, args.output_dir, models=args.models)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=True))
    return 0 if result["success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
