"""No server or real quote connection is opened by these tests."""
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "elab-save/scripts"))
sys.path.insert(0, str(ROOT / "elab-model/scripts"))
import desk_store
import journal
import session_store
import strategy_refresh


class DeskTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "custom"
        session_store.update_journal(self.root)
        self.directory = self.root / "journal"
        sample = (ROOT / "elab-model/references/bull-call.md").read_text(encoding="utf-8")
        self.snap = json.loads(re.search(r"```json\n(.+?)\n```", sample, re.S)[1])["snapshots"][0]
        self.spec = dict(name="Example", symbol="XYZ", expiry="2025-01-17", strikes=[100,105],
                         budget=400, fees=None, shocks=[-5,0,5])

    def query(self, action, **data):
        return desk_store.request(journal, strategy_refresh, self.root, dict(action=action, **data),
                                  False, session_store._reject_credentials)

    def test_save_refresh_deduplicate_keep_previous(self):
        ident = self.query("save", spec=self.spec)["id"]
        with patch.object(strategy_refresh, "_fetch", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "provider_disabled"):
                self.query("refresh", id=ident)
            with self.assertRaisesRegex(ValueError, "invalid_snapshot"):
                self.query("refresh", id=ident, snapshot=None)
        first = self.query("refresh", id=ident, snapshot=self.snap)["items"][0]["history"][0]
        self.assertEqual(first["loss"], 310)
        self.assertTrue(self.query("refresh", id=ident, snapshot=self.snap)["unchanged"])
        self.snap["quotes"][0]["ask"] = 5.25
        second = self.query("refresh", id=ident, snapshot=self.snap)["items"][0]
        self.assertEqual([r["loss"] for r in second["history"]], [325,310])
        self.snap["quotes"][0]["ask"] = 4.25
        with self.assertRaisesRegex(ValueError, "crossed_market"):
            self.query("refresh", id=ident, snapshot=self.snap)
        self.assertEqual(self.query("list")["items"][0], second)
        self.assertEqual((self.directory / "strategies.json").stat().st_mode & 0o777, 0o600)
        page = self.directory / "desk.html"
        self.assertIn('id="offline"', page.read_text(encoding="utf-8"))
        page.unlink()
        session_store.update_journal(self.root)
        self.assertIn("Example", page.read_text(encoding="utf-8"))

    def test_version_boundary(self):
        ident = self.query("save", spec=self.spec)["id"]
        renamed = self.query("save", id=ident, spec=dict(self.spec, name="Other"))
        self.assertEqual(renamed["items"][0]["spec"]["name"], "Other")
        with self.assertRaisesRegex(ValueError,"save_as_new"):
            self.query("save", id=ident, spec=dict(self.spec, budget=1))
        self.assertNotEqual(self.query("save", spec=dict(self.spec, budget=1))["id"], ident)
        with self.assertRaises(ValueError):
            self.query("list", extra=True)
        with self.assertRaises(session_store.StoreError):
            self.query("save", spec=dict(self.spec, name="密码：示例"))
        self.assertFalse((self.root / "sessions").exists())

    def test_no_follow_on_storage(self):
        other = self.root / "example"
        other.write_bytes(b"unmanaged")
        (self.directory / "strategies.json").symlink_to(other)
        with self.assertRaises(OSError):
            self.query("save", spec=self.spec)
        self.assertEqual(other.read_bytes(), b"unmanaged")
        self.assertIn("desk_error", session_store.update_journal(self.root))


if __name__ == "__main__":
    unittest.main()
