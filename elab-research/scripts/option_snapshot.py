#!/usr/bin/env python3
"""Explicit, read-only US option snapshots from local Futu OpenD. Use only on request."""
import argparse
from contextlib import closing
from datetime import date, datetime
from decimal import Decimal
import json
import logging
import math
import os
import re
import sys
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo


class SnapshotError(Exception):
    """Only fixed public error codes may cross the CLI boundary."""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise SnapshotError("invalid_request")


def request(argv):
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--symbol", action="append", required=True)
    parser.add_argument("--expiry", action="append", required=True, metavar="YYYY-MM-DD")
    parser.add_argument("--strikes", action="append", nargs="+", required=True)
    args = parser.parse_args(argv)
    if any(len(values) != 1 for values in vars(args).values()):
        raise SnapshotError("invalid_request")
    symbol, expiry, raw = args.symbol[0], args.expiry[0], args.strikes[0]
    try:
        if (not re.fullmatch(r"[A-Z]{1,6}", symbol)
                or date.fromisoformat(expiry).isoformat() != expiry
                or 1 + 2 * len(raw) > 400
                or not all(re.fullmatch(r"[0-9]{1,5}(?:\.[0-9]{1,3})?", s) for s in raw)):
            raise ValueError
        strikes = [Decimal(s) for s in raw]
        if min(strikes) <= 0 or len(strikes) != len(set(strikes)):
            raise ValueError
    except ValueError:
        raise SnapshotError("invalid_request") from None
    return symbol, expiry, strikes


def stamp(value):
    # OpenD reports US securities in local market time, sometimes with milliseconds.
    if not isinstance(value, str) or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?", value):
        raise SnapshotError("invalid_timestamp")
    try:
        dt = datetime.fromisoformat(value).replace(tzinfo=ZoneInfo("America/New_York"))
    except (ValueError, KeyError):
        raise SnapshotError("invalid_timestamp") from None
    if dt.utcoffset() != dt.replace(fold=1).utcoffset():
        raise SnapshotError("invalid_timestamp")
    return dt.isoformat()


def number(value):
    # DataFrame.to_dict("records") yields Python scalars, NaN or 'N/A'.
    if type(value) in (int, float) and math.isfinite(value) and value >= 0:
        return float(value)
    return None


def size(value):
    value = number(value)
    return int(value) if value is not None and value.is_integer() else None


def contracts(rows, owner, expiry, strikes):
    prefix = owner + date.fromisoformat(expiry).strftime("%y%m%d")
    expected = {(float(k), side): f"{prefix}{side[0]}{int(k * 1000)}"
                for k in strikes for side in ("CALL", "PUT")}
    requested = {float(k) for k in strikes}
    codes = set(expected.values())
    seen = set()
    for row in rows:
        strike = number(row.get("strike_price"))
        if strike not in requested and row.get("code") not in codes:
            continue
        if row.get("suspension") is not False:
            raise SnapshotError("suspended_or_unknown")
        if row.get("option_standard_type") != "STANDARD":
            raise SnapshotError("nonstandard_or_unknown")
        key = strike, row.get("option_type")
        if (row.get("stock_type") != "DRVT" or row.get("stock_owner") != owner
                or row.get("strike_time") != expiry or key not in expected
                or row.get("code") != expected[key]):
            raise SnapshotError("contract_mismatch")
        if key in seen:
            raise SnapshotError("duplicate_contract")
        seen.add(key)
    if seen != expected.keys():
        raise SnapshotError("missing_contract")
    return {code: key for key, code in expected.items()}


def quote(row, symbol, expiry, strike, side):
    if (row.get("option_valid") is not True or row.get("option_type") != side
            or number(row.get("option_strike_price")) != strike
            or row.get("stock_owner", "US." + symbol) != "US." + symbol
            or row.get("strike_time", expiry) != expiry):
        raise SnapshotError("contract_mismatch")
    if number(row.get("option_contract_size")) != 100:
        raise SnapshotError("nonstandard_or_unknown")
    iv = number(row.get("option_implied_volatility"))
    return dict(symbol=symbol, expiry=expiry, kind=side.lower(), strike=strike,
                multiplier=100, bid=number(row.get("bid_price")), ask=number(row.get("ask_price")),
                bid_size=size(row.get("bid_vol")), ask_size=size(row.get("ask_vol")),
                iv=iv / 100 if iv else None, stamp=stamp(row.get("update_time")), code=row["code"])


def snapshot(context, symbol, expiry, strikes):
    owner = "US." + symbol
    ret, frame = context.get_option_chain(owner, start=expiry, end=expiry)
    if ret != 0:
        raise SnapshotError("chain_unavailable")
    selected = contracts(frame.to_dict("records"), owner, expiry, strikes)
    ret, frame = context.get_market_snapshot([owner, *selected])
    if ret != 0:
        raise SnapshotError("snapshot_unavailable")
    rows = {}
    for row in frame.to_dict("records"):
        code = row.get("code")
        if code in rows or (code != owner and code not in selected):
            raise SnapshotError("unexpected_or_duplicate_snapshot")
        if row.get("suspension", False) is not False:
            raise SnapshotError("suspended_or_unknown")
        rows[code] = row
    if len(rows) != len(selected) + 1:
        raise SnapshotError("missing_snapshot")
    stock = rows[owner]
    spot = number(stock.get("last_price"))
    if not spot or stock.get("option_valid", False) is not False:
        raise SnapshotError("invalid_underlying")
    return dict(source="futu_snapshot", access="private", symbol=symbol, currency="USD",
                spot=spot, spot_time=stamp(stock.get("update_time")),
                quotes=[quote(rows[code], symbol, expiry, *key) for code, key in selected.items()])


def main():
    try:
        args = request(sys.argv[1:])
    except SnapshotError as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2

    # CLI process only. Silence SDK output from import through interpreter shutdown,
    # including native writes and late callbacks. Keep separate descriptors for JSON.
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
                with closing(OpenQuoteContext(host="127.0.0.1", port=11111)) as context:
                    result = snapshot(context, *args)
            print(json.dumps(result, allow_nan=False), file=out)
            return 0
        except SnapshotError as exc:
            print(json.dumps({"error": str(exc)}), file=err)
        except Exception:
            print(json.dumps({"error": "provider_error"}), file=err)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
