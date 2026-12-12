"""Revalue fixed strategy definitions from one local OpenD response or one supplied snapshot.

No order interface, file writes, or user-provided calculations.
Historical uploads are explicitly labelled. A refresh never rolls a leg.
"""
from datetime import date, datetime, time, timedelta
import csv
import re
import sys
import unicodedata

import bull_call as engine
import bull_call_run
import desk_history


class RefreshError(ValueError):
    """Safe error code for a local application, never an SDK response or raw input."""


def _require(ok, code="invalid_snapshot"):
    if not ok:
        raise RefreshError(code)


def _now():
    return datetime.now(engine.MARKET)


def _observed(d):
    return d + timedelta(days={5: -1, 6: 1}.get(d.weekday(), 0))


def _good_friday(year):
    # Gregorian Easter computus, minus two days.
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19*a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2*e + 2*i - h - k) % 7
    m = (a + 11*h + 22*l) // 451
    month, offset = divmod(h + l - 7*m + 114, 31)
    return date(year, month, offset + 1) - timedelta(days=2)


def _holidays(year):
    """Regular US equity closures. Exceptional halts are not inferred from prices."""
    def nth(month, weekday, n):
        start = date(year, month, 1)
        return start + timedelta(days=(weekday - start.weekday()) % 7 + (n - 1) * 7)

    may_end = date(year, 5, 31)
    days = {_observed(date(year, 1, 1)), nth(1, 0, 3), nth(2, 0, 3), _good_friday(year),
            may_end - timedelta(days=may_end.weekday()), _observed(date(year, 7, 4)),
            nth(9, 0, 1), nth(11, 3, 4), _observed(date(year, 12, 25))}
    if year >= 2022:
        days.add(_observed(date(year, 6, 19)))
    if year == 2025:
        days.add(date(year, 1, 9))
    # No prior-year US equities closure for a Saturday New Year's Day.
    return {d for d in days if d.year == year}


def _trading_day(d):
    return d.weekday() < 5 and d not in _holidays(d.year)


def _close(d):
    shortened = ((d.month, d.day) in ((7, 3), (12, 24)) or
                 (d.month == 11 and d.weekday() == 4 and 23 <= d.day <= 29))
    return time(13) if shortened else time(16)


def _freshness(day, now):
    today = now.date()
    if day == today:
        return "same_day"
    if _trading_day(today) and now.time() >= time(9, 30):
        return "historical"
    previous = today - timedelta(days=1)
    while not _trading_day(previous):
        previous -= timedelta(days=1)
    return "previous_close" if day == previous else "historical"


def _model(key):
    if key in ("A04", "A05", "A06", "B02", "C06"):
        import income_refresh
        return income_refresh
    if key in ("C11", "C12", "F03"):
        import horizon_refresh
        return horizon_refresh
    raise RefreshError("invalid_spec")


def validate(spec):
    """Normalize an untrusted strategy definition without selecting or changing contracts."""
    try:
        _require(isinstance(spec, dict), "invalid_spec")
        key = spec.get("strategy", "B01")
        if key == "B01":
            engine.fields(spec, "name symbol expiry strikes budget fees shocks", "strategy")
        name = spec["name"]
        _require(isinstance(name, str) and name.strip() and len(name) <= 80
                 and all(not unicodedata.category(c).startswith("C") for c in name)
                 and not any(c in name for c in "<>"), "invalid_spec")
        if key == "F02":
            return desk_history.validate(dict(spec, name=name.strip()))
        symbol = spec["symbol"]
        _require(isinstance(symbol, str) and re.fullmatch("[A-Z]{1,6}", symbol),
                 "invalid_spec")
        _require(symbol not in {"SPX", "SPXW", "XSP", "NDX", "NDXP", "XND", "VIX", "VIXW",
                                "RUT", "RUTW", "DJX", "OEX", "XEO"}, "invalid_spec")
        expiry = engine.iso_day(spec["expiry"])
        _require(_trading_day(expiry), "invalid_spec")
        strikes, shocks = spec["strikes"], spec["shocks"]
        _require(isinstance(strikes, list) and 1 <= len(strikes) <= 4, "invalid_spec")
        prices = [engine.money(k) / 100 for k in strikes]
        budget = engine.money(spec["budget"])
        _require(all(prices) and budget > 0, "invalid_spec")
        fees = None if spec["fees"] is None else engine.money(spec["fees"]) / 100
        _require(isinstance(shocks, list) and len(shocks) <= 100
                 and len(set(shocks)) == len(shocks), "invalid_spec")
        for shift in shocks:
            _require(type(shift) in (int, float) and -100 <= shift <= 1000, "invalid_spec")
            engine.money(abs(shift))
        clean = dict(spec, name=name.strip(), strikes=prices, budget=budget / 100, fees=fees,
                     shocks=list(shocks))
        if key != "B01":
            return _model(key).validate(clean)
        _require(len(prices) == 2 and prices[0] < prices[1], "invalid_spec")
        clean.pop("strategy", None)
        return clean
    except (ValueError, KeyError, TypeError, ArithmeticError):
        raise RefreshError("invalid_spec") from None


def _fetch(spec):
    day = spec["expiry"]
    try:
        return bull_call_run.read_calls(spec["symbol"], {"expiry_start": day, "expiry_end": day})
    except Exception as exc:
        allowed = ("sdk_unavailable", "chain_unavailable", "no_standard_calls",
                   "snapshot_unavailable", "missing_snapshot")
        code = str(exc) if isinstance(exc, engine.Gap) and str(exc) in allowed else "provider_error"
        raise RefreshError(code) from None


def _legs(spec, snap, day, now):
    """Select only the two exact legs. Do not substitute a nearby expiry or strike."""
    wanted = {engine.money(k) for k in spec["strikes"]}
    selected = {}
    _require(isinstance(snap["quotes"], list) and len(snap["quotes"]) <= 30000)
    for row in snap["quotes"]:
        _require(isinstance(row, dict))
        if row.get("expiry") != spec["expiry"] or row.get("kind") != "call":
            continue
        strike = engine.money(row["strike"])
        if strike not in wanted:
            continue
        _require(row.get("symbol") == spec["symbol"] and row.get("multiplier") == 100,
                 "instrument_mismatch")
        _require(strike not in selected, "duplicate_contract")
        selected[strike] = row
    _require(wanted == selected.keys(), "missing_quote")
    clean, legs = [], []
    for side, k in zip(("buy", "sell"), sorted(wanted)):
        row = selected[k]
        _require(all(row.get(key) is not None for key in ("bid", "ask", "stamp")), "missing_quote")
        _require(all(row.get(key) is not None for key in ("bid_size", "ask_size")), "insufficient_depth")
        status = engine.screen_row(row, day, now)
        if isinstance(status, str):
            raise RefreshError({"cross": "crossed_market", "null": "missing_quote",
                                "depth": "insufficient_depth", "otherday": "stale_snapshot"}
                               .get(status, "invalid_snapshot"))
        clean.append(row)
        legs.append(dict(side=side, strike=k / 100, bid=row["bid"], ask=row["ask"],
                         bid_size=row["bid_size"], ask_size=row["ask_size"],
                         iv=row.get("iv"), stamp=engine.when(row["stamp"]).isoformat()))
    return clean, legs


def _calculate(spec, snap, manual, now):
    engine.fields(snap, "symbol currency source access spot spot_time quotes", "excluded_contracts")
    _require(snap["symbol"] == spec["symbol"] and snap["currency"] == "USD", "instrument_mismatch")
    if not manual:
        _require(snap["source"] == "futu_snapshot" and snap["access"] == "private")
    expiry = engine.iso_day(spec["expiry"])
    expired = now.date() > expiry or (now.date() == expiry and now.time() >= _close(expiry))
    _require(manual or not expired, "expired")
    stamp = engine.when(snap["spot_time"])
    asof = stamp.date()
    _require(stamp <= now and _trading_day(asof) and asof <= expiry)
    freshness = _freshness(asof, now)
    _require(manual or freshness != "historical", "stale_snapshot")
    day = asof.isoformat()
    rows, legs = _legs(spec, snap, day, now)
    closed = sorted(d.isoformat() for y in range(asof.year, expiry.year + 1)
                    for d in _holidays(y) if asof <= d <= expiry)
    cfg = dict(as_of=day, entry_start=day, entry_end=day, expiry_start=spec["expiry"],
               expiry_end=spec["expiry"], holidays=closed, budget=spec["budget"], fees=spec["fees"],
               contracts=1, snapshots=[dict(snap, quotes=rows, excluded_contracts=0)],
               examples=[dict(symbol=spec["symbol"], entry=day,
                              expiry=spec["expiry"], strikes=spec["strikes"])],
               shocks=spec["shocks"])
    result = engine.calculate(cfg)
    item = result["symbols"][spec["symbol"]]["examples"][0]
    if item["reason"] is not None:
        raise RefreshError({"invalid_debit": "invalid_debit", "no_profit": "no_profit"}
                           .get(item["reason"], "invalid_snapshot"))
    stamps = [stamp] + [engine.when(leg["stamp"]) for leg in legs]
    quote = dict(spec, as_of=day, mode="reference", provider="manual" if manual else "futu",
                 source=snap["source"], access=snap["access"], spot=snap["spot"],
                 spot_time=stamp.isoformat(), legs=legs, freshness=freshness, expired=expired,
                 age_seconds=round((now - min(stamps)).total_seconds(), 3),
                 skew_seconds=round((max(stamps) - min(stamps)).total_seconds(), 3))
    for k in ("debit", "loss", "profit", "be", "need", "left", "within_budget", "vs_mid", "scenarios"):
        quote[k] = item[k]
    return {"result": result, "quote": quote}


def _additional(spec, snapshot, feed):
    key = spec["strategy"]
    try:
        if key == "F02":
            return desk_history.regime(spec, snapshot, _now(), sys.modules[__name__], feed)
        import desk_snapshot
        model = _model(key)
        book = desk_snapshot.read_book(spec["symbol"], model.legs(spec), snapshot, _now())
        values = model.evaluate(spec, book)
        sides = values.pop("sides")
        legs = [dict(q, side=side) for q, side in zip(book.pop("quotes"), sides)]
        values["scenarios"] = [dict(shock=shift, spot=engine.rounded(book["spot"]*(1+shift/100), 6),
                                    pl=pl) for shift, pl in values["scenarios"]]
        return dict(book, strategy=key, legs=legs, **values)
    except RefreshError:
        raise
    except (ValueError, TypeError, KeyError, ArithmeticError, IndexError, csv.Error) as exc:
        safe = ("invalid_spec", "missing_iv", "invalid_debit", "no_profit", "invalid_credit",
                "insufficient_days", "missing_overlap")
        raise RefreshError(str(exc) if str(exc) in safe else "invalid_snapshot") from None


def refresh(spec, snapshot=None, *, feed=None):
    """Only an absent snapshot requests the local provider. Never retry uploads remotely."""
    spec = validate(spec)
    if feed is not None:
        _require(spec.get("strategy") == "F02" and snapshot is None)
    if "strategy" in spec:
        return {"quote": _additional(spec, snapshot, feed)}
    if snapshot is None:
        now, expiry = _now(), engine.iso_day(spec["expiry"])
        _require(now.date() < expiry or (now.date() == expiry and now.time() < _close(expiry)),
                 "expired")
        snap = _fetch(spec)
    else:
        snap = snapshot
    try:
        return _calculate(spec, snap, snapshot is not None, _now())
    except RefreshError:
        raise
    except (ValueError, TypeError, KeyError, ArithmeticError, IndexError, RecursionError):
        raise RefreshError("invalid_snapshot") from None
