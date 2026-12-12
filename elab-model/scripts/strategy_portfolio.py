"""Scenario calculations for the public strategy cards. Local data only."""
from datetime import date
import math
from statistics import mean

from strategy_inputs import exact, number, positive, whole, vector


def _weights(c, n):
    w = vector(c["weights"], "weights")
    if len(w) != n or not math.isclose(sum(w), 1, abs_tol=1e-10):
        raise ValueError("weights must sum to one")
    return [v/sum(w) for v in w]


def _series(periods, n, ordered):
    if not isinstance(periods, list) or not periods:
        raise ValueError("missing periods")
    previous = None
    for i, row in enumerate(periods, 1):
        if ordered:
            values = vector(row, "returns", -1)
            if len(values) != n:
                raise ValueError("each period requires a complete vector of returns")
            yield i, values
            continue
        exact(row, "date returns")
        day = date.fromisoformat(row["date"])
        values = vector(row["returns"], "returns", -1)
        if len(values) != n or (previous and day <= previous):
            raise ValueError("align returns on unique increasing dates")
        previous = day
        yield row["date"], values


def core_satellite(c, *, ordered=False):
    exact(c, "id capital weights periods fee_rate rebalance_every")
    w = _weights(c, 3)
    capital = positive(c["capital"], "capital")
    rate = number(c["fee_rate"], "fee_rate", 0)
    if rate >= 1:
        raise ValueError("fee rate must be below 1")
    every = whole(c["rebalance_every"], "rebalance_every")
    periods = list(_series(c["periods"], 3, ordered))

    def path(rebalance):
        holdings = [capital*v for v in w]
        rows = []
        peak = capital
        drawdown = fees = 0
        for i, (day, returns) in enumerate(periods, 1):
            gains = [a*b for a, b in zip(holdings, returns)]
            holdings = [a+b for a, b in zip(holdings, gains)]
            gross = sum(holdings)
            turnover = cost = 0
            if rebalance and i % every == 0 and i < len(periods):
                # Solve fee = rate * traded notional on two non-cash sleeves.
                lo, hi = 0, gross
                for _ in range(64):
                    cost = (lo+hi)/2
                    turnover = sum(abs(w[j]*(gross-cost)-holdings[j]) for j in (0, 1))
                    if rate * turnover > cost:
                        lo = cost
                    else:
                        hi = cost
                cost = rate * turnover
                holdings = [(gross-cost)*v for v in w]
            fees += cost
            value = sum(holdings)
            peak = max(value, peak)
            drawdown = max(drawdown, 1-value/peak)
            rows.append(dict(date=day, gains=gains, holdings=holdings, turnover=turnover,
                             fee=cost, value=value))
        return dict(rows=rows, final_value=value, fees=fees, drawdown=drawdown,
                    contribution=[sum(r["gains"][j] for r in rows) for j in range(3)])
    fixed, reset = path(False), path(True)
    return dict(hold=fixed, rebalance=reset, difference=reset["final_value"]-fixed["final_value"],
                warnings=["同初始仓位、含现金。末期不调仓，起仓和平仓成本未计。"])


def barbell(c, *, ordered=False):
    exact(c, "id weights periods window loss_threshold shocks")
    w = _weights(c, 2)
    data = list(_series(c["periods"], 2, ordered))
    window = whole(c["window"], "window")
    if not 2 <= window <= len(data):
        raise ValueError("window needs at least two observations and sufficient history")
    threshold = positive(c["loss_threshold"], "loss_threshold")
    if threshold > 1:
        raise ValueError("loss threshold in (0, 1]")
    rows = []
    def stress(pair):
        a, b = pair[0]*w[0], pair[1]*w[1]
        return dict(left=a, right=b, combined=a+b)
    for i in range(window, len(data)+1):
        pairs = [r for _, r in data[i-window:i]]
        x, y = zip(*pairs)
        mx, my = mean(x), mean(y)
        xx = sum((v-mx)**2 for v in x)
        yy = sum((v-my)**2 for v in y)
        xy = sum((a-mx)*(b-my) for a, b in pairs)
        rho = xy / math.sqrt(xx*yy) if xx*yy else None
        worst = min(map(stress, pairs), key=lambda r:r["combined"])
        rows.append(dict(end=data[i-1][0], correlation=rho, worst=worst,
                         joint_losses=sum(a <= -threshold and b <= -threshold for a, b in pairs)))
    shocks = vector(c["shocks"], "shocks", -1)
    if len(shocks) != 2:
        raise ValueError("two shocks required")
    return dict(rows=rows, stress=stress(shocks),
                warnings=["按配对观测数滚动，零方差时相关性缺失。核对原始日历，遗漏整行无法推知。"])
