"""Scenario calculations for the public strategy cards. Local data only."""
from datetime import date

from strategy_inputs import exact, number, positive, whole, vector


def wheel(c, *, ordered=False):
    exact(c, "id initial_cash lot cycles mark")
    initial = cash = positive(c["initial_cash"], "initial_cash")
    lot = whole(c["lot"], "lot")
    shares = 0
    rows = []
    previous = None
    if not isinstance(c["cycles"], list) or not c["cycles"]:
        raise ValueError("missing cycles")
    for i, leg in enumerate(c["cycles"], 1):
        exact(leg, ("" if ordered else "start end ") + "type strike premium fees event buyback")
        if not ordered:
            start, end = [date.fromisoformat(leg[x]) for x in ("start", "end")]
            if end < start or (previous and start < previous):
                raise ValueError("overlap or reversed interval")
            previous = end
        is_put = not shares
        if leg["type"] != ("put" if is_put else "call"):
            raise ValueError("sell a put only when flat, call only against inventory")
        strike = positive(leg["strike"], "strike")
        fees = number(leg["fees"], "fees", 0)
        premium = number(leg["premium"], "premium", 0)
        if is_put and cash < lot * strike:
            raise ValueError("insufficient collateral before opening")
        if leg["event"] not in ("assigned", "expired", "closed"):
            raise ValueError("unknown event")
        if ("buyback" in leg) != (leg["event"] == "closed"):
            raise ValueError("buyback required only for closed legs")
        net = (premium - number(leg.get("buyback", 0), "buyback", 0)) * lot - fees
        cash += net
        change = 0
        if leg["event"] == "assigned":
            change = lot if is_put else -lot
            shares += change
            cash -= change * strike
        if cash < 0:
            raise ValueError("borrowing outside model")
        rows.append(dict(end=i if ordered else leg["end"], net_option_cash=net,
                         delivery_cash=-change*strike,
                         cash=cash, shares=shares))
    final = cash + shares * number(c["mark"], "mark", 0)
    return dict(rows=rows, equity=final, net_pl=final-initial, cash=cash, shares=shares,
                warnings=["仅覆盖已终结的卖腿。股息、利息、税和未平期权市值未计。"])


def insurance(c):
    exact(c, "id budget rule terms")
    budget = number(c["budget"], "budget", 0)
    if not isinstance(c["rule"], str) or not c["rule"].strip():
        raise ValueError("describe selection rule")
    if not isinstance(c["terms"], list) or not c["terms"]:
        raise ValueError("missing terms")
    previous = None
    cost = claims = gaps = 0
    rows = []
    for leg in c["terms"]:
        exact(leg, "start expiry strike premium units fees settlement missed")
        start, end = [date.fromisoformat(leg[x]) for x in ("start", "expiry")]
        if end <= start or (previous and start < previous):
            raise ValueError("invalid term or overlap")
        gap = (start - previous).days if previous else 0
        previous = end
        if "missed" in leg:
            exact(leg, "start expiry missed")
            if leg["missed"] is not True:
                raise ValueError("omit missed unless true")
            gap += (end-start).days
            outlay = payment = 0
        else:
            units = positive(leg["units"], "units")
            outlay = units*number(leg["premium"], "premium", 0) + number(leg["fees"], "fees", 0)
            payment = units*max(0, positive(leg["strike"], "strike") - number(leg["settlement"], "settlement", 0))
        cost += outlay
        claims += payment
        gaps += gap
        rows.append(dict(expiry=leg["expiry"], gap_days=gap, cost=outlay, payment=payment,
                         cumulative_pl=claims-cost, over_budget=cost > budget))
    return dict(rows=rows, cost=cost, claims=claims, gap_days=gaps, net_pl=claims-cost,
                remaining_budget=budget-cost, rule=c["rule"],
                warnings=["只含保险腿，预算不靠赔付补充。日内空窗、提前平仓和持仓损益另核。"])


def hedge_compare(c):
    exact(c, "id portfolio_start portfolio_end budget direct proxy")
    base = positive(c["portfolio_start"], "portfolio_start")
    raw = number(c["portfolio_end"], "portfolio_end", 0) - base
    budget = number(c["budget"], "budget", 0)
    out = {}
    intervals = []
    for key in ("direct", "proxy"):
        book = c[key]
        exact(book, "rule terms")
        report = insurance(dict(book, budget=budget))
        if report["remaining_budget"] < 0:
            raise ValueError("protection exceeds common cost budget")
        interval = (book["terms"][0]["start"], book["terms"][-1]["expiry"])
        intervals.append(interval)
        out[key] = dict(portfolio_pl=raw + report["net_pl"], **report)
    if intervals[0] != intervals[1]:
        raise ValueError("different risk horizons")
    return dict(unhedged_pl=raw, **out,
                proxy_minus_direct=out["proxy"]["portfolio_pl"]-out["direct"]["portfolio_pl"],
                warnings=["独立输入组合和两种保护的结算情景。未使用预算视为现金，代理保护不保证组合底线。"])


def _explicit_legs(c):
    """Only plain linear settlement. Signed quantities are actual contract counts."""
    mult = positive(c["multiplier"], "multiplier")
    fees = number(c["fees"], "fees", 0)
    if c["settlement"] not in ("cash", "physical"):
        raise ValueError("specify cash or physical")
    if not isinstance(c["legs"], list) or not c["legs"]:
        raise ValueError("missing legs")
    legs = []
    for leg in c["legs"]:
        exact(leg, "type qty strike premium dte")
        qty = number(leg["qty"], "qty")
        whole(abs(qty), "abs(qty)")
        if leg["type"] not in ("put", "call"):
            raise ValueError("expected call or put")
        legs.append((leg["type"], qty, positive(leg["strike"], "strike"),
                     number(leg["premium"], "premium", 0), whole(leg["dte"], "dte")))
    if len({t[-1] for t in legs}) != 1:
        raise ValueError("mixed expiry not supported here")
    return legs, mult, fees


def _explicit_result(c, legs, mult, fees):
    cost = sum(q*p for _, q, _, p, _ in legs)*mult+fees

    def pl(s):
        return mult*sum(q*max(0, (s-k) if t == "call" else (k-s))
                        for t, q, k, _, _ in legs)-cost
    kink_values = [pl(s) for s in [0]+[x[2] for x in legs]]
    slope = mult*sum(q for t, q, *_ in legs if t == "call")
    rows = [dict(price=s, total=pl(s)) for s in vector(c["prices"], "prices")]
    return dict(dte=legs[0][-1], cost=cost, rows=rows, upper_slope=slope,
                min_pl=None if slope < 0 else min(kink_values),
                max_pl=None if slope > 0 else max(kink_values),
                warnings=["明确同标的、相同乘数、相同到期。只计到期价值，不处理提前交割或保证金。"])


def stock_variant(c):
    exact(c, "id multiplier fees settlement legs prices spot")
    legs, mult, fees = _explicit_legs(c)
    spot = positive(c["spot"], "spot")
    if len(legs) < 2 or legs[0][0] != "call" or legs[0][1] < 0 or legs[0][2] >= spot:
        raise ValueError("first leg must be a long ITM call and other legs must be explicit")
    result = _explicit_result(c, legs, mult, fees)
    for row in result["rows"]:
        row["stock_reference"] = legs[0][1]*mult*(row["price"]-spot)
    result["warnings"].append("自行核实深度实值与平值标准。持股基准为首腿名义股数，不是 Delta 匹配。")
    return result


def inverse_overlay(c):
    exact(c, "id product multiplier settlement collateral premium_btc fees_btc amount spot_btc entry_usd strike_usd delivery_usd")
    if (c["product"], c["settlement"], c["collateral"]) != ("BTC-inverse-call", "BTC", "BTC"):
        raise ValueError("only BTC inverse call with BTC accounting")
    if positive(c["multiplier"], "multiplier") != 1:
        raise ValueError("this product requires a verified multiplier of one")
    amount = positive(c["amount"], "amount")
    held = number(c["spot_btc"], "spot_btc", 0)
    start = positive(c["entry_usd"], "entry_usd")
    strike = positive(c["strike_usd"], "strike_usd")
    net = number(c["premium_btc"], "premium_btc", 0)*amount - number(c["fees_btc"], "fees_btc", 0)
    rows = []
    for price in vector(c["delivery_usd"], "delivery_usd"):
        positive(price, "delivery_usd")
        debit = amount*max(0, price-strike)/price
        btc = held+net-debit
        rows.append(dict(delivery_usd=price, debit_btc=debit, final_btc=btc,
                         overlay_btc=net-debit, overlay_usd=(net-debit)*price,
                         total_usd=btc*price-held*start))
    return dict(rows=rows, uncovered_btc=max(0, amount-held),
                warnings=["期末按交割价折算，未模拟清算、保证金、资金费或期货净额抵消。现货数量不证明担保充足。"])


def two_sided(c):
    exact(c, "id structure multiplier fees settlement legs prices")
    legs, mult, fees = _explicit_legs(c)
    types, qty, strikes, _, _ = zip(*legs)
    if c["structure"] == "double_long":
        valid = (types == ("put", "call") and qty[0] == qty[1] > 0 and strikes[0] <= strikes[1])
    elif c["structure"] == "double_backspread":
        valid = (types == ("put", "put", "call", "call")
                 and qty[1] < 0 and qty[2] < 0 and qty[0] > -qty[1] and qty[3] > -qty[2]
                 and strikes[0] < strikes[1] <= strikes[2] < strikes[3])
    else:
        raise ValueError("specify double_long or double_backspread")
    if not valid:
        raise ValueError("confirm leg types, ratios, order and strikes")
    return dict(structure=c["structure"], **_explicit_result(c, legs, mult, fees))


def long_vol(c):
    exact(c, "id prices budget elapsed_days multiplier settlement reference alternative")
    budget = positive(c["budget"], "budget")
    elapsed = whole(c["elapsed_days"], "elapsed_days")
    prices = vector(c["prices"], "prices")
    if len(prices) < 3 or any(x >= y for x, y in zip(prices, prices[1:])):
        raise ValueError("provide increasing prices including both tails and center")
    reports = []
    for key in ("reference", "alternative"):
        item = c[key]
        exact(item, "legs fees later_marks delta gamma vega")
        merged = dict(c, **item)
        legs, mult, fees = _explicit_legs(merged)
        result = _explicit_result(c, legs, mult, fees)
        marks = vector(item["later_marks"], "later_marks")
        if elapsed >= result["dte"] or len(legs) != len(marks):
            raise ValueError("provide pre-expiry marks for every leg")
        if result["cost"] > budget:
            raise ValueError("cost exceeds budget")
        result.update(delta=number(item["delta"], "delta"), gamma=number(item["gamma"], "gamma"),
                      vega=number(item["vega"], "vega"),
                      unchanged_pl=mult*sum(v*q[1] for v, q in zip(marks, legs))-result["cost"])
        reports.append(result)
    a, b = reports
    if a["dte"] != b["dte"]:
        raise ValueError("align expiry")
    diff = [y["total"]-x["total"] for x, y in zip(a["rows"], b["rows"])]
    return dict(reference=a, alternative=b, savings=a["cost"]-b["cost"],
                pl_difference=diff, worse_at=[p for p, d in zip(prices, diff) if d < 0],
                warnings=["仅比较用户给定敞口及同条件估值。检查两翼、净风险与保证金，有限情景不能证明等效。"])
