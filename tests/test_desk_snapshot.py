"""Synthetic exact books only. No SDK, account, network or saved user state."""
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "elab-research/scripts"
sys.path[:0] = [str(SCRIPTS), str(ROOT / "elab-model/scripts")]
import desk_snapshot as desk
import strategy_refresh as sr
del sys.path[:2]

NEAR, FAR = "2025-01-17", "2025-02-21"
LEGS = [("call", FAR, 105), ("put", NEAR, 100), ("call", NEAR, 100), ("put", NEAR, 97.5)]
CODES = ["US.XYZ250221C105000", "US.XYZ250117P100000", "US.XYZ250117C100000", "US.XYZ250117P97500"]


def at(value):
    return datetime.fromisoformat(value).replace(tzinfo=sr.engine.MARKET)


NOW = at("2025-01-03T16:01:00")


class Frame(list):
    def to_dict(self, orient):
        assert orient == "records"
        return list(self)


class Market:
    def __init__(self):
        self.calls = []
        self.chain = Frame()
        self.prices = Frame([dict(code="US.XYZ", update_time="2025-01-03 16:00:00",
                                  suspension=False, last_price=101, option_valid=False)])
        for idx, (code, (kind, expiry, strike)) in enumerate(zip(CODES, LEGS)):
            base = dict(code=code, stock_owner="US.XYZ", strike_time=expiry,
                        option_type=kind.upper(), suspension=False)
            self.chain.append(dict(base, strike_price=strike, stock_type="DRVT",
                                   option_standard_type="STANDARD"))
            self.prices.append(dict(base, option_contract_size=100, option_valid=True,
                                    option_strike_price=strike, option_implied_volatility=32,
                                    bid_price=1 + idx, ask_price=1.1 + idx, bid_vol=3.0, ask_vol=2,
                                    update_time=f"2025-01-03 15:59:5{idx}", extra="hidden"))

    def get_option_chain(self, owner, start, end):
        self.calls.append((owner, start, end))
        return 0, Frame(row for row in self.chain if row["strike_time"] == start)

    def get_market_snapshot(self, codes):
        self.calls.append(codes)
        return 0, Frame(reversed(self.prices))


class Book(unittest.TestCase):
    def setUp(self):
        self.market = Market()
        self.snapshot = desk._snapshot(self.market, "XYZ", LEGS)
        self.manual = dict(deepcopy(self.snapshot), source="synthetic", access="public")
        provider = patch.object(desk, "_fetch", return_value=self.snapshot)
        self.fetch = provider.start()
        self.addCleanup(provider.stop)
        clock = patch.object(sr, "_now", return_value=NOW)
        self.now = clock.start()
        self.addCleanup(clock.stop)

    def test_one_batch_exact_contracts_and_order(self):
        self.assertEqual(self.market.calls, [("US.XYZ", FAR, FAR), ("US.XYZ", NEAR, NEAR),
                                             ["US.XYZ", *CODES]])
        book = desk.read_book("XYZ", LEGS, None, NOW)
        self.fetch.assert_called_once_with("XYZ", LEGS)
        self.assertEqual(book["provider"], "futu")
        self.assertEqual(book["as_of"], "2025-01-03")
        self.assertEqual(book["freshness"], "previous_close")
        self.assertEqual((book["age_seconds"], book["skew_seconds"]), (70, 10))
        self.assertEqual([q["bid"] for q in book["quotes"]], [1, 2, 3, 4])
        self.assertEqual(book["quotes"][0], dict(kind="call", expiry=FAR, strike=105, bid=1,
                         ask=1.1, bid_size=3, ask_size=2, stamp="2025-01-03T15:59:50-05:00", iv=.32))
        self.assertNotIn("hidden", json.dumps(book, allow_nan=False))

    def test_manual_full_chain_reordered_one_to_four_legs(self):
        self.manual["quotes"].reverse()
        self.manual["quotes"][-1].pop("iv")
        self.manual["quotes"][-1].pop("code")
        self.manual["spot_time"] = "2025-01-03T21:00:00Z"
        original = deepcopy(self.manual)
        for n in range(1, 5):
            result = desk.read_book("XYZ", LEGS[:n], self.manual, NOW)
            self.assertEqual(result["provider"], "manual")
            self.assertEqual(result["freshness"], "historical")
            self.assertEqual(result["spot_time"], "2025-01-03T16:00:00-05:00")
            self.assertIsNone(result["quotes"][0]["iv"])
            self.assertEqual([(q["kind"], q["expiry"], q["strike"]) for q in result["quotes"]], LEGS[:n])
        self.assertEqual(original, self.manual)
        self.fetch.assert_not_called()

    def test_bad_spec_before_provider(self):
        for legs in ([], [LEGS[0]] * 2, [*LEGS, ("call", FAR, 115)], [("call", "2025-01-01", 100)],
                     [("sell", FAR, 100)], [("put", FAR, True)], [("put", FAR, 1.234)], [None]):
            with self.assertRaisesRegex(ValueError, "^invalid_spec$"):
                desk.read_book("XYZ", legs, None, NOW)
        with self.assertRaisesRegex(ValueError, "^invalid_spec$"):
            desk.read_book("US.XYZ", LEGS, None, NOW)
        self.fetch.assert_not_called()

    def test_fractional_timestamps_and_elapsed_time_across_dst(self):
        self.manual["quotes"][0]["stamp"] = "2025-01-03T20:59:50.5Z"
        result = desk.read_book("XYZ", LEGS, self.manual, NOW)
        self.assertEqual(result["quotes"][0]["stamp"], "2025-01-03T15:59:50.500000-05:00")
        self.assertEqual(result["age_seconds"], 69.5)
        after_dst = at("2025-03-10T16:00:00")
        result = desk.read_book("XYZ", LEGS, self.manual, after_dst)
        self.assertEqual(result["age_seconds"], 66 * 86400 - 3600 + 9.5)
        self.fetch.assert_not_called()

    def test_bad_upload_never_falls_back(self):
        for snap in (False, [], {}, dict(self.manual, source="hidden"), dict(self.manual, access="hidden"),
                     dict(self.manual, source="futu_snapshot"), dict(self.manual, extra="hidden"),
                     dict(self.manual, excluded_contracts=True), dict(self.manual, spot=True),
                     dict(self.manual, spot_time="2025-01-03T16:01:01-05:00"),
                     dict(self.manual, spot_time="2025-01-01T16:00:00-05:00")):
            with self.assertRaisesRegex(ValueError, "^invalid_snapshot$"):
                desk.read_book("XYZ", LEGS, snap, NOW)
        for change, error in (
                (dict(multiplier=10), "instrument_mismatch"), (dict(symbol="ABC"), "instrument_mismatch"),
                (dict(code=CODES[1]), "instrument_mismatch"), (dict(ask=None), "missing_quote"),
                (dict(bid=1.2), "crossed_market"), (dict(bid=0), "missing_quote"),
                (dict(bid_size=True), "insufficient_depth"), (dict(ask_size=0), "insufficient_depth"),
                (dict(iv=float("nan")), "invalid_snapshot"), (dict(extra="hidden"), "invalid_snapshot"),
                (dict(stamp="2025-01-03T15:59:00"), "invalid_snapshot"),
                (dict(stamp="2025-01-03T15:59:00-04:60"), "invalid_snapshot"),
                (dict(stamp="2025-01-03T16:02:00-05:00"), "invalid_snapshot"),
                (dict(stamp="2025-01-02T15:00:00-05:00"), "stale_snapshot")):
            snap = deepcopy(self.manual)
            snap["quotes"][0].update(change)
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "^" + error + "$"):
                desk.read_book("XYZ", LEGS, snap, NOW)
        for field in ("bid_size", "ask_size"):
            partial = deepcopy(self.manual)
            del partial["quotes"][0][field]
            with self.assertRaisesRegex(ValueError, "^insufficient_depth$"):
                desk.read_book("XYZ", LEGS, partial, NOW)
        rows = self.manual["quotes"]
        for quotes, error in ((rows[:-1], "missing_quote"), (rows + rows, "duplicate_contract")):
            with self.assertRaisesRegex(ValueError, "^" + error + "$"):
                desk.read_book("XYZ", LEGS, dict(self.manual, quotes=quotes), NOW)
        self.fetch.assert_not_called()

    def test_first_expiry_and_reference_cutoffs(self):
        self.now.return_value = at("2025-01-06T09:29:59")
        self.assertEqual(desk.read_book("XYZ", LEGS, None, NOW)["freshness"], "previous_close")
        self.now.return_value = at("2025-01-06T09:30:00")
        with self.assertRaisesRegex(ValueError, "^stale_snapshot$"):
            desk.read_book("XYZ", LEGS, None, NOW)
        self.now.return_value = cutoff = at("2025-01-17T16:00:00")
        with self.assertRaisesRegex(ValueError, "^expired$"):
            desk.read_book("XYZ", LEGS, None, NOW)
        self.fetch.reset_mock()
        with self.assertRaisesRegex(ValueError, "^expired$"):
            desk.read_book("XYZ", LEGS, None, cutoff)
        book = desk.read_book("XYZ", LEGS, self.manual, cutoff)
        self.assertTrue(book["expired"])
        self.assertEqual(book["freshness"], "historical")
        self.fetch.assert_not_called()

    def test_intraday_checks_every_selected_leg_and_the_final_response_time(self):
        now = at("2025-01-03T15:30:00")
        self.now.return_value = now
        self.snapshot["spot_time"] = now.isoformat()
        for leg in self.snapshot["quotes"]:
            leg["stamp"] = now.isoformat()
        for i, leg in enumerate(self.snapshot["quotes"]):
            for stamp, code in (("10:30:00", "stale_snapshot"), ("15:27:59", "asynchronous_snapshot"),
                                ("15:30:01", "invalid_snapshot")):
                leg["stamp"] = "2025-01-03T" + stamp + "-05:00"
                with self.subTest(i=i, code=code), self.assertRaisesRegex(sr.RefreshError, "^" + code + "$"):
                    desk.read_book("XYZ", LEGS, None, now)
            leg["stamp"] = now.isoformat()
        self.assertEqual(desk.read_book("XYZ", LEGS, None, now)["freshness"], "same_day")
        self.now.return_value = at("2025-01-03T15:35:01")
        with self.assertRaisesRegex(sr.RefreshError, "^stale_snapshot$"):
            desk.read_book("XYZ", LEGS, None, now)

    def test_chain_or_price_ambiguity_fails_closed(self):
        for name, change in (("chain", dict(option_standard_type="NON_STANDARD")),
                             ("chain", dict(suspension=None)), ("chain", dict(stock_owner="US.ABC")),
                             ("chain", dict(strike_price=101)), ("chain", dict(code="US.ADJ")),
                             ("chain", "missing"), ("chain", "duplicate"), ("prices", "duplicate"),
                             ("prices", "missing"), ("prices", dict(option_contract_size=50)),
                             ("prices", dict(option_type="PUT")), ("prices", dict(suspension=True))):
            market = Market()
            rows = getattr(market, name)
            if change == "missing":
                rows.pop()
            elif change == "duplicate":
                rows.append(rows[0])
            else:
                rows[int(name == "prices")].update(change)
            with self.subTest(change=change), self.assertRaises(desk.SnapshotError):
                desk._snapshot(market, "XYZ", LEGS)
            if name == "chain":
                self.assertFalse(any(isinstance(request, list) for request in market.calls))

    def test_provider_errors_are_fixed_codes(self):
        for cause, code in ((OSError("hidden"), "provider_error"),
                            (desk.SnapshotError("hidden"), "provider_error"),
                            (desk.SnapshotError("chain_unavailable"), "chain_unavailable")):
            self.fetch.side_effect = cause
            with self.assertRaisesRegex(ValueError, "^" + code + "$"):
                desk.read_book("XYZ", LEGS, None, NOW)

    def test_isolated_worker_hides_sdk_output_and_errors(self):
        # Site packages disabled even if a real SDK is installed.
        setup = """
import atexit, os, sys, types
sys.path.insert(0, sys.argv[1])
from test_desk_snapshot import desk, sr, Market, NOW
sr._now = lambda: NOW
original = os.environ.get("HOME")
class Local(Market):
    def __init__(self, *, host, port):
        assert host == "127.0.0.1" and port == 11111
        assert os.environ["HOME"] != original
        os.write(2, b"hidden")
        atexit.register(os.write, 1, b"hidden")
        super().__init__()
    def close(self):
        print("hidden")
"""
        for config, error in (("", "sdk_unavailable"),
                              ("sys.modules['futu'] = types.SimpleNamespace(OpenQuoteContext=Local)", None)):
            run = subprocess.run([sys.executable, "-I", "-S", "-B", "-c",
                                  setup + config + "\nraise SystemExit(desk._worker())", str(ROOT / "tests")],
                                 input=json.dumps(["XYZ", LEGS]), capture_output=True, text=True, timeout=10)
            self.assertEqual(run.stderr, "")
            self.assertNotIn("hidden", run.stdout)
            self.assertEqual(run.returncode, int(bool(error)))
            if error:
                self.assertEqual(run.stdout.strip(), error)
            else:
                self.assertEqual(json.loads(run.stdout), self.snapshot)


if __name__ == "__main__":
    unittest.main()
