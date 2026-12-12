#!/usr/bin/env python3
"""Apply historical close-to-close shocks to fixed expiry terms. Offline, JSON stdin."""
import argparse
import csv
import json
from fractions import Fraction
import re
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from price_windows import paths, iso_day, read_series
from strategy_cases import PATTERNS, expiry, desk
from strategy_inputs import exact, positive, required, whole
from realized_history import regime_groups, summarize


def cached(name, symbol, currency, root):
    """Only the requested chart, never scan the state directory."""
    if name not in ("yahoo", "yahoo-nav") or not re.fullmatch(r"[A-Za-z0-9^][A-Za-z0-9.^_-]{0,31}", symbol):
        raise ValueError("invalid cache or symbol")
    folder = root / "cache" / name
    file = folder / (symbol + ".json")
    if any(p.is_symlink() for p in (folder.parent, folder, file)) or not file.is_file():
        raise ValueError("requested local chart unavailable")
    chart = json.loads(file.read_bytes())["chart"]
    if not isinstance(chart, dict) or chart.get("error") or len(chart["result"]) != 1:
        raise ValueError("invalid chart")
    result = chart["result"][0]
    meta = result["meta"]
    if (meta["symbol"], meta["currency"], meta["dataGranularity"]) != (symbol, currency, "1d"):
        raise ValueError("symbol, currency or frequency mismatch")
    zone = ZoneInfo(meta["exchangeTimezoneName"])
    ticks = result["timestamp"]
    close = result["indicators"]["quote"][0]["close"]
    if len(ticks) != len(close):
        raise ValueError("incomplete chart")
    # A daily bar stamped at the open can still be forming.
    market_day = datetime.fromtimestamp(meta["regularMarketTime"], zone).date()
    rows = []
    for tick, value in zip(ticks, close):
        day = datetime.fromtimestamp(tick, zone).date()
        if day < market_day:
            rows.append([day.isoformat(), value])
    return "local_cache/" + name, "close", rows, len(ticks) - len(rows)


def archive(root, name, symbol, basis):
    """Resolve only a matching instrument file under the selected state root."""
    if (not re.fullmatch(r"[A-Za-z0-9^][A-Za-z0-9.^_-]{0,31}", symbol)
            or not re.fullmatch(re.escape(symbol) + r"_[a-zA-Z0-9_-]+\.csv", name)):
        raise ValueError("series file must match the requested instrument")
    folder = root / "strategy" / "data"
    file = folder / name
    if any(p.is_symlink() for p in (folder.parent, folder, file)) or not file.is_file():
        raise ValueError("missing local series")
    columns = {"close": "raw", "adj_close": "adjusted"}
    dates, values = read_series(file.read_bytes(), columns[basis], date.min, date.max)
    return dict(zip(dates, values))


def environments(config, days, root):
    exact(config, "vix vix3m")
    near = archive(root, config["vix"], "VIX", "close")
    far = archive(root, config["vix3m"], "VIX3M", "close")
    labels = []
    for day in days:
        if day not in near or day not in far:
            labels.append("missing")
        elif near[day] == far[day]:
            labels.append("equal")
        else:
            labels.append("near_higher" if near[day] > far[day] else "near_lower")
    return labels


def series(h, symbol, currency, root):
    if "file" in h:
        exact(h, "file basis currency")
        if h["currency"] != currency:
            raise ValueError("different currency")
        records = archive(root, h["file"], symbol, h["basis"])
        return "strategy/data/" + h["file"], h["basis"], [[d, float(v)] for d,v in records.items()], 0
    if "cache" in h:
        exact(h, "cache")
        return cached(h["cache"], symbol, currency, root)
    fields = "source symbol currency basis closes"
    exact(h, fields)
    required(h, *fields.split())
    if h["symbol"] != symbol or h["currency"] != currency:
        raise ValueError("history differs from scenario symbol or currency")
    if h["basis"] not in ("close", "adj_close", "index"):
        raise ValueError("unknown price basis")
    return h["source"], h["basis"], h["closes"], 0


def group_summary(groups, rows):
    result = {}
    for label in sorted(set(groups)):
        values = [r["total"] for r, group in zip(rows, groups) if group == label]
        result[label] = dict(count=len(values), negative=sum(v < 0 for v in values),
                             worst_observed=min(values), best_observed=max(values))
    return result


def project(case, prices, windows, days, horizon, show_all, spot, earnings, groups, hv_groups):
    if case["id"] not in PATTERNS or "prices" in case:
        raise ValueError("provide a fixed expiry structure without prices")
    result = expiry(dict(case, prices=prices))
    rows = result.pop("rows")
    def event(i):
        return dict(start=days[i], end=days[i+horizon], shock=windows[i][0], **rows[i])
    worst = min(range(len(rows)), key=lambda i: rows[i]["total"])
    best = max(range(len(rows)), key=lambda i: rows[i]["total"])
    # Touch is a path statistic, never an assumed exit or assignment.
    levels = []
    for level in sorted(set(case["strikes"])):
        levels.append(dict(strike=level, end_le=sum(p <= level for p in prices),
                           end_ge=sum(p >= level for p in prices),
                           touch_le=sum(lo <= level for _, lo, _ in windows),
                           touch_ge=sum(hi >= level for _, _, hi in windows)))
    result.update(id=case["id"], worst_observed=event(worst), best_observed=event(best),
                  levels=levels, negative=sum(r["total"] < 0 for r in rows),
                  zero=sum(r["total"] == 0 for r in rows), positive=sum(r["total"] > 0 for r in rows))
    result["breakeven_moves"] = [k/spot-1 for k in result["breakevens"]]
    result["earnings_within_dte"] = earnings <= result["dte"] if earnings is not None else None
    if case["id"] == "A11":
        result["touch_without_profit"] = sum(lo <= case["strikes"][0] and r["total"] <= 0
                                             for (_, lo, _), r in zip(windows, rows))
    if case["id"] in ("A12", "B05"):
        result["above_short_at_loss"] = sum(p > case["strikes"][-1] and r["total"] < 0
                                            for p, r in zip(prices, rows))
    if case["id"] == "A09":
        units = case["contracts"] * case["multiplier"]
        strike = case["strikes"][0]
        cash = (case["premiums"][1] - case["premiums"][0]) * units - result["fees"]
        result["physical_put_cash_if_assigned"] = strike * units
        result["stock_comparison"] = dict(
            units=units, reference_cost=spot, synthetic_unit_cost=round(strike-cash/units, 10),
            pl_minus_stock=round((spot-strike)*units + cash, 6))
        result["warnings"].append("持股基准按参考价买入等量股票且不另计股票费用。价差为合成组合损益减持股损益，未计分红与融资。")
    if groups:
        result["by_start"] = group_summary(groups, rows)
    if hv_groups:
        result["by_realized"] = group_summary(hv_groups, rows)
    if show_all:
        result["windows"] = [event(i) for i in range(len(rows))]
    return result


def replay(cfg, root=None, context=None):
    fields = "source as_of currency symbol spot horizon history cases"
    exact(cfg, fields + " start details volatility realized")
    required(cfg, *fields.split())
    if not isinstance(cfg["history"], dict) or not isinstance(cfg["cases"], list) or type(cfg.get("details", False)) is not bool:
        raise ValueError("expected cases array and optional boolean details")
    cutoff = iso_day(cfg["as_of"])
    start = iso_day(cfg["start"]) if "start" in cfg else None
    spot = cfg["spot"]
    earnings = None
    if context is not None:
        if (context["provider"] != "EdgeLab" or context["access"] != "member"
                or context["currency"] != "USD" or context["contract_quotes"] is not False
                or any(context[k] != cfg[k] for k in ("as_of", "symbol", "currency"))):
            raise ValueError("wrong snapshot, symbol, currency or business day")
        datasets = context["datasets"]
        if spot == "trading_close":
            spot = datasets["trading_close"]["values"]["price_usd"]
        earnings = datasets.get("fear_card", {}).get("values", {}).get("earnings_days")
        if earnings is not None and (type(earnings) is not int or earnings < 0):
            raise ValueError("invalid earnings distance")
    spot = positive(spot, "spot")
    horizon = whole(cfg["horizon"], "horizon")
    symbol, currency = cfg["symbol"], cfg["currency"]
    root = root or Path.home()/".elab"
    source, basis, records, unconfirmed = series(cfg["history"], symbol, currency, root)
    if not all(isinstance(s, str) and s.strip() for s in (source, symbol, currency, cfg["source"])):
        raise ValueError("missing provenance")
    days, closes = [], []
    previous = None
    excluded = 0
    for row in records:
        if not isinstance(row, list) or len(row) != 2:
            raise ValueError("expected [date, price]")
        day = iso_day(row[0])
        if previous and day <= previous:
            raise ValueError("duplicate or unordered date")
        previous = day
        if day > cutoff or (start and day < start):
            excluded += 1
            continue
        days.append(row[0])
        closes.append(positive(row[1], "close"))
    if len(days) <= horizon:
        raise ValueError("not enough observations within cutoff")
    # Preserve exact equality at decimal strikes and intermediate touches.
    anchor = Fraction(str(spot))
    exact_closes = [Fraction(str(x)) for x in closes]
    moves = list(paths(exact_closes, horizon))
    windows = [(float(r), float(anchor*(1+lo)), float(anchor*(1+hi))) for r, lo, hi in moves]
    prices = [positive(float(anchor*(1+r)), "scenario price") for r, _, _ in moves]
    warnings = ["以历史相邻观测的涨跌幅冲击给定参考价，固定合约到期结算。窗口可能重叠，未对齐交易日历或历史期权链。观测间隔与合约自然日独立，不按期限缩放。",
                "样本极值不限制理论风险。收盘触及不代表盘中成交、行权或指派。结果不代表历史业绩、胜率或预测。"]
    groups = []
    regime = None
    if "volatility" in cfg:
        groups = environments(cfg["volatility"], days[:-horizon], root)
        aligned = [day for day, label in zip(days, groups) if label != "missing"]
        regime = dict(sources=cfg["volatility"], matched=len(aligned), missing=groups.count("missing"),
                      first=aligned[0] if aligned else None, last=aligned[-1] if aligned else None)
        warnings.append("按窗口起点同日 VIX 和 VIX3M 收盘分组，缺任一项单列，未前填。仅描述市场背景。")
    hv, hv_groups = None, []
    if "realized" in cfg:
        params = cfg["realized"]
        exact(params, "lookbacks annualization lookback threshold")
        annualization = params.get("annualization", 252)
        hv = summarize(days, closes, params["lookbacks"], annualization)
        if "threshold" in params or "lookback" in params:
            hv_groups = regime_groups(days, closes, params["lookback"], params["threshold"],
                                      annualization)[:-horizon]
            hv["group_rule"] = dict(lookback=params["lookback"], threshold=params["threshold"],
                                    missing=hv_groups.count("missing"))
        warnings.append("历史波动率按收盘对数收益和样本标准差年化。分组只用窗口起点及之前的收盘，不替代合约 IV。")
    if days[-1] != cfg["as_of"]:
        warnings.append("样本早于截止日，不代表当日行情。")
    if basis == "close":
        warnings.append("采用供应商 close，未另行调整分红或拆股，请核对公司行动。")
    if not cfg["cases"]:
        warnings.append("仅统计标的冲击，未代填合约报价。")
    if context is not None:
        warnings.append("保留会员权限，按北京时间业务日对照财报距离。快照不是逐合约或同步报价。")
    if any(c["dte"] != cfg["cases"][0]["dte"] for c in cfg["cases"]):
        warnings.append("各方案到期日不同，不能当作同日损益直接比较。")
    return dict(symbol=symbol, currency=currency, source=cfg["source"], spot=spot, as_of=cfg["as_of"],
                spot_source="EdgeLab/trading_close" if cfg["spot"] == "trading_close" else cfg["source"],
                access="member" if context is not None else "inherit",
                history=dict(source=source, basis=basis, first=days[0], last=days[-1],
                             lag_days=(cutoff-iso_day(days[-1])).days, observations=len(days),
                             excluded=excluded, unconfirmed=unconfirmed),
                volatility=regime, realized=hv, horizon=horizon, count=len(windows), low=min(prices), high=max(prices),
                cases=[project(c, prices, windows, days, horizon, cfg.get("details", False), spot, earnings, groups, hv_groups)
                       for c in cfg["cases"]], warnings=warnings)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-root", type=Path, help="explicit local cache root")
    parser.add_argument("--context", type=Path, help="dated strategy_context.py output")
    args = parser.parse_args()
    try:
        if args.state_root is not None and not args.state_root.is_absolute():
            raise ValueError("expected absolute state root")
        ctx = json.loads(args.context.read_bytes()) if args.context else None
        out = replay(json.load(sys.stdin), args.state_root, ctx)
        print(json.dumps(out, ensure_ascii=False, allow_nan=False))
    except (csv.Error, AttributeError, ValueError, OSError, LookupError, TypeError, ArithmeticError, desk.InputError, ZoneInfoNotFoundError):
        print("Invalid scenario, history or chart. Check source, dates, units and legs.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
