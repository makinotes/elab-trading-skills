#!/usr/bin/env python3
"""Options desk models for the user's own trades (standard library only).

Subcommands:
  check   pre-trade check: compare a proposed multi-leg trade with the user's own rules
          (days to expiry, short-leg delta, width, credit / width, earnings, margin budget,
          cash to take assignment), then expiry and holding-period P/L
  roll    close the current legs and open new ones: net credit or debit, P/L locked in,
          new max loss / breakeven including all cash collected so far, roll-count rules
  assign  what happens if short legs are assigned: shares, cash needed, effective cost
  margin  Reg-T style margin estimate with the formula spelled out

Legs: {"type": "put"|"call"|"stock", "side": "long"|"short", "strike", "premium" (per share,
positive; for stock the entry price), "ratio" (default 1), "dte", "iv", "delta", "mark"}.
Holding-period values use Black-Scholes (European, no dividends) with the IV held constant.

All inputs are user-supplied local JSON; nothing is fetched. stdout carries JSON only, errors
go to stderr with exit code 1. Outputs describe arithmetic under the stated inputs; they are
not trade instructions, probabilities of profit or recommendations.
"""
import argparse
import json
import math
import sys
from datetime import date

DEFAULT_MULTIPLIER = 100
SPOT_MOVES = (-0.15, -0.10, -0.05, 0.0, 0.05, 0.10, 0.15)
KNOWN_STRUCTURE_RULES = {"dte_min", "dte_max", "short_delta_min", "short_delta_max", "width_max",
                         "width_max_steps", "strike_step", "credit_to_width_max", "credit_to_width_min",
                         "avoid_earnings", "take_profit", "note"}
KNOWN_TOP_RULES = {"source", "structures", "budget", "sell_put", "roll", "note"}
# Settlement method only. Exercise style must be verified separately.
CASH_SETTLED_ROOTS = {"SPX", "SPXW", "XSP", "NDX", "NDXP", "XND", "RUT", "RUTW", "MRUT", "VIX", "VIXW", "DJX", "OEX", "XEO"}


class InputError(Exception):
    pass


def fail(msg):
    raise InputError(msg)


def load_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        fail(f"cannot read JSON {path}: {exc}")


def num(value, name, low=None, high=None, low_open=False):
    try:
        x = float(value)
    except (TypeError, ValueError):
        fail(f"{name} must be a number")
    if not math.isfinite(x):
        fail(f"{name} must be finite")
    if low is not None and (x < low or (low_open and x == low)):
        fail(f"{name} must be {'>' if low_open else '>='} {low}")
    if high is not None and x > high:
        fail(f"{name} must be <= {high}")
    return x


def r4(x):
    return None if x is None else round(x, 4)


# ------------------------------------------------------------------ display helpers

def d_money(x):
    if x is None:
        return "无上限"
    return f"{x:,.0f}" if abs(x - round(x)) < 1e-9 else f"{x:,.2f}"


def d_px(x):
    return "—" if x is None else f"{x:.2f}"


def d_pct(x, signed=False):
    if x is None:
        return "—"
    return f"{x * 100:+.1f}%" if signed else f"{x * 100:.1f}%"


def md_table(header, rows):
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(lines)


def md_list(items):
    return "\n".join(f"- {x}" for x in items) if items else "- 无"


# ------------------------------------------------------------------ legs

def parse_legs(raw, name="legs", need_premium=True):
    if not isinstance(raw, list) or not raw:
        fail(f"{name} must be a non-empty list")
    legs = []
    for i, lg in enumerate(raw):
        if not isinstance(lg, dict):
            fail(f"{name}[{i}] must be an object")
        t = str(lg.get("type", "")).lower()
        side = str(lg.get("side", "")).lower()
        if t not in ("put", "call", "stock"):
            fail(f"{name}[{i}].type must be put, call or stock")
        if side not in ("long", "short"):
            fail(f"{name}[{i}].side must be long or short")
        leg = dict(type=t, side=side, sign=1 if side == "long" else -1,
                   ratio=num(lg.get("ratio", 1), f"{name}[{i}].ratio", 0, low_open=True))
        if t == "stock":
            leg["strike"] = None
            leg["premium"] = num(lg.get("premium", lg.get("price")), f"{name}[{i}].premium (entry price)", 0)
            leg["dte"] = None
        else:
            leg["strike"] = num(lg.get("strike"), f"{name}[{i}].strike", 0, low_open=True)
            leg["premium"] = (num(lg.get("premium"), f"{name}[{i}].premium", 0) if need_premium or lg.get("premium") is not None
                              else None)
            dte = lg.get("dte")
            if dte is not None:
                dte = num(dte, f"{name}[{i}].dte", 0)
                if not dte.is_integer() or isinstance(lg["dte"], bool):
                    fail(f"{name}[{i}].dte must be a whole number of days")
                dte = int(dte)
            leg["dte"] = dte
        leg["iv"] = None if lg.get("iv") is None else num(lg["iv"], f"{name}[{i}].iv", 0, 5, low_open=True)
        leg["delta"] = None if lg.get("delta") is None else num(lg["delta"], f"{name}[{i}].delta", -1, 1)
        leg["mark"] = None if lg.get("mark") is None else num(lg["mark"], f"{name}[{i}].mark", 0)
        legs.append(leg)
    # Validate every command at the same boundary, including both sides of a roll.
    common_dte(legs)
    return legs


def option_legs(legs):
    return [lg for lg in legs if lg["type"] != "stock"]


def common_dte(legs):
    opts = option_legs(legs)
    dtes = {lg["dte"] for lg in opts}
    if len(opts) > 1 and None in dtes:
        fail("dte is required on every option in a multi-option position to verify a common expiry")
    if len(dtes) > 1:
        fail("legs with different expiries are not supported yet (calendars / diagonals)")
    return dtes.pop() if dtes else None


def intrinsic(lg, s):
    if lg["type"] == "call":
        return max(s - lg["strike"], 0.0)
    if lg["type"] == "put":
        return max(lg["strike"] - s, 0.0)
    return s


def expiry_pl(legs, s, cash_per_share):
    """Per-share P/L at expiry for one unit of the structure, plus cash already received."""
    total = cash_per_share
    for lg in legs:
        total += lg["sign"] * lg["ratio"] * intrinsic(lg, s)
    return total


def entry_cash(legs):
    """Cash received at entry per share (positive = net credit)."""
    return sum(-lg["sign"] * lg["ratio"] * lg["premium"] for lg in legs)


def payoff_profile(legs, cash_per_share):
    strikes = sorted({lg["strike"] for lg in legs if lg["strike"]})
    points = [0.0] + strikes
    values = [expiry_pl(legs, p, cash_per_share) for p in points]
    values = [0.0 if abs(x) < 1e-10 else x for x in values]
    slope = sum(lg["sign"] * lg["ratio"] for lg in legs if lg["type"] in ("call", "stock"))
    roots = {p for p, v in zip(points, values) if v == 0}
    ranges = []

    def flat(a, b):
        if ranges and ranges[-1][1] == a:
            ranges[-1][1] = b
        else:
            ranges.append([a, b])

    for a, b, va, vb in zip(points, points[1:], values, values[1:]):
        if va == vb == 0:
            flat(a, b)
        elif va * vb < 0:
            roots.add(a + (b - a) * (-va) / (vb - va))
    if abs(slope) <= 1e-12:
        if values[-1] == 0:
            flat(points[-1], None)
    elif values[-1] * slope < 0:
        roots.add(points[-1] - values[-1] / slope)
    isolated = {r4(x) for x in roots if not any(a <= x and (b is None or x <= b) for a, b in ranges)}
    return dict(max_profit=None if slope > 1e-12 else max(values),
                max_loss=None if slope < -1e-12 else min(values),
                breakevens=sorted(isolated),
                breakeven_ranges=[[r4(a), r4(b)] for a, b in ranges])


def breakeven_text(profile):
    labels = [d_px(p) for p in profile["breakevens"]]
    labels.extend(f"{d_px(a)} 及以上" if b is None else f"{d_px(a)} 至 {d_px(b)}（含两端）"
                  for a, b in profile["breakeven_ranges"])
    return "、".join(labels) or "—"


# ------------------------------------------------------------------ Black-Scholes

def n_cdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def n_pdf(x):
    return math.exp(-0.5 * x * x) / math.sqrt(2 * math.pi)


def bs(lg, s, t_years, r):
    """Price and greeks of one option leg (per share, unsigned)."""
    k, sigma = lg["strike"], lg["iv"]
    if t_years <= 0 or sigma is None:
        return dict(price=intrinsic(lg, s), delta=None, gamma=None, theta=None, vega=None)
    st = sigma * math.sqrt(t_years)
    d1 = (math.log(s / k) + (r + 0.5 * sigma * sigma) * t_years) / st
    d2 = d1 - st
    disc = math.exp(-r * t_years)
    if lg["type"] == "call":
        price = s * n_cdf(d1) - k * disc * n_cdf(d2)
        delta = n_cdf(d1)
        theta = -s * n_pdf(d1) * sigma / (2 * math.sqrt(t_years)) - r * k * disc * n_cdf(d2)
    else:
        price = k * disc * n_cdf(-d2) - s * n_cdf(-d1)
        delta = n_cdf(d1) - 1
        theta = -s * n_pdf(d1) * sigma / (2 * math.sqrt(t_years)) + r * k * disc * n_cdf(-d2)
    return dict(price=price, delta=delta, gamma=n_pdf(d1) / (s * st),
                theta=theta / 365, vega=s * n_pdf(d1) * math.sqrt(t_years) / 100)


def holding_value(legs, s, days_elapsed, r):
    total = 0.0
    for lg in legs:
        if lg["type"] == "stock":
            total += lg["sign"] * lg["ratio"] * s
        else:
            t = max(lg["dte"] - days_elapsed, 0) / 365
            total += lg["sign"] * lg["ratio"] * bs(lg, s, t, r)["price"]
    return total


def can_price(legs):
    return all(lg["iv"] is not None and lg["dte"] is not None for lg in option_legs(legs))


def holding_grid(legs, spot, r, scale):
    dte = common_dte(legs)
    cost = sum(lg["sign"] * lg["ratio"] * lg["premium"] for lg in legs)
    cols = sorted({min(7, dte), dte // 2, dte}) if dte else [0]
    rows = []
    for mv in SPOT_MOVES:
        s = spot * (1 + mv)
        rows.append([mv] + [(holding_value(legs, s, d, r) - cost) * scale for d in cols])
    return cols, rows


def position_greeks(legs, spot, r, scale):
    out = dict(delta=0.0, gamma=0.0, theta=0.0, vega=0.0)
    for lg in legs:
        if lg["type"] == "stock":
            out["delta"] += lg["sign"] * lg["ratio"] * scale
            continue
        g = bs(lg, spot, lg["dte"] / 365, r)
        for k in out:
            out[k] += lg["sign"] * lg["ratio"] * g[k] * scale
    return {k: r4(v) for k, v in out.items()}


# ------------------------------------------------------------------ structure helpers

def stock_balance(legs):
    return sum(lg["sign"] * lg["ratio"] for lg in legs if lg["type"] == "stock")


def call_shortfall(legs):
    calls = sum(lg["sign"] * lg["ratio"] for lg in legs if lg["type"] == "call")
    return max(0, -calls - stock_balance(legs)) if any(lg["type"] == "call" and lg["sign"] < 0 for lg in legs) else 0


def classify(legs, settlement="physical"):
    opts = option_legs(legs)
    stocks = [lg for lg in legs if lg["type"] == "stock"]
    if len(opts) == 1 and not stocks:
        lg = opts[0]
        return f"{lg['side']}_{lg['type']}"
    if len(opts) == 2 and not stocks:
        long_, short = sorted(opts, key=lambda leg: -leg["sign"])
        if long_["type"] == "call" and long_["sign"] > 0 and short["sign"] < 0:
            if (short["type"] == "put" and long_["strike"] == short["strike"]
                    and long_["ratio"] == short["ratio"]):
                return "synthetic_long"
            if (short["type"] == "call" and long_["strike"] < short["strike"]
                    and 2 * long_["ratio"] == short["ratio"]):
                return "call_ratio"
    if len(opts) == 2 and not stocks and opts[0]["type"] == opts[1]["type"] \
            and opts[0]["sign"] != opts[1]["sign"] and opts[0]["ratio"] == opts[1]["ratio"] and opts[0]["strike"] != opts[1]["strike"]:
        short = next(lg for lg in opts if lg["sign"] < 0)
        long_ = next(lg for lg in opts if lg["sign"] > 0)
        if short["type"] == "put":
            return "bull_put_spread" if short["strike"] > long_["strike"] else "bear_put_spread"
        return "bear_call_spread" if short["strike"] < long_["strike"] else "bull_call_spread"
    if len(opts) == 1 and len(stocks) == 1 and opts[0]["type"] == "call" and opts[0]["sign"] < 0 \
            and stocks[0]["sign"] > 0 and stocks[0]["ratio"] >= opts[0]["ratio"] and settlement == "physical":
        return "covered_call"
    return "custom"


STRUCTURE_CN = dict(synthetic_long="合成现货", call_ratio="看涨比例价差（买一卖二）",
                    bull_put_spread="牛市看跌价差（BPS）", bear_put_spread="熊市看跌价差", bear_call_spread="熊市看涨价差",
                    bull_call_spread="牛市看涨价差（BCS）", short_put="卖出看跌（sell put）", short_call="卖出看涨",
                    long_put="买入看跌", long_call="买入看涨", covered_call="备兑看涨（covered call）", custom="自定义组合")


def vertical_width(legs):
    opts = option_legs(legs)
    if classify(legs) in ("bull_put_spread", "bear_put_spread", "bull_call_spread", "bear_call_spread"):
        return abs(opts[0]["strike"] - opts[1]["strike"])
    return None


def margin_estimate(legs, spot, structure):
    """Per-share requirement for one unit, with the formula used. None when not estimated."""
    opts = option_legs(legs)
    credit = entry_cash(legs)
    if structure in ("bull_put_spread", "bear_call_spread"):
        width, qty = vertical_width(legs), opts[0]["ratio"]
        w = width * qty
        return dict(requirement=w, basis="价宽", formula=f"价宽 {d_px(width)} × 配比 {qty:g}（再减净收 {d_px(credit)} 得最大亏损）",
                    max_loss_basis=w - credit)
    if structure in ("bear_put_spread", "bull_call_spread", "long_put", "long_call"):
        return dict(requirement=-credit, basis="付出的权利金", formula=f"付出的权利金 {d_px(-credit)}")
    if structure == "short_put":
        k, p, qty = opts[0]["strike"], opts[0]["premium"], opts[0]["ratio"]
        otm = max(spot - k, 0.0)
        naked = p + max(0.20 * spot - otm, 0.10 * k)
        return dict(requirement=naked * qty, basis="Reg-T 裸卖口径",
                    formula=f"配比 {qty:g} × (权利金 {d_px(p)} + max(20% × 现价 {d_px(spot)} − 价外 {d_px(otm)}，10% × 行权价 {d_px(k)}))",
                    cash_secured=(k - p) * qty)
    if structure == "short_call":
        k, p, qty = opts[0]["strike"], opts[0]["premium"], opts[0]["ratio"]
        otm = max(k - spot, 0.0)
        naked = p + max(0.20 * spot - otm, 0.10 * spot)
        return dict(requirement=naked * qty, basis="Reg-T 裸卖口径",
                    formula=f"配比 {qty:g} × (权利金 {d_px(p)} + max(20% × 现价 {d_px(spot)} − 价外 {d_px(otm)}，10% × 现价))")
    if structure == "covered_call":
        return dict(requirement=0.0, basis="正股覆盖", formula="已持有正股覆盖，期权本身不另占保证金")
    return None


def parse_trade(cfg):
    spot = num(cfg.get("spot"), "spot", 0, low_open=True)
    mult = num(cfg.get("multiplier", DEFAULT_MULTIPLIER), "multiplier", 0, low_open=True)
    contracts = num(cfg.get("contracts", 1), "contracts", 0, low_open=True)
    legs = parse_legs(cfg.get("legs"))
    return dict(name=str(cfg.get("underlying", "")), currency=str(cfg.get("currency", "")),
                as_of=cfg.get("as_of"), spot=spot, mult=mult, contracts=contracts, legs=legs,
                scale=mult * contracts, rate=cfg.get("rate"),
                kind=cfg.get("underlying_kind"), earnings=cfg.get("earnings_date"),
                account=cfg.get("account") or {}, settlement=settlement_of(cfg))


def settlement_of(cfg):
    """Return (settlement, how) where settlement is 'cash' or 'physical'."""
    given = cfg.get("settlement")
    if given is not None:
        if given not in ("cash", "physical"):
            fail("settlement must be 'cash' or 'physical'")
        return given, "given"
    root = str(cfg.get("underlying", "")).strip().upper().split()[0] if cfg.get("underlying") else ""
    if root in CASH_SETTLED_ROOTS:
        return "cash", "root"
    if cfg.get("underlying_kind") == "index":
        return "physical", "index_unknown"
    return "physical", "default"


def settlement_warnings(t, warnings):
    s, how = t["settlement"]
    if how == "root":
        warnings.append(f"按代码 {t['name']} 判断为现金结算，行权方式另查合约说明")
    elif how == "index_unknown":
        warnings.append("指数期权常见现金结算（如 SPX），也有实物交割的指数 ETF 期权（如 SPY）；没给结算方式，这里按实物交割算，请确认")
    return s


def rate_of(t, warnings):
    if t["rate"] is None:
        warnings.append("没给无风险利率，持有期估值按 0 算")
        return 0.0
    return num(t["rate"], "rate", -0.1, 0.5)


def legs_table(legs, trade):
    rows = []
    for lg in legs:
        side = "买入" if lg["sign"] > 0 else "卖出"
        qty = lg["ratio"] * trade["contracts"]
        if lg["type"] == "stock":
            rows.append([f"{side}正股", f"{lg['ratio']:g}", f"{d_money(qty * trade['mult'])} 股", "—", d_px(lg["premium"]), "—", "—", "—"])
        else:
            rows.append([f"{side}{'看涨' if lg['type'] == 'call' else '看跌'}", f"{lg['ratio']:g}", f"{d_money(qty)} 张",
                         d_px(lg["strike"]), d_px(lg["premium"]),
                         "—" if lg["dte"] is None else f"{lg['dte']} 天",
                         "—" if lg["delta"] is None else f"{lg['delta']:+.2f}",
                         "—" if lg["iv"] is None else d_pct(lg["iv"])])
    return md_table(["腿", "每组配比", "实际数量", "行权价", "权利金或股价", "到期", "Delta", "IV"], rows)


def grid_md(cols, rows):
    head = ["标的价格变动"] + [("到期" if i == len(cols) - 1 else f"过 {d} 天") for i, d in enumerate(cols)]
    body = [[d_pct(mv, signed=True)] + [f"{v:+,.0f}" for v in vals] for mv, *vals in rows]
    return md_table(head, body)


def profile_rows(prof, scale, credit):
    be = breakeven_text(prof)
    return [["收付（整笔）", f"{'收到' if credit >= 0 else '付出'} {d_money(abs(credit) * scale)}"],
            ["到期最多赚", d_money(None if prof["max_profit"] is None else prof["max_profit"] * scale)],
            ["到期最多亏", d_money(None if prof["max_loss"] is None else -prof["max_loss"] * scale)],
            ["盈亏平衡价", be]]


# ------------------------------------------------------------------ check

def cmd_check(args):
    t = parse_trade(load_json(args.trade))
    rules = load_json(args.rules) if args.rules else None
    warnings, checks = [], []
    if any(lg["sign"] < 0 for lg in option_legs(t["legs"])):
        settlement_warnings(t, warnings)
    legs, spot, scale = t["legs"], t["spot"], t["scale"]
    structure = classify(legs, t["settlement"][0])
    credit = entry_cash(legs)
    prof = payoff_profile(legs, credit)
    dte = common_dte(legs)
    margin = margin_estimate(legs, spot, structure)
    margin_total = None if margin is None else margin["requirement"] * scale
    if margin is None:
        warnings.append("这个组合的保证金脚本不估，按券商显示为准")
        shortfall = call_shortfall(legs)
        if t["settlement"][0] == "physical" and shortfall > 0:
            warnings.append(f"正股与买入看涨仍不足以覆盖卖出看涨，上涨方向还差 {d_money(shortfall * scale)} 股")

    def add(name, rule_text, actual_text, ok):
        status = "缺数据" if ok is None else ("符合" if ok else "不符合")
        checks.append(dict(rule=name, rule_value=rule_text, actual=actual_text, status=status))

    if rules is None:
        warnings.append("没有提供你的规则文件，只算这张单子的数，不做规则核对")
        srules, budget, sp_rules = {}, {}, {}
    else:
        unknown_top = sorted(set(rules) - KNOWN_TOP_RULES)
        srules = (rules.get("structures") or {}).get(structure)
        if srules is None:
            warnings.append(f"你的规则里没有「{STRUCTURE_CN[structure]}」这一类，结构类规则不核对")
            srules = {}
        unknown = sorted(set(srules) - KNOWN_STRUCTURE_RULES) + unknown_top
        if unknown:
            warnings.append("这些规则脚本还不会自动核对：" + "、".join(unknown))
        budget = rules.get("budget") or {}
        sp_rules = rules.get("sell_put") or {}

    shorts = [lg for lg in option_legs(legs) if lg["sign"] < 0]
    r = rate_of(t, warnings) if can_price(legs) else 0.0

    if "dte_min" in srules or "dte_max" in srules:
        lo, hi = srules.get("dte_min"), srules.get("dte_max")
        txt = f"{lo if lo is not None else '—'}～{hi if hi is not None else '—'} 天"
        add("到期天数", txt, "—" if dte is None else f"{dte} 天",
            None if dte is None else ((lo is None or dte >= lo) and (hi is None or dte <= hi)))
    if "short_delta_min" in srules or "short_delta_max" in srules:
        lo, hi = srules.get("short_delta_min"), srules.get("short_delta_max")
        for lg in shorts:
            dv, est = lg["delta"], False
            if dv is None and lg["iv"] is not None and lg["dte"]:
                dv, est = bs(lg, spot, lg["dte"] / 365, r)["delta"], True
            a = None if dv is None else abs(dv)
            add(f"卖腿 Delta（行权价 {d_px(lg['strike'])}）", f"{lo if lo is not None else '—'}～{hi if hi is not None else '—'}",
                "—" if a is None else f"{a:.2f}{'（按 IV 估算）' if est else ''}",
                None if a is None else ((lo is None or a >= lo) and (hi is None or a <= hi)))
    width = vertical_width(legs)
    if "width_max" in srules or "width_max_steps" in srules:
        wmax = srules.get("width_max")
        txt = d_px(wmax) if wmax is not None else None
        if wmax is None:
            step = srules.get("strike_step")
            if step:
                wmax = srules["width_max_steps"] * step
                txt = f"{srules['width_max_steps']} 档 × {d_px(step)} = {d_px(wmax)}"
            else:
                txt = f"{srules['width_max_steps']} 档（没给行权价间隔，没法换算）"
        add("价宽", txt, "—" if width is None else d_px(width),
            None if width is None or wmax is None else width <= wmax + 1e-9)
    if width and ("credit_to_width_max" in srules or "credit_to_width_min" in srules):
        ratio = credit / (width * shorts[0]["ratio"])
        lo, hi = srules.get("credit_to_width_min"), srules.get("credit_to_width_max")
        add("收到的权利金 / 价宽", f"{d_pct(lo) if lo is not None else '—'}～{d_pct(hi) if hi is not None else '—'}",
            d_pct(ratio), (lo is None or ratio >= lo) and (hi is None or ratio <= hi))
    if srules.get("avoid_earnings"):
        ed = t["earnings"]
        if ed and t["as_of"] and dte is not None:
            try:
                days_to = (date.fromisoformat(str(ed)) - date.fromisoformat(str(t["as_of"]))).days
            except ValueError:
                fail("earnings_date and as_of must be ISO dates")
            add("持仓期间避开财报", "避开", f"财报在 {days_to} 天后，到期在 {dte} 天后", not (0 <= days_to <= dte))
        else:
            add("持仓期间避开财报", "避开", "没给财报日期或今天日期", None)
    acct = t["account"]
    if budget.get("options_margin_total") is not None:
        used = acct.get("options_margin_used")
        tot = budget["options_margin_total"]
        after = None if used is None or margin_total is None else used + margin_total
        add("期权总保证金预算", d_money(tot), "—" if after is None else f"加上这笔后 {d_money(after)}",
            None if after is None else after <= tot)
    if budget.get("per_underlying_max") is not None:
        used = acct.get("underlying_margin_used", 0)
        after = None if margin_total is None else used + margin_total
        add("单个标的保证金上限", d_money(budget["per_underlying_max"]), "—" if after is None else f"加上这笔后 {d_money(after)}",
            None if after is None else after <= budget["per_underlying_max"])
    if structure == "short_put" and sp_rules:
        if sp_rules.get("index_only"):
            kind = t["kind"]
            add("卖看跌只做指数", "只做指数", kind or "没说明标的类型", None if not kind else kind == "index")
        if sp_rules.get("size_by_cash"):
            need = shorts[0]["strike"] * shorts[0]["ratio"] * scale
            cash = acct.get("cash")
            if t["settlement"][0] == "cash":
                add("手数按接盘现金定", f"现金结算，标的跌到 0 时最多要付 {d_money(need)}",
                    "—" if cash is None else f"现金 {d_money(cash)}", None if cash is None else cash >= need)
            else:
                add("手数按接盘现金定", f"接盘要 {d_money(need)}", "—" if cash is None else f"现金 {d_money(cash)}",
                    None if cash is None else cash >= need)

    ok = sum(c["status"] == "符合" for c in checks)
    bad = sum(c["status"] == "不符合" for c in checks)
    miss = sum(c["status"] == "缺数据" for c in checks)
    for lg in option_legs(legs):
        if t["settlement"][0] == "physical" and lg["type"] == "put" and lg["sign"] < 0 and lg["strike"] > spot * 1.1:
            warnings.append("卖出的看跌已深度价内，美式期权可能被提前行权")
            break

    out = dict(model="options_desk.check", underlying=t["name"], currency=t["currency"], as_of=t["as_of"],
               structure=structure, spot=spot, contracts=t["contracts"], multiplier=t["mult"],
               entry_cash_per_share=r4(credit), profile={k: (r4(v) if not isinstance(v, list) else v) for k, v in prof.items()},
               margin=None if margin is None else {k: (r4(v) if isinstance(v, float) else v) for k, v in margin.items()},
               margin_total=r4(margin_total), checks=checks, summary=dict(ok=ok, fail=bad, missing=miss))
    grid_md_s = None
    if can_price(legs) and dte:
        cols, rows = holding_grid(legs, spot, r, scale)
        out["holding_grid"] = dict(days=cols, moves=list(SPOT_MOVES), pl=[[r4(v) for v in row[1:]] for row in rows])
        out["greeks"] = position_greeks(legs, spot, r, scale)
        grid_md_s = grid_md(cols, rows)
        warnings.append("持有期盈亏假设 IV 不变、按欧式期权估算，实际成交价会偏离")
    else:
        warnings.append("没给每条腿的 IV 和到期天数，只算到期盈亏，不算持有期")

    lines = [f"这是一张{STRUCTURE_CN[structure]}，{d_money(t['contracts'])} 组，每组乘数 {d_money(t['mult'])}，"
             f"{'收到' if credit >= 0 else '付出'} {d_money(abs(credit) * scale)}，到期最多亏 "
             f"{d_money(None if prof['max_loss'] is None else -prof['max_loss'] * scale)}。"]
    if checks:
        lines.append(f"对照你的规则：{ok} 条符合，{bad} 条不符合，{miss} 条缺数据。")
    for c in checks:
        if c["status"] == "不符合":
            lines.append(f"「{c['rule']}」没过：{c['actual']}；你的规则是 {c['rule_value']}。")
    if margin_total is not None:
        lines.append(f"按{' ' if margin['basis'][0].isascii() else ''}{margin['basis']}估，这笔大约占用 {d_money(margin_total)} 保证金，以券商显示为准。")
    if rules and (rules.get("structures") or {}).get(structure, {}).get("take_profit"):
        tp = rules["structures"][structure]["take_profit"]
        lines.append("你规则里的止盈档：" + "、".join(d_pct(x) for x in tp) + "，建仓时一起挂好。")

    notes = ["规则来自你自己的文件，这里只核对，不替你改规则",
             "到期盈亏按行权价之间的直线算，最多赚、最多亏和盈亏平衡价都是精确值"]
    if grid_md_s:
        notes.append("要看没到期前盈亏怎么变，可以再要一张持有期盈亏表")
    out["display"] = dict(
        warnings_md=md_list(warnings),
        legs_md=legs_table(legs, t),
        checks_md=md_table(["规则", "你的规则", "这张单子", "结果"],
                           [[c["rule"], c["rule_value"], c["actual"], c["status"]] for c in checks]) if checks else "- 没有可核对的规则",
        result_md=md_table(["项目", "数值"], profile_rows(prof, scale, credit)
                           + ([["保证金估算", f"{d_money(margin_total)}（{margin['basis']}）"]] if margin_total is not None else [])),
        grid_md=grid_md_s, notes_md=md_list(notes), lines=lines)
    out.update(warnings=warnings, units=dict(money=f"{t['currency'] or 'input_currency'}_total", per_share="per_share"))
    print(json.dumps(out, ensure_ascii=False, allow_nan=False))


# ------------------------------------------------------------------ roll

def cmd_roll(args):
    cfg = load_json(args.position)
    t = parse_trade(dict(cfg, legs=cfg.get("legs_open")))
    new_legs = parse_legs(cfg.get("legs_new"), "legs_new")
    if any(lg["type"] == "stock" for lg in t["legs"] + new_legs):
        fail("roll only handles option legs; for a covered call list only the call legs")
    rules = load_json(args.rules) if args.rules else None
    warnings, checks = [], []
    old, scale = t["legs"], t["scale"]
    for i, lg in enumerate(old):
        if lg["mark"] is None and lg["type"] != "stock":
            fail(f"legs_open[{i}].mark (current price to close) is required")
    open_cash = entry_cash(old)
    close_cash = sum(lg["sign"] * lg["ratio"] * (lg["mark"] if lg["type"] != "stock" else t["spot"]) for lg in old
                     if lg["type"] != "stock")
    new_open = entry_cash(new_legs)
    net_roll = close_cash + new_open
    locked = sum(lg["sign"] * lg["ratio"] * (lg["mark"] - lg["premium"]) for lg in option_legs(old))
    prior = num(cfg.get("prior_roll_cash", 0), "prior_roll_cash")
    cumulative = open_cash + prior + net_roll
    old_prof = payoff_profile(old, open_cash + prior)
    new_alone = payoff_profile(new_legs, new_open)
    new_total = payoff_profile(new_legs, cumulative)
    old_dte, new_dte = common_dte(old), common_dte(new_legs)
    rolls_done = int(num(cfg.get("rolls_done", 0), "rolls_done", 0))
    rrules = (rules or {}).get("roll") or {}
    if rrules.get("max_rolls") is not None:
        checks.append(dict(rule="最多移仓次数", rule_value=f"{rrules['max_rolls']} 次", actual=f"这次是第 {rolls_done + 1} 次",
                           status="符合" if rolls_done + 1 <= rrules["max_rolls"] else "不符合"))
    if rrules.get("keep_strike"):
        old_k = sorted(lg["strike"] for lg in option_legs(old) if lg["sign"] < 0)
        new_k = sorted(lg["strike"] for lg in option_legs(new_legs) if lg["sign"] < 0)
        checks.append(dict(rule="移仓时行权价不变", rule_value="不变", actual="、".join(d_px(k) for k in new_k),
                           status="符合" if old_k == new_k else "不符合"))
    if rules is None:
        warnings.append("没有提供你的规则文件，只算移仓的数，不做规则核对")
    if net_roll < 0:
        warnings.append("这次移仓要倒贴钱（净付出），付出的部分会加大总亏损上限")

    def mloss(p):
        return None if p["max_loss"] is None else -p["max_loss"] * scale

    out = dict(model="options_desk.roll", underlying=t["name"], currency=t["currency"], as_of=t["as_of"],
               net_roll_per_share=r4(net_roll), net_roll_total=r4(net_roll * scale),
               locked_pl_total=r4(locked * scale), cumulative_cash_total=r4(cumulative * scale),
               old=dict(dte=old_dte, max_loss=r4(mloss(old_prof)), breakevens=old_prof["breakevens"], breakeven_ranges=old_prof["breakeven_ranges"]),
               new_alone=dict(dte=new_dte, max_loss=r4(mloss(new_alone)), breakevens=new_alone["breakevens"], breakeven_ranges=new_alone["breakeven_ranges"]),
               new_with_history=dict(max_loss=r4(mloss(new_total)), breakevens=new_total["breakevens"], breakeven_ranges=new_total["breakeven_ranges"]),
               days_added=None if old_dte is None or new_dte is None else new_dte - old_dte, checks=checks)
    res_rows = [["移仓净收付", f"{'收到' if net_roll >= 0 else '付出'} {d_money(abs(net_roll) * scale)}"],
                ["平掉旧仓已实现", f"{'赚' if locked >= 0 else '亏'} {d_money(abs(locked) * scale)}"],
                ["多拿的天数", "—" if out["days_added"] is None else f"{out['days_added']} 天"],
                ["旧仓到期最多亏", d_money(mloss(old_prof))],
                ["新仓算上之前所有收付，到期最多亏", d_money(mloss(new_total))],
                ["新仓算上之前所有收付，盈亏平衡价", breakeven_text(new_total)]]
    lines = [f"这次移仓{'收到' if net_roll >= 0 else '付出'} {d_money(abs(net_roll) * scale)}，"
             f"平掉旧仓{'赚了' if locked >= 0 else '亏了'} {d_money(abs(locked) * scale)}。",
             f"算上之前所有收付，新仓到期最多亏 {d_money(mloss(new_total))}，盈亏平衡价 "
             f"{breakeven_text(new_total)}。"]
    for c in checks:
        if c["status"] == "不符合":
            lines.append(f"「{c['rule']}」没过：{c['actual']}；你的规则是 {c['rule_value']}。")
    out["display"] = dict(
        warnings_md=md_list(warnings),
        legs_md="旧仓\n" + legs_table(old, t)
                + "\n\n新仓\n" + legs_table(new_legs, t),
        checks_md=md_table(["规则", "你的规则", "这次移仓", "结果"],
                           [[c["rule"], c["rule_value"], c["actual"], c["status"]] for c in checks]) if checks else "- 没有可核对的规则",
        result_md=md_table(["项目", "数值"], res_rows),
        notes_md=md_list(["移仓等于先平旧仓、再开新仓；平旧仓的盈亏已经发生，新仓只决定之后的结果",
                          "「算上之前所有收付」把开旧仓、以前移仓和这次移仓的钱都算进新仓的成本"]),
        lines=lines)
    out.update(warnings=warnings, units=dict(money=f"{t['currency'] or 'input_currency'}_total"))
    print(json.dumps(out, ensure_ascii=False, allow_nan=False))


# ------------------------------------------------------------------ assign

def cmd_assign(args):
    cfg = load_json(args.position)
    t = parse_trade(cfg)
    warnings = []
    legs, spot, scale = t["legs"], t["spot"], t["scale"]
    credit = entry_cash(option_legs(legs)) + num(cfg.get("prior_roll_cash", 0), "prior_roll_cash")
    rows, lines = [], []
    cash = t["account"].get("cash")
    if settlement_warnings(t, warnings) == "cash":
        if not any(lg["sign"] < 0 for lg in option_legs(legs)):
            fail("no short option legs to assign")
        net = sum(lg["sign"] * lg["ratio"] * intrinsic(lg, spot) for lg in option_legs(legs)) * scale
        floor = sum(lg["sign"] * lg["ratio"] * intrinsic(lg, 0.0) for lg in option_legs(legs)) * scale
        rows.append(["结算方式", "现金结算，不交割股票"])
        rows.append(["按现价结算的净收付", f"{'收' if net >= 0 else '付'} {d_money(abs(net))}"])
        rows.append(["标的跌到 0 时的净收付", f"{'收' if floor >= 0 else '付'} {d_money(abs(floor))}"])
        rows.append(["开仓收到的权利金（含以前移仓）", d_money(credit * scale)])
        if cash is not None:
            rows.append(["你现在的现金", d_money(cash)])
        lines.append(f"这是现金结算的期权，到期不会给你股票；按现价 {d_px(spot)} 结算，净{'收' if net >= 0 else '付'} {d_money(abs(net))}，算上开仓收的权利金另计。")
        if cash is not None and floor < 0 and cash < -floor:
            warnings.append("按标的跌到 0 算，现金不够付结算款，券商可能要求补钱或直接平仓")
        out = dict(model="options_desk.assign", underlying=t["name"], currency=t["currency"], as_of=t["as_of"],
                   spot=spot, credit_per_share=r4(credit), settlement="cash", net_settlement_now=r4(net),
                   net_settlement_at_zero=r4(floor))
        out["display"] = dict(warnings_md=md_list(warnings),
                              legs_md=legs_table(legs, t),
                              result_md=md_table(["项目", "数值"], rows),
                              notes_md=md_list(["现金结算按到期结算价计算，这里用现价示意；结算价以交易所公布为准"]),
                              lines=lines)
        out.update(warnings=warnings, units=dict(money=f"{t['currency'] or 'input_currency'}_total"))
        print(json.dumps(out, ensure_ascii=False, allow_nan=False))
        return
    opts = option_legs(legs)
    shorts = [lg for lg in opts if lg["sign"] < 0]
    if not shorts:
        fail("no short option legs to assign")
    stock = stock_balance(legs) * scale
    scenarios = {}
    # A put and a call assignment are separate stress scenarios. Aggregate same-side
    # shorts before netting inventory so no stock or protective leg gets reused.
    for kind, label, direction in (("put", "看跌", 1), ("call", "看涨", -1)):
        sold = [lg for lg in shorts if lg["type"] == kind]
        if not sold:
            continue
        shares = sum(lg["ratio"] for lg in sold) * scale
        gross = sum(lg["strike"] * lg["ratio"] for lg in sold) * scale
        after = stock + direction * shares
        if len(shorts) > 1:
            rows.append([f"情景：卖出{label}全部被指派", "单独计算，其余卖腿不计入本次交割"])
        for lg in sold:
            itm = (spot - lg["strike"]) * direction < 0
            rows.append(["被行权后买入" if kind == "put" else "被行权后卖出",
                         f"{d_money(lg['ratio'] * scale)} 股，每股 {d_px(lg['strike'])}"])
            rows.append(["现在是否价内", "是" if itm else "否"])
        rows.append(["需要的现金" if kind == "put" else "交割收到的现金", d_money(gross)])
        rows.append(["交割前 → 交割后净股数", f"{d_money(stock)} → {d_money(after)}"])
        lines.append(f"如果卖出{label}全部被指派，{'买入' if kind == 'put' else '卖出'} {d_money(shares)} 股，"
                     f"{'支付' if kind == 'put' else '收到'} {d_money(gross)}，交割后净持股 {d_money(after)} 股。")
        if kind == "put" and cash is not None:
            rows.append(["你现在的现金", d_money(cash)])
            if cash < gross:
                warnings.append("现金不够接盘，券商可能要求补钱或直接平仓")
        if len(opts) == 1:
            eff = sold[0]["strike"] - direction * credit / sold[0]["ratio"]
            desc = "实际成本" if kind == "put" else "实际卖价"
            rows.append([f"算上收到的权利金，{desc}", f"每股 {d_px(eff)}"])
            lines.append(f"算上权利金，{desc}每股 {d_px(eff)}。")
        # No assumed exercise or sale of remaining long options at assignment.
        protection = [lg for lg in opts if lg["type"] == kind and lg["sign"] > 0]
        protected = sum(lg["ratio"] for lg in protection) * scale
        exposed = max(0, direction * after - protected)
        for lg in protection:
            rows.append([f"仍持有买入{label}", f"行权价 {d_px(lg['strike'])}，对应 {d_money(lg['ratio'] * scale)} 股"])
        if protection:
            lines.append(f"同到期的买入{label}仍在，对应 {d_money(protected)} 股，不自动抵消本次交割。")
            warnings.append(f"买入{label}的保护取决于这条腿仍有效并及时处理，注意行权期限和临时资金需求")
        if kind == "call" and after < 0:
            rows.append(["交割后空头正股", f"{d_money(-after)} 股"])
            if exposed > 0:
                warnings.append(f"计入现股和买入看涨后，仍有 {d_money(exposed)} 股空头没有覆盖，上涨时亏损在理论上没有上限")
            else:
                warnings.append("交割后暂有空头正股，买入看涨仍提供到期保护，需核实借股和券商处置")
        if kind == "put" and exposed > 0 and protection:
            warnings.append(f"交割后还有 {d_money(exposed)} 股净多头未被买入看跌覆盖")
        scenarios[kind] = dict(stock_change=r4(direction * shares), cash_flow=r4(-direction * gross),
                               stock_before=r4(stock), stock_after=r4(after),
                               long_option_shares=r4(protected), unprotected_shares=r4(exposed))
    if any(lg["type"] == "put" for lg in shorts):
        warnings.append("美式期权到期前也可能被提前行权，价内越深越容易")
    if any(lg["type"] == "call" for lg in shorts):
        warnings.append("美式看涨可能被提前行权，请核对除息日和合约条款")
    if len(opts) > 1:
        rows.append(["全组合期权净收付（含以前移仓）", d_money(credit * scale)])
    out = dict(model="options_desk.assign", underlying=t["name"], currency=t["currency"], as_of=t["as_of"],
               spot=spot, credit_per_share=r4(credit), settlement="physical", scenarios=scenarios)
    notes = (["实际成本或卖价已经计入这个仓位收到的全部权利金（含以前移仓的收付）"] if len(opts) == 1 else
             ["仅列指派交割，不预扣保护腿价值。整笔期权净收付只列一次，不重复摊给不同卖腿。",
              "多种指派情景分别计算，不能相加。实际可能只被指派部分合约。"])
    out["display"] = dict(warnings_md=md_list(warnings), legs_md=legs_table(legs, t),
                          result_md=md_table(["项目", "数值"], rows),
                          notes_md=md_list(notes), lines=lines)
    out.update(warnings=warnings, units=dict(money=f"{t['currency'] or 'input_currency'}_total", per_share="per_share"))
    print(json.dumps(out, ensure_ascii=False, allow_nan=False))


def cmd_margin(args):
    t = parse_trade(load_json(args.trade))
    warnings = ["这是按 Reg-T 规则的估算；券商会按波动、集中度和账户类型上调，组合保证金账户口径也不同，以券商显示为准"]
    legs, spot, scale = t["legs"], t["spot"], t["scale"]
    structure = classify(legs, t["settlement"][0])
    m = margin_estimate(legs, spot, structure)
    if m is None:
        fail("margin estimate is not available for this combination; use the broker's figure")
    rows = [["结构", STRUCTURE_CN[structure]], ["算法", m["formula"]], ["每组每股（已含配比）", d_px(m["requirement"])],
            ["整笔（× 乘数 × 组数）", d_money(m["requirement"] * scale)]]
    lines = [f"按{' ' if m['basis'][0].isascii() else ''}{m['basis']}估，这笔大约占用 {d_money(m['requirement'] * scale)}。"]
    if "cash_secured" in m:
        rows.append(["如果按现金担保（备足接盘的钱）", d_money(m["cash_secured"] * scale)])
        lines.append(f"如果按现金担保，要备 {d_money(m['cash_secured'] * scale)}，就是被行权时买股票的钱减去收到的权利金。")
        warnings.append("券商允许按较低的裸卖保证金多卖，但被行权时要的是全额现金")
    if "max_loss_basis" in m:
        rows.append(["到期最多亏", d_money(m["max_loss_basis"] * scale)])
    out = dict(model="options_desk.margin", underlying=t["name"], currency=t["currency"], structure=structure,
               margin={k: (r4(v) if isinstance(v, float) else v) for k, v in m.items()},
               margin_total=r4(m["requirement"] * scale))
    out["display"] = dict(warnings_md=md_list(warnings), legs_md=legs_table(legs, t), result_md=md_table(["项目", "数值"], rows),
                          notes_md=md_list(["Reg-T 公式的意思：先按股价跌 20% 留出亏损，减掉价外的部分，最少也按行权价（卖看涨按现价）的 10% 留"]),
                          lines=lines)
    out.update(warnings=warnings, units=dict(money=f"{t['currency'] or 'input_currency'}_total"))
    print(json.dumps(out, ensure_ascii=False, allow_nan=False))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    a = sp.add_parser("check"); a.add_argument("--trade", required=True); a.add_argument("--rules")
    a = sp.add_parser("roll"); a.add_argument("--position", required=True); a.add_argument("--rules")
    a = sp.add_parser("assign"); a.add_argument("--position", required=True)
    a = sp.add_parser("margin"); a.add_argument("--trade", required=True)
    args = ap.parse_args(argv)
    try:
        {"check": cmd_check, "roll": cmd_roll, "assign": cmd_assign, "margin": cmd_margin}[args.cmd](args)
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
