"""Offline contracts for vol_regime.py with invented series; expected numbers worked out by hand."""

import importlib.util
import json
from datetime import date, timedelta
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "elab-model/scripts/vol_regime.py"
spec = importlib.util.spec_from_file_location("vol_regime", SCRIPT)
vr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vr)

RULES = {"vix_max": 15, "ratio_max": 0.9, "vix_min": 25, "ratio_min": 1.0, "confirm_days": 1}


def business_days(start, n):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


class VolRegimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write_cboe(self, name, days, values):
        lines = ["DATE,OPEN,HIGH,LOW,CLOSE"]
        lines += [f"{d.strftime('%m/%d/%Y')},{v},{v},{v},{v}" for d, v in zip(days, values)]
        (self.dir / name).write_text("\n".join(lines) + "\n", encoding="utf-8")
        return name

    def write_px(self, name, days, values):
        lines = ["date,close,adj_close"] + [f"{d.isoformat()},{v},{v}" for d, v in zip(days, values)]
        (self.dir / name).write_text("\n".join(lines) + "\n", encoding="utf-8")
        return name

    def run_cli(self, cmd, cfg, extra=()):
        path = self.dir / "cfg.json"
        path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
        res = subprocess.run([sys.executable, str(SCRIPT), cmd, "--config", str(path), *extra],
                             capture_output=True, text=True)
        return res

    def base_cfg(self, days, vix, ratio=None, assets=None):
        cfg = {"source": "synthetic", "signal": {"vix": self.write_cboe("VIX.csv", days, vix)},
               "regimes": {"low": {"vix_max": 15}, "high": {"vix_min": 25}}}
        if ratio is not None:
            cfg["signal"]["vix3m"] = self.write_cboe("VIX3M.csv", days, [v / r for v, r in zip(vix, ratio)])
        cfg["assets"] = {k: self.write_px(f"{k}.csv", days, v) for k, v in (assets or {}).items()}
        return cfg

    # ---------------------------------------------------------------- band rules

    def test_band_golden_cases(self):
        self.assertEqual(vr.raw_band(12, 0.85, RULES), "low")
        self.assertEqual(vr.raw_band(30, 0.85, RULES), "high")
        self.assertEqual(vr.raw_band(20, 1.05, RULES), "high")
        self.assertEqual(vr.raw_band(12, 0.95, RULES), "mid")
        self.assertEqual(vr.raw_band(20, 0.95, RULES), "mid")

    def test_confirm_days_needs_consecutive_days(self):
        rules = dict(RULES, confirm_days=3)
        vix = [12, 12, 30, 30, 12, 30, 30, 30]
        self.assertEqual(vr.band_path(vix, [0.8] * len(vix), rules),
                         ["low", "low", "low", "low", "low", "low", "low", "high"])

    def test_low_vix_max_must_sit_below_high_vix_min(self):
        with self.assertRaises(vr.InputError):
            vr.parse_rules({"low": {"vix_max": 30}, "high": {"vix_min": 25}})

    # ---------------------------------------------------------------- replay

    def test_replay_golden_lag_one_follows_asset_from_day_two(self):
        days = business_days(date(2024, 1, 2), 40)
        px = [100.0] * 40
        px[1], px[2] = 100.0, 110.0
        for k in range(3, 40):
            px[k] = 110.0 * (1.1 ** ((k - 2) / 37))
        cfg = self.base_cfg(days, [12] * 40, assets={"X": px})
        cfg.update(variants=[{"name": "低档持有 X", "weights": {"low": {"X": 1}, "mid": {"CASH": 1}, "high": {"CASH": 1}}}],
                   execution_lag_days=1, cost_bps=0)
        res = self.run_cli("replay", cfg)
        self.assertEqual(res.returncode, 0, res.stderr)
        out = json.loads(res.stdout)
        r0 = out["results"][0]
        # bought at the close of day 1 (signal of day 0), so equity tracks X from day 1 onward
        self.assertAlmostEqual(r0["total"], px[-1] / px[1] - 1, places=4)
        self.assertIn("没有扣交易成本，频繁换档时结果偏乐观", out["warnings"])

    def test_replay_cost_and_switch_count(self):
        days = business_days(date(2024, 1, 2), 60)
        vix = [12] * 20 + [30] * 20 + [12] * 20
        cfg = self.base_cfg(days, vix, assets={"X": [100.0] * 60})
        cfg.update(variants=[{"name": "v", "weights": {"low": {"X": 1}, "mid": {"CASH": 1}, "high": {"CASH": 1}}}],
                   execution_lag_days=1, cost_bps=10)
        out = json.loads(self.run_cli("replay", cfg).stdout)
        r0 = out["results"][0]
        self.assertEqual(r0["switches"], 2)
        # entry 0.1% of 1, exit 0.1% of 0.999, re-entry 0.1% of 0.998001 -> 0.999^3
        self.assertAlmostEqual(r0["total"], 0.999 ** 3 - 1, places=4)

    def test_lag_zero_and_etp_warnings(self):
        days = business_days(date(2018, 2, 1), 60)
        cfg = self.base_cfg(days, [12] * 60, assets={"SVXY": [50.0 + k for k in range(60)]})
        cfg.update(variants=[{"name": "v", "weights": {"low": {"SVXY": 1}, "mid": {"CASH": 1}, "high": {"CASH": 1}}}],
                   execution_lag_days=0, cost_bps=5)
        out = json.loads(self.run_cli("replay", cfg).stdout)
        self.assertIn("当天信号当天成交：用到了收盘后才知道的数，结果偏乐观", out["warnings"])
        self.assertTrue(any("SVXY 在 2018-02-27" in w for w in out["warnings"]))

    def test_weights_must_sum_to_one(self):
        days = business_days(date(2024, 1, 2), 40)
        cfg = self.base_cfg(days, [12] * 40, assets={"X": [100.0] * 40})
        cfg.update(variants=[{"name": "v", "weights": {"low": {"X": 0.5}, "mid": {"CASH": 1}, "high": {"CASH": 1}}}])
        res = self.run_cli("replay", cfg)
        self.assertEqual(res.returncode, 1)
        self.assertIn("must sum to 1", res.stderr)
        self.assertEqual(res.stdout, "")

    def test_ratio_rules_need_vix3m(self):
        days = business_days(date(2024, 1, 2), 40)
        cfg = self.base_cfg(days, [12] * 40, assets={"X": [100.0] * 40})
        cfg["regimes"]["high"]["ratio_min"] = 1.0
        cfg.update(variants=[{"name": "v", "weights": {"low": {"X": 1}, "mid": {"CASH": 1}, "high": {"CASH": 1}}}])
        res = self.run_cli("replay", cfg)
        self.assertEqual(res.returncode, 1)
        self.assertIn("vix3m", res.stderr)

    def test_split_stress_and_sensitivity_shapes(self):
        days = business_days(date(2019, 12, 2), 200)
        vix = [12 + (k % 30) for k in range(200)]
        cfg = self.base_cfg(days, vix, ratio=[0.85] * 200,
                            assets={"X": [100 + 0.1 * k for k in range(200)], "Y": [50.0] * 200})
        cfg.update(variants=[{"name": "v", "weights": {"low": {"X": 1}, "mid": {"Y": 1}, "high": {"CASH": 1}}}],
                   benchmark={"name": "持有 X", "weights": {"X": 1}}, split_date="2020-06-01",
                   sensitivity={"vix_max": [13, 15, 30], "vix_min": [25, 28]})
        out = json.loads(self.run_cli("replay", cfg).stdout)
        self.assertEqual(len(out["results"]), 2)
        self.assertIn("in_sample", out["results"][0])
        self.assertIn("2020 年新冠暴跌", out["results"][0]["stress"])
        # vix_max 30 is not below either vix_min: those cells are skipped
        self.assertEqual(len(out["sensitivity"]), 4)
        self.assertIn("| VIX ≤ 30 | — | — |", out["display"]["sensitivity_md"])

    def test_replay_is_deterministic(self):
        days = business_days(date(2024, 1, 2), 80)
        vix = [12 + (k * 7) % 20 for k in range(80)]
        cfg = self.base_cfg(days, vix, assets={"X": [100 + (k * 13) % 9 for k in range(80)]})
        cfg.update(variants=[{"name": "v", "weights": {"low": {"X": 1}, "mid": {"CASH": 1}, "high": {"CASH": 1}}}])
        a = self.run_cli("replay", cfg).stdout
        b = self.run_cli("replay", cfg).stdout
        self.assertEqual(a, b)

    def test_benchmark_is_buy_and_hold_not_rebalanced(self):
        days = business_days(date(2024, 1, 2), 60)
        x = [100.0 if k % 2 == 0 else 200.0 for k in range(60)]
        y = [100.0 if k % 2 == 0 else 50.0 for k in range(60)]
        vix = [12 if (k // 3) % 2 == 0 else 30 for k in range(60)]
        cfg = self.base_cfg(days, vix, assets={"X": x, "Y": y})
        cfg.update(variants=[{"name": "v", "weights": {"low": {"X": 1}, "mid": {"CASH": 1}, "high": {"CASH": 1}}}],
                   benchmark={"name": "五五开持有", "weights": {"X": 0.5, "Y": 0.5}}, execution_lag_days=1, cost_bps=0)
        out = json.loads(self.run_cli("replay", cfg).stdout)
        bench = out["results"][-1]
        # bought at the close of day 1 (X 200, Y 50) and held: ends on day 59 at the same prices
        self.assertAlmostEqual(bench["total"], 0.0, places=6)
        self.assertEqual(bench["switches"], 0)

    def test_split_columns_are_before_and_after_not_out_of_sample(self):
        days = business_days(date(2019, 12, 2), 120)
        cfg = self.base_cfg(days, [12 + (k % 30) for k in range(120)], assets={"X": [100 + k for k in range(120)]})
        cfg.update(variants=[{"name": "v", "weights": {"low": {"X": 1}, "mid": {"CASH": 1}, "high": {"CASH": 1}}}],
                   split_date="2020-03-02")
        out = json.loads(self.run_cli("replay", cfg).stdout)
        self.assertIn("分界后年化", out["display"]["split_md"])
        self.assertNotIn("样本外年化", out["display"]["split_md"])
        self.assertTrue(any("才算样本外" in n for n in out["display"]["notes_md"].splitlines()))

    # ---------------------------------------------------------------- regime

    def test_stale_asset_file_does_not_move_the_regime_date(self):
        days = business_days(date(2024, 1, 2), 120)
        vix = [12] * 110 + [30] * 10
        cfg = self.base_cfg(days, vix)
        stale = days[:100]
        cfg["assets"] = {"OLD": self.write_px("OLD.csv", stale, [100 + k for k in range(100)])}
        out = json.loads(self.run_cli("regime", cfg, ("--date", days[-1].isoformat())).stdout)
        self.assertEqual(out["as_of"], days[-1].isoformat())
        self.assertEqual(out["band"], "high")
        self.assertTrue(any("OLD 的数据只到" in w for w in out["warnings"]))

    def test_regime_reports_band_run_and_forward_stats(self):
        days = business_days(date(2024, 1, 2), 120)
        vix = [12] * 60 + [30] * 10 + [18] * 50
        cfg = self.base_cfg(days, vix, ratio=[0.85] * 120, assets={"X": [100 + k for k in range(120)]})
        cfg["regimes"]["low"]["ratio_max"] = 0.9
        res = self.run_cli("regime", cfg, ("--date", days[-1].isoformat()))
        self.assertEqual(res.returncode, 0, res.stderr)
        out = json.loads(res.stdout)
        self.assertEqual(out["band"], "mid")
        self.assertEqual(out["days_in_band"], 50)
        self.assertEqual(out["recent_switches"][0][1:3], ["高档", "中档"])
        self.assertIn("X_21", out["forward"])
        self.assertTrue(all(k in out["display"] for k in
                            ("warnings_md", "rules_md", "signal_md", "share_md", "switches_md", "forward_md", "notes_md", "lines")))

    def test_regime_date_falls_back_to_previous_trading_day(self):
        days = business_days(date(2024, 1, 2), 40)
        cfg = self.base_cfg(days, [12] * 40)
        saturday = days[-1] + timedelta(days=(5 - days[-1].weekday()) % 7 or 7)
        out = json.loads(self.run_cli("regime", cfg, ("--date", saturday.isoformat())).stdout)
        self.assertEqual(out["as_of"], days[-1].isoformat())
        self.assertTrue(any("没有数据" in w for w in out["warnings"]))


if __name__ == "__main__":
    unittest.main()
