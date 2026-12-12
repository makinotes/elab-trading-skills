"""Fixed dates and synthetic closes. Every provider is replaced before a refresh."""
from datetime import date, datetime
from io import BytesIO
import json
from math import log, sqrt
import os
from pathlib import Path
from statistics import stdev
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / name / "scripts") for name in ("elab-save", "elab-model", "elab-research")]
import desk_history
import desk_snapshot
import desk_sources
import desk_store
import journal
import session_store
import strategy_refresh as engine
del sys.path[:3]


NOW = datetime(2025, 3, 12, 16, 15, tzinfo=engine.engine.MARKET)
RULE = dict(strategy="F02", name="示例分档", vix_max=16, ratio_max=.8,
            vix_min=25, ratio_min=1, confirm_days=2)
DAYS = [f"2025-03-{n:02d}" for n in (3, 4, 5, 6, 7, 10, 11, 12, 13)]
LOW, MID, HIGH = (16, 20), (18, 20), (18, 18)


def manual(*pairs):
    return dict(source="synthetic", access="public", rows=[
        [day, a, b] for day, (a, b) in zip(DAYS, pairs)])


def csv_bytes(series):
    rows = ["DATE,OPEN,HIGH,LOW,CLOSE"]
    for day, value in series:
        rows.append(f"{date.fromisoformat(day):%m/%d/%Y},1,1,1,{value}")
    return ("\n".join(rows) + "\n").encode()


def pair_bytes(snapshot):
    return tuple(csv_bytes((r[0], r[i]) for r in snapshot["rows"]) for i in (1, 2))


def metrics(quote):
    return {k: v for k, v, unit in quote["metrics"]}


class FixedClock(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz)


class HistoryDesk(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve() / "state"
        (self.root / "journal").mkdir(mode=0o700, parents=True)
        self.cache = self.root / "strategy" / "data"
        self.cache.mkdir(parents=True)
        self.replace(Path, "home", return_value=self.root.parent)
        self.replace(desk_store, "datetime", new=FixedClock)
        self.clock = self.replace(engine, "_now", return_value=NOW)
        for module in (engine, desk_snapshot):
            fetch = self.replace(module, "_fetch", side_effect=AssertionError("unexpected OpenD"))
            self.addCleanup(fetch.assert_not_called)
        self.https = self.replace(desk_sources, "HTTPSConnection", side_effect=AssertionError("network"))
        self.ident = self.request("save", spec=RULE)["id"]

    def replace(self, module, name, **kwargs):
        p = patch.object(module, name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def request(self, action, *, cboe=False, futu=False, **data):
        return desk_store.request(journal, engine, self.root, dict(action=action, **data), futu,
                                  session_store._reject_credentials, cboe=cboe)

    def refresh(self, **data):
        response = self.request("refresh", id=self.ident, **data)
        self.assertNotIn("warning", response)
        return response["items"][0]["history"][0]

    def mock_pair(self, near, far, far_status=200):
        connections = []
        for status, data in [(200, near), (far_status, far)]:
            body = BytesIO(data)
            body.status = status
            conn = Mock()
            conn.getresponse.return_value = body
            connections.append(conn)
        self.https.side_effect = connections
        return connections

    def test_identical_closes_from_three_sources_and_offline_history(self):
        snap = manual(LOW, LOW, MID, HIGH, HIGH, LOW, MID, MID)
        near, far = pair_bytes(snap)
        first = self.refresh(snapshot=snap)
        for symbol, data in (("VIX", near), ("VIX3M", far)):
            (self.cache / f"{symbol}_History_20250312.csv").write_bytes(data)
        second = self.refresh(feed="local")
        self.https.assert_not_called()
        connections = self.mock_pair(near, far)
        third = self.refresh(feed="cboe", cboe=True)
        self.assertEqual(self.https.call_count, 2)
        for symbol, conn in zip(("VIX", "VIX3M"), connections):
            conn.request.assert_called_once_with("GET", f"/api/global/us_indices/daily_prices/{symbol}_History.csv")
            conn.close.assert_called_once_with()
        self.assertEqual([(q["provider"], q["source"], q["access"]) for q in (first, second, third)],
                         [("manual", "synthetic", "public"), ("local", "local_csv", "private"),
                          ("cboe", "Cboe", "public")])
        for q in (first, second, third):
            self.assertEqual(q["metrics"], first["metrics"])
            self.assertEqual((q["as_of"], q["freshness"]), (DAYS[7], "same_day"))
            self.assertEqual(metrics(q)["确认档位"], "中档")
            self.assertEqual(metrics(q)["最近确认日"], DAYS[7])
            self.assertEqual((q["legs"], q["scenarios"], q["within_budget"]), ([], [], None))
        html = (self.root / "journal" / desk_store.OFFLINE).read_text(encoding="utf8")
        saved = json.loads(html.split('id="offline" type="application/json">', 1)[1].split("</script>", 1)[0])
        self.assertFalse(saved["futu"])
        self.assertEqual(saved["items"][0]["history"], [third, second, first])

    def test_unpaired_new_file_does_not_hide_a_complete_pair(self):
        near, far = pair_bytes(manual(LOW, LOW))
        (self.cache / "VIX_History_20250311.csv").write_bytes(near)
        (self.cache / "VIX3M_History_20250311.csv").write_bytes(far)
        (self.cache / "VIX_History_20250312.csv").write_bytes(b"unmatched")
        self.assertEqual(self.refresh(feed="local")["as_of"], DAYS[1])
        self.https.assert_not_called()

    def test_confirmation_requires_unbroken_run_including_initial_band(self):
        with self.assertRaisesRegex(ValueError, "^insufficient_days$"):
            self.refresh(snapshot=manual(LOW, MID, HIGH))
        pending = metrics(self.refresh(snapshot=manual(LOW, LOW, HIGH, MID, HIGH)))
        self.assertEqual([pending[k] for k in ("确认档位", "当日原始档位", "本档持续", "最近确认日")],
                         ["低档", "高档", 4, DAYS[1]])
        # Friday ratio equality followed by Monday level equality, across DST.
        confirmed = metrics(self.refresh(snapshot=manual(LOW, LOW, HIGH, MID, HIGH, (25, 40))))
        self.assertEqual([confirmed[k] for k in ("确认档位", "本档持续", "最近确认日")],
                         ["高档", 1, DAYS[5]])

    def test_common_dates_only_and_no_confirmation_across_missing_close(self):
        near = csv_bytes(zip(DAYS, [16, 16, 16, 25, 25, 30]))
        def feed(indices):
            far = csv_bytes((DAYS[i], 20) for i in indices)
            return engine.refresh(RULE, feed=("local", near, far))["quote"]
        with self.assertRaisesRegex(ValueError, "^missing_overlap$"):
            feed([6, 7])
        with self.assertRaisesRegex(ValueError, "^insufficient_days$"):
            feed([0, 1, 3])
        q = feed([0, 1, 3, 4, 6])
        self.assertEqual((q["as_of"], metrics(q)["连续样本"]), (DAYS[4], 2))
        self.assertEqual((metrics(q)["VIX"], metrics(q)["VIX3M"]), (25, 20))
        self.assertIn(DAYS[5], "".join(q["notes"]))
        self.assertIn(DAYS[6], "".join(q["notes"]))

    def test_closed_sessions_only_and_no_stale_overwrite(self):
        snap = manual(*([LOW] * 7 + [HIGH, HIGH]))
        for name, payload in zip(("VIX", "VIX3M"), pair_bytes(snap)):
            (self.cache / f"{name}_History.csv").write_bytes(payload)
        self.clock.return_value = NOW.replace(minute=14, second=59)
        self.assertEqual(self.refresh()["as_of"], DAYS[6])
        self.clock.return_value = NOW
        last = self.refresh()
        self.assertEqual((last["as_of"], metrics(last)["确认档位"]), (DAYS[7], "低档"))
        self.assertTrue(self.request("refresh", id=self.ident)["unchanged"])
        with self.assertRaisesRegex(ValueError, "^invalid_snapshot$"):
            self.refresh(snapshot=snap)
        with self.assertRaisesRegex(ValueError, "^stale_snapshot$"):
            self.refresh(snapshot=manual(LOW, LOW))
        self.assertEqual(self.request("list")["items"][0]["history"][0], last)

    def test_reject_malformed_data_without_provider_fallback(self):
        for change in [dict(confirm_days=True), dict(confirm_days=61), dict(vix_min=16),
                       dict(ratio_max=1), dict(ratio_min=float("nan")), dict(extra=1)]:
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "^invalid_spec$"):
                self.request("save", spec=dict(RULE, **change))
        snap = manual(LOW, LOW)
        for row in [[DAYS[1], 10, 20], ["2025-03-08", 10, 20], [DAYS[2], 1, 0],
                    [DAYS[2], True, 1], [DAYS[2], 1, float("inf")], [DAYS[2], 1]]:
            changed = dict(snap, rows=snap["rows"] + [row])
            with self.subTest(row=row), self.assertRaisesRegex(ValueError, "^invalid_snapshot$"):
                self.refresh(snapshot=changed, futu=True, cboe=True)
        near, far = pair_bytes(snap)
        for malformed in [near + near, b"DATE,CLOSE\n2025-03-03,NaN", b"date,close,close\n"]:
            with self.assertRaisesRegex(ValueError, "^invalid_snapshot$"):
                engine.refresh(RULE, feed=("local", malformed, far))
        self.https.assert_not_called()
        self.assertEqual(self.request("list")["items"][0]["history"], [])

    def test_manual_and_csv_level_bounds_agree(self):
        near, _ = pair_bytes(manual(LOW, LOW))
        for text in ("0.0000001", "1000.0001"):
            level = float(text)
            far = csv_bytes([(d, text) for d in DAYS[:2]])
            for args in [dict(snapshot=manual((16, level), (16, level))),
                         dict(feed=("local", near, far)), dict(feed=("cboe", near, far))]:
                with self.subTest(level=text), self.assertRaisesRegex(ValueError, "^invalid_snapshot$"):
                    engine.refresh(RULE, **args)
        floor = csv_bytes([(d, "0.000001") for d in DAYS[:2]])
        q = engine.refresh(RULE, feed=("local", floor, floor))["quote"]
        self.assertEqual(metrics(q)["期限比值"], 1)

    def test_permissions_are_independent_and_no_implicit_download(self):
        with self.assertRaisesRegex(ValueError, "^provider_disabled$"):
            self.refresh(feed="cboe", futu=True)
        with self.assertRaisesRegex(ValueError, "^missing_series$"):
            self.refresh(cboe=True, futu=True)
        for params in [dict(feed="cboe", snapshot=manual(LOW, LOW)), dict(feed="other")]:
            with self.assertRaisesRegex(ValueError, "^invalid_request$"):
                self.refresh(cboe=True, **params)
        option = dict(name="示例", symbol="XYZ", expiry="2025-03-21", strikes=[100, 105],
                      fees=None, budget=400, shocks=[0])
        key = self.request("save", spec=option)["id"]
        with self.assertRaisesRegex(ValueError, "^provider_disabled$"):
            self.request("refresh", id=key, cboe=True)
        self.https.assert_not_called()

    def test_provider_failure_does_not_replace_observation_or_fall_back(self):
        snap = manual(LOW, LOW)
        stored = self.refresh(snapshot=snap)
        near, far = pair_bytes(snap)
        (self.cache / "VIX_History.csv").write_bytes(near)
        (self.cache / "VIX3M_History.csv").write_bytes(far)
        for status, body in [(302, far), (200, b"unexpected data")]:
            responses = self.mock_pair(near, body, status)
            with self.assertRaisesRegex(ValueError, "^cboe_unavailable$"):
                self.refresh(feed="cboe", cboe=True, futu=True)
            for connection in responses:
                connection.close.assert_called_once_with()
        self.assertEqual(self.request("list")["items"][0]["history"], [stored])

    def test_linked_quotes_and_directories_are_never_read(self):
        outside = self.root.parent / "outside"
        outside.mkdir()
        near, far = pair_bytes(manual(LOW, LOW))
        target = outside / "VIX_History.csv"
        target.write_bytes(near)
        (outside / "VIX3M_History.csv").write_bytes(far)
        (self.cache / target.name).symlink_to(target)
        (self.cache / "VIX3M_History.csv").write_bytes(far)
        (self.cache / "XYZ_yahoo.csv").symlink_to(target)
        original = os.fdopen
        forbidden = {p.stat().st_ino for p in outside.iterdir()}
        def guarded(fd, *args, **kwargs):
            self.assertNotIn(os.fstat(fd).st_ino, forbidden)
            return original(fd, *args, **kwargs)
        with patch.object(os, "fdopen", side_effect=guarded):
            for linked_dir in (False, True):
                if linked_dir:
                    self.cache.rename(self.cache.with_name("saved"))
                    self.cache.symlink_to(outside, target_is_directory=True)
                with self.assertRaisesRegex(ValueError, "^missing_series$"):
                    self.refresh()
                quote = dict(as_of=DAYS[7])
                desk_sources.context(dict(symbol="XYZ"), quote, self.root, journal, engine)
                self.assertIsNone(quote["volatility"])
        self.https.assert_not_called()


class HistoricalVolatility(unittest.TestCase):
    def setUp(self):
        # March has 21 weekday sessions in this synthetic history.
        self.closes = [100 + i % 3 for i in range(21)]
        days = [date(2025, 3, n) for n in range(1, 32) if date(2025, 3, n).weekday() < 5]
        self.rows = [f"{d},50,{p}" for d, p in zip(days, self.closes)]

    def hv(self, rows):
        data = ("Date,Close,Adj Close\n" + "\n".join(rows)).encode()
        return desk_history.volatility(data, "2025-04-01", engine)

    def test_adjusted_twenty_returns_strictly_before_quote(self):
        q = self.hv(self.rows + ["2025-04-01,50,9999", "2025-04-02,50,1"])
        returns = [log(b/a) for a, b in zip(self.closes, self.closes[1:])]
        self.assertEqual(q, dict(as_of="2025-03-31", hv=round(stdev(returns)*sqrt(252)*100, 4),
                                 windows=0, percentile=None))
        self.assertEqual(q, self.hv(self.rows))
        self.assertEqual(self.hv(["2025-02-28,50,100"] + self.rows)["windows"], 1)

    def test_missing_closes_and_gaps_cannot_be_filled_by_same_day_price(self):
        for rows in [[], self.rows[1:] + ["2025-04-01,50,100"],
                     ["2025-02-28,50,100"] + self.rows[:10] + self.rows[11:]]:
            with self.assertRaisesRegex(ValueError, "^missing_history$"):
                self.hv(rows)


if __name__ == "__main__":
    unittest.main()
