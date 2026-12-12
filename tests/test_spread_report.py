"""Exercise B01's local-only renderer using the public synthetic guide."""
import base64
from hashlib import sha256
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import unittest

MODEL = Path(__file__).resolve().parents[1] / "elab-model"
sys.path.insert(0, str(MODEL / "scripts"))
import bull_call
import spread_report as report
del sys.path[0]


def example():
    guide = (MODEL / "references" / "bull-call.md").read_text(encoding="utf-8")
    return json.loads(re.search(r"```json\n(.*?)\n```", guide, re.S).group(1))


class Structure(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.ids = []

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if key == "id":
                self.ids.append(value)
            if key in ("src", "href", "action", "srcdoc") or key.startswith("on"):
                self.links.append(key)


class SpreadReport(unittest.TestCase):
    def test_example_renders_with_only_a_hash_authorized_script(self):
        result = bull_call.calculate(example())
        html = report.render(result)
        self.assertIn("<!-- EdgeLab B01 report v1 -->", html[:200])
        self.assertIn("default-src 'none'", html)
        self.assertNotIn("innerHTML", html)
        self.assertNotIn("eval(", html)
        script = html.split("<script>")[1].split("</script>")[0]
        digest = base64.b64encode(sha256(script.encode("utf-8")).digest()).decode()
        self.assertIn("script-src 'sha256-" + digest + "'", html)
        structure = Structure()
        structure.feed(html)
        self.assertFalse(structure.links)
        self.assertEqual(len(structure.ids), len(set(structure.ids)))
        self.assertTrue(set(re.findall(r"\$\('([A-Za-z]+)'\)", script)) <= set(structure.ids))
        raw = html.split('id="report">')[1].split("</script>")[0]
        self.assertEqual(json.loads(raw), result)
        self.assertEqual(result["symbols"]["XYZ"]["examples"][0]["loss"], 310)

    def test_untrusted_labels_cannot_close_the_data_block(self):
        result = bull_call.calculate(example())
        marker = "</script><img src=x onerror=alert(0)>&\u2028"
        result["symbols"]["XYZ"]["source"] = marker
        html = report.render(result)
        self.assertNotIn("<img", html)
        self.assertEqual(html.count("</script>"), 2)
        raw = html.split('id="report">')[1].split("</script>")[0]
        self.assertEqual(json.loads(raw)["symbols"]["XYZ"]["source"], marker)

    def test_portable_preset_is_an_explicit_handoff(self):
        html = report.render(bull_call.calculate(example()))
        structure = Structure()
        structure.feed(html)
        self.assertIn("pin", structure.ids)
        self.assertIn("presetJson", structure.ids)
        self.assertIn("固定这组策略", html)
        self.assertIn('name="referrer" content="no-referrer"', html)
        self.assertIn("application/json", html)
        script = html.split("<script>")[1].split("</script>")[0]
        self.assertNotRegex(script, r"\b(?:fetch|XMLHttpRequest|localStorage|sessionStorage)\b")
        builder = script.split("function preset(", 1)[1].split("function pin()", 1)[0]
        self.assertNotRegex(builder, r"\b(?:data|location|source|spot|debit|account|price|history)\b")
        self.assertIn("encodeURIComponent(JSON.stringify(spec))", script)
        self.assertIn("URL.revokeObjectURL", script)

    def test_missing_data_and_invalid_amounts(self):
        cfg = example()
        cfg["snapshots"][0]["quotes"] = []
        result = bull_call.calculate(cfg)
        self.assertIn("缺少可配对", report.render(result))
        with self.assertRaises(ValueError):
            report.render(dict(result, extra="unrelated private notes"))
        result["budget"] = float("nan")
        with self.assertRaises(ValueError):
            report.render(result)
        with self.assertRaises((ValueError, KeyError)):
            report.render(cfg)

    @unittest.skipUnless(os.name == "posix", "POSIX file modes")
    def test_report_is_private_and_refuses_replacement(self):
        result = bull_call.calculate(example())
        with tempfile.TemporaryDirectory() as path:
            folder = Path(path).resolve()
            dest = folder / "test.html"
            self.assertEqual(report.write_report(result, dest), dest)
            self.assertEqual(stat.S_IMODE(dest.stat().st_mode), 0o600)
            self.assertEqual(dest.read_text(encoding="utf-8"), report.render(result))
            link = folder / "alias.html"
            link.symlink_to(dest)
            for target in (dest, link):
                with self.assertRaises(FileExistsError):
                    report.write_report(result, target)
            self.assertEqual(dest.read_text(encoding="utf-8"), report.render(result))
            directory = folder / "link"
            directory.symlink_to(folder, target_is_directory=True)
            with self.assertRaises(ValueError):
                report.write_report(result, directory / "test2.html")
            self.assertFalse((folder / "test2.html").exists())

    def test_bad_cli_request_does_not_expose_data(self):
        with tempfile.TemporaryDirectory() as path:
            dest = Path(path) / "test.html"
            proc = subprocess.run(
                [sys.executable, "-B", report.__file__, "--output", str(dest)],
                input='{"version":1,"version":"private-test-record"}', text=True,
                capture_output=True, cwd=path, check=False)
            self.assertEqual(proc.returncode, 2)
            self.assertNotIn("private-test-record", proc.stdout + proc.stderr)
            self.assertFalse(dest.exists())


if __name__ == "__main__":
    unittest.main()
