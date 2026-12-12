"""Synthetic standard equity contracts. No market or account access."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "elab-model" / "scripts"))
import income_refresh as model
sys.path.pop(0)


def case(strategy, strikes, **kwargs):
    return dict(dict(name="Synthetic", symbol="XYZ", expiry="2025-01-17",
                     strategy=strategy, strikes=strikes, fees=0, budget=500,
                     shocks=[-100, -10, -5, 0, 5, 10, 25]), **kwargs)


def snapshot(spec, quotes, spot=100):
    rows = [dict(kind=kind, expiry=expiry, strike=k, bid=bid, ask=ask,
                 bid_size=2, ask_size=3, stamp="2025-01-03T15:44:30-05:00", iv=None)
            for (kind, expiry, k), (bid, ask) in zip(model.legs(spec), quotes)]
    return dict(spot=spot, as_of="2025-01-03", quotes=rows)


class IncomeRefresh(unittest.TestCase):
    def check_case(self, spec, quotes, sides, expected, spot=100):
        book = snapshot(spec, quotes, spot)
        original = deepcopy((spec, book))
        result = model.evaluate(model.validate(spec), book)
        self.assertEqual(original, (spec, book))
        self.assertEqual(set(result), {"scenarios", "metrics", "sides", "notes", "within_budget"})
        self.assertEqual(result["sides"], sides)
        self.assertEqual(result["scenarios"], [list(pair) for pair in zip(spec["shocks"], expected)])
        self.assertGreaterEqual(len(result["metrics"]), 4)
        json.dumps(result, allow_nan=False)
        return [value for _, value, _ in result["metrics"]], result

    def test_a04_basis_scenarios_and_budget_from_current_value(self):
        spec = case("A04", [110], basis=80, budget=9800, fees=1.25)
        metrics, result = self.check_case(spec, [(2, 2.4)], ["sell"],
            [-7801.25, 1198.75, 1698.75, 2198.75, 2698.75, 3198.75, 3198.75])
        self.assertEqual(metrics[:7], [198.75, 7801.25, 9801.25, 3198.75, 78.0125, 100, 11000])
        self.assertFalse(result["within_budget"])
        self.assertEqual(metrics[-2:], [-1.25, 20])

    def test_a04_no_invented_breakeven(self):
        for basis, message, upper in [(120, "无法回本", -800), (112, "及以上持平", 0),
                                       (1, "全段盈利", 11100)]:
            spec = case("A04", [110], basis=basis, budget=9800, shocks=[25])
            metrics, result = self.check_case(spec, [(2, 2.1)], ["sell"], [upper])
            self.assertIn(message, metrics[4])
            self.assertIs(result["within_budget"], basis == 1)

    def test_a05_full_cash_is_distinct_from_loss(self):
        spec = case("A05", [95], fees=1, budget=9301)
        metrics, result = self.check_case(spec, [(2, 2.1)], ["sell"],
                                         [-9301, -301, 199, 199, 199, 199, 199])
        self.assertEqual(metrics[:5], [199, 9301, 9500, 93.01, 100])
        self.assertTrue(result["within_budget"])
        for budget, expected in [(9300, None), (9299.99, False)]:
            request = dict(spec, fees=None, budget=budget)
            result = model.evaluate(request, snapshot(request, [(2, 2.1)]))
            self.assertIs(result["within_budget"], expected)
            self.assertIn("费用未知", result["notes"][0])

    def test_a06_single_phase_only(self):
        for phase, extra, expected in [("put", {}, [-9800, 200, 200]),
                                       ("call", {"basis": 97}, [-9500, 500, 500])]:
            spec = case("A06", [100], phase=phase, shocks=[-100, 0, 20], **extra)
            self.assertEqual(model.legs(spec), [(phase, spec["expiry"], 100)])
            _, result = self.check_case(spec, [(2, 2.2)], ["sell"], expected)
            self.assertIn("车轮仅计算本轮", result["notes"][0])

    def test_b02_paid_ask_received_bid_and_fees_once(self):
        spec = case("B02", [90, 95], fees=2.35, budget=402.35)
        metrics, result = self.check_case(spec, [(.9, 1), (2, 2.5)], ["buy", "sell"],
                                         [-402.35, -402.35, 97.65, 97.65, 97.65, 97.65, 97.65])
        self.assertEqual(metrics, [97.65, 402.35, 94.0235, 9500, 500, 0, 30])
        self.assertTrue(result["within_budget"])

    def test_c06_wider_wing_and_side_specific_breakevens(self):
        spec = case("C06", [90, 95, 105, 115], fees=2)
        quotes = [(.9, 1), (2, 2.1), (3, 3.2), (.8, 1)]
        self.assertEqual([leg[0] for leg in model.legs(spec)], ["put", "put", "call", "call"])
        metrics, result = self.check_case(spec, quotes, ["buy", "sell", "sell", "buy"],
                                         [-202, -202, 298, 298, 298, -202, -702])
        self.assertEqual(metrics[:8], [298, 702, 92.02, 107.98, -202, -702, 9500, 10500])
        self.assertFalse(result["within_budget"])
        for strikes, index in [([93, 95, 105, 115], 2), ([85, 95, 105, 107], 3)]:
            for fee, message in [(100, "持平"), (0, "全段盈利")]:
                # Individual vertical credits stay strictly below their widths.
                request = dict(spec, strikes=strikes, fees=fee)
                book = snapshot(request, [(.9, 1), (2.5, 2.6), (2.5, 2.6), (.8, 1)])
                out = model.evaluate(request, book)
                self.assertIn(message, out["metrics"][index][1])

    def test_spec_shape_and_malformed_amounts(self):
        bad = [case("A04", [105]), case("A05", [95], basis=10), case("A06", [90]),
               case("A06", [90], phase="call"), case("A06", [90], phase="put", basis=100),
               case("A06", [90], phase="other"), case("A05", [95], phase="put"),
               case("A04", [105], basis=100, extra=1), case("B02", [90, 90]),
               case("B02", [95, 90]), case("C06", [90, 95, 95, 100]), case("C06", [100]),
               case("ZZZ", [1]), case("A05", [False]), case("A05", [1.001])]
        bad.extend(case("A04", [105], basis=x) for x in
                   (True, -1, 1.005, float("nan"), float("inf"), "90", None))
        for spec in bad:
            with self.subTest(spec=spec), self.assertRaisesRegex(ValueError, "^invalid_spec$"):
                model.validate(spec)

    def test_invalid_fills_and_fee_exhaustion(self):
        for spec, quotes, code in [
                (case("A05", [95]), [(95, 96)], "invalid_credit"),
                (case("A04", [110], basis=100), [(101, 102)], "invalid_snapshot"),
                (case("B02", [90, 95]), [(1, 2), (2, 3)], "invalid_credit"),
                (case("B02", [90, 95]), [(1, 2), (7, 8)], "invalid_credit"),
                (case("B02", [90, 95], fees=100), [(1, 2), (3, 4)], "no_profit"),
                (case("C06", [90, 95, 105, 110]), [(1, 2), (5, 6), (3, 4), (.9, 1)], "invalid_credit"),
                (case("A05", [110]), [(1, 2)], "invalid_snapshot"),
                (case("A05", [95]), [(3, 2)], "invalid_snapshot")]:
            with self.subTest(spec=spec), self.assertRaisesRegex(ValueError, f"^{code}$"):
                model.evaluate(spec, snapshot(spec, quotes))
        spec = case("B02", [90, 95])
        book = snapshot(spec, [(1, 2), (3, 4)])
        for quotes in [book["quotes"][::-1], book["quotes"][:1]]:
            with self.assertRaisesRegex(ValueError, "^invalid_snapshot$"):
                model.evaluate(spec, dict(book, quotes=quotes))

    def test_round_total_once(self):
        spec = case("A05", [100], shocks=[-0.5, 0, 0.5])
        # At 99.99 × 0.995, total P/L is 49.005 USD before rounding.
        self.check_case(spec, [(1, 1.1)], ["sell"], [49.01, 99, 100], spot=99.99)

    def test_c06_aggregate_credit_cannot_hide_an_inverted_wing(self):
        spec = case("C06", [90, 95, 105, 110])
        for quotes in [[(2, 2.1), (1, 1.2), (3, 3.2), (.9, 1)],
                       [(.9, 1), (3, 3.2), (1, 1.2), (2, 2.1)]]:
            with self.assertRaisesRegex(ValueError, "^invalid_snapshot$"):
                model.evaluate(spec, snapshot(spec, quotes))


if __name__ == "__main__":
    unittest.main()
