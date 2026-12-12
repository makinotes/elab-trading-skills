"""Fictional share movements. Never contact a broker."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "elab-trade" / "scripts" / "reconcile.py"
SPEC = importlib.util.spec_from_file_location("reconcile", SCRIPT)
target = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(target)


def event(key, minute, qty, kind="fill", **more):
    return dict(id=key, kind=kind, time=f"2025-01-02T01:{minute:02d}:00Z", qty=qty, **more)


def book(*events, **kwargs):
    result = dict(account="north", symbol="X.TOY", opening=50,
                  start="2025-01-02T09:00+08:00", events=list(events))
    result.update(kwargs)
    return result


class ReconcileTest(unittest.TestCase):
    def setUp(self):
        self.buy = event("one", 1, 35, "order")
        self.fill = event("two", 2, 15, order="one")
        self.cancel = event("three", 3, 20, "cancel", order="one")
        self.fix = dict(kind="correct", id="new", target="two", was=15, qty=10)

    def test_cancel_remainder_and_multiple_books(self):
        a, b = target.reconcile([book(self.fill, self.buy, self.fill, self.cancel),
                                 book(event("two", 1, -30), account="south")])
        self.assertEqual((a["shares"], b["shares"]), (65, 20))
        self.assertEqual(a["pending"], {})
        self.assertEqual(a["duplicates"], ["two"])
        self.assertEqual([s["shares"] for s in a["steps"]], [50, 65, 65])
        with self.assertRaises(ValueError):
            target.reconcile([book(), book()])

    def test_open_sells_do_not_net_against_pending_buys(self):
        a = target.replay(book(self.buy, self.fill, event("sell", 3, -80, "order")))
        self.assertEqual((a["shares"], a["if_only_buys_fill"], a["if_only_sells_fill"]), (65, 85, -15))
        self.assertEqual(a["warnings"][0]["excess"], 15)

    def test_correction_preserves_original_and_duplicate_is_inert(self):
        original = book(self.buy, self.fill)
        a = target.replay(book(self.buy, self.fill, self.fix, self.fill, self.fix))
        self.assertEqual((a["shares"], a["pending"]), (60, {"one": 25}))
        self.assertEqual(target.replay(original)["shares"], 65)
        self.assertEqual(len(a["corrections"]), 1)
        again = dict(self.fix, target="new", id="next", was=10, qty=8)
        self.assertEqual(target.replay(book(self.buy, self.fill, self.fix, again))["shares"], 58)

    def test_bad_evidence_fails_closed(self):
        for seq in [[self.buy, self.fill, dict(self.fill, qty=5)], [self.buy, self.fill, self.fix, self.cancel],
                    [self.fill], [self.fix], [self.buy, self.fill, dict(self.fix, was=2)],
                    [self.buy, self.fill, self.fix, dict(self.fix, id="third")],
                    [self.buy, self.fill, dict(self.fix, qty=-10)],
                    [self.buy, dict(self.fill, qty=45)], [self.buy, dict(self.fill, qty=-1)],
                    [self.buy, dict(self.cancel, qty=35), event("late", 5, 1, order="one")],
                    [event("a", 1, -60)], [event("a", 0, 1)], [event("a", 1, 0)],
                    [event("a", 1, True)], [event("a", 1, 1.5)], [event("a", 1, 1), event("b", 1, 2)],
                    [dict(self.buy, time="2025-01-02T01:01")], [dict(self.buy, extra=1)]]:
            with self.subTest(seq=seq), self.assertRaises(ValueError):
                target.replay(book(*seq))

    def test_repeated_ids_still_require_strict_types(self):
        single = event("a", 1, 1)
        change = dict(kind="correct", id="b", target="a", was=1, qty=2)
        for v in [True, 1.0]:
            for seq in [[single, dict(single, qty=v)], [single, change, dict(change, was=v)]]:
                with self.assertRaises(ValueError):
                    target.replay(book(*seq))

    def test_fractional_timestamps_and_missing_cancel_link(self):
        for n in range(1, 7):
            when = "2025-01-02T01:01:12." + "1" * n + "Z"
            self.assertEqual(target.stamp(when).microsecond, int(("1" * n).ljust(6, "0")))
        with self.assertRaises(ValueError):
            target.replay(book(event("cancel", 2, 2, "cancel")))

    def test_command_line_does_not_invent_summary_on_conflict(self):
        def run(text):
            return subprocess.run([sys.executable, "-B", str(SCRIPT)], input=text, capture_output=True, text=True)
        ok = run(json.dumps([book(self.buy, self.fill)]))
        self.assertEqual(json.loads(ok.stdout)[0]["shares"], 65)
        for text in ['[{"id":1,"id":2}]', json.dumps([book(), book(self.fill)]), "null"]:
            bad = run(text)
            self.assertEqual((bad.returncode, bad.stdout), (1, ""))
            self.assertIn("needs_review", bad.stderr)


def limit(version, cap, minute, source="user"):
    return dict(version=version, source=source, cap=cap, confirmed="2025-01-01T12:30:00Z",
                effective=f"2025-01-02T01:{minute:02d}:00Z")


class HistoricalCapsTest(unittest.TestCase):
    def review(self, *rules):
        return target.replay(book(event("buy", 1, 15), event("wait", 2, 35, "order"),
                                  event("sell", 3, -5), rules=list(rules),
                                  as_of="2025-01-02T01:05Z"))["rule_review"]

    def test_old_excess_retained_after_relaxation(self):
        report = self.review(limit("b", 80, 2), limit("a", 55, 0), limit("c", 120, 6))
        self.assertEqual([item["excess"] for item in report["checks"]], [0, 10, 0, 0, 0])
        self.assertEqual((report["version"], report["excess"], report["excess_if_buys_fill"]),
                         ("b", 0, 15))
        self.assertEqual(report["future"], ["c"])

    def test_suggestions_cannot_waive_limits(self):
        report = self.review(limit("a", 55, 0), limit("b", 80, 1, "ai"),
                             limit("d", 99, 2, "draft"), dict(limit("e", 100, 3), confirmed=None))
        self.assertEqual(report["not_adopted"], ["b", "d", "e"])
        self.assertEqual(report["excess"], 5)

    def test_change_without_trade_and_unknown_past(self):
        report = self.review(limit("a", 55, 4))
        self.assertEqual(report["excess"], 5)
        self.assertEqual(report["checks"][0]["type"], "rule")
        self.assertEqual(len(report["no_rule"]), 4)
        self.assertIsNone(self.review()["excess"])

    def test_no_backdating_or_ambiguous_revision(self):
        for rules in [[dict(limit("a", 55, 0), confirmed="2025-01-02T01:01Z")],
                      [limit("a", 30, 0), limit("a", 45, 1)],
                      [limit("a", 30, 0), limit("b", 40, 0)]]:
            with self.assertRaises(ValueError):
                self.review(*rules)
        with self.assertRaises(ValueError):
            target.replay(book(event("buy", 3, 15), rules=[], as_of="2025-01-02T01:02Z"))


class OrderSummaryTest(unittest.TestCase):
    def setUp(self):
        self.first = dict(account="left", symbol="TEST.X", opening=120, ordered=True, events=[
            dict(kind="order", id="sale", qty=-50), dict(kind="fill", id="a", order="sale", qty=-20),
            dict(kind="fill", id="b", order="sale", qty=-17), dict(kind="cancel", id="c", order="sale", qty=13)])
        self.second = dict(account="right", symbol="TEST.X", opening=65, ordered=True, events=[
            dict(kind="order", id="bid", qty=32), dict(kind="fill", id="a", order="bid", qty=12)])

    def test_confirmed_order_does_not_invent_time(self):
        pair = dict(books=[self.first, self.second], combined_cap=175, same_cutoff=True)
        out = target.reconcile(pair)
        self.assertEqual((out["shares"], out["headroom"]), (160, 15))
        self.assertEqual((out["if_only_buys_fill"], out["excess_if_buys_fill"]), (180, 5))
        self.assertEqual(out["books"][0]["order_totals"]["sale"],
                         dict(side="sell", ordered=50, filled=37, canceled=13, pending=0))
        self.assertEqual(out["books"][1]["order_totals"]["bid"],
                         dict(side="buy", ordered=32, filled=12, canceled=0, pending=20))
        self.assertTrue(all(x["time"] is None for x in out["books"][1]["steps"]))

    def test_late_correction_retains_original_position(self):
        self.second["events"].extend([dict(kind="cancel", id="c", order="bid", qty=22),
                                      dict(kind="correct", id="fix", target="a", was=12, qty=10)])
        result = target.replay(self.second)
        self.assertEqual(result["shares"], 75)
        self.assertEqual([s["event"] for s in result["steps"]], ["bid", "fix", "c"])
        self.assertEqual(result["order_totals"]["bid"]["filled"], 10)

    def test_ambiguous_scope_or_times_rejected(self):
        pair = dict(books=[self.first, self.second], combined_cap=175, same_cutoff=True)
        for invalid in [dict(pair, same_cutoff=False), dict(pair, books=[self.first, dict(self.second, symbol="Y")]),
                        dict(pair, combined_cap=-1), dict(pair, books=pair),
                        [dict(self.first, rules=[], as_of="2025-01-02T10:20Z")],
                        [dict(self.second, ordered=False)], [dict(self.second, events=[event("x", 1, 5)])]]:
            with self.assertRaises(ValueError):
                target.reconcile(invalid)
