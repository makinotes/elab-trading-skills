"""Deterministic checks for opt-in data access using synthetic inputs."""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for folder in ("elab-model", "elab-save", "elab-research"):
    sys.path.insert(0, str(ROOT / folder / "scripts"))
import desk_store
import journal
import member_context
import session_store
import strategy_check as app
import strategy_refresh


SPEC = dict(name="Synthetic", symbol="XYZ", expiry="2025-01-17", strikes=[100],
            strategy="A01", budget=900, fees=0, shocks=[0, 5])
BANDS = dict(strategy="F02", name="Synthetic", vix_max=16, ratio_max=.8,
             vix_min=25, ratio_min=1.1, confirm_days=2)


def sample():
    text = (ROOT / "elab-model/references/bull-call.md").read_text(encoding="utf8")
    return json.loads(re.search(r"[\x60]{3}json\n(.+?)\n[\x60]{3}", text, re.S)[1])


class Check(unittest.TestCase):
    def test_default_or_concept_never_starts_a_provider(self):
        with patch.object(app, "_path", side_effect=AssertionError), \
                patch.object(app, "_market", side_effect=AssertionError):
            self.assertEqual(app.run({}, source="futu")["mode"], "ask")
            self.assertEqual(app.run(dict(strategy="A01"))["question"], app.QUESTION)
            cards = json.loads(app.QUICK.read_text(encoding="utf8"))
            self.assertEqual(len(cards), 37)
            for key in cards:
                ret = app.run(dict(mode="concept", strategy=key), source="member")
                self.assertTrue(ret["structure"] and ret["risk"])
                self.assertEqual(ret["source"], "local_card")
            with self.assertRaisesRegex(app.RequestError, "use_strategy_index"):
                app.lookup("../other")

    def test_given_numbers_only(self):
        case = dict(id="A01", strikes=[100], premiums=[2], dte=20,
                    contracts=1, multiplier=100, fees=0, prices=[95, 105])
        with patch.object(app, "_market", side_effect=AssertionError):
            out = app.run(dict(mode="scenario", case=case), source="futu")
            self.assertEqual([r["total"] for r in out["result"]["rows"]], [-200, 300])
            del case["premiums"]
            with self.assertRaisesRegex(app.RequestError, "invalid_scenario"):
                app.run(dict(mode="scenario", case=case))

    def test_market_needs_the_matching_source_and_input(self):
        with patch.object(strategy_refresh, "refresh", side_effect=AssertionError):
            for spec, source in [(SPEC, None), (SPEC, "member"), (BANDS, "futu"),
                                 (BANDS, "local"), (dict(SPEC, symbol="MRUT"), "futu")]:
                with self.assertRaises(app.RequestError):
                    app.run(dict(mode="market", spec=spec), source=source)
            with self.assertRaises(app.RequestError):
                app.run(dict(mode="snapshot", spec=SPEC, snapshot=None), source="futu")

    def test_explicit_futu_routes_once(self):
        fake = dict(provider="futu", access="private", freshness="previous_close",
                    as_of="2025-01-03")
        with patch.object(strategy_refresh, "refresh", return_value=dict(quote=fake)) as fetch:
            out = app.run(dict(mode="market", spec=SPEC), source="futu")
            fetch.assert_called_once_with(SPEC)
            self.assertEqual(out["freshness"], "previous_close")

    def test_explicit_snapshot_and_rejection_never_refetch(self):
        data = sample()["snapshots"][0]
        with patch("desk_snapshot._fetch", side_effect=AssertionError):
            out = app.run(dict(mode="snapshot", spec=SPEC, snapshot=data), source="futu")
            self.assertEqual(out["provider"], "manual")
            self.assertEqual(out["freshness"], "historical")
            self.assertEqual(out["quote"]["legs"][0]["quantity"], 1)
            with self.assertRaises(app.RequestError):
                app.run(dict(mode="snapshot", spec=SPEC, snapshot={}), source="futu")

    def test_only_requested_dataset_and_only_once(self):
        req = dict(mode="member", symbols=["XYZ", "ABC"], datasets=["options_radar"])
        directory = {"data": {"radars": [{"id": k} for k in
                                          ("options_radar", "trading_close", "fear_card")]}}
        with patch.object(member_context.api, "fetch", side_effect=[
                directory, {"data": {"entries": [], "count": 0}}]) as read:
            with self.assertRaisesRegex(app.RequestError, "member_not_enabled"):
                app.run(req)
            for bad in [[], ["other"], ["fear_card", "fear_card"], None]:
                with self.assertRaises(app.RequestError):
                    app.run(dict(req, datasets=bad), source="member")
            read.assert_not_called()
            out = app.run(req, source="member")
            self.assertEqual(read.call_count, 2)
            self.assertEqual(read.call_args.kwargs["dataset"], "options_radar")
            self.assertFalse(out["contract_quotes"])
            self.assertEqual(out["reports"]["XYZ"]["gaps"], ["missing_snapshot"])

    def test_summary_has_no_side_effects(self):
        cmd = [sys.executable, "-B", ROOT / "elab-model/scripts/bull_call_run.py", "--summary-only"]
        with tempfile.TemporaryDirectory() as folder:
            r = subprocess.run(cmd, input=json.dumps(sample()), text=True, cwd=folder,
                               check=True, capture_output=True)
            reply = json.loads(r.stdout)
            self.assertNotIn("report", reply)
            self.assertEqual(reply["symbols"]["XYZ"]["n"], {"2025-01-17": 1})
            self.assertIn("2025-01-17", reply["symbols"]["XYZ"]["quote_times_et"])
            self.assertFalse(list(Path(folder).iterdir()))

    def test_new_strategy_collection_and_offline_cards(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve() / "synthetic"
            session_store.update_journal(root)
            def query(**args):
                return desk_store.request(journal, strategy_refresh, root, args,
                                          False, session_store._reject_credentials)
            query(action="save", spec=BANDS)
            base = root / "journal"
            old = (base / "models.json").read_bytes()
            query(action="save", spec=SPEC)
            self.assertEqual((base / "models.json").read_bytes(), old)
            self.assertEqual(len(query(action="list")["items"]), 2)
            self.assertEqual(len(json.loads((base / "additional.json").read_bytes())["items"]), 1)
            text = (base / "desk.html").read_text(encoding="utf8")
            self.assertIn('id="concepts"', text)
            self.assertNotIn("@@CONCEPTS@@", text)
            self.assertIn('value="A01"', text)

    def test_cli_duplicate_mode_fails_closed(self):
        cmd = [sys.executable, "-B", app.__file__, "--source", "member"]
        result = subprocess.run(cmd, input='{"mode":"ask","mode":"member","symbols":["XYZ"]}',
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stderr), {"error": "invalid_request"})
