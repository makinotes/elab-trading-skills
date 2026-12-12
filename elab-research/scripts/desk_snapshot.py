"""Exact US option books for the local desk. Only snapshot=None requests OpenD."""
from contextlib import closing
from datetime import datetime
from decimal import Decimal
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from call_chain import records
from option_snapshot import SnapshotError, number, quote, stamp

_PROVIDER_ERRORS = ("sdk_unavailable", "chain_unavailable", "snapshot_unavailable",
                    "missing_snapshot", "instrument_mismatch", "duplicate_contract",
                    "missing_quote", "expired", "invalid_snapshot")


def _code(symbol, kind, expiry, strike):
    suffix = expiry[2:].replace("-", "")
    return f"US.{symbol}{suffix}{kind[0].upper()}{int(Decimal(str(strike)) * 1000)}"


def _request(symbol, legs):
    import strategy_refresh as sr

    try:
        if (not re.fullmatch("[A-Z]{1,6}", symbol)
                or not isinstance(legs, list) or not 1 <= len(legs) <= 4):
            raise ValueError
        clean = []
        for leg in legs:
            if not isinstance(leg, (list, tuple)):
                raise ValueError
            kind, expiry, strike = leg
            cents = sr.engine.money(strike)
            if (kind not in ("call", "put") or not cents
                    or not sr._trading_day(sr.engine.iso_day(expiry))):
                raise ValueError
            clean.append((kind, expiry, cents / 100))
        if len({_code(symbol, *leg) for leg in clean}) != len(clean):
            raise ValueError
        return clean
    except (TypeError, ValueError, ArithmeticError):
        raise sr.RefreshError("invalid_spec") from None


def _expired(legs, now):
    import strategy_refresh as sr

    first = sr.engine.iso_day(min(exp for _, exp, _ in legs))
    return now.date() > first or (now.date() == first and now.time() >= sr._close(first))


def _snapshot(context, symbol, legs):
    """Check standard contracts before requesting one price batch, even across expiries."""
    owner = "US." + symbol
    expected = {_code(symbol, *leg): leg for leg in legs}
    seen = set()
    for expiry in dict.fromkeys(exp for _, exp, _ in legs):
        response = context.get_option_chain(owner, start=expiry, end=expiry)
        for row in records(response, "chain_unavailable"):
            code = row.get("code")
            key = (row.get("option_type"), number(row.get("strike_price")))
            if code not in expected and not any(
                    exp == expiry and key == (kind.upper(), strike) for kind, exp, strike in legs):
                continue
            if (code not in expected or row.get("stock_owner") != owner
                    or row.get("stock_type") != "DRVT" or row.get("strike_time") != expiry
                    or row.get("option_standard_type") != "STANDARD" or row.get("suspension") is not False):
                raise SnapshotError("instrument_mismatch")
            kind, exp, strike = expected[code]
            if exp != expiry or key != (kind.upper(), strike):
                raise SnapshotError("instrument_mismatch")
            if code in seen:
                raise SnapshotError("duplicate_contract")
            seen.add(code)
    if seen != expected.keys():
        raise SnapshotError("missing_quote")

    codes = [owner, *expected]
    rows = {}
    for row in records(context.get_market_snapshot(codes), "snapshot_unavailable"):
        code = row.get("code")
        if code not in codes or row.get("suspension") is not False:
            raise SnapshotError("instrument_mismatch")
        if code in rows:
            raise SnapshotError("duplicate_contract")
        rows[code] = row
    if len(rows) != len(codes):
        raise SnapshotError("missing_snapshot")
    stock = rows[owner]
    spot = number(stock.get("last_price"))
    if not spot or stock.get("option_valid", False) is not False:
        raise SnapshotError("invalid_snapshot")
    prices = []
    for code, (kind, expiry, strike) in expected.items():
        row = rows[code]
        if row.get("option_standard_type", "STANDARD") != "STANDARD":
            raise SnapshotError("instrument_mismatch")
        prices.append(quote(row, symbol, expiry, strike, kind.upper()))
    return dict(symbol=symbol, currency="USD", source="futu_snapshot", access="private",
                spot=spot, spot_time=stamp(stock.get("update_time")), quotes=prices)


def _worker():
    # Only the isolated child changes HOME or descriptors. Native SDK output and
    # late callbacks must never reach the desk, including during shutdown.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "elab-model/scripts"))
    with os.fdopen(os.dup(1), "w") as out:
        with open(os.devnull, "w") as sink:
            os.dup2(sink.fileno(), 1)
            os.dup2(sink.fileno(), 2)
        logging.disable(sys.maxsize)
        try:
            import strategy_refresh as sr
            symbol, legs = json.load(sys.stdin)
            legs = _request(symbol, legs)
            if _expired(legs, sr._now()):
                raise SnapshotError("expired")
            with TemporaryDirectory() as home:
                os.environ["HOME"] = home
                try:
                    from futu import OpenQuoteContext
                except ImportError:
                    raise SnapshotError("sdk_unavailable") from None
                with closing(OpenQuoteContext(host="127.0.0.1", port=11111)) as context:
                    result = _snapshot(context, symbol, legs)
            print(json.dumps(result, allow_nan=False), file=out)
            return 0
        except SnapshotError as exc:
            code = {"contract_mismatch": "instrument_mismatch",
                    "nonstandard_or_unknown": "instrument_mismatch",
                    "invalid_timestamp": "invalid_snapshot"}.get(str(exc), str(exc))
            print(code if code in _PROVIDER_ERRORS else "provider_error", file=out)
        except Exception:
            print("provider_error", file=out)
        return 1


def _fetch(symbol, legs):
    run = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), "--futu"],
                         input=json.dumps([symbol, legs]), capture_output=True, text=True, timeout=120)
    if run.returncode:
        code = run.stdout.strip()
        raise SnapshotError(code if code in _PROVIDER_ERRORS else "provider_error")
    return json.loads(run.stdout)


def _timestamp(value, engine):
    # Python 3.9 otherwise normalizes offsets like -04:60 and rejects 1-2 or
    # 4-5 fractional digits. Keep the same ISO precision across runtimes.
    match = re.fullmatch(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,6}))?"
                         r"(Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)", value, re.ASCII)
    if not match:
        raise ValueError
    base, fraction, zone = match.groups()
    return engine.when(base + "." + (fraction or "").ljust(6, "0") + zone)


def _book(symbol, legs, snap, now, manual):
    import strategy_refresh as sr

    check, engine = sr._require, sr.engine
    engine.fields(snap, "symbol currency source access spot spot_time quotes", "excluded_contracts")
    check(snap["symbol"] == symbol and snap["currency"] == "USD", "instrument_mismatch")
    source, access = snap["source"], snap["access"]
    check(source in ("synthetic", "manual", "futu_snapshot")
          and access in ("private", "member", "public"))
    check((manual or source == "futu_snapshot") and (source != "futu_snapshot" or access == "private"))
    skipped = snap.get("excluded_contracts", 0)
    check(type(skipped) is int and skipped >= 0)
    check(engine.money(snap["spot"]) > 0)
    spot_time = _timestamp(snap["spot_time"], engine)
    day = spot_time.date()
    check(spot_time <= now and sr._trading_day(day) and all(day.isoformat() <= exp for _, exp, _ in legs))
    freshness = sr._freshness(day, now)
    check(manual or freshness != "historical", "stale_snapshot")

    rows = {}
    check(isinstance(snap["quotes"], list) and len(snap["quotes"]) <= 30000)
    for row in snap["quotes"]:
        check(isinstance(row, dict))
        check(all(k in row for k in ("bid_size", "ask_size")), "insufficient_depth")
        check(all(k in row for k in ("bid", "ask", "stamp")), "missing_quote")
        engine.fields(row, "symbol expiry kind strike multiplier bid ask bid_size ask_size stamp", "iv code")
        check(row["symbol"] == symbol and type(row["multiplier"]) is int
              and row["multiplier"] == 100, "instrument_mismatch")
        kind, expiry = row["kind"], row["expiry"]
        strike = engine.money(row["strike"]) / 100
        check(kind in ("call", "put") and strike > 0 and sr._trading_day(engine.iso_day(expiry)))
        key = kind, expiry, strike
        if "code" in row:
            check(row["code"] == _code(symbol, *key), "instrument_mismatch")
        check(key not in rows, "duplicate_contract")
        rows[key] = row

    quotes, times = [], [spot_time]
    for key in legs:
        check(key in rows, "missing_quote")
        row = rows[key]
        check(row["stamp"] is not None, "missing_quote")
        ts = _timestamp(row["stamp"], engine)
        status = engine.screen_row(dict(row, stamp=ts.isoformat()), day.isoformat(), now)
        if isinstance(status, str):
            raise sr.RefreshError({"otherday": "stale_snapshot", "cross": "crossed_market",
                                   "null": "missing_quote", "depth": "insufficient_depth"}
                                  .get(status, "invalid_snapshot"))
        times.append(ts)
        kind, expiry, strike = key
        quotes.append(dict(kind=kind, expiry=expiry, strike=strike, bid=row["bid"], ask=row["ask"],
                           bid_size=row["bid_size"], ask_size=row["ask_size"],
                           stamp=ts.isoformat(), iv=row.get("iv")))
    oldest, newest = min(times).timestamp(), max(times).timestamp()
    return dict(spot=snap["spot"], spot_time=spot_time.isoformat(), as_of=day.isoformat(),
                provider="manual" if manual else "futu", source=source, access=access,
                age_seconds=round(now.timestamp() - oldest, 3), skew_seconds=round(newest - oldest, 3),
                freshness=freshness, expired=_expired(legs, now), quotes=quotes)


def read_book(symbol, legs, snapshot, now):
    """Return ordered (kind, expiry, strike) reference quotes. Never retry an upload remotely."""
    import strategy_refresh as sr

    legs = _request(symbol, legs)
    sr._require(isinstance(now, datetime) and now.utcoffset() is not None, "invalid_spec")
    now = now.astimezone(sr.engine.MARKET)
    manual = snapshot is not None
    if not manual:
        sr._require(not _expired(legs, now), "expired")
        try:
            snapshot = _fetch(symbol, legs)
        except SnapshotError as exc:
            raise sr.RefreshError(str(exc) if str(exc) in _PROVIDER_ERRORS else "provider_error") from None
        except Exception:
            raise sr.RefreshError("provider_error") from None
        now = sr._now()
        sr._require(not _expired(legs, now), "expired")
    try:
        return _book(symbol, legs, snapshot, now, manual)
    except sr.RefreshError:
        raise
    except (ValueError, TypeError, KeyError, ArithmeticError, IndexError, RecursionError):
        raise sr.RefreshError("invalid_snapshot") from None


if __name__ == "__main__":
    raise SystemExit(_worker() if sys.argv[1:] == ["--futu"] else 2)
