"""Offline purchasing screens must fail closed without starting a worker."""
import hashlib
import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from multisim_mcp.cli import main
from multisim_mcp.part_sourcing import review_bom


MPN = "TLV75533PDBVR"
ALT = "TLV73333PDBVR"
FET = "2N7002,215"
EXAMPLE = Path(__file__).resolve().parents[2] / "examples/sourcing-v1.json"


def quote(**fields):
    return {"source": "fixture", "currency": "USD", "dated": "2026-12-15",
            "tiers": [[1, "0.51"], [10, "0.30"]], **fields}


def bom(**fields):
    return {"boards": 5, "as_of": "2026-12-15", "quotes": {MPN: quote()},
            "items": [dict(ref="U1", mpn=MPN, limits={"iout_max_ma": {"min": 200}})], **fields}


class SourcingTests(unittest.TestCase):
    def test_five_families(self):
        data = json.loads(EXAMPLE.read_bytes())
        result = review_bom(data)
        self.assertEqual(result["counts"], {"feasible": 1, "rejected": 3})
        self.assertEqual(result["selection"]["U1"], ALT)
        self.assertEqual(result["total"], "43.76000")
        self.assertFalse(result["purchase_approved"] or result["simulation_verified"])
        self.assertLess(len(json.dumps(result)), 1250)
        detailed = review_bom(dict(data, detail=True))
        self.assertEqual(len(detailed["catalog"]), 7)
        self.assertIn("max_sps", detailed["candidates"]["U2"][1]["failed"])
        self.assertTrue(all(v["source"].startswith("https:") for v in detailed["quotes"].values()))

    def test_on_demand_preserves_amplifier_selection(self):
        from multisim_mcp.tool_discovery import ToolWindow

        window = ToolWindow(["run_ac_sweep", "lookup_component_mapping", *"abcde"], True)
        self.assertEqual(window.search("选型")["tools"], ["run_ac_sweep", "lookup_component_mapping"])
        self.assertEqual(window.search("采购")["tools"], ["lookup_component_mapping"])

    def test_cli(self):
        for flags, code in [([], 0), (["--backend", "kicad"], 2)]:
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(main(["capabilities", "--sourcing", str(EXAMPLE), "--json", *flags]), code)
            if not code:
                self.assertEqual(json.loads(out.getvalue())["status"], "screened")

    def test_aggregate_tier_and_inventory(self):
        req = bom(require_stock=True)
        req["items"].append(dict(req["items"][0], ref="U2"))
        self.assertIn("no_stock_evidence", review_bom(req)["unknown"])
        req["quotes"][MPN].update(stock=9)
        self.assertIn("insufficient_stock", review_bom(req)["failed"])
        req["quotes"][MPN].update(stock=10)
        self.assertEqual(review_bom(req)["total"], "3.00")

    def test_quantities_budget_and_precision(self):
        req = bom(quotes={MPN: quote(moq=10, multiple=6)}, budget="3.59")
        self.assertIn("over_budget", review_bom(req)["failed"])
        req.update(budget="3.60")
        self.assertEqual(review_bom(req)["lines"][0]["order"], 12)

    def test_unknown_and_invalid_prices_are_not_free(self):
        for fields, cause in [({"currency": "CNY"}, "currency_mismatch"),
                              ({"dated": "2026-10-01"}, "quote_out_of_date"),
                              ({"dated": "2026-12-16"}, "quote_out_of_date"),
                              ({"tiers": [[6, 1]]}, "tier_unavailable")]:
            result = review_bom(bom(quotes={MPN: quote(**fields)}, example_prices=True))
            self.assertIn(cause, result["unknown"])
            self.assertNotIn("total", result)
        self.assertIn("no_quote", review_bom(bom(quotes={}))["unknown"])

    def test_cheapest_legal_assignment_is_global(self):
        req = bom(quotes={MPN: quote(tiers=[[1, "0.40"], [10, "0.15"]]),
                          ALT: quote(tiers=[[1, "0.20"]])})
        req["items"][0]["alternates"] = [ALT]
        req["items"].append(dict(ref="U2", mpn=MPN, limits={"iout_max_ma": {"min": 400}}))
        self.assertEqual(review_bom(req)["total"], "1.50")

    def test_package_pins_and_pad(self):
        req = bom(detail=True)
        req["items"][0].update(alternates=[FET], pins={"2": "EN"})
        report = review_bom(req)
        self.assertIn("pin:2", report["failed"])
        self.assertIn("package_mismatch", report["candidates"]["U1"][1]["failed"])
        req["quotes"] = {}
        req["items"][0] = dict(ref="U1", mpn="TPS62162DSGR", pins={"1": "PGND"},
                               limits={"vin_max_v": {"min": 12}})
        self.assertIn("incomplete_pin_map", review_bom(req)["unknown"])
        req["items"][0]["pins"]["EP"] = "VIN"
        self.assertIn("pin:EP", review_bom(req)["failed"])

    def test_adc_resolution_and_headroom(self):
        req = bom(items=[dict(ref="U1", mpn="ADS1015IDGSR", limits={"bits": {"min": 16}})], quotes={})
        self.assertIn("bits", review_bom(req)["failed"])
        req = bom()
        req["items"][0]["limits"] = {"vin_min_v": {"max": 3.2}}
        self.assertIn("no_input_headroom", review_bom(req)["failed"])

    def test_missing_evidence(self):
        for field, cause in [({"limits": {}}, "no_electrical_limits"),
                             ({"mpn": "UNLISTED"}, "part_unlisted"),
                             ({"limits": {"rds_3v3": {"max": 1}}}, "rds_3v3")]:
            req = bom(quotes={})
            req["items"][0].update(field)
            self.assertIn(cause, review_bom(req)["unknown"])

    def test_model_metadata_and_declared_terminal_order(self):
        req = bom(items=[dict(ref="Q1", mpn=FET, limits={"vds_abs_max_v": {"min": 48}})],
                  quotes={FET: quote()}, require_model=True)
        self.assertIn("model_missing", review_bom(req)["unknown"])
        text = ".subckt sample D G S\nR1 D S 1Meg\n.ends sample"
        src = dict(name="sample", uri="urn:test", sha256=hashlib.sha256(text.encode()).hexdigest())
        model = dict(source=src, text=text, terminals=["3", "1", "2"])
        req.update(models={FET: model})
        self.assertIn("model_source_unknown", review_bom(req)["unknown"])
        src["license"] = "MIT"
        result = review_bom(req)
        self.assertTrue(result["model_headers_checked"])
        self.assertFalse(result["simulation_verified"])
        self.assertNotIn(text, json.dumps(result))
        model["terminals"].reverse()
        self.assertIn("model_pin_mismatch", review_bom(req)["failed"])
        model["text"] += "\n"
        self.assertIn("model_hash_mismatch", review_bom(req)["failed"])

    def test_malformed_and_oversized(self):
        for fields in [dict(boards=True), dict(quotes={MPN: quote(tiers=[[1, 0]])}),
                       dict(items=[]), dict(require_stock="true"), dict(price=0),
                       dict(items=bom()["items"] * 2),
                       dict(items=[dict(ref=f"U{i}", mpn=MPN, alternates=[ALT]) for i in range(13)])]:
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                review_bom(bom(**fields))
