#!/usr/bin/env python3
"""Historical breach frequency for option strikes (standard library only).

Subcommand:
  breach  over every historical start day, hold for `horizon` trading days and record how often
          the closing price ends below each level (finished in the money for a short put) and how
          often it touched the level along the way; optionally keep only start days whose VIX close
          falls inside a band

Levels are given as fractions below the start price (0.05 = 5% below) or as strikes with the
current spot. Inputs are user-supplied local CSV files listed in one JSON config; nothing is
fetched. stdout carries JSON only, errors go to stderr with exit code 1. Outputs describe how the
past behaved under the stated window; they are not probabilities of profit or recommendations.
"""
import argparse
import csv
import json
import math
import statistics
import sys
from datetime import date, datetime
from pathlib import Path

TRADING_DAYS = 252
EPS = 1e-9  # a close exactly at the level counts as touching it, not as ending below it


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


def parse_day(text):
    text = text.strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    fail(f"unrecognised date {text!r} (use YYYY-MM-DD or MM/DD/YYYY)")


def load_series(path, name):
    try:
        with open(path, encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.reader(fh))
    except OSError as exc:
        fail(f"cannot read CSV for {name}: {exc}")
    if len(rows) < 3:
        fail(f"{name}: CSV has fewer than two data rows")
    head = [h.strip().lower() for h in rows[0]]
    if "date" not in head:
        fail(f"{name}: CSV needs a date column")
    di = head.index("date")
    vi = next((head.index(c) for c in ("adj_close", "adj close", "close") if c in head), None)
    if vi is None:
        fail(f"{name}: CSV needs an adj_close or close column")
    out = {}
    for r in rows[1:]:
        if len(r) <= max(di, vi) or not r[vi].strip():
            continue
        try:
            v = float(r[vi])
        except ValueError:
            continue
        if math.isfinite(v) and v > 0:
            out[parse_day(r[di])] = v
    if len(out) < 2:
        fail(f"{name}: no usable rows")
    return out


def num(value, name, low=None, high=None):
    try:
        x = float(value)
    except (TypeError, ValueError):
        fail(f"{name} must be a number")
    if not math.isfinite(x):
        fail(f"{name} must be finite")
    if low is not None and x < low:
        fail(f"{name} must be >= {low}")
    if high is not None and x > high:
        fail(f"{name} must be <= {high}")
    return x


def resolve(path, base):
    p = Path(path)
    return str(p if p.is_absolute() else Path(base).parent / p)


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


def r4(x):
    return None if x is None else round(x, 4)


def cmd_breach(args):
    cfg = load_json(args.config)
    if not isinstance(cfg, dict) or not cfg.get("price"):
        fail("config.price (path to a daily price CSV) is required")
    warnings = []
    name = str(cfg.get("label") or "标的")
    px = load_series(resolve(cfg["price"], args.config), name)
    horizon = int(num(cfg.get("horizon_days"), "horizon_days", 1, 500))
    raw_levels = cfg.get("levels")
    strikes = cfg.get("strikes")
    spot = cfg.get("spot")
    if strikes:
        if spot is None:
            fail("strikes need spot (the current price) to convert into distances")
        spot = num(spot, "spot", 0)
        if spot <= 0:
            fail("spot must be > 0")
        levels = [(f"行权价 {num(k, 'strikes[]', 0):g}（低于现价 {d_pct(1 - num(k, 'strikes[]', 0) / spot)}）",
                   1 - num(k, "strikes[]", 0) / spot) for k in strikes]
        if any(lv <= 0 for _, lv in levels):
            warnings.append("有行权价不低于现价，表里这一行统计的是「到期低于现价以上某处」，不是虚值看跌")
    elif raw_levels:
        levels = [(f"低于起点 {d_pct(num(x, 'levels[]', -1, 0.99))}", num(x, "levels[]", -1, 0.99)) for x in raw_levels]
    else:
        fail("give levels (fractions below the start price) or strikes with spot")

    days = sorted(px)
    start = parse_day(cfg["start"]) if cfg.get("start") else None
    end = parse_day(cfg["end"]) if cfg.get("end") else None
    days = [d for d in days if (start is None or d >= start) and (end is None or d <= end)]
    vix = None
    band = cfg.get("vix_band") or {}
    if band:
        if not cfg.get("vix"):
            fail("vix_band needs config.vix (path to a VIX CSV)")
        vix = load_series(resolve(cfg["vix"], args.config), "VIX")
        lo = num(band["min"], "vix_band.min", 0) if "min" in band else None
        hi = num(band["max"], "vix_band.max", 0) if "max" in band else None
        if lo is not None and hi is not None and lo > hi:
            fail("vix_band.min must not exceed vix_band.max")
    vals = [px[d] for d in days]
    n = len(days)
    if n <= horizon + 20:
        fail(f"need more than {horizon + 20} trading days of prices for a {horizon}-day window")
    starts = []
    skipped_vix = 0
    for i in range(0, n - horizon):
        if vix is not None:
            v = vix.get(days[i])
            if v is None:
                skipped_vix += 1
                continue
            if (lo is not None and v < lo) or (hi is not None and v > hi):
                continue
        starts.append(i)
    if skipped_vix:
        warnings.append(f"有 {skipped_vix} 个起点当天没有 VIX 数据，没算进去")
    if len(starts) < 30:
        fail(f"only {len(starts)} start days match; widen the date range or the VIX band")
    finals, mins = [], []
    for i in starts:
        p0 = vals[i]
        finals.append(vals[i + horizon] / p0 - 1)
        mins.append(min(vals[i + 1: i + horizon + 1]) / p0 - 1)
    independent = len(starts) // horizon
    rows, out_levels = [], []
    for label, lv in levels:
        below = sum(1 for f in finals if f < -lv - EPS) / len(finals)
        touch = sum(1 for m in mins if m <= -lv + EPS) / len(mins)
        loss_beyond = [(-lv) - f for f in finals if f < -lv - EPS]
        avg_beyond = statistics.fmean(loss_beyond) if loss_beyond else None
        out_levels.append(dict(level=r4(lv), label=label, ended_below=r4(below), touched=r4(touch),
                               avg_depth_beyond=r4(avg_beyond)))
        rows.append([label, d_pct(below), d_pct(touch), d_pct(avg_beyond) if avg_beyond is not None else "—"])
    worst = min(finals)
    worst_i = starts[finals.index(worst)]
    q = sorted(finals)
    p5 = q[int(0.05 * (len(q) - 1))]
    dist_rows = [["样本起点数", len(starts)], ["互不重叠的窗口约", independent],
                 ["持有天数（交易日）", horizon], ["期末涨跌中位数", d_pct(statistics.median(finals), True)],
                 ["期末最差 5% 分位", d_pct(p5, True)],
                 ["期末最差一次（起点日期）", f"{d_pct(worst, True)}（{days[worst_i]}）"]]
    period = f"{days[starts[0]]} 到 {days[starts[-1] + horizon]}"
    lines = [f"{name} 在 {period} 里，持有 {horizon} 个交易日的 {len(starts)} 个起点统计如上。"]
    if vix is not None:
        cond = []
        if lo is not None:
            cond.append(f"VIX ≥ {lo:g}")
        if hi is not None:
            cond.append(f"VIX ≤ {hi:g}")
        lines.append("只统计开始那天 " + "、".join(cond) + " 的起点。")
    warnings.append("起点每天都算，相邻窗口高度重叠，独立样本远少于起点数")
    stale = (date.today() - days[-1]).days
    if stale > 5:
        warnings.append(f"最新价格是 {days[-1]}，离今天已经 {stale} 天")
    if len(starts) < 250:
        warnings.append(f"符合条件的起点只有 {len(starts)} 个，结果波动大")
    notes = ["「到期低于」按持有期最后一天的收盘价算；「期间触及」按每天收盘价算，盘中更低的价格没算",
             "用复权收盘价，没算分红、提前行权和期权价格本身；只描述价格走势，不是获利概率",
             "历史统计不是预测；换一段时间或换一个标的，频率可能差很多"]
    out = dict(label=name, period=period, horizon_days=horizon, starts=len(starts),
               independent_windows=independent, levels=out_levels,
               distribution=dict(median=r4(statistics.median(finals)), p5=r4(p5), worst=r4(worst),
                                 worst_start=str(days[worst_i])),
               vix_band=band or None, source=cfg.get("source"), warnings=warnings,
               display=dict(warnings_md=md_list(warnings),
                            levels_md=md_table(["价位", "到期收盘低于的比例", "期间收盘触及的比例", "跌破后平均再深"], rows),
                            distribution_md=md_table(["项目", "数值"], dist_rows),
                            notes_md=md_list(notes), lines=lines))
    print(json.dumps(out, ensure_ascii=False, allow_nan=False))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    a = sp.add_parser("breach")
    a.add_argument("--config", required=True)
    args = ap.parse_args(argv)
    try:
        {"breach": cmd_breach}[args.cmd](args)
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
