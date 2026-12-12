"""Read a local scenario or compare several user-defined positions. Python 3.9+."""
import argparse
import json
import math
from datetime import date
from pathlib import Path

import options_desk as desk
from strategy_inputs import exact, number, positive, required, whole, vector
from strategy_paths import (hedge_compare, insurance, inverse_overlay, long_vol,
                            stock_variant, two_sided, wheel)
from strategy_portfolio import barbell, core_satellite
from strategy_signals import failed_breakout, pullback, range_retest, skew, term_iv
from term_scenarios import calendar, diagonal

METHODS = {
    "A03": insurance, "A06": wheel, "A10": stock_variant,
    "C05": two_sided, "C11": calendar, "C12": diagonal,
    "E05": skew, "E06": term_iv,
    "F01": inverse_overlay, "F03": hedge_compare, "F04": long_vol,
    "F05": core_satellite, "F06": barbell,
    "G01": pullback, "G02": range_retest, "G03": failed_breakout,
}

# Each tuple is (option type, signed contracts per spread), in increasing strike order.
# A named structure provides validation, never a default quote, date, size or strike.
PATTERNS = {
    "B05": [("call", 1), ("call", -2)],
    "A09": [("call", 1), ("put", -1)],
    "A12": [("call", -1)],
    "A11": [("put", 1)],
    "A04": [("call", -1)],
    "A02": [('put', 1)],
    "A07": [('put', 1), ('call', -1)],
    "B04": [('put', -1), ('put', 1)],
    "A01": [('call', 1)],
    "A08": [('call', 1)],
    "B01": [('call', 1), ('call', -1)],
    "B03": [('call', -1), ('call', 1)],
    "B06": [('call', -1), ('call', 2)],
    "C01": [('call', 1), ('put', 1)],
    "C02": [('put', 1), ('call', 1)],
    "C06": [('put', 1), ('put', -1), ('call', -1), ('call', 1)],
    "C07": [('call', 1), ('call', -2), ('call', 1)],
    "C08": [('call', 1), ('call', -2), ('call', 1)],
    "C09": [('call', 1), ('call', -1), ('call', -1), ('call', 1)],
    "C10": [('put', -1), ('call', 1)],
}
STANDALONE = {
    "B05": "高行权价以上每组净空一份看涨，上涨亏损无上限。被指派时买腿不会自动补足交割。",
    "A09": "到期每单位价格变化的敞口与等量持股相同，净损益还要比较成本。没有现股股息。实物卖 Put 被指派须准备行权价乘交割数量的现金，保证金不等于最大亏损。",
    "A12": "仅做风险识别。无覆盖卖出 Call 的上行亏损无上限，保证金和样本最差值都不能封顶。",
    "A11": "单独买 Put，未计持股。实物行权需要交付标的，缺股可能形成空头。",
}
WITH_STOCK = {"A04", "A07", "A02"}


def expiry(c):
    exact(c, "id dte strikes premiums stock_cost shares contracts multiplier prices fees")
    k = c["id"]
    pattern = PATTERNS[k]
    dte = whole(c["dte"], "dte")
    scale = whole(c["contracts"], "contracts") * positive(c["multiplier"], "multiplier")
    shares = number(c.get("shares", 0), "shares", 0)
    if k in STANDALONE and shares:
        raise ValueError("this preset excludes stock, check the actual legs")
    if bool(shares) != ("stock_cost" in c):
        raise ValueError("provide shares and stock_cost together")
    cost = number(c.get("stock_cost", 0), "stock_cost", 0)
    strikes = vector(c["strikes"], "strikes")
    premiums = vector(c["premiums"], "premiums")
    prices = vector(c["prices"], "prices")
    if len(strikes) != len(pattern) or len(premiums) != len(pattern) or min(strikes) <= 0:
        raise ValueError("need one positive strike and one nonnegative quote per option")
    if k in ("C01", "A09"):
        if strikes[0] != strikes[1]:
            raise ValueError("this structure requires equal strikes")
    elif any(x >= y for x, y in zip(strikes, strikes[1:])):
        raise ValueError("strikes must increase")
    if k == "C07" and not math.isclose(strikes[1]-strikes[0], strikes[2]-strikes[1], abs_tol=1e-9):
        raise ValueError("wing widths inconsistent with C07")

    if k == "C08" and math.isclose(strikes[1]-strikes[0], strikes[2]-strikes[1], abs_tol=1e-9):
        raise ValueError("wing widths inconsistent with C08")

    if k in WITH_STOCK and shares < scale:
        raise ValueError(f"insufficient stock: short by {scale-shares:g} shares; check actual legs in options_desk")
    fees = number(c.get("fees", 0), "fees", 0)
    opts = [dict(type=t, side="long" if q > 0 else "short", ratio=abs(q), dte=dte,
                 strike=x, premium=p) for (t, q), x, p in zip(pattern, strikes, premiums)]
    physical = ([dict(type="stock", side="long", price=cost, ratio=shares / scale)]
                if shares else [])
    legs = desk.parse_legs(physical + opts)
    cash = desk.entry_cash(legs) - fees / scale
    profile = desk.payoff_profile(legs, cash)
    premium = desk.entry_cash(desk.option_legs(legs)) * scale
    rows = []
    for x in prices:
        stock = (x - cost) * shares
        total = desk.expiry_pl(legs, x, cash) * scale
        rows.append(dict(price=x, stock=round(stock, 6), options=round(total-stock+fees, 6),
                         total=round(total, 6)))
    warnings = ["单一标的、相同到期、普通线性兑付。按到期价计算，未模拟提前指派、股息、滑点、税费或融资。"]
    if k in STANDALONE:
        warnings.append(STANDALONE[k])
    if "fees" not in c:
        warnings.append("未提供交易费用，未扣费。")
    if shares and k in WITH_STOCK and shares > scale:
        warnings.append(f"另有 {shares-scale:g} 股未匹配该结构，已计入总损益。")
    if any(q < 0 for _, q in pattern):
        warnings.append("卖腿可能先被指派，交割资金与到期损益分开核对。")
    return dict(option_cash=round(premium, 6), fees=fees, legs=physical+opts, rows=rows,
                max_pl=desk.r4(None if profile["max_profit"] is None else profile["max_profit"]*scale),
                min_pl=desk.r4(None if profile["max_loss"] is None else profile["max_loss"]*scale),
                breakevens=profile["breakevens"], breakeven_ranges=profile["breakeven_ranges"],
                dte=dte, warnings=warnings)


def calculate(data):
    if not isinstance(data, dict):
        raise ValueError("expected JSON object")
    required(data, "source", "as_of", "currency", "cases")
    exact(data, "source as_of currency cases")
    date.fromisoformat(data["as_of"])
    if not all(isinstance(data[x], str) and data[x].strip() for x in ("source", "currency")):
        raise ValueError("source and currency must be text")
    if not isinstance(data["cases"], list) or not data["cases"]:
        raise ValueError("empty cases")
    out = []
    for c in data["cases"]:
        if not isinstance(c, dict):
            raise ValueError("expected case object")
        k = c["id"]
        if k == "F01" and data["currency"] != "USD":
            raise ValueError("F01 uses USD prices, BTC settlement")
        if k in ("E05", "E06") and c["observed"][:10] != data["as_of"]:
            raise ValueError("observation date does not match as_of")
        if k in ("G01", "G02", "G03") and c["cutoff"][:10] > data["as_of"]:
            raise ValueError("cutoff beyond as_of")
        if k in PATTERNS:
            result = expiry(c)
        elif k in METHODS:
            result = METHODS[k](c)
        else:
            raise ValueError(f"unsupported case {k}")
        out.append(dict(id=k, **result))
    if len({r.get("dte", r.get("near_days")) for r in out if "dte" in r or "near_days" in r}) > 1:
        for row in out:
            row.setdefault("warnings", []).append("各方案到期日不同，不能当作同日损益直接比较。")
    return dict(source=data["source"], as_of=data["as_of"], currency=data["currency"], cases=out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path, help="local JSON")
    args = parser.parse_args()
    try:
        data = json.loads(args.config.read_text(encoding="utf-8"))
        print(json.dumps(calculate(data), ensure_ascii=False, allow_nan=False))
    except (ValueError, OSError, KeyError, IndexError, TypeError, ArithmeticError, desk.InputError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
