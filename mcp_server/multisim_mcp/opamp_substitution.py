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


def _qualification(cfg, candidates):
    if not isinstance(cfg, dict):
        raise ValueError("qualification 需要对象。")
    arrays = {"temperatures_c": (-40, 125, 2, 5), "load_pf": (0, 5000, 1, 4),
              "isolation_options_ohm": (0, 1000, 0, 3)}
    for key, (lo, hi, least, most) in arrays.items():
        seq = cfg.get(key)
        if not isinstance(seq, list) or not least <= len(seq) <= most:
            raise ValueError(f"请核对 {key} 的数量。")
        for value in seq:
            _numbers({key: value}, {key: (lo, hi)})
        if len(set(seq)) != len(seq):
            raise ValueError(f"{key} 有重复值。")
    _numbers({k: v for k, v in cfg.items() if k not in arrays}, dict(
        rf_ppm_c=(-500, 500), rg_ppm_c=(-500, 500), isolation_ohm=(0, 1000),
        offset_allowance_uv_c=(0, 100), max_drift_mv=(0, 500),
        max_peaking_db=(0, 40), max_noise_uv=(0, 10000),
        max_overshoot_pct=(0, 100), max_settling_us=(0, 17)))
    if 25 not in cfg["temperatures_c"]:
        raise ValueError("温扫须包含 25 °C 对照点。")
    points = len(cfg["temperatures_c"])*len(cfg["load_pf"])
    if points*(1+len(cfg["isolation_options_ohm"]))*candidates > 48:
        raise ValueError("候选和工况的乘积不能超过 48。")


def _validate(project):
    if not isinstance(project, dict) or project.get("kind") not in ("dual-opamp-v1", "dual-opamp-v2"):
        raise ValueError("需要 dual-opamp-v1 或 dual-opamp-v2 工程。")
    fields = {"kind", "circuit", "targets", "sourcing", "rf_options_ohm"}
    if project["kind"] == "dual-opamp-v2":
        fields.add("qualification")
    if project.keys() != fields:
        raise ValueError("工程字段不完整或有未知字段。")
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
    if "qualification" in project:
        _qualification(project["qualification"], len(screens["candidates"]["U1"])*(1+len(options)))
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
        if "qualification" in project:
            from .ti_corner_metrics import evaluate

            evaluate(project, exe, deadline, model, row, assess)
            return row
        dc, ac, recovered = ti.measure(exe, deadline, mpn, model, project["circuit"])
        row.update(assess(dc, ac, project["targets"]), dc=dc, ac=ac, recovered=recovered)
    except ti.Unverified as exc:
        row.setdefault("unresolved", []).append(str(exc))
        row.setdefault("failed", [])
    return row


def _brief(row):
    return {k: (round(v, 8) if isinstance(v, float) else v)
            for k, v in row.items() if k not in ("dc", "ac", "price", "corners")}


def _eligible(row):
    return not row["failed"] and not row["unresolved"] and row["price"]["status"] == "screened"


def _variants(project, mpn):
    c = project["circuit"]
    cfg = project.get("qualification")
    for rf in dict.fromkeys([c["rf_ohm"], *project["rf_options_ohm"]]):
        if not cfg:
            yield _copy(project, mpn, rf), False
            continue
        resistors = dict.fromkeys([cfg["isolation_ohm"], *cfg["isolation_options_ohm"]])
        for value in resistors:
            candidate = _copy(project, mpn, rf)
            candidate["qualification"].update(isolation_ohm=value,
                                              isolation_options_ohm=[v for v in resistors if v != value])
            yield candidate, value != cfg["isolation_ohm"]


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
        for candidate, isolation_change in _variants(project, mpn):
            ti.remaining(deadline)
            row = _evaluate(candidate, root, exe, deadline)
            rows.append(row)
            if "timeout" in row["unresolved"]:
                raise ti.Unverified("timeout")
            if len(rows) == 1 and "dc" not in row and "operating_points" not in row:
                raise ti.Unverified(row["unresolved"][0])
            if _eligible(row):
                rank = (Decimal(row["price"]["total"]), mpn != original,
                        row["rf_ohm"] != c["rf_ohm"], isolation_change, row["gain_error_pct"])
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
    if "qualification" in project:
        from .ti_corner_metrics import compare

        compare(selected, replay)
        return payload
    for key in ("dc", "ac"):
        if len(selected[key]) != len(replay[key]) or any(
            a[0] != b[0] or not math.isclose(a[1], b[1], rel_tol=1e-4, abs_tol=1e-6)
            for a, b in zip(selected[key], replay[key])
        ):
            raise ti.Unverified("replay_drift")
    return payload


def _new_target(output_dir, timeout, *, maximum=300):
    _numbers({"timeout": timeout}, {"timeout": (1, maximum)})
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
    return target


def verify(project, output_dir, *, timeout=120, engine_version=None, models=None):
    if isinstance(project, dict) and project.get("kind") == "rail-sar-v13":
        from .rail_c7 import verify as verify_c7

        return verify_c7(project, output_dir, timeout=timeout, engine_version=engine_version, models=models)

    if isinstance(project, dict) and project.get("kind") == "rail-sar-v17":
        from .rail_c11 import verify as verify_c11

        return verify_c11(project, output_dir, timeout=timeout, engine_version=engine_version, models=models)
    if isinstance(project, dict) and project.get("kind") == "rail-sar-v16":
        from .rail_c10 import verify as verify_c10

        return verify_c10(project, output_dir, timeout=timeout, engine_version=engine_version, models=models)

    if isinstance(project, dict) and project.get("kind") == "rail-sar-v15":
        from .rail_c9 import verify as verify_c9

        return verify_c9(project, output_dir, timeout=timeout, engine_version=engine_version, models=models)

    if isinstance(project, dict) and project.get("kind") == "rail-sar-v14":
        from .rail_c8 import verify as verify_c8

        return verify_c8(project, output_dir, timeout=timeout, engine_version=engine_version, models=models)

    if isinstance(project, dict) and project.get("kind") == "rail-sar-v12":
        from .rail_c6 import verify as verify_c6

        return verify_c6(project, output_dir, timeout=timeout, engine_version=engine_version, models=models)
    if isinstance(project, dict) and project.get("kind") == "rail-sar-v11":
        from .rail_c5 import verify as verify_c5

        return verify_c5(project, output_dir, timeout=timeout, engine_version=engine_version, models=models)
    if isinstance(project, dict) and project.get("kind") == "rail-sar-v10":
        from .rail_board import verify as verify_routed

        return verify_routed(project, output_dir, timeout=timeout, engine_version=engine_version, models=models)
    if isinstance(project, dict) and project.get("kind") == "rail-sar-v9":
        from .rail_drive import verify as verify_drive

        return verify_drive(project, output_dir, timeout=timeout, engine_version=engine_version, models=models)
    if isinstance(project, dict) and project.get("kind") == "rail-sar-v8":
        from .rail_plane import verify as verify_plane

        return verify_plane(project, output_dir, timeout=timeout, engine_version=engine_version, models=models)
    if isinstance(project, dict) and project.get("kind") == "rail-sar-v7":
        from .rail_robust import verify as verify_robust

        return verify_robust(project, output_dir, timeout=timeout, engine_version=engine_version, models=models)
    if isinstance(project, dict) and project.get("kind") == "rail-sar-v6":
        from .inrush import verify as verify_inrush

        return verify_inrush(project, output_dir, timeout=timeout, engine_version=engine_version, models=models)
    if isinstance(project, dict) and project.get("kind") == "rail-sar-v5":
        from .closed_buck import verify as verify_closed

        return verify_closed(project, output_dir, timeout=timeout, engine_version=engine_version, models=models)
    if isinstance(project, dict) and project.get("kind") == "rail-sar-v4":
        from .buck_design import verify as verify_buck

        return verify_buck(project, output_dir, timeout=timeout, engine_version=engine_version, models=models)
    if isinstance(project, dict) and project.get("kind") in ("rail-sar-v1", "rail-sar-v2", "rail-sar-v3"):
        from .rail_sar import verify as verify_chain

        return verify_chain(project, output_dir, timeout=timeout, engine_version=engine_version, models=models)
    screens = _validate(project)
    target = _new_target(output_dir, timeout)
    root = models or os.getenv("MULTISIM_MCP_TI_MODELS")
    deadline = time.monotonic() + timeout
    report = dict(source=project, candidates=screens, section_pads=ti.PADS, scope="dc_ac_27C",
                  models={mpn: dict(name=name, sha256=digest, url="https://www.ti.com/lit/zip/"+doc)
                          for mpn, (name, doc, digest) in ti.MODELS.items()})
    if "qualification" in project:
        report.update(scope="model_corners_dc_ac_step_noise", noise_band_hz=[10, 100000],
                      step_window_us=[2, 20.05, 40], offset_drift_verified=False)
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
    if "qualification" in project:
        result["offset_drift_verified"] = False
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
    parser = argparse.ArgumentParser(description="Verify a dual-opamp-v1/v2 or rail-sar-v1/v2/v3/v4/v5/v6/v7/v8/v9/v10/v11/v12/v13/v14/v15/v16/v17 project with local models (v5/v6/v7/v8/v9/v10/v11/v12/v13/v14/v15/v16/v17 also require LTspice)")
    parser.add_argument("project", type=Path)
    parser.add_argument("output_dir")
    parser.add_argument("--models", help="local TI ZIP or LIB directory")
    parser.add_argument("--timeout", type=float, default=120, help="simulation budget in seconds (1-300, up to 600 for rail-sar-v3/v4/v5/v6/v7/v8/v9/v10/v11/v12/v13/v14/v15, up to 1800 for rail-sar-v16/v17)")
    args = parser.parse_args(argv)
    try:
        project = json.loads(args.project.read_text(encoding="utf-8-sig"))
        result = verify(project, args.output_dir, models=args.models, timeout=args.timeout)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=True))
    return 0 if result["success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
