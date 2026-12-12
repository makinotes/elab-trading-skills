"""Evaluate self-contained hypothetical cases from a JSON object or array on stdin.

This interface has no access to accounts, quotes, files or order systems. A dated
source document belongs in strategy_cases.py. Neither dates nor contract terms
are inferred from local machine state.
"""
import argparse
import json
import sys

import options_desk as desk
import strategy_cases as cases
from strategy_signals import failed_breakout, range_retest, skew, term_iv
from strategy_paths import wheel
from strategy_portfolio import core_satellite, barbell
from strategy_inputs import exact, number, positive, whole, vector


def _shares(c):
    n = number(c.get("shares", 0), "shares", 0)
    if bool(n) != ("stock_cost" in c):
        raise ValueError("provide shares and stock_cost together")
    return n, number(c.get("stock_cost", 0), "stock_cost", 0)


def _legs(rows, mult):
    if not isinstance(rows, list) or not rows:
        raise ValueError("supply [type, signed_contracts, strike, premium] for each leg")
    legs = []
    for row in rows:
        if not isinstance(row, list) or len(row) != 4 or row[0] not in ("put", "call"):
            raise ValueError("expected [put|call, signed_contracts, strike, premium]")
        kind, qty, strike, premium = row
        number(qty, "signed_contracts")
        units = whole(abs(qty), "abs(signed_contracts)") * mult
        legs.append(dict(type=kind, sign=1 if qty > 0 else -1, ratio=units,
                         strike=positive(strike, "strike"), premium=number(premium, "premium", 0)))
    return legs


def payoff(c):
    """Whole-position amounts. All quantities are expressed in underlying units."""
    exact(c, "id single_expiry shares stock_cost multiplier legs prices fees")
    if c["single_expiry"] is not True:
        raise ValueError("verify one underlying, expiry and settlement before using payoff")
    shares, basis = _shares(c)
    fees = number(c["fees"], "fees", 0)
    opts = _legs(c["legs"], positive(c["multiplier"], "multiplier"))
    premium = desk.entry_cash(opts)
    legs = list(opts)
    if shares:
        legs.append(dict(type="stock", sign=1, ratio=shares, premium=basis, strike=None))
    cash = desk.entry_cash(legs)-fees
    profile = desk.payoff_profile(legs, cash)
    rows = []
    for price in vector(c["prices"], "prices"):
        stock = (price-basis)*shares
        total = desk.expiry_pl(legs, price, cash)
        rows.append(dict(price=price, stock_alone=stock, total=total, versus_stock=total-stock))
    uncovered = max(0, -sum(opt["sign"]*opt["ratio"] for opt in opts if opt["type"] == "call")-shares)
    warnings = ["仅同标的同到期线性兑付。假设整仓留到期，未计提前交割、分红和融资。"]
    if uncovered:
        warnings.append("卖出看涨超出股票和有效买腿的覆盖量，标的上涨时损失无固定上限。")
    return dict(rows=rows, option_cash=premium, fees=fees, uncovered_call_units=uncovered,
                min_pl=profile["max_loss"], max_pl=profile["max_profit"],
                breakevens=profile["breakevens"], breakeven_ranges=profile["breakeven_ranges"],
                warnings=warnings)


def call_delivery(c):
    """All specified short calls were assigned. Long calls stay in the account."""
    exact(c, "id physical shares stock_cost multiplier legs fees cover_price expiry_prices")
    if c["physical"] is not True:
        raise ValueError("call_delivery requires actual physical delivery")
    shares, basis = _shares(c)
    fees = number(c["fees"], "fees", 0)
    legs = _legs(c["legs"], positive(c["multiplier"], "multiplier"))
    if any(x["type"] != "call" for x in legs):
        raise ValueError("only assigned short calls and remaining long calls")
    sold = [x for x in legs if x["sign"] < 0]
    kept = [x for x in legs if x["sign"] > 0]
    if not sold:
        raise ValueError("no assigned calls")
    delivered = sum(x["ratio"] for x in sold)
    receipt = sum(x["strike"]*x["ratio"] for x in sold)
    premiums = desk.entry_cash(legs)
    net = shares-delivered
    protected = sum(x["ratio"] for x in kept)
    warnings = ["仅核算列出的实际交割和未平买权，保费只计一次。交割收款不是利润。未计借股和融资。"]
    unprotected = max(0, -net-protected)
    if unprotected:
        warnings.append("交割后有未保护空头股数，未补股时上涨损失无固定上限。")
    if net < 0:
        warnings.append("核对借股、交割资金和券商处置。买权不会自动抵消股票空头。")
    cash = receipt+premiums-shares*basis-fees
    result = dict(delivered=delivered, stock_after=net, original_stock_cost=shares*basis,
                  delivery_cash=receipt, option_cash=premiums, fees=fees, cumulative_cash=cash,
                  long_call_units=protected, unprotected_short_shares=unprotected, warnings=warnings)
    if "cover_price" in c:
        if net >= 0:
            raise ValueError("no net short shares to cover")
        debit = -net*number(c["cover_price"], "cover_price", 0)
        result["after_full_cover"] = dict(debit=debit, shares=0, cash=cash-debit,
                                          closed_pl=None if kept else cash-debit)
        if kept:
            warnings.append("补股后仍有买权，未结清，不能把累计现金当作整仓净损益。")
    if "expiry_prices" in c:
        if "cover_price" in c:
            raise ValueError("test buyback and holding to expiry as separate cases")
        prices = vector(c["expiry_prices"], "expiry_prices")
        result["rows"] = [dict(price=s, stock_value=net*s,
                               total=desk.expiry_pl(kept, s, cash)+net*s) for s in prices]
        warnings.append("假设股票数量不变，剩余买权在共同到期日有效兑现。")
    return result


def evaluate(c):
    if not isinstance(c, dict):
        raise ValueError("each scenario must be an object")
    k = c["id"]
    if k == "payoff":
        out = payoff(c)
    elif k == "call_delivery":
        out = call_delivery(c)
    elif k in ("E05", "E06"):
        method = skew if k == "E05" else term_iv
        out = method(c, optional_ceiling=True)
        if "iv_ceiling" not in c:
            out["warnings"].append("未给出 IV 上限，已检查小数单位与双边报价，未作额外上限过滤。")
    elif k in ("G02", "G03", "A06", "F05", "F06") and c.get("ordered") is True:
        method = {"G02": range_retest, "G03": failed_breakout, "A06": wheel,
                  "F05": core_satellite, "F06": barbell}[k]
        body = dict(c)
        del body["ordered"]
        out = method(body, ordered=True)
        out["warnings"].append("按给定顺序从第 1 期计，未核对日历、期间重叠或交易时点。")
    elif k in cases.PATTERNS:
        out = cases.expiry(c)
    elif k in cases.METHODS:
        out = cases.METHODS[k](c)
    else:
        raise ValueError(f"unknown scenario {k}")
    return dict(id=k, **out)


def _unique(items):
    obj = {}
    for k, v in items:
        if k in obj:
            raise ValueError(f"duplicate key {k}")
        obj[k] = v
    return obj


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        data = json.load(sys.stdin, object_pairs_hook=_unique)
        items = data if isinstance(data, list) else [data]
        if not items:
            raise ValueError("empty scenarios")
        result = dict(source="hypothetical", cases=[evaluate(c) for c in items])
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    except (KeyError, ValueError, ArithmeticError, TypeError, desk.InputError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
