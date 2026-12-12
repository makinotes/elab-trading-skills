"""Synthetic desk refreshes. Local provider calls are always intercepted."""
from copy import deepcopy
from datetime import date, datetime
import json
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

MODEL = Path(__file__).resolve().parents[1] / "elab-model"
sys.path.insert(0, str(MODEL / "scripts"))
import strategy_refresh as sr
sys.path.pop(0)


class StrategyRefresh(unittest.TestCase):
    def setUp(self):
        guide = (MODEL / "references/bull-call.md").read_text(encoding="utf-8")
        request = json.loads(re.search(r"```json\n(.*?)\n```", guide, re.S).group(1))
        self.snap = request["snapshots"][0]
        self.spec = dict(name="XYZ 100/105", symbol="XYZ", expiry="2025-01-17",
                         strikes=[100, 105], budget=500, fees=None, shocks=[-5, 0, 5])
        provider = patch.object(sr.bull_call_run, "read_calls")
        self.fetch = provider.start()
        self.addCleanup(provider.stop)
        self.fetch.return_value = dict(self.snap, source="futu_snapshot", access="private")
        clock = patch.object(sr, "_now")
        self.now = clock.start()
        self.addCleanup(clock.stop)
        self.at("2025-01-04T12:00:00")

    def at(self, eastern):
        self.now.return_value = datetime.fromisoformat(eastern).replace(tzinfo=sr.engine.MARKET)

    def test_fixed_pair_and_provenance(self):
        original = deepcopy((self.spec, self.snap))
        value = sr.refresh(self.spec, self.snap)
        self.assertEqual((self.spec, self.snap), original)
        self.fetch.assert_not_called()
        quote = value["quote"]
        self.assertEqual(quote["provider"], "manual")
        self.assertEqual(quote["mode"], "reference")
        self.assertEqual(quote["freshness"], "historical")
        self.assertIsNone(quote["fees"])
        self.assertFalse(quote["expired"])
        self.assertEqual(quote["skew_seconds"], 2)
        self.assertEqual(quote["spot_time"], self.snap["spot_time"])
        self.assertEqual(quote["age_seconds"], 72002)
        self.assertEqual(quote["legs"][0]["side"], "buy")
        self.assertEqual(quote["legs"][1]["side"], "sell")
        self.assertEqual(quote["legs"][1]["stamp"], self.snap["quotes"][1]["stamp"])
        self.assertEqual(quote["legs"][0]["iv"], .32)
        self.assertEqual(quote["legs"][1]["bid_size"], 2)
        self.assertEqual([quote[k] for k in ("spot", "debit", "loss", "profit", "be", "need",
                                             "left", "within_budget", "vs_mid")],
                         [100, 3.1, 310, 190, 103.1, 3.1, 190, True, 10])
        x = value["result"]["symbols"]["XYZ"]["examples"][0]
        self.assertEqual(quote["scenarios"], x["scenarios"])
        self.assertEqual(quote["scenarios"][2]["pl"], 190)
        json.dumps(value, allow_nan=False)

    def test_only_explicit_provider_path_reads_one_expiry(self):
        self.at("2025-01-03T16:02:00")
        quote = sr.refresh(self.spec)["quote"]
        self.assertEqual(quote["provider"], "futu")
        self.assertEqual(quote["freshness"], "previous_close")
        self.fetch.assert_called_once_with("XYZ", {"expiry_start": "2025-01-17",
                                                   "expiry_end": "2025-01-17"})

    def test_unknown_or_untrusted_parameters_never_reach_a_provider(self):
        bad = [dict(name=" "), dict(name="hidden\nspec"), dict(name="<span>"),
               dict(symbol="ABC;xyz"), dict(symbol="ZZ12"), dict(expiry="2025-01-18"),
               dict(expiry="2025-01-01"), dict(expiry="01-17"), dict(budget=True),
               dict(budget=0), dict(fees=-2), dict(fees=float("inf")), dict(shocks=[2, 2]),
               dict(shocks=[-101]), dict(shocks=[1.234]), dict(shocks=[False]),
               dict(shocks=["1+1"]), dict(strikes=[105, 100]), dict(strikes=[0]),
               dict(strikes=[100, 100]), dict(strikes=[100.121, 105]),
               dict(command="forbidden"), dict(file="forbidden"), dict(endpoint="forbidden")]
        for change in bad:
            with self.subTest(change=change), self.assertRaisesRegex(sr.RefreshError, "^invalid_spec$"):
                sr.refresh(dict(self.spec, **change))
        self.fetch.assert_not_called()

    def test_upload_has_no_provider_fallback(self):
        for bad in [{}, False, [], {"file": "hidden"}, {"source": "demo"}]:
            with self.assertRaisesRegex(sr.RefreshError, "^invalid_snapshot$"):
                sr.refresh(self.spec, bad)
        self.fetch.assert_not_called()

    def test_fees_budget_and_no_positive_profit(self):
        cfg = dict(self.spec, fees=1.25, budget=311.24)
        q = sr.refresh(cfg, self.snap)["quote"]
        self.assertEqual((q["loss"], q["be"], q["left"], q["within_budget"]),
                         (311.25, 103.1125, -0.01, False))
        with self.assertRaisesRegex(sr.RefreshError, "^no_profit$"):
            sr.refresh(dict(cfg, fees=190), self.snap)
        self.snap["quotes"][1].update(bid=5.1, ask=5.1)
        with self.assertRaisesRegex(sr.RefreshError, "^invalid_debit$"):
            sr.refresh(cfg, self.snap)

    def test_no_nearby_fallback_or_downgrade(self):
        for change, error in [
            (dict(strike=99), "missing_quote"), (dict(expiry="2025-01-16"), "missing_quote"),
            (dict(symbol="ZZZ"), "instrument_mismatch"), (dict(multiplier=10), "instrument_mismatch"),
            (dict(kind="put"), "missing_quote"), (dict(bid=None), "missing_quote"),
            (dict(bid=5.2), "crossed_market"), (dict(ask_size=0), "insufficient_depth"),
            (dict(bid_size=None), "insufficient_depth"),
            (dict(stamp="2025-01-02T16:00:00-05:00"), "stale_snapshot"),
            (dict(stamp="2025-01-03T16:00:00"), "invalid_snapshot")]:
            snap = deepcopy(self.snap)
            snap["quotes"][0].update(change)
            with self.subTest(change=change), self.assertRaisesRegex(sr.RefreshError, "^" + error + "$"):
                sr.refresh(self.spec, snap)
        self.snap["quotes"].append(self.snap["quotes"][0])
        with self.assertRaisesRegex(sr.RefreshError, "^duplicate_contract$"):
            sr.refresh(self.spec, self.snap)
        self.fetch.assert_not_called()

    def test_refresh_never_reuses_the_previous_session_after_open(self):
        self.at("2025-01-06T09:29:59")
        self.assertEqual(sr.refresh(self.spec)["quote"]["freshness"], "previous_close")
        self.at("2025-01-06T09:30:00")
        with self.assertRaisesRegex(sr.RefreshError, "^stale_snapshot$"):
            sr.refresh(self.spec)
        self.assertEqual(sr.refresh(self.spec, self.snap)["quote"]["freshness"], "historical")

    def test_same_day_is_not_enough_and_upload_never_claims_intraday_freshness(self):
        self.at("2025-01-03T15:00:00")
        book = self.fetch.return_value
        book["spot_time"] = "2025-01-03T10:00:00-05:00"
        for leg in book["quotes"]:
            leg["stamp"] = book["spot_time"]
        with self.assertRaisesRegex(sr.RefreshError, "^stale_snapshot$"):
            sr.refresh(self.spec)
        old = sr.refresh(self.spec, book)["quote"]
        self.assertEqual((old["provider"], old["freshness"], old["age_seconds"]),
                         ("manual", "historical", 18000))
        book["spot_time"] = "2025-01-03T14:59:59-05:00"
        book["quotes"][0]["stamp"] = book["spot_time"]
        with self.assertRaisesRegex(sr.RefreshError, "^stale_snapshot$"):
            sr.refresh(self.spec)
        book["quotes"][1]["stamp"] = "2025-01-03T14:57:58-05:00"
        with self.assertRaisesRegex(sr.RefreshError, "^asynchronous_snapshot$"):
            sr.refresh(self.spec)
        book["quotes"][1]["stamp"] = "2025-01-03T19:57:59.5Z"
        q = sr.refresh(self.spec)["quote"]
        self.assertEqual((q["freshness"], q["skew_seconds"], q["age_seconds"]),
                         ("same_day", 119.5, 120.5))
        self.assertEqual(sr.refresh(self.spec, book)["quote"]["freshness"], "historical")

    def test_expired_live_contract_blocked_but_historical_upload_is_explicit(self):
        self.at("2025-01-17T16:00:00")
        with self.assertRaisesRegex(sr.RefreshError, "^expired$"):
            sr.refresh(self.spec)
        q = sr.refresh(self.spec, self.snap)["quote"]
        self.assertTrue(q["expired"])
        self.assertEqual(q["freshness"], "historical")
        self.fetch.assert_not_called()

    def test_expiry_and_holiday_calendar(self):
        for closed in [date(2025, 4, 18), date(2025, 11, 27), date(2026, 7, 3),
                       date(2026, 12, 25), date(2027, 1, 1)]:
            self.assertFalse(sr._trading_day(closed))
        self.at("2025-12-24T13:00:00")
        with self.assertRaisesRegex(sr.RefreshError, "^expired$"):
            sr.refresh(dict(self.spec, expiry="2025-12-24"))
        self.fetch.assert_not_called()

    def test_no_raw_provider_error_in_response(self):
        for cause, message in [(OSError("hidden"), "provider_error"),
                               (sr.engine.Gap("hidden"), "provider_error"),
                               (sr.engine.Gap("sdk_unavailable"), "sdk_unavailable")]:
            self.fetch.side_effect = cause
            with self.assertRaisesRegex(sr.RefreshError, "^" + message + "$"):
                sr.refresh(self.spec)


if __name__ == "__main__":
    unittest.main()
