"""B01 public tests use synthetic quotes only. The optional provider is never connected."""
from datetime import date, timedelta
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / "elab-model/scripts"
RESEARCH = ROOT / "elab-research/scripts"
sys.path[:0] = [str(MODEL), str(RESEARCH)]
import bull_call as bc
import call_chain as provider
import strategy_cases
del sys.path[:2]


def fixture():
    text = (ROOT / "elab-model/references/bull-call.md").read_text(encoding="utf-8")
    return json.loads(re.search(r"```json\n(.*?)\n```", text, re.S).group(1))


def instrument(cfg):
    return bc.calculate(cfg)["symbols"]["XYZ"]


class BullCall(unittest.TestCase):
    def test_documented_cli_and_independent_expiry_result(self):
        cfg = fixture()
        r = subprocess.run([sys.executable, "-B", str(MODEL / "bull_call.py")],
                           input=json.dumps(cfg), capture_output=True, text=True, check=True)
        data = json.loads(r.stdout)
        self.assertEqual(data["mode"], "reference")
        self.assertIsNone(data["fees"])
        d = data["symbols"]["XYZ"]
        self.assertEqual(d["n"], {"2025-01-17": 1})
        self.assertEqual(d["chains"]["2025-01-17"][0],
                         [10000, 500, 510, 2, 3, "15:59:59", 32])
        x = d["examples"][0]
        self.assertEqual([x["loss"], x["profit"], x["be"], x["need"], x["vs_mid"], x["horizon"]],
                         [310, 190, 103.1, 3.1, 10, 9])
        case = strategy_cases.expiry(dict(id="B01", contracts=1, multiplier=100, dte=14,
                                         strikes=[100, 105], premiums=[5.10, 2],
                                         prices=[95, 100, 105, 110]))
        self.assertEqual([item["pl"] for item in x["scenarios"]],
                         [item["total"] for item in case["rows"]])
        self.assertIsNone(x["history"])
        self.assertEqual(d["hv"], [None, None])

    def test_fee_budget_and_width_boundaries(self):
        cfg = fixture()
        cfg.update(budget=311.25, fees=1.25)
        x = instrument(cfg)["examples"][0]
        self.assertEqual((x["be"], x["left"], x["profit"]), (103.1125, 0, 188.75))
        self.assertTrue(x["within_budget"])
        d = instrument(dict(cfg, fees=1.26))
        self.assertEqual(d["n"]["2025-01-17"], 0)
        self.assertFalse(d["examples"][0]["within_budget"])
        self.assertEqual(instrument(dict(cfg, fees=190))["examples"][0]["reason"], "no_profit")
        cfg["snapshots"][0]["quotes"][1].update(bid=5.1, ask=5.2)
        self.assertEqual(instrument(cfg)["examples"][0]["reason"], "invalid_debit")

    def test_no_rounding_underlying_before_intrinsic_and_half_cent(self):
        cfg = fixture()
        cfg["snapshots"][0]["spot"] = 102.5
        cfg["shocks"] = [0.01, -0.01, 1.11]
        self.assertEqual([i["pl"] for i in instrument(cfg)["examples"][0]["scenarios"]],
                         [-58.98, -61.03, 53.78])

    def test_malformed_legs_never_count(self):
        for change, reason in [
            (dict(symbol="ABC"), "invalid"), (dict(multiplier=50), "invalid"),
            (dict(kind="put"), "invalid"), (dict(code="US.OTHER"), "invalid"),
            (dict(bid=5.11), "cross"), (dict(bid=0), "null"), (dict(ask=None), "null"),
            (dict(ask_size=0), "depth"), (dict(bid_size=True), "depth"),
            (dict(ask_size=None), "depth"), (dict(bid=4.999), "invalid"),
            (dict(stamp="2025-01-03T15:30:00"), "invalid"),
            (dict(stamp="2025-01-03T16:00:01-05:00"), "invalid"),
            (dict(stamp="2025-01-02T15:58:00-05:00"), "otherday"),
            (dict(expiry="2025-01-21"), "invalid")]:
            with self.subTest(change=change):
                cfg = fixture()
                cfg["at"] = "2025-01-03T16:00:00-05:00"
                cfg["snapshots"][0]["quotes"][0].update(change)
                r = instrument(cfg)
                self.assertEqual(r["cut"][reason], 1)
                self.assertEqual(sum(r["n"].values()), 0)
                self.assertEqual(r["examples"][0]["reason"], "quote_unavailable")

    def test_no_inferred_examples_or_missing_fields(self):
        cfg = fixture()
        del cfg["examples"]
        d = instrument(cfg)
        self.assertEqual(d["examples"], [])
        self.assertIsNone(d["b"])
        for bad in [dict(contracts=2), dict(contracts=True), dict(fees=-1),
                    dict(budget=0), dict(budget=True), dict(holidays=None),
                    dict(shocks=[1.002]), dict(shocks=[-101]),
                    dict(entry_start="2025-01-01"), dict(holiday=[])]:
            with self.subTest(change=bad), self.assertRaises(ValueError):
                bc.calculate(dict(cfg, **bad))
        quotes = cfg["snapshots"][0]["quotes"]
        quotes.append(quotes[0])
        with self.assertRaisesRegex(ValueError, "duplicate_contract"):
            bc.calculate(cfg)

    def test_multiple_symbols_and_expiries_do_not_mix(self):
        cfg = fixture()
        second = fixture()["snapshots"][0]
        second["symbol"] = "ABC"
        for q in second["quotes"]:
            q["symbol"] = "ABC"
        second["quotes"][0]["expiry"] = "2025-01-10"
        cfg["snapshots"].append(second)
        result = bc.calculate(cfg)["symbols"]
        self.assertEqual(sum(result["ABC"]["n"].values()), 0)
        self.assertEqual(sum(result["XYZ"]["n"].values()), 1)
        cfg["snapshots"].append(second)
        with self.assertRaisesRegex(ValueError, "duplicate_instrument"):
            bc.calculate(cfg)

    def test_window_alignment_missing_regime_and_exact_breakeven(self):
        cfg = fixture()
        cfg["examples"][0].update(entry="2025-01-09", expiry="2025-01-10")
        for q in cfg["snapshots"][0]["quotes"]:
            q["expiry"] = "2025-01-10"
        days = ["2024-12-27", "2024-12-30", "2024-12-31", "2025-01-02", "2025-01-03"]
        closes = [[d, x] for d, x in zip(days, [100, 103.1, 111, 110, 111])]
        cfg["history"] = {"XYZ": dict(source="synthetic", basis="close", closes=closes)}
        cfg["vix"] = [[days[i], price] for i, price in enumerate([15, 21, 20])]
        cfg["vix3m"] = [[day, 20] for day in days]
        d = instrument(cfg)
        self.assertEqual(d["reg"], [-1, 1, 0, -2, -2])
        self.assertEqual(d["examples"][0]["history"],
                         dict(all=[4, 1, 1, 1], lower=[1, 0, 0, 0], higher=[1, 0, 1, 1],
                              equal=[1, 1, 0, 0], missing=[1, 0, 0, 0]))
        cfg["examples"][0]["entry"] = "2025-01-10"
        self.assertIsNone(instrument(cfg)["examples"][0]["history"])
        closes.append(["2025-01-06", 115])
        with self.assertRaisesRegex(ValueError, "history_dates"):
            bc.calculate(cfg)

    def test_holiday_and_explicit_local_history(self):
        cfg = fixture()
        cfg["holidays"] = ["2025-01-09"]
        cfg["history"] = {"XYZ": dict(source="synthetic", basis="close", file="XYZ_daily.csv")}
        with self.assertRaisesRegex(ValueError, "explicit_state_root_required"):
            bc.calculate(cfg)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "strategy/data"
            folder.mkdir(parents=True)
            rows = ["date,close"]
            start = date(2024, 8, 5)
            for i in range(70):
                d = start + timedelta(days=i)
                if d.weekday() < 5:
                    rows.append(f"{d},{i+50}")
            (folder / "XYZ_daily.csv").write_text("\n".join(rows))
            r = bc.calculate(cfg, Path(tmp))
            self.assertNotIn("2025-01-09", r["entries"])
            data = r["symbols"]["XYZ"]
            self.assertEqual(data["examples"][0]["horizon"], 8)
            self.assertIsNotNone(data["hv"][0])
            self.assertIsNone(data["hv"][1])
            cfg["history"]["XYZ"]["file"] = "../XYZ_daily.csv"
            with self.assertRaises(ValueError):
                bc.calculate(cfg, Path(tmp))

    def test_cli_invalid_json_safe_diagnostic(self):
        for bad in ['{"sensitive":false,"sensitive":true}', '{"sensitive":NaN}', '{"sensitive": 7}']:
            proc = subprocess.run([sys.executable, "-B", str(MODEL / "bull_call.py")],
                                  input=bad, text=True, capture_output=True)
            self.assertEqual((proc.returncode, proc.stdout), (2, ""))
            self.assertNotIn("sensitive", proc.stderr)
            self.assertIn("error", json.loads(proc.stderr))


class Rows(list):
    def to_dict(self, orient):
        assert orient == "records"
        return list(self)


class Market:
    def __init__(self):
        self.dates = []
        self.batches = []
        self.missing = False
        self.rows = {}
        for k in range(1, 405):
            code = "US.XYZ250117C" + str(k * 1000)
            self.rows[code] = dict(code=code, stock_owner="US.XYZ", strike_time="2025-01-17",
                                   option_type="CALL", stock_type="DRVT", strike_price=k,
                                   suspension=False, option_standard_type="STANDARD")

    def get_option_chain(self, owner, start, end):
        self.dates.append((owner, start, end))
        return 0, Rows(r for r in self.rows.values() if start <= r["strike_time"] <= end)

    def get_market_snapshot(self, codes):
        self.batches.append(len(codes))
        rows = Rows()
        for code in codes:
            r = dict(code=code, update_time="2025-01-03 15:59:05", suspension=False)
            if code == "US.XYZ":
                r.update(last_price=100, option_valid=False)
            else:
                r.update(option_contract_size=100, option_valid=True, option_type="CALL",
                         option_strike_price=self.rows[code]["strike_price"],
                         bid_price=2.0, ask_price=2.1, ask_vol=3, bid_vol=1)
            rows.append(r)
        if self.missing:
            rows.pop()
        return 0, rows


class CallAdapter(unittest.TestCase):
    def test_split_pages_and_standard_calls_only(self):
        market = Market()
        market.rows["other"] = dict(market.rows["US.XYZ250117C1000"], option_type="PUT")
        market.rows["US.XYZ250117C2000"]["suspension"] = True
        snap = provider.snapshot(market, "XYZ", date(2025, 1, 6), date(2025, 2, 14))
        self.assertEqual(len(snap["quotes"]), 403)
        self.assertEqual(snap["excluded_contracts"], 1)
        self.assertEqual(market.batches, [400, 4])
        self.assertEqual(market.dates, [("US.XYZ", "2025-01-06", "2025-02-02"),
                                        ("US.XYZ", "2025-02-03", "2025-02-14")])
        cfg = fixture()
        cfg["snapshots"] = [snap]
        self.assertEqual(instrument(cfg)["n"]["2025-01-17"], 403 * 402 // 2)

    def test_no_partial_output_or_contract_substitution(self):
        for missing in [True, False]:
            market = Market()
            market.missing = missing
            if not missing:
                market.rows["US.XYZ250117C1000"]["stock_owner"] = "US.ABC"
            with self.assertRaises(provider.SnapshotError):
                provider.snapshot(market, "XYZ", date(2025, 1, 6), date(2025, 1, 17))

    def test_reject_invalid_or_unspecified_scope(self):
        args = "--symbol XYZ --expiry-start 2025-01-17 --expiry-end 2025-01-18".split()
        self.assertEqual(provider.request(args)[0], "XYZ")
        for bad in [args[:4], args + ["--symbol", "ZZZ"], args[:-1] + ["2025-01-01"],
                    args + ["--host", "elsewhere"]]:
            with self.assertRaises(provider.SnapshotError):
                provider.request(bad)


if __name__ == "__main__":
    unittest.main()
