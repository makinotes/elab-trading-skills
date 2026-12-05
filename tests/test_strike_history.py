"""Offline contracts for strike_history.py with invented price paths; expected numbers worked out by hand."""

import json
from datetime import date, timedelta
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "elab-model/scripts/strike_history.py"


def business_days(start, n):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


class StrikeHistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.days = business_days(date(2020, 1, 2), 200)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, values, cboe=False):
        if cboe:
            rows = ["DATE,OPEN,HIGH,LOW,CLOSE"] + [f"{d.strftime('%m/%d/%Y')},{v},{v},{v},{v}" for d, v in zip(self.days, values)]
        else:
            rows = ["date,close,adj_close"] + [f"{d.isoformat()},{v},{v}" for d, v in zip(self.days, values)]
        (self.dir / name).write_text("\n".join(rows) + "\n", encoding="utf-8")
        return name

    def run_cfg(self, cfg):
        path = self.dir / "cfg.json"
        path.write_text(json.dumps(cfg), encoding="utf-8")
        return subprocess.run([sys.executable, str(SCRIPT), "breach", "--config", str(path)], capture_output=True, text=True)

    def test_rising_path_never_breaches(self):
        px = [100 * 1.01 ** k for k in range(200)]
        out = json.loads(self.run_cfg({"price": self.write("P.csv", px), "horizon_days": 10, "levels": [0.05]}).stdout)
        self.assertEqual(out["levels"][0]["ended_below"], 0)
        self.assertEqual(out["levels"][0]["touched"], 0)
        self.assertEqual(out["starts"], 190)

    def test_single_drop_counts_windows_that_contain_it(self):
        px = [100.0] * 100 + [80.0] * 100
        out = json.loads(self.run_cfg({"price": self.write("P.csv", px), "horizon_days": 10, "levels": [0.10, 0.25]}).stdout)
        # starts 90..99 see the drop inside their window and end 20% lower
        self.assertAlmostEqual(out["levels"][0]["ended_below"], 10 / 190, places=4)
        self.assertAlmostEqual(out["levels"][0]["touched"], 10 / 190, places=4)
        self.assertAlmostEqual(out["levels"][0]["avg_depth_beyond"], 0.10, places=4)
        self.assertEqual(out["levels"][1]["touched"], 0)
        self.assertEqual(out["independent_windows"], 19)

    def test_strikes_convert_with_spot(self):
        px = [100.0] * 100 + [80.0] * 100
        out = json.loads(self.run_cfg({"price": self.write("P.csv", px), "horizon_days": 10,
                                       "strikes": [90], "spot": 100}).stdout)
        self.assertAlmostEqual(out["levels"][0]["level"], 0.10, places=4)
        self.assertIn("行权价 90", out["display"]["levels_md"])

    def test_vix_band_filters_start_days(self):
        px = [100.0] * 100 + [80.0] * 100
        vix = [30.0 if 85 <= k < 100 else 15.0 for k in range(200)]
        cfg = {"price": self.write("P.csv", px), "vix": self.write("VIX.csv", vix, cboe=True),
               "vix_band": {"min": 25}, "horizon_days": 10, "levels": [0.10]}
        res = self.run_cfg(cfg)
        self.assertEqual(res.returncode, 1)
        self.assertIn("only 15 start days", res.stderr)

    def test_missing_levels_and_bad_band_fail_cleanly(self):
        p = self.write("P.csv", [100.0] * 200)
        res = self.run_cfg({"price": p, "horizon_days": 10})
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stdout, "")
        res = self.run_cfg({"price": p, "horizon_days": 10, "strikes": [90]})
        self.assertIn("spot", res.stderr)

    def test_overlap_warning_and_display_keys(self):
        px = [100 + (k % 7) for k in range(200)]
        out = json.loads(self.run_cfg({"price": self.write("P.csv", px), "horizon_days": 10, "levels": [0.03]}).stdout)
        self.assertTrue(any("相邻窗口高度重叠" in w for w in out["warnings"]))
        self.assertTrue(all(k in out["display"] for k in ("warnings_md", "levels_md", "distribution_md", "notes_md", "lines")))

    def test_close_exactly_at_level_touches_but_does_not_end_below(self):
        px = [100.0] * 100 + [95.0] * 100
        out = json.loads(self.run_cfg({"price": self.write("P.csv", px), "horizon_days": 10, "levels": [0.05]}).stdout)
        self.assertEqual(out["levels"][0]["ended_below"], 0)
        self.assertAlmostEqual(out["levels"][0]["touched"], 10 / 190, places=4)
        self.assertIn("期间收盘触及的比例", out["display"]["levels_md"])

    def test_deterministic(self):
        px = [100 + (k * 13) % 9 for k in range(200)]
        cfg = {"price": self.write("P.csv", px), "horizon_days": 15, "levels": [0.02, 0.05]}
        self.assertEqual(self.run_cfg(cfg).stdout, self.run_cfg(cfg).stdout)


if __name__ == "__main__":
    unittest.main()
