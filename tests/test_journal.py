"""Synthetic, offline journal and report integration tests."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import base64
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "elab-save/scripts/session_store.py"


def sample(**overrides):
    note = dict(title="练习", source_skill="elab-strategy", data_classification="private",
                question="当时问了什么？", discussion=["本人追问", "分析的依据"], symbols=["XYZ"],
                summary="合成示例，仅练习。",
                sources=[dict(id="one", classification="private", reference="虚构练习资料")],
                body="## 关键判断\n[来源 one] 尚未确认\n## 已排除的方向\n无\n"
                     "## 待回填假设\n缺数据\n## 下一步\n复核。")
    note.update(overrides)
    return note


class JournalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.state = self.base / "test"
        self.page = self.state / "journal/index.html"

    def cli(self, action, *args, data=None, fail=False):
        cmd = [sys.executable, "-IBS", SCRIPT, action, "--state-root", self.state, *args]
        proc = subprocess.run(cmd, input=json.dumps(data), capture_output=True, text=True)
        if fail:
            self.assertNotEqual(proc.returncode, 0)
            return proc.stderr
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def save(self, slug="study", **values):
        return self.cli("save", "--slug", slug, "--status", "open", "--input", "-", data=sample(**values))

    def entries(self):
        text = self.page.read_text(encoding="utf-8")
        script = text.split("<script>", 1)[1].split("</script>", 1)[0]
        sha = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
        self.assertIn("'sha256-" + sha + "'", text)
        return json.loads(text.split('id="entries" type="application/json">')[1].split("</script>")[0])["items"]

    def test_incremental_chain_and_rebuild(self):
        first = self.save()
        original = Path(first["path"])
        second = self.save(previous_snapshot=original.name, title="复核", discussion=["更正"])
        result = second["journal"]
        self.assertEqual((result["count"], result["indexed"], result["reused"]), (2, 1, 1))
        self.assertEqual(Path(result["path"]), self.page)
        self.assertEqual(stat.S_IMODE(self.page.stat().st_mode), 0o600)
        rows = {entry["name"]: entry for entry in self.entries()}
        self.assertEqual(rows[Path(second["path"]).name]["parent"], rows[original.name]["id"])
        self.assertEqual(rows[original.name]["discussion"], sample()["discussion"])
        original_content = original.read_bytes()
        self.page.unlink()
        self.assertEqual(self.cli("journal", "--rebuild")["count"], 2)
        self.assertEqual(original.read_bytes(), original_content)
        original.write_bytes(original_content + b"changed")
        self.assertEqual(self.cli("journal")["indexed"], 1)
        self.assertTrue(any(item["link"] == "前档内容有变" for item in self.entries()))
        original.unlink()
        self.assertEqual(self.cli("journal")["count"], 1)
        self.assertEqual(self.entries()[0]["link"], "前档缺失")

    def test_journal_carries_matching_installed_release_notes(self):
        self.save()
        page = self.page.read_text(encoding="utf-8")
        payload = json.loads(page.split('id="entries" type="application/json">')[1].split("</script>")[0])
        shared = ROOT / "_shared"
        lines = (shared / "WHATS_NEW.md").read_text(encoding="utf-8").splitlines()
        version = (shared / "SUITE_VERSION").read_text().strip()
        self.assertEqual(lines[0], "# EdgeLab Trading Skills " + version)
        self.assertEqual(payload["release"]["version"], version)
        self.assertEqual(payload["release"]["changes"], [s[2:] for s in lines if s.startswith("- ")])
        self.assertEqual(len(self.entries()), 1)

    def test_stale_or_absent_release_notes_do_not_block_archive(self):
        import shutil
        suite = self.base / "portable"
        shutil.copytree(SCRIPT.parent, suite / "elab-save/scripts")
        shared = suite / "_shared"
        shared.mkdir()
        (shared / "SUITE_VERSION").write_text("1.0.0")
        self.save()
        for old in (False, True):
            if old:
                (shared / "WHATS_NEW.md").write_text("# EdgeLab Trading Skills 0.9.0\n- obsolete")
            subprocess.run([sys.executable, "-IBS", str(suite / "elab-save/scripts/session_store.py"),
                            "journal", "--state-root", str(self.state)], check=True, capture_output=True)
            payload = self.page.read_text(encoding="utf-8").split('id="entries" type="application/json">')[1]
            self.assertIsNone(json.loads(payload.split("</script>")[0])["release"])
            self.assertEqual(len(self.entries()), 1)

    def test_library_not_code(self):
        tag = "</script><img src=x onerror=alert(1)>"
        self.save(summary=tag, question=tag)
        self.assertNotIn(tag, self.page.read_text(encoding="utf-8"))
        self.assertEqual(self.entries()[0]["summary"], tag)
        for payload in (sample(report="../x.html"), sample(symbols="XYZ"),
                        sample(discussion=["密码：synthetic"]), sample(question=3)):
            err = self.cli("save", "--slug", "study", "--status", "open", "--input", "-",
                           data=payload, fail=True)
            self.assertNotIn("synthetic", err)
        self.assertEqual(len(self.entries()), 1)

    def test_bad_notes_unrelated_files_and_legacy(self):
        p = Path(self.save()["path"]).parent
        (p / "report-20240501.md").write_bytes(b"not a snapshot")
        (p / "20240502-123000-early.md").write_bytes(b"# Early\nPlain text")
        (p / "20240502-123000-bad.md").write_bytes(b"broken")
        (p / "20240502-123000-link.md").symlink_to(self.page)
        (p / "20240502-123000-secret.md").write_bytes(b"# title\npassword=synthetic")
        self.save("second")
        result = self.cli("journal")
        self.assertEqual((result["count"], result["legacy"], result["skipped"]), (3, 1, 3))
        self.assertNotIn("password=synthetic", self.page.read_text(encoding="utf-8"))
        self.assertEqual(len([r for r in self.entries() if r["access"] == "unknown"]), 1)

    def test_day_only_notes_are_read_only_and_do_not_invent_a_time(self):
        current = Path(self.save()["path"])
        folder = current.parent
        plain = folder / "20240229-title.md"
        plain.write_bytes(b"# Early\nPlain text")
        header = folder / "20240229-more.md"
        header.write_bytes(current.read_bytes())
        (folder / "20240230-invalid.md").write_bytes(plain.read_bytes())
        (folder / "20240301-250001-invalid.md").write_bytes(plain.read_bytes())
        (folder / "20240301-secret.md").write_bytes(b"# Early\npassword=synthetic")
        (folder / "20240302-link.md").symlink_to(plain)
        result = self.cli("journal")
        self.assertEqual((result["count"], result["legacy"], result["skipped"]), (3, 2, 4))
        early = [r for r in self.entries() if r["stamp"] == "20240229"]
        self.assertEqual(len(early), 2)
        for r in early:
            self.assertEqual((r["status"], r["access"], r["parent"]), ("unknown", "unknown", None))
        self.assertEqual(self.cli("journal")["reused"], 3)
        self.cli("trace", "--slug", "study", "--name", header.name, fail=True)
        self.cli("save", "--slug", "study", "--status", "open", "--input", "-",
                 data=sample(previous_snapshot=header.name), fail=True)
        self.assertEqual(header.read_bytes(), current.read_bytes())

    def test_save_preserved_when_page_conflicts(self):
        self.page.parent.mkdir(parents=True, mode=0o700)
        self.page.write_bytes(b"keep")
        first = self.save()
        self.assertTrue(Path(first["path"]).exists())
        self.assertEqual(first["journal"]["status"], "failed")
        self.assertEqual(self.page.read_bytes(), b"keep")
        self.cli("journal", "--rebuild", fail=True)
        self.page.unlink()
        target = self.base / "outside"
        target.write_bytes(b"do not touch")
        self.page.symlink_to(target)
        self.assertEqual(self.save()["journal"]["status"], "failed")
        self.assertEqual(target.read_bytes(), b"do not touch")

    def test_private_auto_opt_in_and_concurrent_saves(self):
        self.assertFalse(self.cli("journal", "--preferences")["auto"])
        self.assertFalse(self.state.exists())
        self.assertTrue(self.cli("journal", "--auto", "on")["auto"])
        self.assertTrue(self.cli("journal", "--preferences")["auto"])
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda i: self.save(title="记录" + str(i)), range(6)))
        self.assertTrue(all(r["journal"]["status"] == "ready" for r in results))
        self.assertEqual(len(set(r["id"] for r in self.entries())), 6)
        self.assertFalse(self.cli("journal", "--auto", "off")["auto"])

    def test_end_to_end_b01_report_attaches_to_session(self):
        text = (ROOT / "elab-model/references/bull-call.md").read_text(encoding="utf-8")
        request = re.search(r"```json\n(.*?)\n```", text, re.S)[1]
        note = self.base / "note.json"
        note.write_text(json.dumps(sample()))
        run = [sys.executable, "-B", ROOT / "elab-model/scripts/bull_call_run.py",
               "--state-root", self.state, "--save", note, "--slug", "demo", "--status", "open"]
        result = json.loads(subprocess.check_output(run, input=request, text=True))
        self.assertEqual(result["saved"]["journal"]["missing_reports"], 0)
        self.assertTrue(self.entries()[0]["attached"])
        report = Path(result["report"])
        self.assertEqual(self.entries()[0]["report"], report.name)
        report.unlink()
        self.assertEqual(self.cli("journal")["missing_reports"], 1)
        self.assertFalse(self.entries()[0]["attached"])


if __name__ == "__main__":
    unittest.main()
