#!/usr/bin/env python3
"""Offline, same-session B01 reference screen. Accept JSON on stdin; never place orders."""
import argparse
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from fractions import Fraction
from itertools import combinations
import json
import math
from pathlib import Path
import re
import sys

from quote_study import MARKET, Gap, check, instant
from realized_history import summarize
from strategy_replay import archive, iso_day


def fields(data, required, optional=""):
    check(isinstance(data, dict) and set(required.split()) <= data.keys()
          and data.keys() <= set((required + " " + optional).split()), "invalid_fields")


def money(x):
    """Integer cents. Do not silently round broken prices into qualifying trades."""
    check(type(x) in (int, float) and 0 <= x <= 1_000_000, "invalid_amount")
    z = Decimal(str(x)) * 100
    check(z == int(z), "subcent_amount")
    return int(z)


def rounded(x, digits=2):
    return float(Decimal(str(x)).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP))


def source(value):
    check(isinstance(value, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9._-]{0,39}", value),
          "invalid_source_label")
    return value


def when(value):
    check(isinstance(value, str) and re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})", value),
        "invalid_timestamp")
    return instant(value)


def calendar(cfg):
    asof, first, last, begin, end = (iso_day(cfg[k]) for k in
        ("as_of", "entry_start", "entry_end", "expiry_start", "expiry_end"))
    check(asof <= first <= last <= end and first <= begin <= end
          and (end - first).days <= 1095, "invalid_dates")
    holidays = cfg["holidays"]
    check(isinstance(holidays, list) and len(set(holidays)) == len(holidays),
          "invalid_holidays")
    closed = set(map(iso_day, holidays))
    check(asof.weekday() < 5 and asof not in closed, "nontrading_snapshot_day")
    index, entries = {}, []
    for day in (first + timedelta(days=i) for i in range((end - first).days + 1)):
        if day.weekday() < 5 and day not in closed:
            index[day.isoformat()] = len(index)
            if day <= last:
                entries.append(day.isoformat())
    check(entries, "no_entry_sessions")
    return entries, index


def series(value, symbol, asof, root, basis="close"):
    if isinstance(value, dict):
        fields(value, "file")
        check(root is not None, "explicit_state_root_required")
        entries = archive(root, value["file"], symbol, basis).items()
    else:
        check(isinstance(value, list) and len(value) <= 50000, "invalid_history")
        entries = value
    out, last = {}, None
    for row in entries:
        check(isinstance(row, (list, tuple)) and len(row) == 2, "invalid_history")
        day, price = row
        iso_day(day)
        check((last is None or day > last) and day <= asof, "history_dates")
        check(type(price) in (int, float, Fraction) and math.isfinite(price)
              and price > 0, "history_price")
        out[day] = float(price)
        last = day
    return out


def history(data, name, asof, root, near, far):
    if data is None:
        return dict(past=[], first=None, last=None, hv=[None, None], reg=[],
                    history_source=None, basis=None)
    fields(data, "source basis", "symbol currency closes file")
    check(data.get("symbol", name) == name and data.get("currency", "USD") == "USD",
          "history_instrument_mismatch")
    check(("file" in data) != ("closes" in data) and data["basis"] in ("close", "adj_close"),
          "invalid_history")
    value = {"file": data["file"]} if "file" in data else data["closes"]
    prices = series(value, name, asof, root, data["basis"])
    check(prices, "empty_history")
    days, closes = list(prices), list(prices.values())
    measures = summarize(days, closes, [20, 60])["windows"]
    reg = [-2 if d not in near or d not in far else (near[d] > far[d]) - (near[d] < far[d])
           for d in days]
    return dict(first=days[0], last=days[-1], past=closes, reg=reg, basis=data["basis"],
                history_source=source(data["source"]),
                hv=[rounded(r["hv"] * 100) if r["hv"] is not None else None for r in measures])


def screen_row(row, asof, at):
    ts = when(row["stamp"])
    if ts.date().isoformat() != asof:
        return "otherday"
    if ts > at:
        return "invalid"
    if row["bid"] is None or row["ask"] is None:
        return "null"
    bid, ask = money(row["bid"]), money(row["ask"])
    if not bid or not ask:
        return "null"
    if bid > ask:
        return "cross"
    sizes = row["bid_size"], row["ask_size"]
    if not all(type(v) is int and 1 <= v <= 2**53 - 1 for v in sizes):
        return "depth"
    vol = row.get("iv")
    if vol is not None:
        check(type(vol) in (float, int) and math.isfinite(vol) and vol > 0, "invalid_iv")
        vol = rounded(Decimal(str(vol)) * 100)
    return [bid, ask, *sizes, ts.time().isoformat(), vol]


def instrument(snap, cfg, result, at):
    fields(snap, "symbol currency source access spot spot_time quotes", "excluded_contracts")
    name, asof = snap["symbol"], cfg["as_of"]
    check(isinstance(name, str) and re.fullmatch("[A-Z]{1,6}", name)
          and snap["currency"] == "USD" and snap["access"] in ("private", "public", "member"),
          "invalid_instrument")
    spot, stamp = money(snap["spot"]), when(snap["spot_time"])
    check(spot and stamp.date().isoformat() == asof and stamp <= at, "wrong_spot_time_or_price")
    quotes = snap["quotes"]
    check(isinstance(quotes, list) and len(quotes) <= 30000, "invalid_quotes")
    excluded = snap.get("excluded_contracts", 0)
    check(type(excluded) is int and excluded >= 0, "invalid_exclusions")
    cut = dict(otherday=0, null=0, cross=0, depth=0, invalid=excluded)
    chains, seen = {}, set()
    for row in quotes:
        fields(row, "symbol expiry kind strike multiplier bid ask bid_size ask_size stamp",
               "iv code")
        exp = row["expiry"]
        if (row["symbol"] != name or row["kind"] != "call" or row["multiplier"] != 100
                or exp not in result["h"] or not cfg["expiry_start"] <= exp <= cfg["expiry_end"]):
            cut["invalid"] += 1
            continue
        book = chains.setdefault(exp, [])
        try:
            k = money(row["strike"])
            check(k, "zero_strike")
            if "code" in row:
                code = f"US.{name}{iso_day(exp):%y%m%d}C{k * 10}"
                check(row["code"] == code, "contract_mismatch")
        except (ValueError, TypeError, ArithmeticError):
            cut["invalid"] += 1
            continue
        check((exp, k) not in seen, "duplicate_contract")
        seen.add((exp, k))
        try:
            quote = screen_row(row, asof, at)
        except (ValueError, TypeError, ArithmeticError):
            quote = "invalid"
        if isinstance(quote, str):
            cut[quote] += 1
        else:
            book.append([k, *quote])
    fees, budget = money(result["fees"] or 0), money(result["budget"])
    counts = {}
    for exp, rows in sorted(chains.items()):
        rows.sort()
        check(len(rows) <= 2500, "too_many_strikes")
        # Cents/share are also USD/group for a 100-share multiplier.
        counts[exp] = sum(1 for a, b in combinations(rows, 2)
                          if 0 < (net := a[2] - b[1]) and net * 100 + fees <= budget
                          and net * 100 + fees < (b[0] - a[0]) * 100)
    return dict(price=spot, time=stamp.time().isoformat(), chains=dict(sorted(chains.items())),
                total=len(quotes) + excluded, cut=cut, n=counts, b=None, examples=[],
                source=source(snap["source"]), access=snap["access"])


def windows(d, horizon, lower, upper, be):
    """Compare exact return ratios, grouping on the start day only."""
    if horizon <= 0 or horizon >= len(d["past"]):
        return None
    labels = {-2: "missing", -1: "lower", 0: "equal", 1: "higher"}
    counts = {key: [0, 0, 0, 0] for key in ("all", *labels.values())}
    close = [Fraction(str(v)) for v in d["past"]]
    for i, end in enumerate(close[horizon:]):
        price = d["price"] * end / close[i]
        for key in ("all", labels[d["reg"][i]]):
            z = counts[key]
            z[0] += 1
            z[1] += price <= lower
            z[2] += price > be
            z[3] += price >= upper
    return counts


def example(req, d, result):
    entry, exp = req["entry"], req["expiry"]
    check(entry in result["entries"] and exp in result["h"]
          and entry <= exp and result["expiry_start"] <= exp <= result["expiry_end"],
          "invalid_example_dates")
    check(isinstance(req["strikes"], list) and len(req["strikes"]) == 2, "invalid_strikes")
    low, high = map(money, req["strikes"])
    check(0 < low < high, "invalid_strikes")
    row = dict(entry=entry, expiry=exp, strikes=req["strikes"], reason=None)
    book = {r[0]: r for r in d["chains"].get(exp, [])}
    if low not in book or high not in book:
        return dict(row, reason="quote_unavailable")
    a, b = book[low], book[high]
    net, width = a[2] - b[1], high - low
    loss = Decimal(net) + Decimal(str(result["fees"] or 0))
    if net <= 0:
        return dict(row, reason="invalid_debit")
    if loss >= width:
        return dict(row, reason="no_profit")
    horizon = result["h"][exp] - result["h"][entry]
    budget = Decimal(str(result["budget"]))
    be = low + loss
    scenarios = []
    for shock in result["shocks"]:
        # Keep full precision until total P/L is rounded to whole cents.
        s = d["price"] * (1 + Decimal(str(shock)) / 100)
        pnl = min(max(s - low, 0), width) - loss
        scenarios.append(dict(shock=shock, spot=float(s / 100), pl=rounded(pnl)))
    return dict(row, debit=net / 100, loss=float(loss), profit=float(width - loss),
                be=float(be / 100), need=rounded((be / d["price"] - 1) * 100),
                left=float(budget - loss), within_budget=loss <= budget,
                vs_mid=(a[2] - a[1] + b[2] - b[1]) / 2, scenarios=scenarios, horizon=horizon,
                history=windows(d, horizon, low, high, Fraction(be)))


def calculate(cfg, root=None):
    fields(cfg, "as_of entry_start entry_end expiry_start expiry_end holidays budget contracts snapshots",
           "fees examples shocks history vix vix3m at")
    entries, h = calendar(cfg)
    now = datetime.now(MARKET)
    at = when(cfg["at"]) if "at" in cfg else now
    asof = cfg["as_of"]
    check(at <= now and asof <= at.date().isoformat()
          and ("at" not in cfg or at.date().isoformat() == asof), "invalid_cutoff")
    check(type(cfg["contracts"]) is int and cfg["contracts"] == 1 and money(cfg["budget"]),
          "expected_one_spread_and_positive_budget")
    if cfg.get("fees") is not None:
        money(cfg["fees"])
    shocks = cfg.get("shocks", [])
    check(isinstance(shocks, list) and len(shocks) <= 100 and len(set(shocks)) == len(shocks),
          "invalid_shocks")
    for shock in shocks:
        check(type(shock) in (float, int) and -100 <= shock <= 1000, "invalid_shocks")
        money(abs(shock))
    check(("vix" in cfg) == ("vix3m" in cfg), "incomplete_volatility_pair")
    near, far = (series(cfg.get(k, []), k.upper(), asof, root) for k in ("vix", "vix3m"))
    result = dict(version=1, id="B01", mode="reference", as_of=asof, currency="USD",
                  entries=entries, h=h, holidays=cfg["holidays"], contracts=1,
                  budget=cfg["budget"], fees=cfg.get("fees"), shocks=shocks,
                  expiry_start=cfg["expiry_start"], expiry_end=cfg["expiry_end"],
                  vix=near.get(asof), v3=far.get(asof), symbols={})
    hist = cfg.get("history", {})
    check(isinstance(hist, dict), "invalid_history")
    check(isinstance(cfg["snapshots"], list) and 1 <= len(cfg["snapshots"]) <= 20,
          "invalid_snapshots")
    for snap in cfg["snapshots"]:
        d = instrument(snap, cfg, result, at)
        name = snap["symbol"]
        check(name not in result["symbols"], "duplicate_instrument")
        d.update(history(hist.get(name), name, asof, root, near, far))
        result["symbols"][name] = d
    check(hist.keys() <= result["symbols"].keys(), "history_instrument_mismatch")
    examples = cfg.get("examples", [])
    check(isinstance(examples, list) and len(examples) <= 100, "invalid_examples")
    for req in examples:
        fields(req, "symbol strikes expiry entry")
        check(req["symbol"] in result["symbols"], "unknown_instrument")
        d = result["symbols"][req["symbol"]]
        row = example(req, d, result)
        check(row not in d["examples"], "duplicate_example")
        d["examples"].append(row)
        if row["reason"] is None and d["b"] is None:
            d["b"] = money(req["strikes"][0])
    return result


def unique(pairs):
    out = {}
    for k, v in pairs:
        check(k not in out, "duplicate_field")
        out[k] = v
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--state-root", type=Path, help="for explicitly named local series only")
    args = parser.parse_args()
    try:
        def invalid(_):
            raise Gap("invalid_number")
        cfg = json.load(sys.stdin, object_pairs_hook=unique, parse_constant=invalid)
        print(json.dumps(calculate(cfg, args.state_root), ensure_ascii=False, allow_nan=False))
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError, RecursionError) as exc:
        code = str(exc) if isinstance(exc, Gap) else "invalid_input"
        print(json.dumps({"error": code}), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
