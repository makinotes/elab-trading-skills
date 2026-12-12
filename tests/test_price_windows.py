"""Offline daily-close window checks with invented series."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from fractions import Fraction
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import random
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "elab-model/scripts/price_windows.py"
spec = importlib.util.spec_from_file_location("price_windows", SCRIPT)
pw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pw)


class PriceWindowsTest(unittest.TestCase):
    def run_csv(self, text, basis="index", horizons=("1",), levels=("0.05",),
                start="2020-01-01", end="2020-01-31", success=True):
        args = ["--csv", "synthetic.csv", "--basis", basis, "--start", start, "--end", end,
                "--horizons", *horizons, "--levels", *levels]
        out, err = io.StringIO(), io.StringIO()
        with patch.object(Path, "is_file", return_value=True), \
                patch.object(Path, "read_bytes", return_value=text.encode()), \
                redirect_stdout(out), redirect_stderr(err):
            status = pw.main(args)
        if not success:
            self.assertEqual(status, 1)
            self.assertEqual(out.getvalue(), "")
            self.assertTrue(err.getvalue())
            return
        self.assertEqual(status, 0, err.getvalue())
        return json.loads(out.getvalue())

    def test_equal_boundaries_count_as_inside_and_touched(self):
        for close, side in (("9.975", "upper"), ("9.025", "lower")):
            text = f"DATE,SPX\n01/02/2020,9.50\n01/03/2020,{close}\n"
            row = self.run_csv(text)["windows"][0]["levels"][0]
            self.assertEqual(row["ended_inside"], {"count": 1, "share": 1})
            self.assertEqual(row["ended_above"]["count"] + row["ended_below"]["count"], 0)
            self.assertEqual(row["touched_" + side]["count"], 1)

    def test_close_touches_both_and_recovers(self):
        text = ("date,close\n2020-01-02,100\n2020-01-03,111\n"
                "2020-01-06,89\n2020-01-07,100\n")
        w = self.run_csv(text, "raw", ("3",), ("0.1", "0.2"))["windows"][0]
        a, b = w["levels"]
        self.assertEqual(a["ended_inside"]["count"], 1)
        self.assertEqual(a["touched_both"]["count"], 1)
        self.assertEqual(a["touched_neither"]["count"], 0)
        self.assertEqual(b["touched_neither"]["count"], 1)
        self.assertEqual(w["nonoverlapping_intervals"], 1)

    def test_crop_before_rolling_and_extreme_dates(self):
        text = ("DATE,SPX\n12/31/2019,20\n01/02/2020,100\n01/03/2020,110\n"
                "01/06/2020,88\n01/07/2020,88\n02/03/2020,999\n")
        result = self.run_csv(text, horizons=("1", "2"))
        self.assertEqual(result["observations"], 4)
        self.assertEqual(result["sha256"], hashlib.sha256(text.encode()).hexdigest())
        self.assertEqual((result["start"], result["end"]), ("2020-01-02", "2020-01-07"))
        self.assertIn("重叠", "".join(result["warnings"]))
        first, second = result["windows"]
        self.assertEqual((first["starts"], second["starts"]), (3, 2))
        self.assertEqual(second["last_start"], "2020-01-03")
        self.assertEqual(first["best"], {"start": "2020-01-02", "end": "2020-01-03", "return": 0.1})
        self.assertEqual(first["worst"], {"start": "2020-01-03", "end": "2020-01-06", "return": -0.2})
        self.assertEqual(first["median"], 0)
        self.assertEqual(second["median"], -0.16)
        row = first["levels"][0]
        self.assertEqual([row[k]["count"] for k in ("ended_below", "ended_inside", "ended_above")], [1, 1, 1])

    def test_raw_and_adjusted_are_separate(self):
        text = "\ufeffDate,Close,Adj Close\n2020-01-02,100,50\n2020-01-03,50,50\n"
        self.assertEqual(self.run_csv(text, "raw")["windows"][0]["median"], -0.5)
        self.assertEqual(self.run_csv(text, "adjusted")["windows"][0]["median"], 0)
        self.run_csv(text, "index", success=False)
        self.run_csv("DATE,CLOSE\n2020-01-02,100\n2020-01-03,50\n", "adjusted", success=False)

    def test_rolling_extremes_match_naive_slice(self):
        rng = random.Random(13)
        prices = [Fraction(rng.randrange(90, 110)) for _ in range(80)]
        for h in (1, 5, 21, 79):
            expected = []
            for i in range(len(prices) - h):
                path = [p / prices[i] - 1 for p in prices[i + 1:i + h + 1]]
                expected.append((path[-1], min(path), max(path)))
            self.assertEqual(list(pw.paths(prices, h)), expected)

    def test_bad_dates_prices_and_columns_never_drop_silently(self):
        header = "DATE,SPX\n"
        first = "2020-01-03,100\n"
        for problem in ("2020-01-03,101", "2020-01-02,102", "2020-02-30,100", "01/06/2020,100",
                        "2020-1-06,99", "2020-01-06,99,99", "2020-01-06,", "2020-01-06,NaN",
                        "2020-01-06,0", "2020-01-06,Inf", "2020-01-06,-1"):
            with self.subTest(problem=problem):
                self.run_csv(header + first + problem + "\n2020-01-07,100\n", success=False)
        with self.assertRaises(ValueError):
            pw.read_series(b"date,spx,SPX\n", "index", date.min, date.max)

    def test_invalid_thresholds_dates_and_short_windows(self):
        text = "DATE,SPX\n01/02/2020,10\n01/03/2020,15\n"
        for opts in ({"start": "2020-02-01"}, {"start": "01/01/2020"}, {"horizons": ("0",)},
                     {"horizons": ("1", "1")}, {"horizons": ("1", "2")}, {"levels": ("1",)},
                     {"levels": ("0",)}, {"levels": ("0.1", ".10")}, {"levels": ("NaN",)}):
            with self.subTest(opts=opts):
                self.run_csv(text, success=False, **opts)


if __name__ == "__main__":
    unittest.main()
