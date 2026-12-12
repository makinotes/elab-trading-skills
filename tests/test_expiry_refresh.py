"""Synthetic one-set option books. No market, account or external services."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "elab-model/scripts"))
import expiry_refresh as model
sys.path.pop(0)


def case(key, strikes, **overrides):
    return dict(dict(strategy=key, name="Synthetic", expiry="2025-01-17", symbol="XYZ",
                     strikes=strikes, budget=10000, fees=0, shocks=[-100, -5, 0, 5, 10, 30]),
                **overrides)


def book(spec, quotes, spot=100):
    return dict(spot=spot, as_of="2025-01-03", quotes=[
        dict(kind=kind, strike=strike, expiry=expiry, bid=bid, ask=ask, ask_size=2, bid_size=2)
        for (kind, expiry, strike), (bid, ask) in zip(model.legs(spec), quotes)])


def values(result):
    return {name: value for name, value, unit in result["metrics"]}


class ExpiryRefresh(unittest.TestCase):
    def check(self, spec, kinds, signed, quotes, amounts, expected, within=True, spot=100):
        snapshot = book(spec, quotes, spot)
        original = deepcopy((spec, snapshot))
        clean = model.validate(spec)
        self.assertEqual(model.legs(clean), [
            ("call" if kind == "C" else "put", spec["expiry"], strike)
            for kind, strike in zip(kinds, spec["strikes"])])
        result = model.evaluate(clean, snapshot)
        self.assertEqual(original, (spec, snapshot))
        self.assertEqual(result["sides"], ["buy" if n > 0 else "sell" for n in signed])
        self.assertEqual(result["quantities"], list(map(abs, signed)))
        self.assertEqual(result["scenarios"], [list(x) for x in zip(spec["shocks"], expected)])
        self.assertEqual([row[1] for row in result["metrics"][:4]], amounts)
        self.assertTrue(all(row[2] in ("USD", "股", "") for row in result["metrics"]))
        self.assertIs(result["within_budget"], within)
        json.dumps(result, allow_nan=False)
        return values(result)

    def test_a01_call_debit_includes_one_fee(self):
        spec = case("A01", [100], fees=1.25, budget=401.24)
        m = self.check(spec, "C", [1], [(3.9, 4)], [401.25, 401.25, "无上限", "104.0125"],
                       [-401.25, -401.25, -401.25, 98.75, 598.75, 2598.75], False)
        self.assertEqual(m["买 Call 全部行权需款"], 10000)
        self.assertEqual(m["预算余额"], -.01)

    def test_a02_floor_vs_holdings_cost_and_spot(self):
        spec = case("A02", [95], basis=92, budget=799.99)
        m = self.check(spec, "P", [1], [(2.8, 3)], [300, 0, "无上限", "95 及以下"],
                       [0, 0, 500, 1000, 1500, 3500], False)
        self.assertEqual(m["从现价最多亏"], 800)
        self.assertEqual(m["买 Put 行权交股"], 100)
        self.check(dict(spec, basis=85, budget=800), "P", [1], [(2.8, 3)],
                   [300, 0, "无上限", "全段盈利"], [700, 700, 1200, 1700, 2200, 4200])

    def test_a07_collar_budget_uses_larger_cost_loss(self):
        spec = case("A07", [95, 110], basis=109, budget=1500)
        m = self.check(spec, "PC", [1, -1], [(2.9, 3), (2, 2.2)],
                       [100, 1500, 0, "110 及以上"], [-1500, -1500, -1000, -500, 0, 0])
        self.assertEqual(m["从现价最多亏"], 600)
        self.assertEqual(m["卖 Call 全部指派交股"], 100)
        self.check(dict(spec, basis=110), "PC", [1, -1], [(2.9, 3), (2, 2.2)],
                   [100, 1600, -100, "无法回本"], [-1600, -1600, -1100, -600, -100, -100], False)

    def test_a08_long_dated_call(self):
        spec = case("A08", [70], expiry="2026-12-18")
        self.check(spec, "C", [1], [(36, 37)], [3700, 3700, "无上限", "107"],
                   [-3700, -1200, -700, -200, 300, 2300])

    def test_a09_synthetic_long_requires_assignment_cash(self):
        spec = case("A09", [100, 100], fees=2, budget=11000)
        m = self.check(spec, "CP", [1, -1], [(4.9, 5), (4, 4.3)], [102, 10102, "无上限", "101.02"],
                       [-10102, -602, -102, 398, 898, 2898], None)
        self.assertEqual(m["卖 Put 指派接股需款"], 10000)
        self.assertNotIn("预算余额", m)

    def test_a11_put_zero_floor_and_excessive_fees(self):
        spec = case("A11", [100], fees=2)
        self.check(spec, "P", [1], [(3.8, 4)], [402, 402, 9598, "95.98"],
                   [9598, 98, -402, -402, -402, -402])
        self.check(case("A11", [2], fees=101), "P", [1], [(.5, 1)],
                   [201, 201, -1, "无法回本"], [-1, -201, -201, -201, -201, -201])

    def test_a12_unlimited_loss_even_without_a_high_shock(self):
        spec = case("A12", [110], fees=2, shocks=[0])
        m = self.check(spec, "C", [-1], [(3, 3.2)], [298, "无上限", 298, "112.98"], [298], None)
        self.assertNotIn("预算余额", m)
        self.check(dict(spec, fees=300), "C", [-1], [(3, 3.2)],
                   [0, "无上限", 0, "110 及以下"], [0], None)
        self.check(dict(spec, fees=301), "C", [-1], [(3, 3.2)],
                   [1, "无上限", -1, "无法回本"], [-1], None)

    def test_b03_bear_call_credit(self):
        spec = case("B03", [105, 110], fees=2)
        self.check(spec, "CC", [-1, 1], [(3, 3.1), (.9, 1)], [198, 302, 198, "106.98"],
                   [198, 198, 198, 198, -302, -302])

    def test_b04_bear_put_no_stock(self):
        spec = case("B04", [85, 95])
        m = self.check(spec, "PP", [-1, 1], [(1, 1.2), (2.9, 3)], [200, 200, 800, "93"],
                       [800, -200, -200, -200, -200, -200])
        self.assertEqual(m["卖 Put 指派接股需款"], 8500)

    def test_b05_call_ratio_debit_and_flat_segment(self):
        spec = case("B05", [100, 110], fees=2)
        m = self.check(spec, "CC", [1, -2], [(4.9, 5), (2, 2.2)],
                       [102, "无上限", 898, "101.02、118.98"], [-102, -102, -102, 398, 898, -1102], None)
        self.assertEqual(m["卖 Call 全部指派交股"], 200)
        self.assertEqual(m["较中间价增加的成本"], 25)
        self.assertNotIn("预算余额", m)
        self.check(dict(spec, fees=0), "CC", [1, -2], [(3.9, 4), (2, 2.2)],
                   [0, "无上限", 1000, "100 及以下、120"], [0, 0, 0, 500, 1000, -1000], None)

    def test_b06_backspread_worst_at_high_strike(self):
        spec = case("B06", [95, 105], budget=799)
        m = self.check(spec, "CC", [-1, 2], [(8, 8.2), (2.9, 3)], [200, 800, "无上限", "97、113"],
                       [200, 200, -300, -800, -300, 1700], False)
        self.assertEqual(m["买 Call 全部行权需款"], 21000)
        self.assertEqual(m["较中间价增加的成本"], 20)

    def test_c01_same_strike_straddle(self):
        self.check(case("C01", [100, 100]), "CP", [1, 1], [(3.9, 4), (3.8, 4)],
                   [800, 800, "无上限", "92、108"], [9200, -300, -800, -300, 200, 2200])

    def test_c02_strangle_nonnegative_roots_only(self):
        self.check(case("C02", [95, 105]), "PC", [1, 1], [(1.8, 2), (2.9, 3)],
                   [500, 500, "无上限", "90、110"], [9000, -500, -500, -500, 0, 2000])
        self.check(case("C02", [2, 105]), "PC", [1, 1], [(.9, 1), (2.9, 3)],
                   [400, 400, "无上限", "109"], [-200, -400, -400, -400, 100, 2100])

    def test_c07_equal_wing_fly(self):
        spec = case("C07", [95, 100, 105])
        m = self.check(spec, "CCC", [1, -2, 1], [(6.9, 7), (4, 4.2), (1.9, 2)],
                       [100, 100, 400, "96、104"], [-100, -100, 400, -100, -100, -100])
        self.assertEqual(m["卖 Call 全部指派交股"], 200)
        self.assertEqual(m["较中间价增加的成本"], 30)

    def test_c08_broken_wing_right_and_left_tails(self):
        spec = case("C08", [95, 100, 110], budget=549)
        m = self.check(spec, "CCC", [1, -2, 1], [(6.9, 7), (4, 4.1), (1.4, 1.5)],
                       [50, 550, 450, "95.5、104.5"], [-50, -50, 450, -50, -550, -550], False)
        self.assertEqual(m["标的归零损益"], -50)
        self.assertEqual(m["最高行权价及以上损益"], -550)
        self.check(case("C08", [90, 100, 105]), "CCC", [1, -2, 1], [(10.9, 11), (4, 4.1), (1.9, 2)],
                   [500, 500, 500, "95、105 及以上"], [-500, 0, 500, 0, 0, 0])

    def test_c09_four_call_condor_with_unequal_wings(self):
        spec = case("C09", [90, 95, 105, 115])
        m = self.check(spec, "CCCC", [1, -1, -1, 1], [(11.9, 12), (8, 8.1), (3, 3.1), (.9, 1)],
                       [200, 700, 300, "92、108"], [-200, 300, 300, 300, -200, -700])
        self.assertEqual(m["卖 Call 全部指派交股"], 200)

    def test_c10_risk_reversal_three_premium_cases(self):
        spec = case("C10", [95, 105])
        for cost, root, lower, expected in [(3, "106", 9600, None), (2, "95 至 105（含两端）", 9500, None),
                                             (1, "94", 9400, None), (9, "112", 10200, False)]:
            net = (2-cost) * 100
            m = self.check(spec, "PC", [-1, 1], [(2, 2.1), (cost-.5, cost)],
                           [abs(net), lower, "无上限", root], [-lower, net, net, net, net+500, net+2500],
                           expected)
            self.assertEqual(m["卖 Put 指派接股需款"], 9500)

    def test_unknown_fees_and_budget(self):
        for budget, expected in [(399.99, False), (400, None), (500, None)]:
            spec = case("A01", [100], fees=None, budget=budget)
            result = model.evaluate(spec, book(spec, [(3.9, 4)]))
            self.assertIs(result["within_budget"], expected)
            self.assertIn("未扣费", result["metrics"][0][0])
            self.assertIn("费用未知", result["notes"][0])

    def test_round_each_scenario_once(self):
        spec = case("A01", [100], shocks=[.5])
        # 99.99 × 1.005 gives 100.48995. The unrounded P/Ls are 3.995 and -51.005.
        self.check(spec, "C", [1], [(.4, .45)], [45, 45, "无上限", "100.45"], [4], spot=99.99)
        self.check(spec, "C", [1], [(.9, 1)], [100, 100, "无上限", "101"], [-51.01], spot=99.99)

    def test_invalid_spec(self):
        bad = [case("A02", [100]), case("A07", [95, 105]), case("A12", [105], basis=100),
               case("A01", [False]), case("C01", [99, 100]), case("A09", [100]),
               case("A09", [100, 101]), case("C02", [100, 100]), case("B04", [110, 105]),
               case("B06", [105, 110], quantities=[1, 3]), case("C07", [90, 100, 105]),
               case("C08", [90, 100, 110]), case("C09", [90, 95, 95, 100]),
               case("B03", [100, 105], fees=.001), case("A11", [100], shocks=[False]),
               case("B01", [95, 100]), case("XXXX", [100]), None]
        bad.extend(case("A02", [95], basis=x) for x in (None, -1, False, "1", .001, float("nan")))
        for spec in bad:
            with self.subTest(spec=spec), self.assertRaisesRegex(ValueError, "^invalid_spec$"):
                model.validate(spec)
        model.validate(case("A02", [95], basis=0))
        model.validate(case("C07", [90.01, 90.02, 90.03]))

    def test_ratio_depth_only_on_relevant_side(self):
        for key, strikes, quotes, field in [
                ("B05", [100, 110], [(4.9, 5), (2, 2.2)], "bid_size"),
                ("B06", [95, 105], [(8, 8.2), (2.9, 3)], "ask_size"),
                ("C07", [95, 100, 105], [(6.9, 7), (4, 4.1), (1.9, 2)], "bid_size"),
                ("C08", [95, 100, 110], [(6.9, 7), (4, 4.1), (1.4, 1.5)], "bid_size")]:
            spec = case(key, strikes)
            snapshot = book(spec, quotes)
            row = snapshot["quotes"][1]
            row["bid_size"] = row["ask_size"] = 1
            for n in (True, 1, 2.5, None):
                row[field] = n
                with self.subTest(key=key, n=n), self.assertRaisesRegex(ValueError, "^insufficient_depth$"):
                    model.evaluate(spec, snapshot)
            row[field] = 2
            model.evaluate(spec, snapshot)

    def test_bad_snapshot_or_economics(self):
        for spec, quotes, code in [
                (case("A01", [90]), [(2, 3)], "invalid_snapshot"),
                (case("A11", [95]), [(2, 1)], "invalid_snapshot"),
                (case("A12", [110]), [(101, 105)], "invalid_snapshot"),
                (case("B03", [105, 110]), [(2, 3), (1, 2)], "invalid_credit"),
                (case("B04", [95, 100]), [(1, 1.1), (5.9, 6)], "invalid_debit"),
                (case("C07", [95, 100, 105]), [(7, 8), (3, 4), (5, 6)], "invalid_snapshot")]:
            with self.subTest(spec=spec), self.assertRaisesRegex(ValueError, f"^{code}$"):
                model.evaluate(spec, book(spec, quotes))
        spec = case("A09", [100, 100])
        snapshot = book(spec, [(4, 5), (3, 4)])
        for rows in [snapshot["quotes"][::-1], snapshot["quotes"][:1], None]:
            with self.assertRaisesRegex(ValueError, "^invalid_snapshot$"):
                model.evaluate(spec, dict(snapshot, quotes=rows))


if __name__ == "__main__":
    unittest.main()
