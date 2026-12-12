"""Synthetic US contract identifiers and dated price observations only."""
from copy import deepcopy
from datetime import date
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / name / "scripts") for name in ("elab-model", "elab-research")]
import quote_study as model
import radar_history
del sys.path[:2]


def stamp(day, second=0):
    return f"2026-03-{day:02d}T15:45:{second:02d}-04:00"


def book(day=10):
    def quote(side, k, bid, ask):
        return dict(symbol="XYZ", kind=side, strike=k, multiplier=100, expiry="2026-03-20",
                    stamp=stamp(day), bid=bid, ask=ask, bid_size=2, ask_size=2,
                    code=f"XYZ-{side}-{k}", iv=.31)
    return dict(source="synthetic", access="public", symbol="XYZ", currency="USD", spot=80,
                spot_time=stamp(day), quotes=[quote("call", 80, 5, 5.2),
                                               quote("call", 85, 2, 2.2), quote("put", 80, 4.2, 4.6)])


def case(key="A09", strikes=None):
    return dict(id=key, strikes=strikes or [80, 80], contracts=1, multiplier=100,
                expiry="2026-03-20", fees=2)


def req():
    return dict(symbol="XYZ", currency="USD", at=stamp(10, 5), mode="timed",
                max_age_seconds=10, max_skew_seconds=3, cases=[case()], prices=[0, 90])


def record():
    return dict(at=stamp(10, 5), snapshot=book(), case=case(),
                settlement=dict(symbol="XYZ", currency="USD", price=90, date="2026-03-20",
                                basis="settlement", source="synthetic"),
                environment=dict(date="2026-03-10", vix=20, vix3m=16))


def history(*rows):
    return dict(symbol="XYZ", currency="USD", id="A09", through="2026-03-21",
                max_age_seconds=10, max_skew_seconds=3, records=list(rows))


class QuotedCases(unittest.TestCase):
    def test_four_books(self):
        cases = [case(), case("A12", [85]), case("A11", [80]), case("B05", [80, 85])]
        out = model.study(dict(req(), cases=cases), book())
        self.assertEqual([x["rows"][1]["total"] for x in out["at_expiry"]], [898, -302, -462, -122])
        self.assertEqual([x["cost_vs_mid"] for x in out["books"]], [30, 10, 20, 30])
        self.assertIsNone(out["at_expiry"][3]["min_pl"])

    def test_book_rejections(self):
        for change in (dict(expiry="2026-03-19"), dict(kind="put"), dict(symbol="ABC"),
                       dict(multiplier=50), dict(bid=5.4), dict(ask_size=0), dict(iv=-.5),
                       dict(bid=None), dict(stamp=stamp(10, 4)), dict(stamp=stamp(10, 6)),
                       dict(stamp=stamp(9)), dict(stamp=stamp(10)[:-6])):
            data = book()
            data["quotes"][0].update(change)
            with self.assertRaises(ValueError):
                model.study(req(), data)
        data = book()
        data["quotes"].append(deepcopy(data["quotes"][0]))
        with self.assertRaisesRegex(model.Gap, "duplicate"):
            model.study(req(), data)
        data = book()
        data["quotes"][1]["bid_size"] = 1
        with self.assertRaisesRegex(model.Gap, "depth"):
            model.study(dict(req(), cases=[case("B05", [80, 85])]), data)

    def test_timing_and_no_same_day_close(self):
        cfg = dict(req(), at=stamp(10, 40))
        with self.assertRaisesRegex(model.Gap, "stale"):
            model.study(cfg, book())
        cfg.update(mode="reference")
        with self.assertRaises(model.Gap):
            model.study(cfg, book())
        del cfg["max_age_seconds"], cfg["max_skew_seconds"]
        cfg.update(history=dict(symbol="XYZ", currency="USD", source="synthetic", basis="close",
                               closes=[["2026-03-05", 80], ["2026-03-06", 84], ["2026-03-09", 80],
                                       ["2026-03-10", 400]]), horizon=1,
                   realized=dict(lookbacks=[2], lookback=2, threshold=.1))
        out = model.study(cfg, book())
        self.assertEqual(out["stress"]["high"], 84)
        self.assertEqual(out["stress"]["realized"]["windows"][0]["as_of"], "2026-03-09")
        self.assertEqual(out["stress"]["cases"][0]["by_realized"]["missing"]["count"], 2)

    def test_matching_exit_and_exclusions(self):
        row = record()
        row["exit"] = dict(at=stamp(11, 5), snapshot=book(11), fees=2)
        bad = deepcopy(row)
        bad["snapshot"]["quotes"][2]["symbol"] = "ABC"
        result = model.settled(history(row, bad))
        self.assertEqual((result["matched"], result["requested"]), (1, 2))
        self.assertEqual(result["rows"][0]["alternative_exit"]["total"], -64)
        self.assertEqual(result["rows"][0]["total"], 898)
        self.assertEqual(result["by_start"]["near_higher"]["count"], 1)
        self.assertEqual(result["rows"][0]["min_pl"], -8102)

    def test_duplicate_and_settlement_conflicts(self):
        a, b = record(), record()
        b["at"] = stamp(10, 6)
        self.assertEqual(model.settled(history(a, b))["matched"], 1)
        b["settlement"]["price"] = 89
        result = model.settled(history(a, b))
        self.assertEqual(result["matched"], 0)
        self.assertEqual(len(result["excluded"]), 2)
        self.assertEqual(model.settled(dict(history(a), through="2026-03-19"))["matched"], 0)
        b = record()
        b.update(at=stamp(11, 2), snapshot=book(11), case=dict(case(), contracts=2))
        result = model.settled(history(a, b))
        self.assertFalse(result["equal_sizes"])
        self.assertIsNone(result["by_start"]["missing"]["best"])

    def test_radar_scope(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            day = date(2026, 3, 10)
            source = dict(radar_id="options_radar", status="ok", kind="options", market="us",
                          as_of_date=str(day), date=str(day), generated_at=str(day)+"T09:30:00+08:00",
                          payload=dict(yf_chains={"XYZ": dict(atm_iv=.33, expirations=["2026-03-20"])},
                                       extra="not for output"))
            (directory/(str(day)+".json")).write_text(json.dumps(source))
            out = radar_history.history(directory, "XYZ", day, day)
            self.assertNotIn("not for output", str(out))
            self.assertIsNone(out["iv_rank"])
            self.assertEqual(out["rows"][0]["atm_iv_decimal"], .33)
            self.assertEqual(radar_history.history(directory, "ABC", day, day)["observations"], 0)


if __name__ == "__main__":
    unittest.main()
