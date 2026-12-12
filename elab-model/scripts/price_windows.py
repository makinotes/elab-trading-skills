#!/usr/bin/env python3
"""Offline daily-close windows. Rates are fractions, not option returns or forecasts."""

import argparse
from collections import deque
import csv
from datetime import date, datetime
from fractions import Fraction
import hashlib
import io
import json
from pathlib import Path
import re
import statistics
import sys


COLUMNS = {"index": "spx", "raw": "close", "adjusted": "adj_close"}
BASIS_NOTES = {
    "index": "SPX 价格指数收盘点位，不含现金分红再投资。",
    "raw": "使用未复权收盘价，拆股、分红等可能造成跳变。",
    "adjusted": "使用供应商的复权收盘价，请核对分红、拆股处理。历史复权价不能直接当作当时的报价。",
}


def iso_day(s):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", s):
        raise ValueError("expected YYYY-MM-DD")
    return date.fromisoformat(s)


def positive(s):
    if not re.fullmatch(r"(?:[0-9]{1,20}(?:\.[0-9]{1,15})?|\.[0-9]{1,15})", s):
        raise ValueError("expected a positive decimal")
    value = Fraction(s)
    if value <= 0:
        raise ValueError("expected a positive decimal")
    return value


def read_series(data, basis, start, end):
    reader = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    head = [c.strip().lower().replace(" ", "_") for c in next(reader, [])]
    col = COLUMNS[basis]
    if not all(head) or len(set(head)) != len(head) or "date" not in head or col not in head:
        raise ValueError(f"need unambiguous date and {col} columns")
    di, pi = head.index("date"), head.index(col)
    days, prices = [], []
    prev = american = None
    for row in reader:
        if len(row) != len(head):
            raise ValueError(f"invalid column count on row {reader.line_num}")
        s = row[di].strip()
        us = bool(re.fullmatch(r"[0-9]{2}/[0-9]{2}/[0-9]{4}", s))
        if american is not None and us != american:
            raise ValueError(f"mixed date formats on row {reader.line_num}")
        american = us
        try:
            day = datetime.strptime(s, "%m/%d/%Y").date() if us else iso_day(s)
            px = positive(row[pi].strip())
        except ValueError:
            raise ValueError(f"invalid date or price on row {reader.line_num}") from None
        if prev is not None and day <= prev:
            raise ValueError(f"dates must be strictly increasing on row {reader.line_num}")
        prev = day
        if start <= day <= end:
            days.append(day.isoformat())
            prices.append(px)
    return days, prices


def paths(prices, h):
    """Terminal return and both extremes on [i+1, i+h], one pass per horizon."""
    lows, highs = deque(), deque()
    for j in range(1, len(prices)):
        i = j - h
        while lows and lows[0] <= i:
            lows.popleft()
        while highs and highs[0] <= i:
            highs.popleft()
        while lows and prices[lows[-1]] >= prices[j]:
            lows.pop()
        while highs and prices[highs[-1]] <= prices[j]:
            highs.pop()
        lows.append(j)
        highs.append(j)
        if i >= 0:
            yield (prices[j] / prices[i] - 1, prices[lows[0]] / prices[i] - 1,
                   prices[highs[0]] / prices[i] - 1)


def summarize(days, prices, h, levels):
    windows = list(paths(prices, h))
    n = len(windows)
    if not n:
        raise ValueError(f"need at least {h + 1} observations in the requested range")
    finals = [row[0] for row in windows]

    def metric(count):
        return {"count": count, "share": count / n}

    def extreme(value):
        i = finals.index(value)
        return {"return": float(value), "start": days[i], "end": days[i + h]}

    results = []
    for level in levels:
        below = above = lower = upper = both = 0
        for final, low, high in windows:
            below += final < -level
            above += final > level
            down, up = low <= -level, high >= level
            lower += down
            upper += up
            both += down and up
        results.append({
            "level": float(level),
            "ended_below": metric(below), "ended_inside": metric(n - below - above),
            "ended_above": metric(above), "touched_lower": metric(lower),
            "touched_upper": metric(upper), "touched_both": metric(both),
            "touched_neither": metric(n - lower - upper + both),
        })
    return {
        "horizon_days": h, "starts": n, "last_start": days[n - 1],
        "nonoverlapping_intervals": (len(days) - 1) // h,
        "median": float(statistics.median(finals)),
        "worst": extreme(min(finals)), "best": extreme(max(finals)), "levels": results,
    }


def calculate(args):
    start, end = iso_day(args.start), iso_day(args.end)
    if start >= end:
        raise ValueError("start must be earlier than end")
    levels = [positive(x) for x in args.levels]
    if any(x >= 1 for x in levels) or len(set(levels)) != len(levels):
        raise ValueError("levels must be distinct fractions strictly between zero and one")
    if min(args.horizons) < 1 or len(set(args.horizons)) != len(args.horizons):
        raise ValueError("horizons must be distinct positive integers")
    if not args.csv.is_file():
        raise ValueError("expected a local daily CSV file")
    data = args.csv.read_bytes()
    days, prices = read_series(data, args.basis, start, end)
    windows = [summarize(days, prices, h, levels) for h in args.horizons]
    notes = [
        BASIS_NOTES[args.basis],
        "按文件中相邻收盘记录计日，未用交易所日历校验缺失日期。请核对实际覆盖期和数据完整性。",
        "每日滚动取样，多日窗口会重叠。不重叠的收益区间也不保证相互独立。",
        "期末严格超出才计越界，恰好等于边界归入区间内。期间触及含相等和末日，只看收盘，同一窗口可触及两侧。",
        "仅描述标的历史收盘变化，未计期权价格、行权、交易成本等，不能据此推算策略收益、胜率或未来概率。",
    ]
    if any(w["nonoverlapping_intervals"] < 30 for w in windows):
        notes.append("部分期限不足 30 段互不重叠的收益区间，结果可能对所选时段很敏感。")
    return {
        "sha256": hashlib.sha256(data).hexdigest(), "basis": args.basis,
        "column": COLUMNS[args.basis], "requested_start": args.start, "requested_end": args.end,
        "start": days[0], "end": days[-1], "observations": len(days),
        "windows": windows, "warnings": notes,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--csv", type=Path, required=True)
    parser.add_argument("--basis", choices=COLUMNS, required=True)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--horizons", type=int, nargs="+", required=True)
    parser.add_argument("--levels", nargs="+", required=True)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(calculate(args), ensure_ascii=False, allow_nan=False))
    except (ValueError, csv.Error, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
