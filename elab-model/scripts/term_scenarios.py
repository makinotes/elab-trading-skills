"""Scenario calculations for the public strategy cards. Local data only."""
import math

from strategy_inputs import exact, number, positive, whole, vector


def _call(spot, strike, days, iv, rate, dividend):
    """European call, continuously compounded carry, ACT/365."""
    if spot == 0:
        return 0.0
    t = days/365
    vol = iv*math.sqrt(t)
    d1 = (math.log(spot/strike) + (rate-dividend)*t + .5*vol**2)/vol
    d2 = d1-vol
    def cdf(z):
        return .5*math.erfc(-z/math.sqrt(2))
    return spot*math.exp(-dividend*t)*cdf(d1)-strike*math.exp(-rate*t)*cdf(d2)


def _spread(c, diagonal=False):
    exact(c, "id near far contracts multiplier fees prices far_iv far_marks rate dividend settlement assigned_day")
    n, f = c["near"], c["far"]
    for leg in (n, f):
        exact(leg, "dte strike premium entry_iv")
        whole(leg["dte"], "dte")
        positive(leg["strike"], "strike")
        number(leg["premium"], "premium", 0)
        if "entry_iv" in leg:
            positive(leg["entry_iv"], "entry_iv")
    if n["dte"] >= f["dte"] or (n["strike"] != f["strike"]) != diagonal:
        raise ValueError("verify spread strikes and near/far dates")
    if c["settlement"] not in ("physical", "cash"):
        raise ValueError("specify settlement")
    qty = whole(c["contracts"], "contracts")
    units = positive(c["multiplier"], "multiplier") * qty
    cost = (f["premium"] - n["premium"])*units + number(c["fees"], "fees", 0)
    remain = f["dte"] - n["dte"]
    prices = vector(c["prices"], "prices")
    rows = []

    def add(spot, far, iv):
        owed = max(0, spot-n["strike"])
        rows.append(dict(price=spot, iv=iv, far_per_unit=far, near_per_unit=owed,
                         total=(far-owed)*units-cost))

    if "far_marks" in c:
        if any(key in c for key in ("far_iv", "rate", "dividend")):
            raise ValueError("choose given far marks OR a model, never both")
        marks = vector(c["far_marks"], "far_marks")
        if len(marks) != len(prices):
            raise ValueError("one far mark per near-expiry price")
        for spot, mark in zip(prices, marks):
            add(spot, mark, None)
        basis = "采用题给的近月结算时远月单位价格，未推算 IV 或提前行权溢价。"
    else:
        rate = number(c["rate"], "rate")
        div = number(c["dividend"], "dividend")
        for iv in vector(c["far_iv"], "far_iv"):
            positive(iv, "far_iv")
            for spot in prices:
                add(spot, _call(spot, f["strike"], remain, iv, rate, div), iv)
        basis = "按剩余期限估欧式远月 Call，未计提前行权溢价。"
    assignment = None
    if "assigned_day" in c:
        day = whole(c["assigned_day"], "assigned_day")
        if c["settlement"] != "physical" or day >= n["dte"]:
            raise ValueError("early assignment requires physical delivery before expiry")
        assignment = dict(day=day, cash_in=n["strike"]*units, net_shares=-units,
                          remaining_long_calls=qty, far_days=f["dte"]-day)
    return dict(cost=cost, near_days=n["dte"], remaining_days=remain, rows=rows,
                near_entry_iv=n.get("entry_iv"), far_entry_iv=f.get("entry_iv"),
                separate_assignment=assignment,
                warnings=["主情景假设未提前指派，未计融资、借券。" + basis,
                          "另列的提前指派是假设可提前行权且初始无股的交割记录。不能叠加到上述估值。"])


def calendar(c):
    return _spread(c)


def diagonal(c):
    base = dict(c)
    roll = base.pop("roll", None)
    result = _spread(base, diagonal=True)
    if roll is not None:
        if "far_marks" in base:
            raise ValueError("roll path needs separate model inputs for the two valuation dates")
        exact(roll, "day buyback replacement fees prices far_iv")
        day = whole(roll["day"], "day")
        if day >= base["near"]["dte"] or roll["replacement"]["dte"] <= base["near"]["dte"]:
            raise ValueError("roll before near expiry into a later expiration")
        # Parallel scenario, original short closed before assignment.
        rolled = dict(base, near=roll["replacement"], prices=roll["prices"], far_iv=roll["far_iv"])
        rolled.pop("assigned_day", None)
        units = base["contracts"]*base["multiplier"]
        report = _spread(rolled, diagonal=True)
        cash = (rolled["near"]["premium"]-number(roll["buyback"], "buyback", 0))*units
        cash -= number(roll["fees"], "fees", 0)
        updated_cost = result["cost"] - cash
        for row in report["rows"]:
            row["total"] += report["cost"]-updated_cost
        report.update(cost=updated_cost, roll_cash=cash, roll_day=day)
        result["separate_roll"] = report
        result["warnings"].append("展期是未被指派时买回旧腿、另卖新腿的独立情景，估值日在新卖腿到期日。")
    return result
