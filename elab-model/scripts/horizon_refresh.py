"""One set of fixed C11/C12 or F03 contracts, priced from a validated quote book."""
from decimal import Decimal
import math

from bull_call import fields, iso_day, money, rounded
import strategy_refresh
from term_scenarios import _call


_COMMON = "strategy name symbol expiry strikes fees budget shocks"
_TERM = "far_expiry rate yield_pct iv_shift"
_HEDGE = "portfolio beta"


def _require(condition, code="invalid_spec"):
    if not condition:
        raise ValueError(code)


def _bounded(value, lower, upper):
    _require(type(value) in (int, float) and lower <= value <= upper)
    return float(value)


def _decimal(value):
    return Decimal(str(value))


def validate(spec):
    """Check strategy-specific fields after the desk's common checks."""
    try:
        _require(isinstance(spec, dict) and spec["strategy"] in ("C11", "C12", "F03"))
        hedge = spec["strategy"] == "F03"
        fields(spec, _COMMON + " " + (_HEDGE if hedge else _TERM))
        strikes = spec["strikes"]
        _require(isinstance(strikes, list) and len(strikes) == (1 if hedge else 2))
        clean = dict(spec, strikes=[money(k) / 100 for k in strikes], shocks=list(spec["shocks"]))
        _require(all(clean["strikes"]))
        if hedge:
            value = _bounded(spec["portfolio"], 0, 1_000_000_000_000)
            cents = _decimal(value) * 100
            _require(cents > 0 and cents == int(cents))
            beta = _bounded(spec["beta"], 0, 10)
            _require(all(_decimal(beta) * _decimal(s) >= -100 for s in clean["shocks"]))
            return dict(clean, portfolio=value, beta=beta)

        near, far = iso_day(spec["expiry"]), iso_day(spec["far_expiry"])
        _require(far > near and strategy_refresh._trading_day(far))
        _require((strikes[0] == strikes[1]) == (spec["strategy"] == "C11"))
        return dict(clean, rate=_bounded(spec["rate"], -100, 100),
                    yield_pct=_bounded(spec["yield_pct"], 0, 100),
                    iv_shift=_bounded(spec["iv_shift"], -1000, 1000))
    except (ValueError, TypeError, KeyError, ArithmeticError):
        raise ValueError("invalid_spec") from None


def legs(spec):
    """Preserve the requested near/far order even when the strikes descend."""
    if spec["strategy"] == "F03":
        return [("put", spec["expiry"], spec["strikes"][0])]
    return [("call", spec["expiry"], spec["strikes"][0]),
            ("call", spec["far_expiry"], spec["strikes"][1])]


def _natural(spec, book):
    """Return debit and excess over mid, in cents per set of standard options."""
    try:
        expected, rows = legs(spec), book["quotes"]
        spot = money(book["spot"])
        _require(spot > 0 and isinstance(rows, list) and len(expected) == len(rows),
                 "invalid_snapshot")
        debit = spread = 0
        for (kind, expiry, strike), row in zip(expected, rows):
            _require((kind, expiry, strike) == (row["kind"], row["expiry"], row["strike"]),
                     "invalid_snapshot")
            bid, ask = money(row["bid"]), money(row["ask"])
            upper, other = (spot, money(strike)) if kind == "call" else (money(strike), spot)
            _require(0 < bid <= ask and bid <= upper and ask >= upper - other, "invalid_snapshot")
            debit += -bid if expiry == spec["expiry"] and kind == "call" else ask
            spread += ask - bid
        return debit * 100, spread * 50
    except (ValueError, TypeError, KeyError, ArithmeticError):
        raise ValueError("invalid_snapshot") from None


def _scenario(first, second, cost):
    """The displayed components are rounded separately. Charge the full set once."""
    return [rounded(first), rounded(second)], rounded(first + second - _decimal(cost))


def _spread(spec, spot, quote, cost):
    near, far = spec["strikes"]
    days = (iso_day(spec["far_expiry"]) - iso_day(spec["expiry"])).days
    iv = quote.get("iv")
    _require(iv is not None, "missing_iv")
    _require(type(iv) in (int, float) and math.isfinite(iv) and iv > 0, "invalid_snapshot")
    shifted = float(_decimal(iv) + _decimal(spec["iv_shift"]) / 100)
    _require(shifted > 0)

    def position(shock):
        price = _decimal(spot) * (1 + _decimal(shock) / 100)
        long_call = _call(float(price), far, days, shifted, spec["rate"] / 100,
                          spec["yield_pct"] / 100)
        obligation = min(0, _decimal(near) - price) * 100
        return _scenario(obligation, _decimal(long_call) * 100, cost)

    flat, flat_pnl = position(0)
    scenarios, breakdown = [], []
    for shock in spec["shocks"]:
        components, pnl = position(shock)
        scenarios.append([shock, pnl])
        breakdown.append(components)
    metrics = [["近月平盘估算盈亏", flat_pnl, "USD"], ["远月剩余期限", days, "天"],
               ["远月情景 IV", rounded(shifted * 100, 4), "%"],
               ["平盘时远月估值", flat[1], "USD"],
               ["连续复利年利率", spec["rate"], "%"], ["年股息率", spec["yield_pct"], "%"]]
    notes = [
        "卖近月、买远月 Call 各一张，开仓按远月卖价减近月买价，每张对应 100 股。",
        "情景为近月到期时的估算盈亏。平盘指标假设标的价格不变。"
        "按远月报价 IV 加指定位移，以欧式 Black–Scholes 模型和剩余自然日 ÷ 365 估价，扣近月内在价值和成本。",
        "未计提前指派、展期、离散股息、融资和退出滑点。近月实物交割可能需交付 100 股，"
        "远月买权仍在。预算只检查开仓支出，不能据此确定保证金或最大亏损。",
    ]
    if near < far:
        notes.append("远月行权价更高，标的大涨时近月交割义务可能超过远月价值，亏损可超过开仓支出。")
    return metrics, scenarios, breakdown, notes


def _hedge(spec, spot, cost):
    strike = spec["strikes"][0]
    portfolio, beta = spec["portfolio"], spec["beta"]
    scenarios, breakdown, details = [], [], []
    downside = min(spec["shocks"], default=0)
    for shock in spec["shocks"]:
        move = _decimal(shock) / 100
        unhedged = _decimal(portfolio) * _decimal(beta) * move
        payout = max(_decimal(strike) - _decimal(spot) * (1 + move), 0) * 100
        components, pnl = _scenario(unhedged, payout, cost)
        scenarios.append([shock, pnl])
        breakdown.append(components)
        if shock == downside and shock < 0:
            details = [[f"ETF {shock:g}% 时裸组合盈亏", rounded(unhedged), "USD"],
                       [f"ETF {shock:g}% 时赔付", rounded(payout), "USD"],
                       [f"ETF {shock:g}% 时保护净贡献", rounded(payout - _decimal(cost)), "USD"]]
    metrics = [["组合期初市值", portfolio, "USD"], ["ETF 现价名义金额", rounded(spot * 100), "USD"],
               ["行权价相对现价", rounded((strike / spot - 1) * 100), "%"],
               ["组合假设 β", beta, ""], ["单期成本占组合", rounded(cost / portfolio * 100, 4), "%"]]
    notes = [
        "按卖价买入一张 ETF Put，每张对应 100 股。预算仅核对本期支出，未计续保。",
        "冲击指 ETF 到期涨跌幅。组合期初市值不含保险，假设组合涨跌幅等于 β 乘以 ETF 涨跌幅。"
        "情景盈亏为组合盈亏加上 Put 到期内在价值，再扣成本。",
        "β 由用户假设，未从持仓估算。若组合下跌而 ETF 仍高于行权价，Put 到期赔付为零。"
        "代理保护无法保证组合亏损下限。实物行权前需核对可交付份额。",
    ]
    return metrics + details, scenarios, breakdown, notes


def evaluate(spec, book):
    """The caller has already checked quote timestamps, depth and contract identity."""
    spec = validate(spec)
    hedge = spec["strategy"] == "F03"
    debit, excess = _natural(spec, book)
    known = spec["fees"] is not None
    total = debit + (money(spec["fees"]) if known else 0)
    bound = spec["strikes"][0] if hedge else book["spot"]
    _require(debit > 0 and total < money(bound) * 100, "invalid_debit")
    left = money(spec["budget"]) - total
    cost = total / 100
    if hedge:
        metrics, scenarios, breakdown, notes = _hedge(spec, book["spot"], cost)
    else:
        try:
            metrics, scenarios, breakdown, notes = _spread(spec, book["spot"], book["quotes"][-1], cost)
        except ArithmeticError:
            raise ValueError("invalid_snapshot") from None
    metrics.insert(0, ["每组含费支出" if known else "每组费前支出", cost, "USD"])
    metrics.extend([["预算余额" if known else "费前预算余额", left / 100, "USD"],
                    ["较中间价多付", excess / 100, "USD"]])
    if not known:
        notes.insert(0, "费用未知，支出和盈亏均按费前计算。费前未超预算时，仍需核对费用。")
    if any(_decimal(a) + _decimal(b) - _decimal(cost) != _decimal(pnl)
           for (a, b), (_, pnl) in zip(breakdown, scenarios)):
        notes.append("情景盈亏先合计再取整到美分，与分项显示值相加再扣成本可能相差一美分。")
    notes.append("按每腿盘口估算开仓成本，实际成交价可能不同。")
    return dict(metrics=metrics, scenarios=scenarios, breakdown=breakdown, notes=notes,
                within_budget=left >= 0 if known or left < 0 else None,
                sides=["buy"] if hedge else ["sell", "buy"])
