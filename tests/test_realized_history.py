"""Historical volatility and window-start groups on invented observations."""

from datetime import date, timedelta
from fractions import Fraction
import importlib.util
import json
import math
from pathlib import Path
import random
import statistics
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "elab-model/scripts/realized_history.py"
spec = importlib.util.spec_from_file_location("realized_history", SCRIPT)
rh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rh)


def days(n):
    return [(date(2021, 1, 1) + timedelta(days=i)).isoformat() for i in range(n)]


class RealizedHistoryTest(unittest.TestCase):
    def test_n_plus_one_closes_sample_log_returns_and_decimal_units(self):
        prices = list(map(Fraction, [100, 101, 100]))
        result = rh.summarize(days(3), prices, [2, 4])
        self.assertEqual(json.loads(json.dumps(result, allow_nan=False)), result)
        self.assertEqual(result["unit"], "decimal")
        self.assertEqual(result["annualization"], 252)
        self.assertEqual(result["observations"], 3)
        current, short = result["windows"]
        self.assertAlmostEqual(current["hv"], math.log(1.01) * math.sqrt(2 * 252))
        self.assertEqual(current["return_count"], 2)
        self.assertEqual(current["as_of"], "2021-01-03")
        self.assertIsNone(current["percentile"])
        self.assertEqual(current["history_count"], 0)
        self.assertEqual(current["missing_closes"], 0)
        self.assertEqual(current["missing_closes_for_percentile"], 1)
        self.assertIsNone(short["hv"])
        self.assertIsNone(short["percentile"])
        self.assertEqual(short["return_count"], 2)
        self.assertEqual(short["missing_closes"], 2)
        self.assertEqual(short["missing_closes_for_percentile"], 3)

    def test_empty_history_and_large_lookback(self):
        row = rh.summarize([], [], [5])["windows"][0]
        self.assertIsNone(row["as_of"])
        self.assertIsNone(row["hv"])
        self.assertEqual(row["return_count"], 0)
        self.assertEqual(row["missing_closes"], 6)
        self.assertEqual(rh.regime_groups([], [], 3, 0), [])
        self.assertEqual(rh.regime_groups(days(1), [1], 10**8, 0), ["missing"])

    def test_percentile_excludes_current_and_ties(self):
        # Two-return windows have HV zero, positive, then exactly the same positive HV.
        row = rh.summarize(days(5), [1, 1, 1, 2, 2], [2], annualization=1)["windows"][0]
        self.assertAlmostEqual(row["hv"], math.log(2) / math.sqrt(2))
        self.assertEqual(row["history_count"], 2)
        self.assertEqual(row["percentile"], .5)
        self.assertEqual(row["missing_closes_for_percentile"], 0)
        highest = rh.summarize(days(4), [1, 1, 1, 2], [2])["windows"][0]
        self.assertEqual(highest["percentile"], 1)
        geometric = [Fraction(11, 10) ** i for i in range(7)]
        flat = rh.summarize(days(7), geometric, [2])["windows"][0]
        self.assertEqual(flat["hv"], 0)
        self.assertEqual(flat["percentile"], 0)

    def test_extreme_finite_prices_do_not_overflow_or_underflow_ratio(self):
        prices = [1e-300, 1e300, 1e-300]
        row = rh.summarize(days(3), prices, [2], annualization=1)["windows"][0]
        self.assertAlmostEqual(row["hv"], 600 * math.log(10) * math.sqrt(2))

    def test_groups_use_start_close_and_never_future_prices(self):
        prices = [100, 100, 100, 102, 102, 102, 1, 900]
        labels = rh.regime_groups(days(8), prices, 2, Fraction(1, 10))
        self.assertEqual(labels[:6], ["missing", "missing", "below", "at_or_above",
                                      "at_or_above", "below"])
        for length in range(1, len(prices) + 1):
            self.assertEqual(rh.regime_groups(days(length), prices[:length], 2, .1),
                             labels[:length])
        hv = rh.summarize(days(4), prices[:4], [2])["windows"][0]["hv"]
        self.assertEqual(rh.regime_groups(days(4), prices[:4], 2, hv)[-1], "at_or_above")
        self.assertEqual(rh.regime_groups(days(3), prices[:3], 2, 0)[-1], "at_or_above")
        self.assertEqual(rh.regime_groups(days(4), prices[:4], 2, .1, 1)[-1], "below")

    def test_rolling_results_match_independent_sample_stdev(self):
        rng = random.Random(17)
        prices = [rng.uniform(95, 105) for _ in range(64)]
        returns = [math.log(b / a) for a, b in zip(prices, prices[1:])]
        dates = days(len(prices))
        for row in rh.summarize(dates, prices, [2, 10, 21])["windows"]:
            n = row["lookback"]
            values = [statistics.stdev(returns[k - n:k]) * math.sqrt(252)
                      for k in range(n, len(prices))]
            self.assertAlmostEqual(row["hv"], values[-1])
            self.assertEqual(row["history_count"], len(values) - 1)
            self.assertEqual(row["percentile"],
                             sum(v < values[-1] for v in values[:-1]) / (len(values) - 1))
            expected = ["missing"] * n + ["below" if v < .6 else "at_or_above" for v in values]
            self.assertEqual(rh.regime_groups(dates, prices, n, .6), expected)

    def test_invalid_inputs_fail_without_dropping_rows(self):
        for invalid in (0, -1, True, "1", None, math.inf, math.nan):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                rh.summarize(days(3), [1, invalid, 1], [2])
            with self.assertRaises(ValueError):
                rh.regime_groups(days(1), [1], 2, .1, invalid)
        for cutoff in (-.1, "0", True, None, math.inf, math.nan):
            with self.assertRaises(ValueError):
                rh.regime_groups(days(1), [1], 2, cutoff)
        for lookbacks in ([], [2, 2], [1], [2.0], [False]):
            with self.assertRaises(ValueError):
                rh.summarize([], [], lookbacks)
        for dates in (days(1), days(2)[::-1], days(1) * 2, days(1) + ["2021-02-30"],
                      days(1) + ["20210201"]):
            with self.assertRaises(ValueError):
                rh.summarize(dates, [1, 1], [2])


class DatedInput(unittest.TestCase):
    def test_future_row_and_short_history(self):
        cfg = dict(through="2025-01-03", lookbacks=[2, 3],
                   closes=[["2025-01-01", 100], ["2025-01-02", 110],
                           ["2025-01-03", 100], ["2025-01-04", 500]])
        out = rh.from_rows(cfg)
        self.assertEqual(out["excluded"], 1)
        self.assertAlmostEqual(out["windows"][0]["mean_log_return"], 0)
        self.assertIsNone(out["windows"][1]["hv"])
        self.assertEqual(len(out["windows"][0]["log_returns"]), 2)
        with self.assertRaises(ValueError):
            rh.from_rows(dict(cfg, closes=cfg["closes"]*2))


if __name__ == "__main__":
    unittest.main()
