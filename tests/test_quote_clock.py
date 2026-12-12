"""Local synthetic quote times. No SDK calls, network, report writes or saved state."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from datetime import datetime, timedelta
from io import StringIO
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

MODEL = Path(__file__).resolve().parents[1] / "elab-model/scripts"
sys.path.insert(0, str(MODEL))
import bull_call_run as run
import quote_clock as clock
import spread_report
sys.path.pop(0)


def eastern(value):
    return datetime.fromisoformat(value).replace(tzinfo=clock.MARKET)


class QuoteClock(unittest.TestCase):
    def test_inclusive_age_and_skew_bounds_and_no_rounding_into_limits(self):
        now = eastern("2025-01-03T14:00:00")
        spot = now - timedelta(seconds=180)
        oldest = now - timedelta(seconds=300)
        self.assertEqual(clock.assess(spot, [oldest], now),
                         dict(freshness="same_day", age_seconds=300, skew_seconds=120))
        with self.assertRaisesRegex(clock.ClockError, "^stale_snapshot$"):
            clock.assess(spot, [oldest - timedelta(microseconds=1)], now)
        with self.assertRaisesRegex(clock.ClockError, "^asynchronous_snapshot$"):
            clock.assess(spot, [oldest, spot + timedelta(microseconds=1)], now)
        with self.assertRaisesRegex(clock.ClockError, "^invalid_snapshot$"):
            clock.assess(now, [now + timedelta(microseconds=1)], now)

    def test_open_cutoff_and_weekend_following_early_close(self):
        close = eastern("2025-11-28T13:00:00")
        preopen = eastern("2025-12-01T09:29:59")
        self.assertEqual(clock.assess(close, [close], preopen)["freshness"], "previous_close")
        for stamp, at in ((close, preopen + timedelta(seconds=1)),
                          (close + timedelta(seconds=1), preopen),
                          (close - timedelta(seconds=301), preopen),
                          (preopen, preopen), (preopen, preopen + timedelta(seconds=1)),
                          (eastern("2025-11-26T16:00:00"), preopen)):
            with self.subTest(stamp=stamp, at=at), self.assertRaisesRegex(clock.ClockError, "^stale_snapshot$"):
                clock.assess(stamp, [stamp], at)
        with self.assertRaisesRegex(clock.ClockError, "^stale_snapshot$"):
            clock.assess(close, [close + timedelta(seconds=1)], preopen)

    def test_market_holiday_dst_and_rejected_naive_or_malformed_inputs(self):
        holiday = eastern("2025-01-20T13:00:00")
        previous = eastern("2025-01-17T16:00:00")
        self.assertEqual(clock.assess(previous, [], holiday)["freshness"], "previous_close")
        for value in (holiday, previous.replace(tzinfo=None)):
            with self.assertRaisesRegex(clock.ClockError, "^invalid_snapshot$"):
                clock.assess(value, [], holiday)
        for value in ("2025-03-07T15:59:00-04:60", "2025-03-07T15:00:00", "bad", None):
            with self.assertRaisesRegex(clock.ClockError, "^invalid_snapshot$"):
                clock.timestamp(value)
        friday = clock.timestamp("2025-03-07T21:00:00Z")
        monday = clock.timestamp("2025-03-10T13:00:00Z")
        self.assertEqual(clock.assess(friday, [], monday)["age_seconds"], 64 * 3600)


class RangeScreen(unittest.TestCase):
    def setUp(self):
        self.now = eastern("2025-01-03T15:00:00")
        self.spot = self.now - timedelta(seconds=120)
        self.expiry = "2025-01-17"
        self.cfg = dict(as_of="2025-01-03", entry_start="2025-01-06", entry_end="2025-01-08",
                        expiry_start="2025-01-10", expiry_end=self.expiry, holidays=[],
                        budget=500, contracts=1, fees=None, shocks=[0])
        self.book = dict(source="futu_snapshot", access="private", symbol="XYZ", currency="USD",
                         spot_time=self.spot.isoformat(), spot=100, quotes=[], excluded_contracts=2)

    def leg(self, strike, seconds, **changes):
        row = dict(symbol="XYZ", kind="call", expiry=self.expiry, strike=strike, multiplier=100,
                   bid=2, ask=2.1, bid_size=1, ask_size=1,
                   stamp=(self.spot + timedelta(seconds=seconds)).isoformat())
        row.update(changes)
        self.book["quotes"].append(row)
        return row

    def cli(self, manual=False, fail=False):
        cfg = dict(self.cfg)
        argv = ["bull_call_run.py", "--state-root", "unused"]
        if manual:
            cfg["snapshots"] = [self.book]
        else:
            argv += ["--futu", "XYZ"]
        output, error = StringIO(), StringIO()
        notes = SimpleNamespace(update_journal=lambda root, prepare: {"reports": "unused"})
        before = deepcopy(self.book)
        with patch.dict(sys.modules, {"session_store": notes}), patch.object(sys, "argv", argv), \
                patch.object(sys, "path", sys.path[:]), patch.object(sys, "stdin", StringIO(json.dumps(cfg))), \
                patch.object(run, "read_calls", return_value=self.book) as fetch, \
                patch.object(run, "datetime") as time, patch.object(run, "write_report") as write, \
                redirect_stdout(output), redirect_stderr(error):
            time.now.return_value = self.now
            result = run.main()
        self.assertEqual(before, self.book)
        self.assertEqual(fetch.call_count, int(not manual))
        if fail:
            self.assertEqual((result, output.getvalue()), (2, ""))
            write.assert_not_called()
            return json.loads(error.getvalue())["error"]
        self.assertEqual((result, error.getvalue()), (0, ""))
        write.assert_called_once()
        report = write.call_args.args[0]
        spread_report.render(report)
        return json.loads(output.getvalue())["symbols"]["XYZ"], report["symbols"]["XYZ"]["chains"]

    def test_mixed_chain_keeps_valid_pairs_and_reports_rejections_without_double_counting(self):
        self.leg(100, -20)
        self.leg(105, 5)
        self.leg(106, -18000)
        self.leg(107, -121)
        self.leg(108, 121)
        self.leg(109, -86400)
        self.leg(110, 0, stamp=None)
        self.leg(111, 0, bid_size=0)
        info, chains = self.cli()
        self.assertEqual([q[0] for q in chains[self.expiry]], [10000, 10500])
        self.assertEqual(info["n"], {self.expiry: 1})
        self.assertEqual(info["clock_cut"], {"stale_snapshot": 2, "asynchronous_snapshot": 1,
                                             "invalid_snapshot": 2})
        self.assertEqual(info["cut"], {"otherday": 1, "null": 0, "cross": 0, "depth": 1, "invalid": 6})
        self.assertEqual((info["provider"], info["freshness"], info["total"]), ("futu", "same_day", 10))

    def test_per_expiry_window_is_coherent_and_incomplete_rows_cannot_crowd_it_out(self):
        self.leg(100, -120)
        self.leg(105, -100)
        self.leg(110, 120)
        for k in (115, 120, 125):
            self.leg(k, 120, bid=None)
        self.leg(100, 120, expiry="2025-01-10")
        self.leg(105, 110, expiry="2025-01-10")
        info, chains = self.cli()
        self.assertEqual(info["clock_cut"]["asynchronous_snapshot"], 1)
        self.assertEqual(info["cut"]["null"], 3)
        self.assertEqual(info["n"], {self.expiry: 1, "2025-01-10": 1})
        self.assertEqual([q[0] for q in chains[self.expiry]], [10000, 10500])

    def test_no_stale_pair_or_relabelled_manual_provider(self):
        self.leg(100, -18000)
        self.leg(105, -18000)
        info, chains = self.cli()
        self.assertEqual((info["freshness"], info["clock_cut"]["stale_snapshot"], chains),
                         ("unavailable", 2, {}))
        self.book["spot_time"] = self.book["quotes"][0]["stamp"]
        self.cfg["at"] = self.book["spot_time"]
        self.assertEqual(self.cli(fail=True), "stale_snapshot")
        info, _ = self.cli(manual=True)
        self.assertEqual((info["provider"], info["freshness"]), ("manual", "historical"))
        self.assertEqual(info["n"], {self.expiry: 1})

    def test_stale_duplicate_is_not_silently_treated_as_unique(self):
        self.leg(100, 0)
        self.leg(100, -18000)
        self.assertEqual(self.cli(fail=True), "duplicate_contract")


if __name__ == "__main__":
    unittest.main()
