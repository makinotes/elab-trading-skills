"""Scenario calculations for the public strategy cards. Local data only."""
from datetime import date
import math
from statistics import mean

from strategy_inputs import exact, number, positive, whole, vector, required


def _quotes(c, keys):
    from datetime import datetime
    now = datetime.fromisoformat(c["observed"])
    if now.utcoffset() is None:
        raise ValueError("timezone required")
    max_age = number(c["max_age_seconds"], "max_age_seconds", 0)
    result = []
    for key in keys:
        q = c[key]
        exact(q, "symbol expiry stamp unit delta bid_iv ask_iv")
        required(q, "symbol", "expiry", "stamp")
        if not isinstance(q["symbol"], str) or not q["symbol"].strip() or q["symbol"] != c[keys[0]]["symbol"]:
            raise ValueError("same symbol required")
        if q["unit"] != "decimal" or q["stamp"] != c[keys[0]]["stamp"]:
            raise ValueError("require aligned timestamps and decimal IV")
        age = (now - datetime.fromisoformat(q["stamp"])).total_seconds()
        days = (date.fromisoformat(q["expiry"]) - now.date()).days
        if not 0 <= age <= max_age or days <= 0:
            raise ValueError("stale, future or expired quote")
        bid, ask = [positive(q[x], x) for x in ("bid_iv", "ask_iv")]
        if bid > ask or ("iv_ceiling" in c and ask > c["iv_ceiling"]):
            raise ValueError("crossed or out-of-range quote")
        delta = number(q["delta"], "delta")
        if not 0 < abs(delta) < 1:
            raise ValueError("delta must be a signed decimal")
        result.append((days, delta, bid, ask))
    return result


def skew(c, *, optional_ceiling=False):
    exact(c, "id observed max_age_seconds iv_ceiling put call direction history_points")
    if not optional_ceiling or "iv_ceiling" in c:
        positive(c["iv_ceiling"], "iv_ceiling")
    p, a = _quotes(c, ("put", "call"))
    if p[0] != a[0] or p[1] >= 0 or not math.isclose(-p[1], a[1]):
        raise ValueError("match expiry and absolute Delta")
    if c["direction"] == "call-put":
        p, a = a, p
    elif c["direction"] != "put-call":
        raise ValueError("specify direction")
    lo, hi = (p[2]-a[3])*100, (p[3]-a[2])*100
    midpoint = (lo+hi)/2
    history = vector(c["history_points"], "history_points", None) if "history_points" in c else None
    return dict(direction=c["direction"], midpoint_points=midpoint, low_points=lo, high_points=hi,
                versus_mean=midpoint-mean(history) if history else None, n=len(history) if history else 0,
                warnings=["两点差，非完整微笑曲线。报价区间不代表可成交承诺，不能从单个差值推断回归。"])


def term_iv(c, *, optional_ceiling=False):
    exact(c, "id observed max_age_seconds iv_ceiling near far target_days event_dates")
    if not optional_ceiling or "iv_ceiling" in c:
        positive(c["iv_ceiling"], "iv_ceiling")
    n, f = _quotes(c, ("near", "far"))
    target = whole(c["target_days"], "target_days")
    if n[0] >= f[0] or not n[0] <= target <= f[0] or not math.isclose(n[1], f[1]):
        raise ValueError("require same signed Delta and a bracketed maturity")
    near, far = mean(n[2:]), mean(f[2:])
    w = (target-n[0])/(f[0]-n[0])
    nv, fv = near**2*n[0], far**2*f[0]
    labels = {}
    if not isinstance(c["event_dates"], list):
        raise ValueError("supply event dates or an empty list")
    for day in c["event_dates"]:
        left = (date.fromisoformat(day) - date.fromisoformat(c["observed"][:10])).days
        if not 0 < left <= f[0]:
            raise ValueError("event outside quote horizon")
        labels[day] = "both" if left <= n[0] else "far_only"
    warnings = ["假设总方差按天线性变化，非指数复制。事件日期按日近似，需另查日内结算时间。"]
    if fv < nv:
        warnings.append("远端总方差更低，先核对报价、选点和事件。暂停插值。")
    return dict(near_days=n[0], far_days=f[0], near_minus_far_points=100*(near-far),
                target_iv=math.sqrt(((1-w)*nv+w*fv)/target) if fv >= nv else None,
                events=labels, warnings=warnings)


def _bars(items, cutoff, ordered=False):
    if ordered:
        end = whole(cutoff, "cutoff")
        if not isinstance(items, list) or end > len(items):
            raise ValueError("cutoff exceeds supplied bars")
        for i, item in enumerate(items[:end], 1):
            if not isinstance(item, list) or len(item) != 3:
                raise ValueError("supply [high,low,close] per completed bar")
            high, low, close = (positive(v, "price") for v in item)
            if not low <= close <= high:
                raise ValueError("invalid bar")
            yield i, high, low, close
        return
    from datetime import datetime
    until = datetime.fromisoformat(cutoff)
    if until.utcoffset() is None or not isinstance(items, list):
        raise ValueError("provide bars and timezone-aware cutoff")
    previous = None
    for item in items:
        exact(item, "end high low close")
        end = datetime.fromisoformat(item["end"])
        if end.utcoffset() is None or (previous and end <= previous):
            raise ValueError("ordered unique bar end timestamps with timezones required")
        previous = end
        if end > until:
            continue
        high, low, close = [positive(item[k], k) for k in ("high", "low", "close")]
        if not low <= close <= high:
            raise ValueError("invalid bar")
        yield end, high, low, close


def pullback(c):
    exact(c, "id cutoff large small trend_bars key_level exit_level")
    large = list(_bars(c["large"], c["cutoff"]))
    small = list(_bars(c["small"], c["cutoff"]))
    n = whole(c["trend_bars"], "trend_bars")
    resistance = positive(c["key_level"], "key_level")
    exit_level = positive(c["exit_level"], "exit_level")
    if n < 2 or exit_level >= resistance:
        raise ValueError("need at least two trend bars and a lower exit level")
    j = 0
    tracking = False
    rows = []
    prev = None
    for t, high, _, close in small:
        while j < len(large) and large[j][0] <= t:
            j += 1
        closes = [r[3] for r in large[max(0, j-n):j]]
        down = len(closes) == n and all(a > b for a, b in zip(closes, closes[1:]))
        state = "waiting" if j >= n else "insufficient"
        if tracking:
            if not down or close >= resistance:
                state, tracking = "invalidated", False
            elif close <= exit_level:
                state, tracking = "exit", False
            else:
                state = "tracking"
        elif down and prev is not None and prev < resistance <= high and exit_level < close < resistance:
            state, tracking = "confirmed", True
        rows.append(dict(end=t.isoformat(), available=j, down=down, state=state))
        prev = close
    return dict(rows=rows, warnings=["只回放已收盘信号。下一可交易时点、滑点、成本和退出成交均未知。"])


def range_retest(c, *, ordered=False):
    exact(c, "id cutoff bars lookback wait_bars tolerance")
    data = list(_bars(c["bars"], c["cutoff"], ordered))
    n = whole(c["lookback"], "lookback")
    wait = whole(c["wait_bars"], "wait_bars")
    tol = number(c["tolerance"], "tolerance", 0)
    if tol >= 1:
        raise ValueError("tolerance must be a fraction below 1")
    active = None
    rows = []
    for i, (t, _, low, close) in enumerate(data):
        if i < n:
            continue
        if active is None:
            prior = data[i-n:i]
            top = max(x[1] for x in prior)
            bottom = min(x[2] for x in prior)
            state = "inside"
            if close > top:
                active = i
                state = "breakout"
        else:
            if low < top*(1-tol):
                state, active = "failed", None
            elif low <= top*(1+tol) and close >= top:
                state, active = "confirmed", None
            elif i-active >= wait:
                state, active = "expired", None
            else:
                state = "pending"
        rows.append(dict(end=t if ordered else t.isoformat(), top=top, bottom=bottom, state=state))
    return dict(rows=rows, pending=active is not None,
                counts={s: sum(r["state"] == s for r in rows)
                        for s in ("breakout", "confirmed", "failed", "expired")},
                warnings=["箱体以此前高低点定义，不检验横盘强度。收盘后才知道结果，未模拟下一期成交。"])


def failed_breakout(c, *, ordered=False):
    exact(c, "id cutoff bars lookback wait_bars")
    data = list(_bars(c["bars"], c["cutoff"], ordered))
    n = whole(c["lookback"], "lookback")
    wait = whole(c["wait_bars"], "wait_bars")
    rows = []
    active = None
    for i, (t, high, _, close) in enumerate(data):
        if i < n:
            continue
        if active is None:
            level = max(r[1] for r in data[i-n:i])
            if high <= level:
                continue
            if close <= level:
                state = "intraday_only"
            else:
                active = i
                state = "breakout"
        elif close < level:
            state, active = "failed_breakout", None
        elif i-active >= wait:
            state, active = "expired", None
        else:
            state = "waiting"
        rows.append(dict(end=t if ordered else t.isoformat(), level=level, state=state))
    return dict(rows=rows, pending=active is not None,
                confirmed=sum(r["state"] == "failed_breakout" for r in rows),
                warnings=["未收盘数据不参与判断。只记录当时可见的事件，不回填前高日期。"])
