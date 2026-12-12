"""Offline, synthetic market observations. No credentials, account or network."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "elab-research/scripts"))
import member_context as mc
sys.path.pop(0)


NOW = datetime(2026, 1, 7, 23, 30, tzinfo=timezone.utc)  # 08 Jan 07:30 in Beijing
DAY = "2026-01-08"
PREV = "2026-01-07"
SECRET = "synthetic-private-text"


def entry(name, day=DAY, **overrides):
    kind, market = mc.sc.TYPES[name]
    payload = dict(session="close", prices={"XYZ": dict(price=110, prev_close=100)},
                   yf_chains={"XYZ": dict(atm_iv=.35)}, macro_anchor=dict(vix_price=21, vix_as_of=PREV),
                   tickers_us=[dict(symbol="XYZ", days_to_earnings=0, drawdown=-5, iv_rank=74)],
                   comment=SECRET)
    row = dict(date=day, as_of_date=day, radar_id=name, status="ok", kind=kind, market=market,
               generated_at=day + "T07:00:00+08:00", payload=payload)
    row.update(overrides)
    return row


def source(batches):
    def read(endpoint, **kwargs):
        if endpoint == "radars":
            data = dict(radars=[dict(id=k) for k in batches] + [dict(id="crowding")])
        else:
            rows = batches[kwargs["dataset"]]
            if isinstance(rows, Exception):
                raise rows
            data = dict(entries=rows, count=len(rows))
        return dict(ok=True, http_status=200, data=data)
    return Mock(side_effect=read)


class MemberContextTests(unittest.TestCase):
    def test_batch_uses_only_three_listed_datasets_and_per_metric_dates(self):
        fetch = source({"trading_close": [entry("trading_close", PREV)],
                        "options_radar": [entry("options_radar", PREV), entry("options_radar")],
                        "fear_card": [entry("fear_card", PREV), entry("fear_card", "2026-01-06")]})
        batch = mc.enrich_many(["XYZ", "ABC", "XYZ"], now=NOW, fetch=fetch)
        self.assertEqual(fetch.call_count, 4)
        self.assertEqual(fetch.call_args_list[0].args, ("radars",))
        queries = fetch.call_args_list[1:]
        self.assertCountEqual([q.kwargs["dataset"] for q in queries], mc.sc.TYPES)
        for q in queries:
            self.assertEqual(q.args, ("signals",))
            self.assertEqual(q.kwargs, dict(dataset=q.kwargs["dataset"],
                                            since="2026-01-05", until=DAY, limit=5))
        self.assertNotIn(SECRET, json.dumps(batch, allow_nan=False))
        report = batch["XYZ"]
        self.assertEqual((report["provider"], report["access"], report["contract_quotes"]),
                         ("EdgeLab", "member", False))
        self.assertEqual((report["status"], report["as_of"], report["gaps"]), ("ok", DAY, []))
        self.assertEqual(report["dataset_dates"], dict(trading_close=PREV, options_radar=DAY, fear_card=PREV))
        self.assertEqual(report["metrics"], [
            ["收盘时段快照价", 110, "USD", PREV], ["较前收涨跌", 10, "%", PREV],
            ["平值 IV", 35, "%", DAY], ["VIX", 21, "点", PREV],
            ["回撤", -5, "%", PREV], ["IV Rank", 74, "/100", PREV], ["距财报", 0, "天", PREV]])
        self.assertEqual(report["unsupported"]["crowding"], "schema_unverified")
        self.assertEqual(batch["ABC"]["status"], "unavailable")
        self.assertEqual(batch["ABC"]["metrics"], [])
        self.assertIsNone(batch["ABC"]["as_of"])

    def test_credentials_fail_before_transport_and_arbitrary_errors_stay_private(self):
        for code in ("token_unavailable", "token_invalid", "token_permissions"):
            with patch.object(mc.api, "read_token", side_effect=mc.api.ClientError(code, SECRET)), \
                    patch.object(mc.api, "build_opener") as connect:
                report = mc.enrich("XYZ", now=NOW)
                self.assertEqual(report["gaps"], [code])
                self.assertEqual(report["status"], "unavailable")
                self.assertNotIn(SECRET, json.dumps(report))
                connect.assert_not_called()
        for exc in (RuntimeError(SECRET), mc.api.ClientError(SECRET, SECRET)):
            fetch = Mock(side_effect=exc)
            report = mc.enrich("XYZ", now=NOW, fetch=fetch)
            fetch.assert_called_once_with("radars")
            self.assertNotIn(SECRET, json.dumps(report))
            self.assertEqual(report["gaps"], ["client_error"])

    def test_no_cache_between_calls_no_retries_and_no_fallback(self):
        fetch = source({"trading_close": [entry("trading_close")], "fear_card": mc.api.http_failure(503)})
        first = mc.enrich("XYZ", now=NOW, fetch=fetch)
        self.assertEqual(first["status"], "partial")
        self.assertEqual(first["detail"], {"options_radar": ["not_listed"], "fear_card": ["not_ready"]})
        self.assertEqual(fetch.call_count, 3)
        for status, code in ((401, "authentication_failed"), (403, "access_denied"), (429, "rate_limited")):
            fetch = source({"trading_close": mc.api.http_failure(status)})
            report = mc.enrich("XYZ", now=NOW, fetch=fetch)
            self.assertEqual(fetch.call_count, 2)
            self.assertIn(code, report["gaps"])
            self.assertEqual(report["metrics"], [])
            self.assertIsNone(report["as_of"])

    def test_auth_failure_discards_other_results_and_denies_retry(self):
        fetch = source({"trading_close": [entry("trading_close")],
                        "options_radar": mc.api.ClientError("authentication_failed", SECRET)})
        batch = mc.enrich_many(["XYZ", "ABC"], now=NOW, fetch=fetch)
        for result in batch.values():
            self.assertEqual(result["gaps"], ["authentication_failed"])
            self.assertFalse(result["metrics"])
            self.assertFalse(result["dataset_dates"])
        self.assertNotIn(SECRET, json.dumps(batch))
        self.assertLessEqual(fetch.call_count, 3)

    def test_do_not_replace_bad_latest_with_a_good_older_day(self):
        name = "trading_close"
        for change in (dict(market="hk"), dict(radar_id="fear_card"), dict(kind="fear"),
                       dict(status="degraded"), dict(as_of_date=PREV),
                       dict(generated_at=DAY+"T07:30:00.001+08:00"),
                       dict(generated_at=DAY+"T07:30:00.1+08:00"),
                       dict(generated_at=DAY+"T07:29:00+07:60"),
                       dict(generated_at=DAY+"T09:00:00"), dict(generated_at=PREV+"T03:00:00Z"),
                       dict(payload=dict(prices={"XYZ": dict(symbol="ABC", price=5)}, session="close"))):
            with self.subTest(change=change):
                fetch = source({name: [entry(name, **change), entry(name, PREV)]})
                report = mc.enrich("XYZ", now=NOW, fetch=fetch)
                self.assertEqual(report["metrics"], [])
                self.assertIsNone(report["as_of"])
        for rows, code in (([], "missing_snapshot"), ([entry(name)]*2, "duplicate_snapshot"),
                           ([entry(name, "2026-01-09")], "future_snapshot"),
                           ([entry(name, "2026-01-04")], "stale_snapshot")):
            report = mc.enrich("XYZ", now=NOW, fetch=source({name: rows}))
            self.assertEqual(report["detail"][name], [code])
            self.assertEqual(report["metrics"], [])

    def test_stale_vix_missing_and_nonfinite_fields_are_not_reported(self):
        options = entry("options_radar", generated_at="2026-01-07T23:29:59Z")
        options["payload"]["macro_anchor"]["vix_as_of"] = "2026-01-04"
        fear = entry("fear_card")
        fear["payload"]["tickers_us"][0].update(drawdown=float("nan"), days_to_earnings=True, iv_rank=0)
        fetch = source({"options_radar": [options], "fear_card": [fear]})
        report = mc.enrich("XYZ", now=NOW, fetch=fetch)
        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["metrics"], [["平值 IV", 35, "%", DAY], ["IV Rank", 0, "/100", DAY]])
        self.assertEqual(report["detail"]["options_radar"], ["stale_vix"])
        self.assertEqual(report["detail"]["fear_card"], ["missing_fields"])
        json.dumps(report, allow_nan=False)

    def test_invalid_inputs_and_directory(self):
        fetch = Mock()
        self.assertEqual(mc.enrich_many([], now=NOW, fetch=fetch), {})
        for malformed in (["XYZ", SECRET], [None], [["XYZ"]]):
            with self.assertRaisesRegex(ValueError, "^invalid_symbol$"):
                mc.enrich_many(malformed, now=NOW, fetch=fetch)
        self.assertEqual(mc.enrich("../XYZ", now=NOW, fetch=fetch)["gaps"], ["invalid_symbol"])
        self.assertEqual(mc.enrich("XYZ", now=NOW.replace(tzinfo=None), fetch=fetch)["gaps"], ["invalid_time"])
        fetch.assert_not_called()
        for reply in (dict(ok=False, data=dict(radars=[])), dict(data=dict(radars=[None])), None,
                      dict(data=dict(radars=[dict(id="fear_card")]*2))):
            fetch = Mock(return_value=reply)
            self.assertEqual(mc.enrich("XYZ", now=NOW, fetch=fetch)["status"], "unavailable")
            fetch.assert_called_once_with("radars")


if __name__ == "__main__":
    unittest.main()
