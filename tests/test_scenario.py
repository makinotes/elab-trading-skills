"""Differential and failure cases for the stdin-only teaching interface."""
import json
from pathlib import Path
import re
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "elab-model/scripts"
sys.path.insert(0, str(SCRIPTS))
import scenario
import strategy_cases
sys.path.pop(0)


def fixtures():
    for card in (ROOT/"elab-strategy/references/cards").glob("*.md"):
        for text in re.findall(r"```json\n(.*?)\n```", card.read_text(), re.S):
            data = json.loads(text)
            for c in data.get("cases", []):
                yield c["id"], data


class ScenarioTest(unittest.TestCase):
    def setUp(self):
        self.data = dict(fixtures())
        self.payoff = dict(id="payoff", single_expiry=True, shares=60, stock_cost=34,
                           multiplier=30, fees=3, prices=[18, 36, 50],
                           legs=[["put", 2, 31, 1.5], ["call", -2, 39, .5]])
        self.delivery = dict(id="call_delivery", physical=True, shares=45, stock_cost=30,
                             multiplier=25, fees=2, legs=[["call", -3, 40, 1.2]])

    def one(self, k):
        return self.data[k]["cases"][0]

    def test_all_numbered_examples_keep_their_contract(self):
        self.assertEqual(len(self.data), 36)
        self.assertEqual(set(self.data), set(strategy_cases.PATTERNS) | set(strategy_cases.METHODS))
        for k, data in self.data.items():
            with self.subTest(case=k):
                self.assertEqual(scenario.evaluate(self.one(k)), strategy_cases.calculate(data)["cases"][0])

    def test_portfolio_cash_and_boundaries(self):
        p = scenario.evaluate(self.payoff)
        self.assertEqual([x["stock_alone"] for x in p["rows"]], [-960, 120, 960])
        self.assertEqual([x["total"] for x in p["rows"]], [-243, 57, 237])
        self.assertEqual(p["breakevens"], [35.05])
        self.assertEqual((p["min_pl"], p["max_pl"]), (-243, 237))

    def test_exposed_and_protected(self):
        over = scenario.evaluate(dict(self.payoff, shares=30))
        self.assertEqual(over["uncovered_call_units"], 30)
        self.assertIsNone(over["min_pl"])
        covered = scenario.evaluate(dict(self.payoff, shares=30, legs=self.payoff["legs"]+[["call",1,42,1]]))
        self.assertEqual(covered["uncovered_call_units"], 0)
        self.assertIsNotNone(covered["min_pl"])

    def test_call_delivery_and_buyback(self):
        d = scenario.evaluate(dict(self.delivery, cover_price=50))
        self.assertEqual(d["delivery_cash"], 3000)
        self.assertEqual(d["stock_after"], -30)
        self.assertEqual(d["unprotected_short_shares"], 30)
        self.assertEqual(d["after_full_cover"]["closed_pl"], 238)
        legs = self.delivery["legs"]+[["call",1,45,.3]]
        d = scenario.evaluate(dict(self.delivery, legs=legs, expiry_prices=[60]))
        self.assertEqual(d["long_call_units"], 25)
        self.assertEqual(d["unprotected_short_shares"], 5)
        self.assertAlmostEqual(d["rows"][0]["total"], 305.5)
        d = scenario.evaluate(dict(self.delivery, legs=legs, cover_price=50))
        self.assertIsNone(d["after_full_cover"]["closed_pl"])

    def test_mixed_terms_and_invalid_contracts(self):
        bad = [dict(self.payoff, single_expiry=False), dict(self.payoff, fees=-2),
               dict(self.payoff, legs=[["call", True, 10, 2]]),
               dict(self.payoff, legs=[["put", -.1, 10, 2]]),
               dict(self.payoff, legs=[["put", 1, 10, 2, 6]]),
               dict(self.delivery, physical=False), dict(self.delivery, cover_price=50, expiry_prices=[55]),
               dict(self.delivery, legs=[["put", -1, 20, 4]])]
        for c in bad:
            with self.subTest(case=c), self.assertRaises(ValueError):
                scenario.evaluate(c)

    def test_observed_far_mark_and_separate_delivery(self):
        c = self.one("C12")
        for key in ("roll", "rate", "dividend", "far_iv"):
            c.pop(key)
        r = scenario.evaluate(dict(c, far_marks=[11,22]))
        self.assertEqual([x["total"] for x in r["rows"]], [99, 199])
        self.assertEqual(r["separate_assignment"]["far_days"], 50)
        with self.assertRaises(ValueError):
            scenario.evaluate(dict(c, far_marks=[11,22], far_iv=[.31]))
        with self.assertRaises(ValueError):
            scenario.evaluate(dict(c, far_marks=[11]))

    def test_undated_cycles_and_returns(self):
        c = self.one("A06")
        for t in c["cycles"]:
            del t["start"], t["end"]
        self.assertEqual(scenario.evaluate(dict(c, ordered=True))["net_pl"], 1046)
        for k in ("F05", "F06"):
            c = self.one(k)
            seq = [r["returns"] for r in c["periods"]]
            actual = scenario.evaluate(dict(c, ordered=True, periods=seq))
            key = "difference" if k == "F05" else "stress"
            self.assertEqual(actual[key], scenario.evaluate(c)[key])
            with self.assertRaises(ValueError):
                scenario.evaluate(dict(c, ordered=True, periods=[seq[0][1:]]))

    def test_unobserved_future_does_not_change_a_signal(self):
        for k in ("G02", "G03"):
            c = self.one(k)
            seq = [[r["high"],r["low"],r["close"]] for r in c["bars"]]
            c.update(ordered=True, bars=seq, cutoff=3)
            a = scenario.evaluate(c)
            self.assertTrue(a["pending"])
            seq[-1] = [250, 1, 80]
            self.assertEqual(scenario.evaluate(c), a)
            self.assertFalse(scenario.evaluate(dict(c, cutoff=4))["pending"])

    def test_no_upper_filter_is_not_no_validation(self):
        c = self.one("E05")
        del c["iv_ceiling"]
        self.assertAlmostEqual(scenario.evaluate(c)["midpoint_points"], 10)
        with self.assertRaises(ValueError):
            scenario.evaluate(dict(c, max_age_seconds=0))
        with self.assertRaises((KeyError, ValueError)):
            strategy_cases.calculate(self.data["E05"])

    def test_batch_or_error_no_partial_output(self):
        cmd = [sys.executable,"-B",str(SCRIPTS/"scenario.py")]
        for bad in ['[]','{"id":"a","id":"a"}',json.dumps([self.payoff,{}])]:
            p = subprocess.run(cmd,input=bad,text=True,capture_output=True)
            self.assertEqual((p.returncode,p.stdout),(2,""))
            self.assertNotIn("Traceback",p.stderr)
        p = subprocess.run(cmd,input=json.dumps([self.payoff,self.delivery]),text=True,capture_output=True,check=True)
        self.assertEqual(len(json.loads(p.stdout)["cases"]),2)


if __name__ == "__main__":
    unittest.main()
