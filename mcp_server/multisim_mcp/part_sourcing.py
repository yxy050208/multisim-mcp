"""Offline, bounded whole-BOM screening. Never grants manufacturing approval."""
from __future__ import annotations

import hashlib
import itertools
import json
import math
import re
from collections import Counter
from datetime import date
from decimal import Decimal
from pathlib import Path

from .model_provenance import has_declared_model_license, validated_model_source


def _check(value, message):
    if not value:
        raise ValueError(message)


def _fields(obj, allowed, name):
    _check(isinstance(obj, dict) and not obj.keys() - set(allowed.split()), f"请核对 {name} 字段。")


def _integer(value, minimum=1):
    _check(type(value) is int and minimum <= value <= 10**9, "数量必须是范围内的整数。")
    return value


def _amount(value):
    _check(type(value) in (int, float, str) and re.fullmatch(r"\d{1,10}(?:\.\d{1,8})?", str(value)),
           "金额须为非负十进制数，最多八位小数。")
    return Decimal(str(value))


def _day(value):
    _check(isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value), "请使用 YYYY-MM-DD。")
    return date.fromisoformat(value)


def _offer(raw, currency, as_of, age):
    _fields(raw, "currency source dated tiers stock moq multiple", "quotes")
    _check(isinstance(raw.get("source"), str) and 0 < len(raw["source"].strip()) <= 256,
           "报价须标注来源或单号。")
    tiers = raw.get("tiers")
    _check(isinstance(tiers, list) and 1 <= len(tiers) <= 32, "请提供阶梯价。")
    _check(isinstance(raw.get("currency"), str) and re.fullmatch("[A-Z]{3}", raw["currency"]), "缺少报价币种。")
    prices = {}
    for pair in tiers:
        _check(isinstance(pair, list) and len(pair) == 2, "阶梯价格式为 [起订数量, 单价]。")
        qty, amount = _integer(pair[0]), _amount(pair[1])
        _check(qty not in prices and amount > 0, "阶梯数量须唯一，单价须大于零。")
        prices[qty] = amount
    issues = []
    if raw.get("currency") != currency:
        issues.append("currency_mismatch")
    if not 0 <= (as_of - _day(raw.get("dated"))).days <= age:
        issues.append("quote_out_of_date")
    return dict(tiers=sorted(prices.items()), stock=_integer(raw["stock"], 0) if "stock" in raw else None,
                moq=_integer(raw.get("moq", 1)), multiple=_integer(raw.get("multiple", 1)), issues=issues)


def _line(part, needed, offer, require_stock):
    if not offer:
        return {"mpn": part, "needed": needed, "unknown": ["no_quote"]}
    step = offer["multiple"]
    qty = ((max(needed, offer["moq"]) + step - 1) // step) * step
    price = next((price for n, price in reversed(offer["tiers"]) if n <= qty), None)
    line = dict(mpn=part, needed=needed, order=qty)
    unknown = offer["issues"].copy()
    if price is None:
        unknown.append("tier_unavailable")
    if offer["stock"] is None:
        line["stock"] = "unknown"
        if require_stock:
            unknown.append("no_stock_evidence")
    elif not offer["issues"] and qty > offer["stock"]:
        line["failed"] = ["insufficient_stock"]
    if unknown:
        line["unknown"] = unknown
    else:
        line.update(unit=str(price), cost=str(qty * price))
    return line


def _binding(raw, record):
    """Check identity and terminal order only. Never load or execute a netlist."""
    _fields(raw, "source text terminals", "models")
    _check(isinstance(raw.get("source"), dict), "缺少模型来源。")
    src = validated_model_source(raw["source"])
    text = raw.get("text")
    _check(isinstance(text, str) and len(text) <= 65536, "请提供小型 UTF-8 模型文本。")
    if hashlib.sha256(text.encode("utf-8")).hexdigest() != src["sha256"]:
        return "model_hash_mismatch"
    headers = re.findall(r"(?im)^[ \t]*\.subckt[ \t]+([^\r\n]+)", text)
    if len(headers) != 1 or not re.search(r"(?im)^[ \t]*\.ends\b", text):
        return "model_header_unknown"
    tokens = headers[0].split()
    if not tokens or tokens[0].casefold() != src["name"].casefold():
        return "model_name_mismatch"
    pins = raw.get("terminals")
    if (not isinstance(pins, list) or not all(isinstance(v, str) for v in pins)
            or len(set(pins)) != len(pins) or set(pins) != set(record["pins"])):
        return "model_pin_mismatch"
    if tokens[1:] != [record["pins"][pin] for pin in pins]:
        return "model_pin_mismatch"
    if not src["uri"] or not has_declared_model_license(src["license"]):
        return "model_source_unknown"
    return "header_checked"


def _screen(item, part, catalog, models, require_model):
    base, candidate = catalog.get(item["mpn"]), catalog.get(part)
    failed, unknown = [], []
    if not base or not candidate:
        unknown.append("part_unlisted")
    else:
        if base["family"] != candidate["family"]:
            failed.append("family_mismatch")
        if base["package"] != candidate["package"]:
            failed.append("package_mismatch")
        pins = candidate["pins"]
        for pad, func in item.get("pins", base["pins"]).items():
            if pins.get(pad) != func:
                failed.append(f"pin:{pad}")
        if pins != base["pins"]:
            failed.append("pinout_mismatch")
        if "pins" in item and pins.keys() - item["pins"].keys():
            unknown.append("incomplete_pin_map")
        if not item.get("limits"):
            unknown.append("no_electrical_limits")
        for key, bounds in item.get("limits", {}).items():
            value = candidate["ratings"].get(key)
            if value is None:
                unknown.append(key)
            elif not bounds.get("min", -math.inf) <= value <= bounds.get("max", math.inf):
                failed.append(key)
        if candidate["family"] in ("ldo", "buck"):
            vin = item.get("limits", {}).get("vin_min_v", {}).get("max")
            if vin is not None and vin <= candidate["ratings"]["vout_v"]:
                failed.append("no_input_headroom")
    model = models.get(part, "model_missing")
    if require_model or part in models:
        if model.endswith("_mismatch"):
            failed.append(model)
        elif model != "header_checked":
            unknown.append(model)
    result = dict(mpn=part, failed=failed, unknown=unknown, model=model)
    if "operating" in item and base and candidate and base["family"] == candidate["family"]:
        from .part_operating import check

        result["operating"] = check(candidate, item["operating"], failed, unknown)
    return result


def _validate_item(item):
    _fields(item, "ref mpn alternates limits pins operating", "items")
    _check(isinstance(item.get("ref"), str) and re.fullmatch(r"[A-Z][A-Z0-9_]{0,31}", item["ref"]),
           "位号须为大写字母开头的短标识。")
    alts = item.get("alternates", [])
    _check(isinstance(alts, list) and len(alts) <= 7, "每个位号最多 7 个备选料。")
    parts = [item.get("mpn"), *alts]
    _check(all(isinstance(v, str) and re.fullmatch(r"[A-Z0-9,._/-]{1,48}", v) for v in parts)
           and len(set(parts)) == len(parts), "请核对原厂完整料号，避免重复。")
    if "operating" in item:
        _check(isinstance(item["operating"], dict), "operating 应为工况对象。")
    pins = item.get("pins", {})
    _check(isinstance(pins, dict) and len(pins) <= 64
           and all(isinstance(v, str) and v for v in pins.values()), "请提供焊盘号到功能的映射。")
    limits = item.get("limits", {})
    _check(isinstance(limits, dict) and len(limits) <= 32, "请核对 limits。")
    for bounds in limits.values():
        _fields(bounds, "min max", "limits")
        _check(bounds and all(type(v) in (float, int) and abs(v) <= 1e12 for v in bounds.values())
               and bounds.get("min", -math.inf) <= bounds.get("max", math.inf), "额定参数范围无效。")
    return parts


def review_bom(request: dict) -> dict:
    """Evaluate explicit alternatives and rank the least costly feasible combination."""
    _fields(request, "items boards quotes models currency as_of max_age_days budget require_stock "
            "require_model example_prices detail", "sourcing")
    for flag in ("require_stock", "require_model", "example_prices", "detail"):
        _check(type(request.get(flag, False)) is bool, f"{flag} 应为布尔值。")
    items = request.get("items")
    _check(isinstance(items, list) and 1 <= len(items) <= 48, "请提供 1 至 48 个位号。")
    choices = [_validate_item(item) for item in items]
    refs = [item["ref"] for item in items]
    _check(len(set(refs)) == len(refs), "位号重复。")
    count = math.prod(map(len, choices))
    _check(count <= 4096, "组合超过 4096，请缩小候选范围。")
    parts = sorted(set(itertools.chain.from_iterable(choices)))
    boards = _integer(request.get("boards", 1))
    as_of = _day(request["as_of"]) if "as_of" in request else date.today()
    age = _integer(request.get("max_age_days", 30), 0)
    currency = request.get("currency", "USD")
    _check(isinstance(currency, str) and re.fullmatch("[A-Z]{3}", currency), "请使用三位币种代码。")
    budget = _amount(request["budget"]) if "budget" in request else None
    data = json.loads((Path(__file__).parent / "compatibility" / "sourcing-v1.json").read_text(encoding="utf8"))
    catalog = data["parts"]
    for field in ("quotes", "models"):
        obj = request.get(field, {})
        _check(isinstance(obj, dict) and not obj.keys() - set(parts), f"请核对 {field} 的料号。")
    models = {}
    for part, raw in request.get("models", {}).items():
        _check(part in catalog, "目录缺少该模型的引脚资料。")
        models[part] = _binding(raw, catalog[part])
    offers, sources = {}, {}
    for part in parts:
        if part in request.get("quotes", {}):
            raw = request["quotes"][part]
            origin = "supplied"
        elif request.get("example_prices") and part in data["examples"]:
            raw = data["examples"][part]
            origin = "historical_example"
        else:
            continue
        offers[part] = _offer(raw, currency, as_of, age)
        sources[part] = dict(origin=origin, **raw)

    screens = {item["ref"]: [_screen(item, part, catalog, models, request.get("require_model"))
                             for part in options] for item, options in zip(items, choices)}
    best = None
    counts = Counter()
    examples = {}
    for combination in itertools.product(*screens.values()):
        selection = [row["mpn"] for row in combination]
        lines = [_line(part, n * boards, offers.get(part), request.get("require_stock"))
                 for part, n in Counter(selection).items()]
        failed = {key for row in (*combination, *lines) for key in row.get("failed", [])}
        unknown = {key for row in (*combination, *lines) for key in row.get("unknown", [])}
        subtotal = sum(Decimal(row["cost"]) for row in lines if "cost" in row)
        if budget is not None and subtotal > budget:
            failed.add("over_budget")
        if failed or unknown:
            status = "rejected" if failed else "unresolved"
            counts[status] += 1
            examples.setdefault(status, dict(failed=sorted(failed), unknown=sorted(unknown),
                                              selection=dict(zip(refs, selection)), lines=lines))
            continue
        counts["feasible"] += 1
        changes = sum(item["mpn"] != part for item, part in zip(items, selection))
        rank = subtotal, changes, selection
        if best is None or rank < best[0]:
            best = rank, lines
    result = dict(status="screened" if best else ("unresolved" if counts["unresolved"] else "rejected"),
                  evaluated=count, counts=dict(counts), currency=currency, as_of=as_of.isoformat(),
                  example_prices=any(s["origin"] == "historical_example" for s in sources.values()),
                  scope="declared_limits_only", simulation_verified=False, purchase_approved=False)
    if best:
        (cost, changes, selection), lines = best
        result.update(total=str(cost), substitutes=changes, selection=dict(zip(refs, selection)), lines=lines,
                      model_headers_checked=all(models.get(part) == "header_checked" for part in selection))
    else:
        case = examples[result["status"]]
        result.update(failed=case["failed"], unknown=case["unknown"])
    if any("operating" in item for item in items):
        result["operating_scope"] = "rating_screen_only"
    if request.get("detail"):
        result.update(candidates=screens, quotes=sources, examples=examples,
                      catalog={part: catalog[part] for part in parts if part in catalog})
    return result
