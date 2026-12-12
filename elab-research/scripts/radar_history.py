#!/usr/bin/env python3
"""Read an explicitly supplied directory of dated, owner-authorized radar exports."""
import argparse
from collections import Counter
from datetime import date, timedelta
import json
from pathlib import Path
import re
import sys

from strategy_context import project


def history(directory, symbol, start, through):
    if (not directory.is_dir() or directory.is_symlink() or start > through
            or not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,20}", symbol)):
        raise ValueError
    rows, missing = [], Counter()
    for i in range((through-start).days + 1):
        day = start + timedelta(days=i)
        src = directory / (day.isoformat() + ".json")
        if not src.is_file() or src.is_symlink():
            missing["no_dated_file"] += 1
            continue
        try:
            entry = json.loads(src.read_bytes())
            subset = project(dict(count=1, entries=[entry]), "options_radar", symbol, day)
            iv = subset["values"]["atm_iv_decimal"]
            if iv is None:
                missing["no_symbol_iv"] += 1
                continue
            expiries = entry["payload"]["yf_chains"][symbol].get("expirations")
            if not isinstance(expiries, list) or not expiries:
                expiries = []
            else:
                expiries = sorted({date.fromisoformat(x).isoformat() for x in expiries})
            rows.append(dict(day=str(day), stamp=subset["generated_at"], atm_iv_decimal=iv,
                             listed_expiries=expiries))
        except (AttributeError, TypeError, ValueError, ArithmeticError, LookupError):
            missing["unusable_record"] += 1
    baskets = {tuple(r["listed_expiries"]) for r in rows if r["listed_expiries"]}
    return dict(source="local_radar_export", access="private", symbol=symbol, start=str(start),
                through=str(through), observations=len(rows), missing=dict(missing), rows=rows,
                distinct_expiry_lists=len(baskets), contract_books=0, iv_rank=None,
                note="业务日平值 IV 仅作描述。列出的到期日组合不证明期限或 Delta 一致，不计算可比 IV 分位或历史成交。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exports", type=Path, required=True)
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--through", type=date.fromisoformat, required=True)
    args = parser.parse_args()
    try:
        out = history(args.exports, args.symbol, args.start, args.through)
        print(json.dumps(out, ensure_ascii=False, allow_nan=False))
        return 0 if out["rows"] else 1
    except (ValueError, OSError, ArithmeticError):
        print("Invalid export scope or unreadable input.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
