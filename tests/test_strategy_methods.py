"""Exercise published synthetic fixtures via the same Python API as the local CLI."""
from pathlib import Path
import json
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"elab-model/scripts"))
import strategy_cases as cases
sys.path.pop(0)


def example(identifier):
    parent = {"A10": "A08", "F01": "A04"}.get(identifier, identifier)
    file = next((ROOT/"elab-strategy/references/cards").glob(parent+"-*.md"))
    for text in re.findall(r"```json\n(.*?)\n```", file.read_text(), re.S):
        data = json.loads(text)
        if data.get("cases") and data["cases"][0]["id"] == identifier:
            return data
    raise AssertionError("Example not found: " + identifier)


def result(identifier, **updates):
    data = example(identifier)
    data["cases"][0].update(updates)
    return cases.calculate(data)["cases"][0]


class TestStrategyMethods(unittest.TestCase):
    def test_wheel_inventory_and_budget(self):
        r = result("A06")
        self.assertEqual([x["shares"] for x in r["rows"]], [0,100,100,0])
        self.assertEqual(r["net_pl"], 1046)
        with self.assertRaises(ValueError):
            result("A06", initial_cash=9999)

    def test_protection_and_mismatch(self):
        r = result("A03")
        self.assertEqual((r["gap_days"], r["remaining_budget"], r["net_pl"]), (3,-6,1694))
        self.assertEqual(result("F03")["proxy_minus_direct"], -2000)
        with self.assertRaises(ValueError):
            result("F03", budget=1)

    def test_volatility_signals(self):
        self.assertAlmostEqual(result("E05")["midpoint_points"], 10)
        self.assertAlmostEqual(result("E05", direction="call-put")["midpoint_points"], -10)
        self.assertAlmostEqual(result("E06")["target_iv"], (2.2/30)**.5)
        with self.assertRaises(ValueError):
            result("E05", max_age_seconds=2)
        with self.assertRaises(ValueError):
            result("E06", target_days=60)
        data = example("E05")
        data["as_of"] = "2025-01-01"
        with self.assertRaises(ValueError):
            cases.calculate(data)

    def test_portfolios(self):
        r = result("F05")
        for mode in ("rebalance", "hold"):
            book = r[mode]
            self.assertAlmostEqual(sum(book["contribution"])-book["fees"], book["final_value"]-100)
        self.assertAlmostEqual(r["hold"]["final_value"], 110)
        self.assertAlmostEqual(r["rebalance"]["final_value"], 114.76953908)
        self.assertAlmostEqual(result("F06")["rows"][-1]["correlation"], 1)
        self.assertIsNone(result("F06", window=2)["rows"][0]["correlation"])

    def test_explicit_legs(self):
        self.assertEqual(result("A10")["max_pl"], 599)
        self.assertEqual(result("C05")["min_pl"], -801)
        self.assertEqual(result("F04")["worse_at"], [70, 130])
        with self.assertRaises(ValueError):
            result("C05", structure="unspecified")
        with self.assertRaises(ValueError):
            result("A10", legs=[])

    def test_inverse_units(self):
        r = result("F01")
        self.assertAlmostEqual(r["rows"][1]["overlay_btc"], -.151)
        self.assertAlmostEqual(r["rows"][1]["total_usd"], 16125)
        data = example("F01")
        data["currency"] = "CNY"
        with self.assertRaises(ValueError):
            cases.calculate(data)

    def test_no_lookahead(self):
        q = example("G01")["cases"][0]
        q["large"][-1]["close"] = 124
        self.assertEqual(result("G01", **q), result("G01"))
        self.assertEqual(result("G02")["rows"][0]["top"], 100)
        self.assertEqual(result("G03")["confirmed"], 1)
        self.assertEqual(result("G03", cutoff="2025-01-03T16:00:00+08:00")["confirmed"], 0)

    def test_calendar_and_diagonal(self):
        r = result("C11")
        self.assertAlmostEqual(r["rows"][0]["far_per_unit"], 2.287150628)
        self.assertEqual(r["separate_assignment"]["far_days"], 50)
        d = result("C12")
        self.assertEqual(d["separate_assignment"]["net_shares"], -100)
        self.assertEqual(d["separate_assignment"]["remaining_long_calls"], 1)
        self.assertEqual(d["separate_roll"]["cost"], 853)
        self.assertAlmostEqual(d["separate_roll"]["rows"][0]["total"], 147.56537962)
        with self.assertRaises(ValueError):
            result("C12", far_iv=[])


if __name__ == "__main__":
    unittest.main()
