"""Offline arithmetic and example contracts. All inputs are invented."""
import json
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "elab-model/scripts"
sys.path.insert(0, str(SCRIPTS))
import strategy_cases as cases
sys.path.pop(0)


class CaseContracts(unittest.TestCase):
    def test_card_index_matches_files_and_embedded_variants(self):
        root = ROOT / "elab-strategy/references"
        cards = {}
        for path in (root / "cards").glob("*.md"):
            key = path.stem.split("-", 1)[0]
            self.assertNotIn(key, cards)
            cards[key] = path.read_text()
        rows = [line.split("|") for line in (root / "index.md").read_text().splitlines()
                if re.match(r"^\| [A-Z]\d{2} \|", line)]
        self.assertTrue(rows)
        seen, independent = set(), set()
        for row in rows:
            key, state = row[1].strip(), row[-2].strip()
            self.assertNotIn(key, seen)
            seen.add(key)
            if state in ("已上线", "开发版可用"):
                independent.add(key)
                self.assertIn("状态：" + state, cards[key])
                self.assertTrue(cards[key].startswith("# " + key + " "))
            elif state.startswith("变体 → "):
                parent = state.split(" → ")[1]
                self.assertIn("## " + key + " ", cards[parent])
            else:
                self.assertTrue(state.startswith(("暂不收录", "计划中")))
        self.assertEqual(set(cards), independent)

    def test_examples(self):
        for card in sorted((ROOT / "elab-strategy/references/cards").glob("*.md")):
            for text in re.findall(r"```json\n(.*?)\n```", card.read_text(), re.S):
                data = json.loads(text)
                if "cases" in data:
                    with self.subTest(card=card.name):
                        ident = cases.calculate(data)["cases"][0]["id"]
                        self.assertIn(ident, {card.name[:3]} | set(re.findall(r"^## ([A-Z][0-9]{2}) ", card.read_text(), re.M)))

    def test_flat_zero_segments(self):
        for name, levels, quotes, cost, bounds in (
                ("A04", [110], [2], 112, [[110, None]]),
                ("A02", [95], [3], 92, [[0, 95]]),
                ("A07", [95, 110], [3, 2], 109, [[110, None]]),
                ("B04", [85, 95], [1, 3], 93, [[85, 95]])):
            row = cases.expiry(dict(id=name, strikes=levels, premiums=quotes, dte=30,
                                    stock_cost=cost, shares=100, multiplier=100, contracts=1, prices=[0, 150]))
            self.assertEqual(row["breakevens"], [])
            self.assertEqual(row["breakeven_ranges"], bounds)

    def test_stock(self):
        case = dict(id="A04", strikes=[110], premiums=[2], prices=[0, 110, 160],
                    stock_cost=100, shares=100, contracts=1, multiplier=100, dte=21, fees=4)
        x = cases.expiry(case)
        self.assertEqual([r["total"] for r in x["rows"]], [-9804, 1196, 1196])
        self.assertEqual(x["breakevens"], [98.04])
        for change in (dict(shares=50), dict(contracts=2), dict(dte=1.5),
                       dict(prices=[float("nan")]), dict(strikes=[]), dict(typo=1)):
            with self.assertRaises(ValueError):
                cases.expiry(dict(case, **change))


if __name__ == "__main__":
    unittest.main()
