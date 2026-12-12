#!/usr/bin/env python3
"""Map verified US option books into expiry stress or dated, matched observations."""
import argparse
from collections import Counter
from datetime import datetime, timedelta
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

from strategy_cases import STANDALONE, PATTERNS, expiry, desk
from strategy_inputs import exact, number, positive, whole, vector
from strategy_replay import iso_day, replay

MARKET = ZoneInfo("America/New_York")


class Gap(ValueError):
    """Fixed public error codes, never include a raw quote or response."""


def check(condition, code):
    if not condition:
        raise Gap(code)


def instant(value):
    ts = datetime.fromisoformat(value.replace("Z", "+00:00"))
    check(ts.utcoffset() is not None, "missing_timezone")
    return ts.astimezone(MARKET)


def case_from_book(snapshot, req, case, closing=False):
    """One group template. Derive premiums and DTE from the matching legs only."""
    exact(case, "id contracts multiplier strikes fees expiry")
    key = case["id"]
    check(key in STANDALONE, "unsupported_structure")
    owner = req["symbol"]
    check(isinstance(owner, str) and owner.strip() and snapshot["symbol"] == owner
          and req["currency"] == snapshot["currency"] == "USD", "instrument_mismatch")
    check(isinstance(snapshot["source"], str) and snapshot["source"].strip()
          and snapshot["access"] in ("private", "member", "public"), "no_source")
    at = instant(req["at"])
    end = iso_day(case["expiry"])
    dte = (end - at.date()).days
    check(dte > 0, "expired_or_same_day")
    contracts = whole(case["contracts"], "contracts")
    multiplier = whole(case["multiplier"], "multiplier")
    levels = vector(case["strikes"], "strikes")
    pattern = PATTERNS[key]
    check(len(levels) == len(pattern), "wrong_leg_count")
    positive(snapshot["spot"], "spot")
    stamps = [instant(snapshot["spot_time"])]
    legs, premiums = [], []
    spread_cost = 0
    for (kind, units), level in zip(pattern, levels):
        found = [q for q in snapshot["quotes"] if q["symbol"] == owner and q["kind"] == kind
                 and q["expiry"] == case["expiry"] and q["strike"] == level]
        check(len(found) == 1, "missing_or_duplicate_leg")
        q = found[0]
        check(positive(q["strike"], "strike") == level and q["multiplier"] == multiplier
              and type(q["multiplier"]) is not bool, "contract_mismatch")
        stamps.append(instant(q["stamp"]))
        check(q.get("bid") is not None and q.get("ask") is not None, "missing_market")
        bid, ask = number(q["bid"], "bid", 0), number(q["ask"], "ask", 0)
        check(0 < bid <= ask, "zero_or_crossed_market")
        side = "ask" if (units > 0) != closing else "bid"
        need = abs(units)*contracts
        available = q.get(side + "_size")
        check(type(available) is int and available >= need, "insufficient_or_unknown_depth")
        iv = q.get("iv")
        if iv is not None:
            positive(iv, "decimal IV")
        premiums.append(q[side])
        spread_cost += (ask-bid)*need*multiplier/2
        legs.append(dict(kind=kind, strike=level, side=side, quantity=need, displayed=available,
                         code=q.get("code"), stamp=q["stamp"], bid=bid, ask=ask, iv_decimal=iv))
    check(all(t <= at and t.date() == at.date() for t in stamps), "future_or_wrong_session")
    age = (at-min(stamps)).total_seconds()
    skew = (max(stamps)-min(stamps)).total_seconds()
    if req["mode"] == "timed":
        check(age <= number(req["max_age_seconds"], "age", 0), "stale")
        check(skew <= number(req["max_skew_seconds"], "skew", 0), "asynchronous")
    else:
        check(req["mode"] == "reference" and "max_age_seconds" not in req
              and "max_skew_seconds" not in req, "explicit_timing_required")
    params = dict(id=key, contracts=contracts, multiplier=multiplier, dte=dte, strikes=levels,
                  premiums=premiums, fees=number(case["fees"], "fees", 0))
    audit = dict(id=key, expiry=case["expiry"], at=at.isoformat(), spot_time=snapshot["spot_time"],
                 legs=legs, age_seconds=age, skew_seconds=skew,
                 cost_vs_mid=round(spread_cost, 6), mode=req["mode"])
    return params, audit


def study(req, snapshot, root=None):
    exact(req, "symbol currency at mode max_age_seconds max_skew_seconds cases history horizon "
               "start realized volatility details prices")
    check(isinstance(req["cases"], list) and req["cases"], "missing_cases")
    cases, books = [], []
    for c in req["cases"]:
        params, audit = case_from_book(snapshot, req, c)
        cases.append(params)
        books.append(audit)
    out = dict(access="private", source=snapshot["source"], symbol=req["symbol"], currency="USD",
               spot=snapshot["spot"], books=books,
               caution="买入取卖价，卖出取买价。数量只核该侧显示量，不保证同时成交。IV 未用于填价。")
    if req["mode"] == "reference":
        out["timing"] = "同日参考快照，时间可能相差数小时，不能作为同步价格或历史开仓记录。"
    if "history" in req:
        cfg = {k: req[k] for k in ("start", "horizon", "history", "details", "realized", "volatility") if k in req}
        cfg.update(symbol=req["symbol"], currency="USD", source=snapshot["source"],
                   spot=snapshot["spot"], cases=cases,
                   as_of=(instant(req["at"]).date()-timedelta(days=1)).isoformat())
        out["history_cutoff"] = cfg["as_of"]
        out["history_note"] = "无逐条日线发布时间时，只用报价业务日之前的收盘。该日不进入 HV 或历史冲击。"
        out["stress"] = replay(cfg, root)
    else:
        check(not any(k in req for k in ("start", "horizon", "details", "realized", "volatility")),
              "missing_history")
    if "prices" in req or "history" not in req:
        prices = req.get("prices", [snapshot["spot"]])
        out["at_expiry"] = [dict(id=c["id"], **expiry(dict(c, prices=prices))) for c in cases]
    return out


def sample(record, req):
    exact(record, "at snapshot case settlement environment exit")
    book, case, price = record["snapshot"], record["case"], record["settlement"]
    check(case["id"] == req["id"], "mixed_structure")
    params, audit = case_from_book(book, dict(symbol=req["symbol"], currency=req["currency"],
                                  mode="timed", at=record["at"], max_age_seconds=req["max_age_seconds"],
                                  max_skew_seconds=req["max_skew_seconds"]), case)
    check(price["symbol"] == req["symbol"] and price["currency"] == req["currency"]
          and price["date"] == case["expiry"] and price["basis"] == "settlement"
          and isinstance(price["source"], str) and price["source"].strip(), "settlement_mismatch")
    check(iso_day(price["date"]) <= iso_day(req["through"]), "future_settlement")
    calc = expiry(dict(params, prices=[price["price"]]))
    early = None
    if "exit" in record:
        mark = record["exit"]
        exact(mark, "at snapshot fees")
        close, closing_book = case_from_book(mark["snapshot"], dict(
            symbol=req["symbol"], currency=req["currency"], mode="timed", at=mark["at"],
            max_age_seconds=req["max_age_seconds"], max_skew_seconds=req["max_skew_seconds"]),
            case, closing=True)
        check(instant(mark["at"]) > instant(record["at"]) and all(
            instant(leg["stamp"]) > instant(record["at"]) for leg in closing_book["legs"]),
            "unsequenced_exit")
        check(mark["snapshot"]["source"] == book["source"] and all(
            a["code"] == b["code"] for a, b in zip(audit["legs"], closing_book["legs"])),
            "exit_contract_mismatch")
        fee = number(mark["fees"], "exit_fees", 0)
        scale = params["contracts"] * params["multiplier"]
        change = sum(signed*(exit_px-entry_px) for (_, signed), entry_px, exit_px in zip(
            PATTERNS[params["id"]], params["premiums"], close["premiums"]))
        early = dict(total=round(change*scale-params["fees"]-fee, 6), fees=fee, book=closing_book)
    env = record.get("environment") or {}
    day = instant(record["at"]).date().isoformat()
    label = "missing"
    if env.get("date") == day and env.get("vix") is not None and env.get("vix3m") is not None:
        near, far = positive(env["vix"], "vix"), positive(env["vix3m"], "vix3m")
        label = "equal" if near == far else "near_higher" if near > far else "near_lower"
    return dict(start=day, end=case["expiry"], source=book["source"], settlement_source=price["source"],
                settlement_price=price["price"], contracts=params["contracts"], multiplier=params["multiplier"],
                fees=params["fees"], book=audit, environment=label, total=calc["rows"][0]["total"],
                alternative_exit=early, min_pl=calc["min_pl"], max_pl=calc["max_pl"],
                warnings=calc["warnings"])


def settled(req):
    exact(req, "symbol currency id through max_age_seconds max_skew_seconds records")
    iso_day(req["through"])
    check(req["id"] in STANDALONE and req["currency"] == "USD", "unsupported_contract")
    check(isinstance(req["records"], list) and req["records"], "empty_sample")
    number(req["max_age_seconds"], "age", 0)
    number(req["max_skew_seconds"], "skew", 0)
    rows, gaps, accepted = [], [], set()
    settlements = {}
    for i, record in enumerate(req["records"]):
        try:
            row = sample(record, req)
            identity = (row["end"], tuple((leg["kind"], leg["strike"], instant(leg["stamp"]))
                                          for leg in row["book"]["legs"]))
            settlements.setdefault(row["end"], set()).add(row["settlement_price"])
            check(identity not in accepted, "duplicate_observation")
            accepted.add(identity)
            rows.append(dict(index=i, **row))
        except Gap as exc:
            gaps.append(dict(index=i, reason=str(exc)))
        except (ValueError, TypeError, ArithmeticError, LookupError, AttributeError, desk.InputError):
            gaps.append(dict(index=i, reason="invalid_or_missing_input"))
    conflicts = {day for day, values in settlements.items() if len(values) > 1}
    gaps.extend(dict(index=r["index"], reason="conflicting_settlement") for r in rows if r["end"] in conflicts)
    rows = [r for r in rows if r["end"] not in conflicts]
    comparable = len({(r["contracts"], r["multiplier"]) for r in rows}) <= 1
    groups = {}
    for name in sorted(set(r["environment"] for r in rows)):
        values = [r["total"] for r in rows if r["environment"] == name]
        groups[name] = dict(count=len(values), negative=sum(v < 0 for v in values),
                            worst=min(values) if comparable else None, best=max(values) if comparable else None)
    return dict(access="private", id=req["id"], symbol=req["symbol"], currency="USD",
                through=req["through"], requested=len(req["records"]), matched=len(rows),
                equal_sizes=comparable, positive=sum(row["total"] > 0 for row in rows),
                excluded=gaps, reasons=dict(Counter(x["reason"] for x in gaps)), rows=rows, by_start=groups,
                caution="按逐腿盘口与已确认到期价模拟。未核实实际成交、提前指派和保证金。仅用起点同日指数作事后分组。各笔可能重叠，未构建资金曲线。规模不一致不合并金额极值。提前平仓只作独立假设，不重复计入到期结果。")


def unique(pairs):
    result = {}
    for key, value in pairs:
        check(key not in result, "duplicate_field")
        result[key] = value
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-root", type=Path)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--snapshot", type=Path)
    group.add_argument("--settled", action="store_true")
    args = parser.parse_args()
    try:
        check(not args.state_root or args.state_root.is_absolute(), "absolute_root_required")
        req = json.load(sys.stdin, object_pairs_hook=unique)
        if args.settled:
            result = settled(req)
        else:
            snap = json.loads(args.snapshot.read_bytes(), object_pairs_hook=unique)
            result = study(req, snap, args.state_root)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return 0 if result.get("matched", 1) else 1
    except Gap as exc:
        print(json.dumps(dict(error=str(exc))), file=sys.stderr)
    except (AttributeError, TypeError, ArithmeticError, LookupError, ValueError, OSError, desk.InputError):
        print('{"error":"invalid_or_missing_input"}', file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
