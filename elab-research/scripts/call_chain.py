#!/usr/bin/env python3
"""On explicit request, read standard US calls in an expiry range via local OpenD."""
from contextlib import closing
from datetime import date, timedelta
from decimal import Decimal
import json
import logging
import os
import re
import sys
from tempfile import TemporaryDirectory

from option_snapshot import Parser, SnapshotError, number, quote, stamp


def request(argv):
    parser = Parser(description=__doc__, allow_abbrev=False)
    for key in ("--symbol", "--expiry-start", "--expiry-end"):
        parser.add_argument(key, action="append", required=True)
    args = parser.parse_args(argv)
    try:
        if any(len(values) != 1 for values in vars(args).values()):
            raise ValueError
        symbol = args.symbol[0]
        dates = [args.expiry_start[0], args.expiry_end[0]]
        start, end = map(date.fromisoformat, dates)
        if (not re.fullmatch(r"[A-Z]{1,6}", symbol) or not 0 <= (end - start).days <= 1095
                or dates != [start.isoformat(), end.isoformat()]):
            raise ValueError
        return symbol, start, end
    except ValueError:
        raise SnapshotError("invalid_request") from None


def records(response, failure):
    ret, frame = response
    if ret != 0:
        raise SnapshotError(failure)
    return frame.to_dict("records")


def chain(context, owner, start, end):
    selected, excluded = {}, 0
    while start <= end:
        last = start + timedelta(days=min(27, (end - start).days))
        page = context.get_option_chain(owner, start=start.isoformat(), end=last.isoformat())
        for row in records(page, "chain_unavailable"):
            if row.get("option_type") != "CALL":
                continue
            if row.get("option_standard_type") != "STANDARD" or row.get("suspension") is not False:
                excluded += 1
                continue
            k, exp = number(row.get("strike_price")), row.get("strike_time")
            if (row.get("stock_owner") != owner or row.get("stock_type") != "DRVT"
                    or not isinstance(exp, str) or not start.isoformat() <= exp <= last.isoformat()
                    or not k):
                raise SnapshotError("contract_mismatch")
            strike = Decimal(str(k)) * 1000
            code = f"{owner}{date.fromisoformat(exp):%y%m%d}C{int(strike)}"
            if code != row.get("code") or strike != int(strike):
                raise SnapshotError("contract_mismatch")
            if code in selected:
                raise SnapshotError("duplicate_contract")
            selected[code] = exp, k
        start = last + timedelta(days=1)
    if not selected:
        raise SnapshotError("no_standard_calls")
    if len(selected) > 30000:
        raise SnapshotError("narrow_expiry_range")
    return selected, excluded


def snapshot(context, symbol, start, end):
    owner = "US." + symbol
    selected, excluded = chain(context, owner, start, end)
    quotes = []
    codes = [owner, *sorted(selected)]
    for i in range(0, len(codes), 400):
        batch = codes[i:i + 400]
        wanted = set(batch)
        rows = {}
        for row in records(context.get_market_snapshot(batch), "snapshot_unavailable"):
            code = row.get("code")
            if code not in wanted or code in rows:
                raise SnapshotError("unexpected_or_duplicate_snapshot")
            rows[code] = row
        if len(rows) != len(batch):
            raise SnapshotError("missing_snapshot")
        for code in batch:
            row = rows[code]
            if code == owner:
                spot = number(row.get("last_price"))
                if (not spot or row.get("option_valid", False) is not False
                        or row.get("suspension") is not False):
                    raise SnapshotError("invalid_underlying")
                spot_time = stamp(row.get("update_time"))
            else:
                exp, k = selected[code]
                if row.get("suspension") is not False:
                    excluded += 1
                    continue
                try:
                    quotes.append(quote(row, symbol, exp, k, "CALL"))
                except SnapshotError as exc:
                    if str(exc) not in ("invalid_timestamp", "nonstandard_or_unknown"):
                        raise
                    excluded += 1
    return dict(source="futu_snapshot", access="private", symbol=symbol, currency="USD",
                spot=spot, spot_time=spot_time, quotes=quotes, excluded_contracts=excluded)


def main():
    try:
        args = request(sys.argv[1:])
    except SnapshotError as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2

    # Keep SDK logs, including writes from callbacks, out of the user's JSON.
    with os.fdopen(os.dup(1), "w") as out, os.fdopen(os.dup(2), "w") as err:
        with open(os.devnull, "w") as sink:
            os.dup2(sink.fileno(), 1)
            os.dup2(sink.fileno(), 2)
        logging.disable(sys.maxsize)
        try:
            with TemporaryDirectory() as home:
                os.environ["HOME"] = home
                try:
                    from futu import OpenQuoteContext
                except ImportError:
                    raise SnapshotError("sdk_unavailable") from None
                with closing(OpenQuoteContext(host="127.0.0.1", port=11111)) as ctx:
                    result = snapshot(ctx, *args)
            print(json.dumps(result, allow_nan=False), file=out)
            return 0
        except SnapshotError as exc:
            print(json.dumps({"error": str(exc)}), file=err)
        except Exception:
            print(json.dumps({"error": "provider_error"}), file=err)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
