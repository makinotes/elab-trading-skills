#!/usr/bin/env python3
"""Select dated US market observations for option scenarios. No contract quotes."""
from datetime import date, datetime, timedelta, timezone
import json
import math
import re
import sys

import edgelab_api as api

TYPES = {"trading_close": ("trading_news", "us"), "options_radar": ("options", "us"),
         "fear_card": ("fear", "mixed")}
BUSINESS_ZONE = timezone(timedelta(hours=8))


def valid_symbol(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Z][A-Z0-9.-]{0,20}", value) is not None


def scalar(value, low=0, high=math.inf):
    if type(value) in (int, float) and math.isfinite(value) and low <= value <= high:
        return value
    return None


def ticker(rows, symbol):
    row = rows.get(symbol) or {}
    if row.get("symbol", symbol) != symbol:
        raise ValueError
    return row


def generation_time(value):
    # ISO offsets with invalid minutes can be silently normalized by fromisoformat.
    # Normalize fractional seconds for Python versions before 3.11.
    match = re.fullmatch(r"(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2})(?::(\d{2})(?:\.(\d{1,6}))?)?"
                         r"(Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)", value, re.ASCII)
    if not match:
        raise ValueError
    minute, second, fraction, zone = match.groups()
    return datetime.fromisoformat(minute + ":" + (second or "00") + "." +
                                  (fraction or "").ljust(6, "0") + zone.replace("Z", "+00:00"))


def fields(name, body, symbol, day):
    if name == "trading_close":
        if body["session"] != "close":
            raise ValueError
        row = ticker(body["prices"], symbol)
        price = scalar(row.get("price")) or None
        prev = scalar(row.get("prev_close")) or None
        return dict(price_usd=price, prev_close_usd=prev,
                    change_fraction=price/prev-1 if price and prev else None)
    if name == "options_radar":
        quote = ticker(body["yf_chains"], symbol)
        macro = body.get("macro_anchor") or {}
        vday = macro.get("vix_as_of")
        if vday is not None:
            observed = date.fromisoformat(vday)
            if observed.isoformat() != vday or observed > day:
                raise ValueError
        return dict(atm_iv_decimal=scalar(quote.get("atm_iv")) or None,
                    vix_as_of=vday, vix_points=scalar(macro.get("vix_price")) if vday else None)
    hits = [r for r in body["tickers_us"] if r.get("symbol") == symbol]
    if len(hits) != 1:
        raise ValueError
    row = hits[0]
    days = scalar(row.get("days_to_earnings"))
    return dict(drawdown_pct=scalar(row.get("drawdown"), -100, 0),
                iv_rank_0_100=scalar(row.get("iv_rank"), 0, 100),
                earnings_days=int(days) if days is not None and int(days) == days else None)


def project(data, name, symbol, day):
    rows = data["entries"]
    if not isinstance(rows, list) or len(rows) != 1 or type(data["count"]) is not int or data["count"] != 1:
        raise ValueError
    entry = rows[0]
    if (entry["radar_id"] != name or entry["date"] != day.isoformat()
            or entry["as_of_date"] != day.isoformat() or entry["status"] != "ok"
            or (entry["kind"], entry["market"]) != TYPES[name]):
        raise ValueError
    stamp = generation_time(entry["generated_at"])
    if stamp.utcoffset() is None or stamp.astimezone(BUSINESS_ZONE).date() > day:
        raise ValueError
    values = fields(name, entry["payload"], symbol, day)
    return dict(generated_at=stamp.isoformat(), values=values,
                missing=[k for k, v in values.items() if v is None])


def snapshot(symbol, day, fetch=api.fetch):
    if not valid_symbol(symbol):
        raise ValueError
    available = {r["id"] for r in fetch("radars")["data"]["radars"]}
    result, errors = {}, {}
    for name in TYPES:
        if name not in available:
            errors[name] = "not_listed"
            continue
        try:
            data = fetch("signals", dataset=name, date=day.isoformat(), limit=2)["data"]
            result[name] = project(data, name, symbol, day)
        except api.ClientError as exc:
            if exc.code != "not_ready":
                raise
            errors[name] = exc.code
        except (AttributeError, ValueError, TypeError, LookupError, ArithmeticError):
            errors[name] = "missing_or_inconsistent_snapshot"
    return dict(provider="EdgeLab", access="member", symbol=symbol, as_of=day.isoformat(),
                currency="USD", datasets=result, gaps=errors, contract_quotes=False,
                note="北京时间业务日快照，各源生成时点可能不同。price 不是保证的收盘成交价。")


def main():
    parser = api.SafeArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--date", required=True)
    try:
        args = parser.parse_args()
        day = date.fromisoformat(args.date)
        if day.isoformat() != args.date or day > datetime.now(BUSINESS_ZONE).date():
            raise ValueError
        result = snapshot(args.symbol, day)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return 0 if result["datasets"] else 1
    except api.ClientError as exc:
        print(json.dumps(exc.as_json()), file=sys.stderr)
        return 1
    except Exception:
        print("Invalid request or unsupported market snapshot.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
