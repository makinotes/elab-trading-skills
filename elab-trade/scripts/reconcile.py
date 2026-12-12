#!/usr/bin/env python3
"""Read a redacted sequence from stdin. No file access, accounts or orders."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import re
import sys


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate JSON key")
    return result


def label(value):
    require(isinstance(value, str) and re.fullmatch(r"[\w.:-]{1,64}", value),
            "expected a short local alias")
    return value


def number(value):
    require(type(value) is int and abs(value) <= 10**12, "expected integer shares")
    return value


def stamp(value):
    require(isinstance(value, str) and re.fullmatch(
        r"\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d(\.\d{1,6})?)?(Z|[+-]\d\d:[0-5]\d)", value),
        "expected a date and time with UTC offset")
    # Python 3.9 accepts only three or six fractional digits.
    value = re.sub(r"\.(\d{1,6})", lambda m: "." + m[1].ljust(6, "0"), value)
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise ValueError("invalid time") from None


def collect(events, ordered=False):
    """Apply explicit corrections in receipt order. Repeated originals stay inert."""
    seen, live, repeated, changes = {}, {}, [], []
    for event in events:
        require(isinstance(event, dict), "expected event")
        key = label(event.get("id"))
        number(event.get("qty"))
        if "was" in event:
            number(event["was"])
        if key in seen:
            require(seen[key] == event, "conflicting event ID, need explicit correction")
            repeated.append(key)
            continue
        kind = event.get("kind")
        require(kind in ("fill", "order", "cancel", "correct"), "unknown event type")
        seen[key] = event
        if kind == "correct":
            require(set(event) == {"kind", "id", "target", "was", "qty"}, "invalid correction")
            target = label(event["target"])
            prior = live.pop(target, None)
            require(prior is not None and prior["kind"] == "fill", "missing or outdated fill")
            require(number(event["was"]) == prior["qty"], "previous quantity mismatch")
            new = number(event["qty"])
            require(new * prior["qty"] > 0, "only same-side quantity corrections supported")
            # Retain the original event's place even after a later amendment.
            live[key] = dict(prior, id=key, qty=new)
            changes.append({"from": target, "to": key, "was": prior["qty"], "now": new})
            continue
        fields = {"id", "kind", "qty"}
        if not ordered:
            fields.add("time")
        if kind == "cancel" or (kind == "fill" and "order" in event):
            fields.add("order")
            label(event.get("order"))
        require(set(event) == fields, "unexpected or missing fields")
        if not ordered:
            stamp(event["time"])
        qty = number(event["qty"])
        require(qty > 0 if kind == "cancel" else qty != 0, "invalid quantity")
        live[key] = dict(event, position=len(seen))
    return live, repeated, changes


def limits(rules):
    """Only explicitly confirmed, versioned limits for this entire book."""
    require(isinstance(rules, list) and len(rules) <= 500, "invalid rules")
    active, ignored, versions = [], [], set()
    for rule in rules:
        require(isinstance(rule, dict) and set(rule) == {
            "version", "source", "confirmed", "effective", "cap"}, "invalid rule fields")
        version = label(rule["version"])
        require(version not in versions, "duplicate rule version")
        versions.add(version)
        require(rule["source"] in ("user", "ai", "draft"), "unknown rule source")
        require(number(rule["cap"]) >= 0, "invalid share cap")
        if rule["source"] != "user" or rule["confirmed"] is None:
            ignored.append(version)
            continue
        effective = stamp(rule["effective"])
        require(stamp(rule["confirmed"]) <= effective,
                "retroactive confirmation, verify original rule")
        active.append((effective, rule))
    active.sort(key=lambda pair: pair[0])
    require(len({when for when, _ in active}) == len(active), "ambiguous rule change")
    return active, ignored


def review(steps, rules, start, as_of, opening, shares, pending_buys):
    active, ignored = limits(rules)
    moments = [(start, 2, "opening", None, opening)]
    for when, rule in active:
        if when <= as_of:
            moments.append((when, 0, "rule", rule, None))
    for step in steps:
        moments.append((stamp(step["time"]), 1, "event", step["event"], step["shares"]))
    current, amount, checks, gaps = None, None, [], []
    for when, _, kind, item, qty in sorted(moments, key=lambda m: m[:2]):
        if kind == "rule":
            current = item
            if when <= start:
                continue
        else:
            amount = qty
        ref = {"type": kind, "id": item["version"] if kind == "rule" else item}
        if current is None:
            gaps.append(ref)
        else:
            checks.append(dict(ref, version=current["version"], cap=current["cap"],
                               shares=amount, excess=max(0, amount - current["cap"])))
    return {"checks": checks, "no_rule": gaps, "not_adopted": ignored,
            "future": [rule["version"] for when, rule in active if when > as_of],
            "version": current["version"] if current else None,
            "excess": max(0, shares - current["cap"]) if current else None,
            "excess_if_buys_fill": max(0, shares + pending_buys - current["cap"]) if current else None}


def replay(book):
    require(isinstance(book, dict), "expected book")
    ordered = "ordered" in book
    audit = "rules" in book
    require(not ordered or (book["ordered"] is True and not audit),
            "relative order requires explicit confirmation and cannot date a rule")
    require(set(book) - ({"rules", "as_of"} if audit else set()) == {
        "account", "symbol", "opening", "ordered" if ordered else "start", "events"}, "invalid book fields")
    account, symbol = label(book["account"]), label(book["symbol"])
    shares = number(book["opening"])
    require(shares >= 0, "only long stock supported")
    start = 0 if ordered else stamp(book["start"])
    cutoff = stamp(book.get("as_of")) if audit else None
    require(not audit or cutoff >= start, "cutoff precedes opening")
    rows = book["events"]
    require(isinstance(rows, list) and len(rows) <= 5000, "invalid event list")
    live, repeated, changes = collect(rows, ordered)
    orders, totals, steps, warnings = {}, {}, [], []

    def sequence(e):
        return e["position"] if ordered else stamp(e["time"])

    last = start
    for event in sorted(live.values(), key=sequence):
        when = sequence(event)
        require(when > last, "need distinct event times after the opening balance")
        require(not audit or when <= cutoff, "event beyond cutoff")
        last = when
        key, qty, kind = event["id"], event["qty"], event["kind"]
        if kind == "order":
            orders[key] = qty
            totals[key] = {"side": "buy" if qty > 0 else "sell", "ordered": abs(qty),
                           "filled": 0, "canceled": 0}
        elif kind == "cancel":
            order = event["order"]
            remaining = orders.get(order, 0)
            require(abs(remaining) == qty, "cancellation differs from remaining order")
            orders[order] = 0
            totals[order]["canceled"] = qty
        else:
            if "order" in event:
                order = event["order"]
                remaining = orders.get(order, 0)
                require(remaining * qty > 0 and abs(qty) <= abs(remaining),
                        "fill exceeds or contradicts open order")
                orders[order] -= qty
                totals[order]["filled"] += abs(qty)
            shares += qty
            require(shares >= 0, "negative shares, check missing opening balance or fills")
        steps.append({"event": key, "time": event.get("time"), "shares": shares})
    for key, summary in totals.items():
        summary["pending"] = abs(orders[key])
        require(summary["ordered"] == summary["filled"] + summary["canceled"] + summary["pending"],
                "order totals do not reconcile")
    pending = {k: q for k, q in orders.items() if q}
    sell = -sum(min(0, q) for q in pending.values())
    buy = sum(max(0, q) for q in pending.values())
    if sell > shares:
        warnings.append({"risk": "open_sells_exceed_shares", "excess": sell - shares})
    review_fields = {}
    if audit:
        audit_result = review(steps, book["rules"], start, cutoff, book["opening"], shares, buy)
        review_fields["rule_review"] = audit_result
        if audit_result["excess_if_buys_fill"] and buy:
            warnings.append({"risk": "possible_excess_if_buys_fill",
                             "excess": audit_result["excess_if_buys_fill"]})
    return {**review_fields, "order_totals": totals,
            "account": account, "symbol": symbol, "shares": shares, "steps": steps,
            "duplicates": repeated, "corrections": changes, "pending": pending,
            "if_only_buys_fill": shares + buy, "if_only_sells_fill": shares - sell,
            "warnings": warnings}


def reconcile(books):
    if isinstance(books, dict):
        require(set(books) == {"books", "combined_cap", "same_cutoff"}
                and books["same_cutoff"] is True and isinstance(books["books"], list),
                "need books at the same confirmed cutoff")
        cap = number(books["combined_cap"])
        require(cap >= 0, "expected nonnegative combined cap")
        records = books["books"]
        require(not any(isinstance(b, dict) and "as_of" in b for b in records),
                "review time-varying rules separately")
        results = reconcile(records)
        require(len({b["symbol"] for b in results}) == 1, "combined cap requires one symbol")
        actual = sum(b["shares"] for b in results)
        if_bought = sum(b["if_only_buys_fill"] for b in results)
        return {"books": results, "combined_cap": cap, "shares": actual,
                "headroom": cap - actual, "if_only_buys_fill": if_bought,
                "excess_if_buys_fill": max(0, if_bought - cap)}
    require(isinstance(books, list) and 0 < len(books) <= 100, "expected an array of books")
    results = [replay(book) for book in books]
    require(len({(b["account"], b["symbol"]) for b in results}) == len(results),
            "duplicate book, combine only confirmed matching records")
    return results


def main():
    try:
        data = sys.stdin.buffer.read(1048577)
        require(len(data) <= 1048576, "input too large")
        books = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
        result = reconcile(books)
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        message = str(exc) if type(exc) is ValueError and len(str(exc)) < 100 else "invalid input"
        print(json.dumps({"needs_review": message}), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
