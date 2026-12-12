"""Synthetic Futu records. No SDK, credentials or connection even in subprocesses."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "elab-research/scripts"
sys.path.insert(0, str(SCRIPTS))
import option_snapshot as adapter
sys.path.pop(0)

ARGS = "--symbol XYZ --expiry 2031-01-17 --strikes 12.125 10.1".split()
CODES = ["US.XYZ310117C12125", "US.XYZ310117P12125",
         "US.XYZ310117C10100", "US.XYZ310117P10100"]


class Frame(list):
    def to_dict(self, orient):
        assert orient == "records"
        return list(self)


class FakeQuotes:
    def __init__(self):
        self.requests = []
        self.chain = Frame()
        self.prices = Frame([dict(code="US.XYZ", last_price=11, option_valid=False,
                                  suspension=False, update_time="2030-12-03 20:02:14.125")])
        for code in CODES:
            side = "CALL" if "C" in code else "PUT"
            strike = int(code[-5:]) / 1000
            base = dict(code=code, stock_owner="US.XYZ", strike_time="2031-01-17",
                        option_type=side, suspension=False)
            self.chain.append(dict(base, strike_price=strike, stock_type="DRVT",
                                   option_standard_type="STANDARD"))
            self.prices.append(dict(base, update_time="2030-12-03 15:59:32", option_valid=True,
                                    option_contract_size=100.0, option_strike_price=strike,
                                    option_implied_volatility=33.25, ask_price=1.3,
                                    bid_price=1.1, ask_vol=5, bid_vol=3.0, unrelated="hidden"))

    def get_option_chain(self, code, *, start, end):
        self.requests.append((code, start, end))
        return 0, self.chain

    def get_market_snapshot(self, codes):
        self.requests.append(codes)
        return 0, self.prices


def fetch(fake):
    return adapter.snapshot(fake, *adapter.request(ARGS))


class SnapshotTest(unittest.TestCase):
    def test_exact_single_batch_and_independent_times(self):
        fake = FakeQuotes()
        fake.chain.insert(0, dict(fake.chain[0], strike_price=20.0, code="US.XYZ310117C20000"))
        fake.chain.reverse()
        fake.prices.reverse()
        result = fetch(fake)
        self.assertEqual(fake.requests, [("US.XYZ", "2031-01-17", "2031-01-17"), ["US.XYZ", *CODES]])
        self.assertEqual([q["code"] for q in result["quotes"]], CODES)
        self.assertEqual(result["quotes"][0], dict(
            symbol="XYZ", expiry="2031-01-17", kind="call", strike=12.125, multiplier=100,
            bid=1.1, ask=1.3, bid_size=3, ask_size=5, iv=.3325,
            stamp="2030-12-03T15:59:32-05:00", code=CODES[0]))
        self.assertEqual(result["quotes"][3]["kind"], "put")
        self.assertEqual(result["quotes"][3]["strike"], 10.1)
        self.assertEqual({k: v for k, v in result.items() if k != "quotes"}, dict(
            symbol="XYZ", currency="USD", source="futu_snapshot", access="private",
            spot=11.0, spot_time="2030-12-03T20:02:14.125000-05:00"))

    def test_missing_fields_remain_null_and_never_fall_back_to_last_trade(self):
        fake = FakeQuotes()
        fake.prices[1].update(last_price=9, bid_price="N/A", ask_price=float("nan"),
                              ask_vol=2.2, option_implied_volatility=0)
        del fake.prices[1]["bid_vol"]
        result = fetch(fake)
        for key in ("bid", "ask", "bid_size", "ask_size", "iv"):
            self.assertIsNone(result["quotes"][0][key])
        json.dumps(result, allow_nan=False)

    def test_unavailable_or_inconsistent_chain_does_not_request_prices(self):
        for change in (dict(stock_type="STOCK"), dict(stock_owner="US.ABC"),
                       dict(strike_time="2031-02-17"), dict(strike_price=12.126),
                       dict(code="US.XYZ310117C12126"), dict(option_type="PUT"),
                       dict(option_standard_type="NON_STANDARD"), dict(option_standard_type=None),
                       dict(suspension=True), dict(suspension=None), "missing", "duplicate"):
            fake = FakeQuotes()
            if change == "missing":
                fake.chain.pop()
            elif change == "duplicate":
                fake.chain.append(fake.chain[0])
            else:
                fake.chain[0].update(change)
            with self.subTest(change=change), self.assertRaises(adapter.SnapshotError):
                fetch(fake)
            self.assertEqual(len(fake.requests), 1)

    def test_same_code_repeated_at_an_unrequested_strike_is_ambiguous(self):
        fake = FakeQuotes()
        fake.chain.append(dict(fake.chain[0], strike_price=23))
        with self.assertRaisesRegex(adapter.SnapshotError, "contract_mismatch"):
            fetch(fake)
        self.assertEqual(len(fake.requests), 1)

    def test_invalid_batch_never_emits_a_partial_set(self):
        for change in (dict(option_contract_size=50), dict(option_valid=False),
                       dict(option_type="PUT"), dict(stock_owner="US.ABC"), dict(suspension=True),
                       dict(option_strike_price=12.12), dict(update_time="N/A"),
                       dict(strike_time="2031-02-17"), dict(code="US.OTHER"),
                       "duplicate", "extra", "missing", "suspended_stock", "invalid_stock"):
            fake = FakeQuotes()
            if change == "duplicate":
                fake.prices.append(fake.prices[1])
            elif change == "extra":
                fake.prices.append(dict(code="US.EXTRA"))
            elif change == "missing":
                fake.prices.pop()
            elif change == "suspended_stock":
                fake.prices[0]["suspension"] = True
            elif change == "invalid_stock":
                fake.prices[0]["last_price"] = float("inf")
            else:
                fake.prices[1].update(change)
            with self.subTest(change=change), self.assertRaises(adapter.SnapshotError):
                fetch(fake)

    def test_timezone_and_dst_boundaries(self):
        self.assertEqual(adapter.stamp("2025-06-23 16:00:00"), "2025-06-23T16:00:00-04:00")
        for value in ("2025-03-09 02:10:00", "2025-11-02 01:30:00", "2025-11-05"):
            with self.assertRaisesRegex(adapter.SnapshotError, "invalid_timestamp"):
                adapter.stamp(value)

    def test_explicit_arguments_and_single_batch_limit(self):
        limit = ARGS[:5] + list(map(str, range(1, 200)))
        self.assertEqual(len(adapter.request(limit)[2]), 199)
        for args in ([], ARGS[:4], ARGS + ["10.100"], ARGS + ["--host", "localhost"],
                     ARGS + ["--expiry", ARGS[3]], ["--sym", *ARGS[1:]],
                     ["--symbol", "US.XYZ", *ARGS[2:]], ARGS[:3] + ["2031-02-29"] + ARGS[4:],
                     ARGS + ["inf"], ARGS + ["0"], ARGS + ["0.0012"], limit + ["200"]):
            with self.subTest(args=args), self.assertRaisesRegex(adapter.SnapshotError, "invalid_request"):
                adapter.request(args)

    def cli(self, setup, args=ARGS):
        # Isolated interpreter with site disabled. Even a missing fake cannot load Futu.
        return subprocess.run([sys.executable, "-I", "-B", "-S", "-c", """
import atexit, os, runpy, sys, types
sys.path.insert(0, sys.argv.pop(1))
from test_option_snapshot import FakeQuotes
sys.argv.pop(0)
""" + setup + "\nrunpy.run_path(sys.argv[0], run_name='__main__')",
                               str(ROOT / "tests"), str(SCRIPTS / "option_snapshot.py"), *args],
                              capture_output=True, text=True, timeout=10)

    def test_cli_errors_do_not_disclose_arguments_or_sdk_messages(self):
        for setup, args, code in (
                ("", ARGS + ["--unrecognized", "hidden"], "invalid_request"),
                ("", ARGS, "sdk_unavailable"),
                ("""
def fail(**kwargs):
    raise RuntimeError('hidden')
sys.modules['futu'] = types.SimpleNamespace(OpenQuoteContext=fail)
""", ARGS, "provider_error"),
                ("""
fake = FakeQuotes()
fake.get_market_snapshot = lambda codes: (-1, 'hidden')
fake.close = lambda: None
sys.modules['futu'] = types.SimpleNamespace(OpenQuoteContext=lambda **kw: fake)
""", ARGS, "snapshot_unavailable")):
            with self.subTest(code=code):
                result = self.cli(setup, args)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
                self.assertEqual(json.loads(result.stderr), {"error": code})

    def test_cli_isolates_home_closes_quote_context_and_silences_late_output(self):
        result = self.cli("""
old_home = os.environ.get('HOME')
class Local(FakeQuotes):
    def __init__(self, *, host, port):
        assert (host, port) == ('127.0.0.1', 11111)
        assert os.environ['HOME'] != old_home and os.path.isdir(os.environ['HOME'])
        print('hidden')
        os.write(2, b'hidden')
        atexit.register(os.write, 1, b'hidden')
        super().__init__()
    def close(self):
        print('hidden', file=sys.stderr)
        self.prices.clear()
sys.modules['futu'] = types.SimpleNamespace(OpenQuoteContext=Local)
""")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "")
        self.assertEqual(json.loads(result.stdout), fetch(FakeQuotes()))


if __name__ == "__main__":
    unittest.main()
