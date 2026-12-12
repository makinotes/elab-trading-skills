"""Offline tests. All symbols, market observations and contracts are synthetic."""
from datetime import date
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / name / "scripts") for name in ("elab-model", "elab-research")]
import strategy_replay as sr
import strategy_context as sc
del sys.path[:2]


def leg(k, levels, quotes):
    return dict(id=k, strikes=levels, premiums=quotes, contracts=1, dte=14, multiplier=100, fees=2)


PUT = leg("A11", [100], [4])
CALL = leg("A12", [110], [3])
LONG = leg("A09", [100, 100], [5, 4])
RATIO = leg("B05", [100, 110], [5, 2])
DAY = date(2026, 1, 8)


def sample():
    hist = dict(source="synthetic", symbol="XYZ", currency="USD", basis="close",
                closes=[["2026-01-05", 100], ["2026-01-06", 90], ["2026-01-07", 99],
                        ["2026-01-08", 100], ["2026-01-09", 180]])
    return dict(source="example", symbol="XYZ", currency="USD", as_of=DAY.isoformat(), spot=100,
                horizon=1, details=True, history=hist, cases=[PUT, CALL, LONG, RATIO])


class Replay(unittest.TestCase):
    def test_calculations(self):
        out = sr.replay(sample())
        self.assertEqual((out["count"], out["history"]["excluded"]), (3, 1))
        p, c, s, r = out["cases"]
        self.assertEqual([pt["total"] for pt in p["windows"]], [598, -402, -402])
        self.assertEqual(p["touch_without_profit"], 0)
        self.assertEqual(p["worst_observed"]["total"], -402)
        self.assertEqual(s["physical_put_cash_if_assigned"], 10000)
        self.assertEqual(s["min_pl"], -10102)
        self.assertIsNone(s["max_pl"])
        self.assertEqual(r["breakevens"], [101.02, 118.98])
        self.assertEqual(r["best_observed"]["total"], 898)
        for row in (r, c):
            self.assertIsNone(row["min_pl"])
            self.assertIsNotNone(row["worst_observed"]["total"])

    def test_stock_comparison(self):
        for price, quotes, fees in [(105, [3, 7], 6), (100, [6, 4], 4), (98, [3, 7], 8)]:
            case = dict(LONG, premiums=quotes, fees=fees, multiplier=50, contracts=3)
            result = sr.replay(dict(sample(), spot=price, cases=[case]))["cases"][0]
            comparison = result["stock_comparison"]
            self.assertEqual(comparison["units"], 150)
            for w in result["windows"]:
                stock = (w["price"] - price)*150
                self.assertAlmostEqual(w["total"]-stock, comparison["pl_minus_stock"], places=5)
                self.assertAlmostEqual((w["price"]-comparison["synthetic_unit_cost"])*150,
                                       w["total"], places=5)

    def test_boundaries(self):
        for values, level, count in [([100, 115], 115, 1), ([100, 115, 113], 115, 0),
                                     ([110.03, 110], 110, 1)]:
            data = sample()
            data.update(spot=values[0], horizon=len(values)-1, cases=[leg("A12", [level], [2])])
            data["history"]["closes"] = [[f"2026-01-0{i+1}", v] for i, v in enumerate(values)]
            lv = sr.replay(data)["cases"][0]["levels"][0]
            self.assertEqual((lv["touch_ge"], lv["end_ge"]), (1, count))

    def test_classification(self):
        for case, label in [(PUT, "long_put"), (CALL, "short_call"), (LONG, "synthetic_long"),
                            (RATIO, "call_ratio"), (leg("B06", [100, 110], [5, 2]), "custom")]:
            result = sr.expiry(dict(case, prices=[0, 110, 999]))
            legs = sr.desk.parse_legs(result["legs"][::-1])
            self.assertEqual(sr.desk.classify(legs), label)
            if label in ("synthetic_long", "call_ratio"):
                self.assertIsNone(sr.desk.margin_estimate(legs, 100, label))
        for case in [dict(LONG, strikes=[100, 101]), dict(RATIO, strikes=[110, 90]),
                     dict(PUT, shares=100, stock_cost=100), dict(CALL, shares=1, stock_cost=123)]:
            with self.assertRaises(ValueError):
                sr.expiry(dict(case, prices=[100]))

    def test_reject_history(self):
        data = sample()
        for other in [dict(symbol="ABC"), dict(currency="EUR"), dict(basis="iv"),
                      dict(closes=[["2026-01-01", 100]]*2),
                      dict(closes=[["2026-01-01", 100], ["2026-01-02", None]])]:
            with self.assertRaises(ValueError):
                sr.replay(dict(data, history=dict(data["history"], **other)))
        self.assertEqual(sr.replay(dict(data, cases=[]))["cases"], [])
        self.assertIn("到期日不同", str(sr.replay(dict(data, cases=[PUT, dict(CALL, dte=30)]))["warnings"]))

    def test_csv_alignment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fol = root/"strategy/data"
            fol.mkdir(parents=True)
            for file, rows in [("XYZ", "05,100\n06,90\n07,99\n08,100"),
                               ("VIX", "05,10\n06,21\n07,20"), ("VIX3M", "05,15\n07,16")]:
                (fol/(file+"_demo.csv")).write_text("date,close\n"+"".join(
                    "2026-01-"+x+"\n" for x in rows.splitlines()))
            data = dict(sample(), history=dict(file="XYZ_demo.csv", currency="USD", basis="close"),
                        volatility=dict(vix="VIX_demo.csv", vix3m="VIX3M_demo.csv"))
            out = sr.replay(data, root)
            self.assertEqual(out["volatility"]["matched"], 2)
            self.assertEqual(out["volatility"]["missing"], 1)
            self.assertEqual(out["cases"][0]["by_start"]["near_lower"]["best_observed"], 598)
            data["history"]["file"] = "../XYZ_demo.csv"
            with self.assertRaises(ValueError):
                sr.replay(data, root)

    def test_cache_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fol = root/"cache/yahoo"
            fol.mkdir(parents=True)
            file = fol/"XYZ.json"
            meta = dict(symbol="XYZ", currency="USD", dataGranularity="1d",
                        exchangeTimezoneName="UTC", regularMarketTime=259200)
            bars = dict(meta=meta, timestamp=[86400, 172800, 259200],
                        indicators=dict(quote=[dict(close=[100, 105, 120])]))
            file.write_text(json.dumps(dict(chart=dict(result=[bars]))))
            out = sr.replay(dict(sample(), history={"cache": "yahoo"}), root)
            self.assertEqual((out["count"], out["history"]["unconfirmed"]), (1, 1))
            self.assertGreater(out["history"]["lag_days"], 0)
            with self.assertRaises(ValueError):
                sr.replay(dict(sample(), currency="EUR", history={"cache": "yahoo"}), root)
            file.write_text('{"chart":null}')
            with self.assertRaises(ValueError):
                sr.replay(dict(sample(), history={"cache": "yahoo"}), root)


def response(name):
    kind, market = sc.TYPES[name]
    payload = dict(session="close", prices={"XYZ": dict(price=110, prev_close=100)},
                   tickers_us=[dict(symbol="XYZ", days_to_earnings=5, drawdown=-5, iv_rank=74)],
                   yf_chains={"XYZ": dict(atm_iv=.35)}, macro_anchor=dict(vix_price=21, vix_as_of="2026-01-07"),
                   ignored="never propagate")
    return dict(count=1, entries=[dict(date=str(DAY), as_of_date=str(DAY), radar_id=name, status="ok",
                                       kind=kind, market=market, generated_at=str(DAY)+"T07:00:00+08:00",
                                       payload=payload)])


class Context(unittest.TestCase):
    def test_discovery_and_handoff(self):
        calls = []
        def fetch(endpoint, **kwargs):
            calls.append(endpoint)
            if endpoint == "radars":
                return dict(data=dict(radars=[dict(id=x) for x in sc.TYPES]))
            self.assertEqual(kwargs["date"], str(DAY))
            return dict(data=response(kwargs["dataset"]))
        ctx = sc.snapshot("XYZ", DAY, fetch)
        self.assertEqual(calls, ["radars", "signals", "signals", "signals"])
        self.assertNotIn("never propagate", str(ctx))
        self.assertFalse(ctx["contract_quotes"])
        self.assertEqual(ctx["datasets"]["options_radar"]["values"]["atm_iv_decimal"], .35)
        data = dict(sample(), spot="trading_close")
        out = sr.replay(data, context=ctx)
        self.assertEqual((out["access"], out["spot"]), ("member", 110))
        self.assertEqual(out["cases"][0]["windows"][0]["total"], -302)
        self.assertTrue(all(c["earnings_within_dte"] for c in out["cases"]))
        for edit in [dict(symbol="ABC"), dict(as_of="2026-01-09"), dict(access="public")]:
            with self.assertRaises(ValueError):
                sr.replay(data, context=dict(ctx, **edit))

    def test_no_stale_or_cross_market_substitution(self):
        for bad in [dict(date="2026-01-07"), dict(as_of_date="2026-01-09"), dict(market="hk"),
                    dict(status="degraded"), dict(generated_at="2026-01-09T04:00:00+08:00")]:
            data = response("trading_close")
            data["entries"][0].update(bad)
            with self.assertRaises(ValueError):
                sc.project(data, "trading_close", "XYZ", DAY)
        data = response("options_radar")
        self.assertIsNone(sc.project(data, "options_radar", "ABC", DAY)["values"]["atm_iv_decimal"])

    def test_missing_and_rate_limit(self):
        def fetch(endpoint, **kwargs):
            if endpoint == "radars":
                return dict(data=dict(radars=[dict(id="options_radar")]))
            self.assertEqual(kwargs["dataset"], "options_radar")
            raise sc.api.http_failure(status)
        status = 503
        self.assertEqual(sc.snapshot("XYZ", DAY, fetch)["gaps"]["options_radar"], "not_ready")
        status = 429
        with self.assertRaises(sc.api.ClientError):
            sc.snapshot("XYZ", DAY, fetch)


if __name__ == "__main__":
    unittest.main()
