"""Synthetic fixed-leg books. No live broker, account or data files."""
from copy import deepcopy
import json
from math import erf, exp, sqrt
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "elab-model/scripts"))
import horizon_refresh as horizon
sys.path.pop(0)


def quote(kind, expiry, strike, bid, ask, iv=None):
    return dict(kind=kind, expiry=expiry, strike=strike, bid=bid, ask=ask, iv=iv,
                bid_size=1, ask_size=2, stamp="2025-01-03T15:00:00-05:00")


class HorizonRefresh(unittest.TestCase):
    def setUp(self):
        self.near, self.far = "2025-01-14", "2025-02-13"
        self.cal = dict(strategy="C11", name="日历", symbol="XYZ", expiry=self.near,
                        far_expiry=self.far, strikes=[100, 100], fees=1, budget=151,
                        shocks=[-100, 0, 10], rate=0, yield_pct=0, iv_shift=-2)
        self.calls = dict(spot=100, as_of="2025-01-03", quotes=[
            quote("call", self.near, 100, 2, 2.1),
            quote("call", self.far, 100, 3.3, 3.5, .22)])
        self.hedge = dict(strategy="F03", name="代理", symbol="XYZ", expiry=self.near,
                          strikes=[90], fees=1.25, budget=201.24, shocks=[-30, -10, 0, 20],
                          portfolio=10000, beta=1.2)
        self.put = dict(spot=100, as_of="2025-01-03", quotes=[
            quote("put", self.near, 90, 1.8, 2)])

    def test_calendar_natural_quote_residual_and_budget(self):
        before = deepcopy((self.cal, self.calls))
        self.assertEqual(horizon.legs(self.cal), [("call", self.near, 100), ("call", self.far, 100)])
        result = horizon.evaluate(self.cal, self.calls)
        self.assertEqual((self.cal, self.calls), before)
        self.assertEqual(set(result), {"metrics", "scenarios", "breakdown", "sides", "notes",
                                       "within_budget"})
        self.assertEqual(result["sides"], ["sell", "buy"])
        self.assertEqual([m[1] for m in result["metrics"][:4]], [151, 77.72, 30, 20])
        self.assertIn(["较中间价多付", 15, "USD"], result["metrics"])
        self.assertIs(result["within_budget"], True)
        self.assertEqual(result["scenarios"][:2], [[-100, -151], [0, 77.72]])
        self.assertEqual(result["breakdown"], [[0, 0], [0, 228.72], [-1000, 1012.05]])
        self.assertIs(horizon.evaluate(dict(self.cal, budget=150.99), self.calls)["within_budget"], False)
        json.dumps(result, allow_nan=False)

    def test_diagonal_call_keeps_order_and_short_obligation(self):
        spec = dict(self.cal, strategy="C12", strikes=[100, 90], rate=4, yield_pct=2,
                    iv_shift=3, shocks=[10, -100])
        self.calls["quotes"][1].update(strike=90, bid=11.5, ask=12)
        self.assertEqual(horizon.legs(spec), [("call", self.near, 100), ("call", self.far, 90)])
        result = horizon.evaluate(spec, self.calls)
        # Independent integration of the discounted payoff at a near-expiry spot of 110.
        t, step = 30 / 365, .001
        value = 0
        for i in range(-9000, 9000):
            z = (i + .5) * step
            final = 110 * exp((.04 - .02 - .25**2 / 2) * t + .25 * sqrt(t) * z)
            mass = (erf((z + step / 2) / sqrt(2)) - erf((z - step / 2) / sqrt(2))) / 2
            value += max(0, final - 90) * mass
        expected = round(100 * (exp(-.04 * t) * value - 10) - 1001, 2)
        self.assertEqual(result["scenarios"], [[10, expected], [-100, -1001]])
        self.assertEqual(result["breakdown"],
                         [[-1000, round(exp(-.04 * t) * value * 100, 2)], [0, 0]])
        self.assertEqual(result["sides"], ["sell", "buy"])
        self.assertFalse(result["within_budget"])

    def test_higher_far_strike_can_lose_more_than_debit(self):
        spec = dict(self.cal, strategy="C12", strikes=[100, 105], shocks=[50])
        self.calls["quotes"][1].update(strike=105)
        result = horizon.evaluate(spec, self.calls)
        self.assertLess(result["scenarios"][0][1], -151)
        self.assertIn("亏损可超过", "".join(result["notes"]))

    def test_far_iv_required_and_adjusted_in_percentage_points(self):
        with self.assertRaisesRegex(ValueError, "^invalid_spec$"):
            horizon.evaluate(dict(self.cal, iv_shift=-22), self.calls)
        self.calls["quotes"][0]["iv"] = .2
        for iv, code in [(None, "missing_iv"), (0, "invalid_snapshot"),
                         (True, "invalid_snapshot"), (1e308, "invalid_snapshot")]:
            self.calls["quotes"][1]["iv"] = iv
            with self.assertRaisesRegex(ValueError, "^" + code + "$"):
                horizon.evaluate(self.cal, self.calls)

    def test_proxy_pays_on_etf_not_portfolio_move(self):
        self.assertEqual(horizon.legs(self.hedge), [("put", self.near, 90)])
        result = horizon.evaluate(self.hedge, self.put)
        self.assertEqual(result["sides"], ["buy"])
        self.assertEqual(result["scenarios"], [[-30, -1801.25], [-10, -1401.25],
                                               [0, -201.25], [20, 2198.75]])
        self.assertEqual(result["breakdown"], [[-3600, 2000], [-1200, 0], [0, 0], [2400, 0]])
        self.assertIn(["ETF -30% 时裸组合盈亏", -3600, "USD"], result["metrics"])
        self.assertIn(["ETF -30% 时赔付", 2000, "USD"], result["metrics"])
        self.assertIn(["ETF -30% 时保护净贡献", 1798.75, "USD"], result["metrics"])
        self.assertIn("β", "".join(result["notes"]))
        self.assertIs(result["within_budget"], False)
        flat = horizon.evaluate(dict(self.hedge, beta=0, budget=201.25), self.put)
        self.assertEqual(flat["scenarios"][0], [-30, 1798.75])
        self.assertIs(flat["within_budget"], True)
        json.dumps(result, allow_nan=False)

    def test_breakdown_preserves_input_order_and_full_precision_net(self):
        spec = dict(self.hedge, shocks=[2, -10.32, 0], portfolio=10001.01)
        result = horizon.evaluate(spec, dict(self.put, spot=100.01))
        self.assertEqual([s for s, _ in result["scenarios"]], spec["shocks"])
        self.assertEqual(result["breakdown"], [[240.02, 0], [-1238.53, 31.10], [0, 0]])
        # Unrounded portfolio P/L -1238.5250784 and payout 31.1032, less 201.25.
        self.assertEqual(result["scenarios"][1], [-10.32, -1408.67])
        self.assertIn("一美分", "".join(result["notes"]))

    def test_calls_at_zero_spot_and_no_scenarios(self):
        for strategy, strike in [("C11", 100), ("C12", 105)]:
            self.calls["quotes"][1].update(strike=strike)
            spec = dict(self.cal, strategy=strategy, strikes=[100, strike], shocks=[-100])
            value = horizon.evaluate(spec, self.calls)
            self.assertEqual(value["breakdown"], [[0, 0]])
            self.assertEqual(value["scenarios"], [[-100, -151]])
            empty = horizon.evaluate(dict(spec, shocks=[]), self.calls)
            self.assertEqual((empty["breakdown"], empty["scenarios"]), ([], []))

    def test_unknown_fees_do_not_certify_budget(self):
        for spec, book, premium in [(self.cal, self.calls, 150), (self.hedge, self.put, 200)]:
            result = horizon.evaluate(dict(spec, fees=None), book)
            self.assertIsNone(result["within_budget"])
            self.assertEqual(result["metrics"][0][1], premium)
            self.assertIn("费用未知", "".join(result["notes"]))
            over = horizon.evaluate(dict(spec, fees=None, budget=premium - .01), book)
            self.assertIs(over["within_budget"], False)

    def test_invalid_specs(self):
        for spec, changes in [
            (self.cal, [dict(far_expiry=d) for d in (self.near, "2025-01-02", "2025-01-18",
                                                      "2025-01-20", "20250127", None)] +
             [dict(strikes=[90, 100]), dict(strategy="C12"), dict(rate=False), dict(beta=1),
              dict(iv_shift=float("inf")), dict(yield_pct=-1), dict(rate=101), dict(iv_shift=-1001)]),
            (self.hedge, [dict(portfolio=p) for p in [0, 1.234, None, 10**13, float("nan")]] +
             [dict(beta=-1), dict(beta=True), dict(beta=11), dict(beta=2, shocks=[-51]),
              dict(strikes=[90, 80]), dict(rate=0), dict(unknown=True), dict(strategy="C13")])]:
            for change in changes:
                with self.subTest(change=change), self.assertRaisesRegex(ValueError, "^invalid_spec$"):
                    horizon.validate(dict(spec, **change))

    def test_bad_quote_or_impossible_debit(self):
        self.calls["quotes"][1].update(bid=1.9, ask=2)
        with self.assertRaisesRegex(ValueError, "^invalid_debit$"):
            horizon.evaluate(self.cal, self.calls)
        self.put["quotes"][0].update(ask=90)
        with self.assertRaisesRegex(ValueError, "^invalid_debit$"):
            horizon.evaluate(self.hedge, self.put)
        for changes in [dict(ask=1), dict(kind="call"), dict(strike=100), dict(expiry=self.far)]:
            book = deepcopy(self.put)
            book["quotes"][0].update(changes)
            with self.assertRaisesRegex(ValueError, "^invalid_snapshot$"):
                horizon.evaluate(self.hedge, book)
        self.put["quotes"][0].update(ask=2)
        with self.assertRaisesRegex(ValueError, "^invalid_snapshot$"):
            horizon.evaluate(self.hedge, dict(self.put, spot=80))


if __name__ == "__main__":
    unittest.main()
