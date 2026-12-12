"""Revalue fixed strategy definitions from one local OpenD response or one supplied snapshot.

No order interface, file writes, or user-provided calculations.
Historical uploads are explicitly labelled. A refresh never rolls a leg.
"""
from datetime import datetime, time, timedelta
import csv
import re
import sys
import unicodedata

import bull_call as engine
import bull_call_run
import desk_history
import quote_clock
from quote_clock import close as _close, holidays as _holidays, trading_day as _trading_day


class RefreshError(ValueError):
    """Safe error code for a local application, never an SDK response or raw input."""


def _require(ok, code="invalid_snapshot"):
    if not ok:
        raise RefreshError(code)


def _now():
    return datetime.now(engine.MARKET)


def _freshness(day, now):
    """Daily F02 histories only. Quote books require full timestamp validation."""
    today = now.date()
    if day == today:
        return "same_day"
    if _trading_day(today) and now.time() >= time(9, 30):
        return "historical"
    previous = today - timedelta(days=1)
    while not _trading_day(previous):
        previous -= timedelta(days=1)
    return "previous_close" if day == previous else "historical"


def _timing(spot, legs, now, manual):
    try:
        return quote_clock.assess(spot, legs, now, manual=manual)
    except quote_clock.ClockError as exc:
        raise RefreshError(str(exc)) from None


def _model(key):
    if key in ("A04", "A05", "A06", "B02", "C06"):
        import income_refresh
        return income_refresh
    if key in ("C11", "C12", "F03"):
        import horizon_refresh
        return horizon_refresh
    import expiry_refresh
    if key in expiry_refresh.SUPPORTED:
        return expiry_refresh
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
                                "RUT", "RUTW", "MRUT", "DJX", "OEX", "XEO"}, "invalid_spec")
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
    clean, legs, times = [], [], []
    for side, k in zip(("buy", "sell"), sorted(wanted)):
        row = selected[k]
        _require(all(row.get(key) is not None for key in ("bid", "ask", "stamp")), "missing_quote")
        _require(all(row.get(key) is not None for key in ("bid_size", "ask_size")), "insufficient_depth")
        ts = quote_clock.timestamp(row["stamp"])
        row = dict(row, stamp=ts.isoformat())
        status = engine.screen_row(row, day, now)
        if isinstance(status, str):
            raise RefreshError({"cross": "crossed_market", "null": "missing_quote",
                                "depth": "insufficient_depth", "otherday": "stale_snapshot"}
                               .get(status, "invalid_snapshot"))
        clean.append(row)
        times.append(ts)
        legs.append(dict(side=side, strike=k / 100, bid=row["bid"], ask=row["ask"],
                         bid_size=row["bid_size"], ask_size=row["ask_size"],
                         iv=row.get("iv"), stamp=row["stamp"]))
    return clean, legs, times


def _calculate(spec, snap, manual, now):
    engine.fields(snap, "symbol currency source access spot spot_time quotes", "excluded_contracts")
    _require(snap["symbol"] == spec["symbol"] and snap["currency"] == "USD", "instrument_mismatch")
    if not manual:
        _require(snap["source"] == "futu_snapshot" and snap["access"] == "private")
    expiry = engine.iso_day(spec["expiry"])
    expired = now.date() > expiry or (now.date() == expiry and now.time() >= _close(expiry))
    _require(manual or not expired, "expired")
    stamp = quote_clock.timestamp(snap["spot_time"])
    asof = stamp.date()
    _require(asof <= expiry)
    _timing(stamp, [], now, manual)
    day = asof.isoformat()
    rows, legs, times = _legs(spec, snap, day, now)
    timing = _timing(stamp, times, now, manual)
    closed = sorted(d.isoformat() for y in range(asof.year, expiry.year + 1)
                    for d in _holidays(y) if asof <= d <= expiry)
    cfg = dict(as_of=day, entry_start=day, entry_end=day, expiry_start=spec["expiry"],
               expiry_end=spec["expiry"], holidays=closed, budget=spec["budget"], fees=spec["fees"],
               contracts=1, snapshots=[dict(snap, spot_time=stamp.isoformat(), quotes=rows, excluded_contracts=0)],
               examples=[dict(symbol=spec["symbol"], entry=day,
                              expiry=spec["expiry"], strikes=spec["strikes"])],
               shocks=spec["shocks"])
    result = engine.calculate(cfg)
    item = result["symbols"][spec["symbol"]]["examples"][0]
    if item["reason"] is not None:
        raise RefreshError({"invalid_debit": "invalid_debit", "no_profit": "no_profit"}
                           .get(item["reason"], "invalid_snapshot"))
    quote = dict(spec, as_of=day, mode="reference", provider="manual" if manual else "futu",
                 source=snap["source"], access=snap["access"], spot=snap["spot"],
                 spot_time=stamp.isoformat(), legs=legs, expired=expired, **timing)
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
        if "quantities" in values:
            for leg, quantity in zip(legs, values.pop("quantities")):
                leg["quantity"] = quantity
        values["scenarios"] = [dict(shock=shift, spot=engine.rounded(book["spot"]*(1+shift/100), 6),
                                    pl=pl) for shift, pl in values["scenarios"]]
        return dict(book, strategy=key, legs=legs, **values)
    except RefreshError:
        raise
    except (ValueError, TypeError, KeyError, ArithmeticError, IndexError, csv.Error) as exc:
        safe = ("invalid_spec", "missing_iv", "invalid_debit", "no_profit", "invalid_credit",
                "insufficient_days", "missing_overlap", "insufficient_depth")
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
