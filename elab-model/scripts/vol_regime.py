#!/usr/bin/env python3
"""Volatility-regime models: which VIX band are we in, and how a band-rotation rule replays
over history (standard library only).

Subcommands:
  regime  latest (or given) day: VIX, VIX3M, VIX / VIX3M ratio, the band under the user's rules,
          days in the band, recent switches, and what assets did over the next 21 / 63 trading
          days after past days in the same band
  replay  replay a band -> allocation rule over history: signal at the close, trade after
          `execution_lag_days`, costs on every switch; per-variant return, drawdown, switches,
          in-sample / out-of-sample split, named stress windows, threshold sensitivity

Inputs are user-supplied local files listed in one JSON config; nothing is fetched. CSV files
need a date column (YYYY-MM-DD or MM/DD/YYYY) and a value column (adj_close, else close).
stdout carries JSON only, errors go to stderr with exit code 1. Outputs replay arithmetic under
the stated rules; they are not forecasts, signals to trade or recommendations.
"""
import argparse
import csv
import json
import math
import statistics
import sys
from datetime import date, datetime

BANDS = ("low", "mid", "high")
BAND_CN = {"low": "低档", "mid": "中档", "high": "高档"}
CASH = "CASH"
DEFAULT_STRESS = (
    ("2018-02-01", "2018-02-09", "2018 年 2 月做空波动率产品暴跌"),
    ("2020-02-19", "2020-03-23", "2020 年新冠暴跌"),
    ("2022-01-03", "2022-10-12", "2022 年熊市"),
)
# Known structural changes in volatility ETPs that a replay silently spans.
ETP_EVENTS = {
    "SVXY": ("2018-02-27", "SVXY 在 2018-02-27 把目标倍数从 -1 倍降到 -0.5 倍，回测用的是实际价格，前后两段风险不同"),
    "UVXY": ("2018-02-27", "UVXY 在 2018-02-27 把目标倍数从 2 倍降到 1.5 倍，回测用的是实际价格，前后两段风险不同"),
}
FORWARD = (21, 63)
TRADING_DAYS = 252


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
    """Return {date: value} from a CSV with a date column and adj_close / close column."""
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


# ------------------------------------------------------------------ display helpers

def d_pct(x, signed=False):
    if x is None:
        return "—"
    return f"{x * 100:+.1f}%" if signed else f"{x * 100:.1f}%"


def d2(x):
    return "—" if x is None else f"{x:.2f}"


def md_table(header, rows):
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(lines)


def md_list(items):
    return "\n".join(f"- {x}" for x in items) if items else "- 无"


def r4(x):
    return None if x is None else round(x, 4)


# ------------------------------------------------------------------ rules

def parse_rules(raw):
    if not isinstance(raw, dict):
        fail("regimes must be an object with low / high rules")
    known = {"low", "high", "confirm_days", "note"}
    unknown = sorted(set(raw) - known)
    low = raw.get("low") or {}
    high = raw.get("high") or {}
    for part, allowed in ((low, {"vix_max", "ratio_max"}), (high, {"vix_min", "ratio_min"})):
        if not isinstance(part, dict):
            fail("regimes.low / regimes.high must be objects")
        bad = sorted(set(part) - allowed)
        if bad:
            fail(f"unknown band fields: {bad}")
    if not low and not high:
        fail("give at least one of regimes.low / regimes.high")
    rules = dict(
        vix_max=num(low["vix_max"], "regimes.low.vix_max", 0) if "vix_max" in low else None,
        ratio_max=num(low["ratio_max"], "regimes.low.ratio_max", 0) if "ratio_max" in low else None,
        vix_min=num(high["vix_min"], "regimes.high.vix_min", 0) if "vix_min" in high else None,
        ratio_min=num(high["ratio_min"], "regimes.high.ratio_min", 0) if "ratio_min" in high else None,
        confirm_days=int(num(raw.get("confirm_days", 1), "regimes.confirm_days", 1, 60)),
    )
    if rules["vix_max"] is not None and rules["vix_min"] is not None and rules["vix_max"] >= rules["vix_min"]:
        fail("regimes.low.vix_max must be below regimes.high.vix_min")
    return rules, unknown


def rules_text(rules):
    low, high = [], []
    if rules["vix_max"] is not None:
        low.append(f"VIX ≤ {rules['vix_max']:g}")
    if rules["ratio_max"] is not None:
        low.append(f"VIX / VIX3M ≤ {rules['ratio_max']:g}")
    if rules["vix_min"] is not None:
        high.append(f"VIX ≥ {rules['vix_min']:g}")
    if rules["ratio_min"] is not None:
        high.append(f"VIX / VIX3M ≥ {rules['ratio_min']:g}")
    rows = [["高档", "，或".join(high) if high else "不用"],
            ["低档", "，且".join(low) if low else "不用"],
            ["中档", "其余"]]
    if rules["confirm_days"] > 1:
        rows.append(["换档确认", f"新档位连续 {rules['confirm_days']} 天才算换档"])
    return rows


def raw_band(vix, ratio, rules):
    high = (rules["vix_min"] is not None and vix >= rules["vix_min"]) or \
           (rules["ratio_min"] is not None and ratio is not None and ratio >= rules["ratio_min"])
    if high:
        return "high"
    conds = []
    if rules["vix_max"] is not None:
        conds.append(vix <= rules["vix_max"])
    if rules["ratio_max"] is not None:
        conds.append(ratio is not None and ratio <= rules["ratio_max"])
    if conds and all(conds):
        return "low"
    return "mid"


def band_path(vix, ratio, rules):
    """Bands with hysteresis: a new band counts only after confirm_days consecutive days."""
    out, cur, pend, run = [], None, None, 0
    for v, r in zip(vix, ratio):
        b = raw_band(v, r, rules)
        if cur is None:
            cur = b
        elif b != cur:
            if b == pend:
                run += 1
            else:
                pend, run = b, 1
            if run >= rules["confirm_days"]:
                cur, pend, run = b, None, 0
        else:
            pend, run = None, 0
        out.append(cur)
    return out


# ------------------------------------------------------------------ data

def load_config(path):
    cfg = load_json(path)
    if not isinstance(cfg, dict):
        fail("config must be a JSON object")
    sig = cfg.get("signal")
    if not isinstance(sig, dict) or "vix" not in sig:
        fail("config.signal.vix (path to a VIX CSV) is required")
    return cfg


def resolve(path, base):
    from pathlib import Path
    p = Path(path)
    return str(p if p.is_absolute() else Path(base).parent / p)


def aligned(cfg, base, need_assets):
    warnings = []
    vix = load_series(resolve(cfg["signal"]["vix"], base), "VIX")
    v3 = load_series(resolve(cfg["signal"]["vix3m"], base), "VIX3M") if cfg["signal"].get("vix3m") else None
    assets = {}
    for name in need_assets:
        if name == CASH:
            continue
        path = (cfg.get("assets") or {}).get(name)
        if not path:
            fail(f"asset {name} is used in weights but has no file in config.assets")
        assets[name] = load_series(resolve(path, base), name)
    days = set(vix)
    if v3 is not None:
        days &= set(v3)
    for s in assets.values():
        days &= set(s)
    start = parse_day(cfg["start"]) if cfg.get("start") else None
    end = parse_day(cfg["end"]) if cfg.get("end") else None
    days = sorted(d for d in days if (start is None or d >= start) and (end is None or d <= end))
    if len(days) < 30:
        fail("fewer than 30 common trading days across the signal and asset files")
    firsts = {"VIX": min(vix)}
    if v3 is not None:
        firsts["VIX3M"] = min(v3)
    firsts.update({k: min(s) for k, s in assets.items()})
    binding = max(firsts, key=lambda k: firsts[k])
    if firsts[binding] > min(firsts.values()) and (start is None or firsts[binding] > start):
        warnings.append(f"样本从 {days[0]} 开始，受 {binding} 的数据起点限制（{firsts[binding]}）")
    union = set(vix) | set().union(*[set(s) for s in assets.values()]) if assets else set(vix)
    in_range = [d for d in union if days[0] <= d <= days[-1]]
    dropped = len(in_range) - len(days)
    if dropped > 0:
        warnings.append(f"有 {dropped} 个交易日不是每个文件都有数据，这些日子没算")
    vix_l = [vix[d] for d in days]
    ratio_l = [vix[d] / v3[d] for d in days] if v3 is not None else [None] * len(days)
    px = {k: [s[d] for d in days] for k, s in assets.items()}
    return days, vix_l, ratio_l, px, warnings


def needs_ratio(rules):
    return rules["ratio_max"] is not None or rules["ratio_min"] is not None


# ------------------------------------------------------------------ regime

def cmd_regime(args):
    cfg = load_config(args.config)
    rules, unknown = parse_rules(cfg.get("regimes"))
    names = sorted(set((cfg.get("assets") or {}).keys()))
    # Bands come from the signal files alone so a stale asset file cannot pull "today" back.
    days, vix, ratio, _, warnings = aligned(cfg, args.config, [])
    asset_series = {k: load_series(resolve(cfg["assets"][k], args.config), k) for k in names}
    if needs_ratio(rules) and ratio[0] is None:
        fail("rules use VIX / VIX3M but config.signal.vix3m is missing")
    if unknown:
        warnings.append("这些规则脚本还不会用：" + "、".join(unknown))
    bands = band_path(vix, ratio, rules)
    i = len(days) - 1
    if args.date:
        target = parse_day(args.date)
        cand = [k for k, d in enumerate(days) if d <= target]
        if not cand:
            fail(f"no data on or before {target}")
        i = cand[-1]
        if days[i] != target:
            warnings.append(f"{target} 没有数据，用的是之前最近的交易日 {days[i]}")
    cur = bands[i]
    k = i
    while k > 0 and bands[k - 1] == cur:
        k -= 1
    run_days = i - k + 1
    switches = []
    for j in range(i, 0, -1):
        if bands[j] != bands[j - 1]:
            switches.append([str(days[j]), BAND_CN[bands[j - 1]], BAND_CN[bands[j]], f"{vix[j]:.2f}"])
            if len(switches) == 5:
                break
    lookback = bands[max(0, i - TRADING_DAYS + 1): i + 1]
    share = {b: lookback.count(b) / len(lookback) for b in BANDS}
    stale = (date.today() - days[i]).days if not args.date else None
    if stale is not None and stale > 5:
        warnings.append(f"最新数据是 {days[i]}，离今天已经 {stale} 天，先更新数据文件")

    fwd_rows, fwd = [], {}
    band_by_day = {d: b for d, b in zip(days[: i + 1], bands[: i + 1])}
    for name in names:
        s = asset_series[name]
        adays = [d for d in sorted(s) if d <= days[i]]
        if adays and adays[-1] < days[i]:
            warnings.append(f"{name} 的数据只到 {adays[-1]}，比 VIX 早；它的「之后怎样」只统计到那天")
        apx = [s[d] for d in adays]
        for h in FORWARD:
            rets = [apx[j + h] / apx[j] - 1 for j in range(0, len(adays) - h) if band_by_day.get(adays[j]) == cur]
            if not rets:
                continue
            ups = sum(1 for x in rets if x > 0) / len(rets)
            fwd[f"{name}_{h}"] = dict(n=len(rets), mean=r4(statistics.fmean(rets)),
                                      median=r4(statistics.median(rets)), up_share=r4(ups),
                                      worst=r4(min(rets)))
            fwd_rows.append([name, f"{h} 天", len(rets), d_pct(statistics.median(rets), True),
                             d_pct(statistics.fmean(rets), True), d_pct(ups), d_pct(min(rets), True)])
    if fwd_rows:
        warnings.append("「之后怎样」把历史上所有同档的日子都算进去，相邻日子高度重叠，样本数看着多，独立样本少得多")

    sig_rows = [["日期", str(days[i])], ["VIX 收盘", f"{vix[i]:.2f}"]]
    if ratio[i] is not None:
        sig_rows += [["VIX3M 收盘", f"{vix[i] / ratio[i]:.2f}"], ["VIX / VIX3M", f"{ratio[i]:.3f}"]]
    sig_rows += [["按你的规则", BAND_CN[cur]], ["已在这一档", f"{run_days} 个交易日"]]
    lines = [f"按你的规则，{days[i]} 处在{BAND_CN[cur]}（VIX {vix[i]:.2f}），已经 {run_days} 个交易日。"]
    if ratio[i] is not None:
        state = "期限结构倒挂（近端比远端贵）" if ratio[i] >= 1 else "期限结构正常（近端比远端便宜）"
        lines.append(f"VIX / VIX3M 为 {ratio[i]:.3f}，{state}。")
    notes = ["档位只按你给的阈值划分，脚本不判断阈值好不好",
             "「之后怎样」是历史统计，不是对接下来的预测"]
    out = dict(
        as_of=str(days[i]), band=cur, band_cn=BAND_CN[cur], vix=r4(vix[i]),
        vix3m=r4(vix[i] / ratio[i]) if ratio[i] is not None else None, ratio=r4(ratio[i]),
        days_in_band=run_days, last_year_share={b: r4(v) for b, v in share.items()},
        recent_switches=switches, forward=fwd, rules=rules, source=cfg.get("source"),
        warnings=warnings,
        display=dict(
            warnings_md=md_list(warnings),
            rules_md=md_table(["档位", "你的规则"], rules_text(rules)),
            signal_md=md_table(["项目", "数值"], sig_rows),
            share_md=md_table(["档位", "过去一年占比"], [[BAND_CN[b], d_pct(share[b])] for b in BANDS]),
            switches_md=md_table(["日期", "从", "到", "当天 VIX"], switches) if switches else "- 样本内没有换过档",
            forward_md=md_table(["标的", "之后", "样本数", "中位数", "平均", "上涨占比", "最差"], fwd_rows)
            if fwd_rows else "- 没有可统计的标的",
            notes_md=md_list(notes), lines=lines))
    print(json.dumps(out, ensure_ascii=False, allow_nan=False))


# ------------------------------------------------------------------ replay

def parse_weights(raw, name):
    if not isinstance(raw, dict):
        fail(f"{name}.weights must map low / mid / high to allocations")
    out = {}
    for b in BANDS:
        w = raw.get(b)
        if not isinstance(w, dict) or not w:
            fail(f"{name}.weights.{b} is required (use {{\"CASH\": 1}} to sit out)")
        tot = 0.0
        clean = {}
        for k, v in w.items():
            x = num(v, f"{name}.weights.{b}.{k}", 0, 1)
            if x > 0:
                clean[k] = x
                tot += x
        if abs(tot - 1) > 1e-6:
            fail(f"{name}.weights.{b} must sum to 1 (got {tot:.4f}); put the rest in CASH")
        out[b] = clean
    return out


def simulate(days, bands, px, weights, lag, cost):
    """Daily equity path. Holdings set at the close of day j follow the band of day j - lag."""
    n = len(days)
    eq = [1.0] * n
    hold = None
    held_band = None
    switches = 0
    costs = 0.0
    for j in range(n):
        if j > 0 and hold is not None:
            val = {}
            for k, v in hold.items():
                val[k] = v if k == CASH else v * px[k][j] / px[k][j - 1]
            hold = val
            eq[j] = sum(hold.values())
        elif j > 0:
            eq[j] = eq[j - 1]
        if j - lag < 0:
            continue
        target = bands[j - lag]
        if target != held_band:
            total = eq[j]
            new = {k: total * w for k, w in weights[target].items()}
            if hold is not None:
                keys = set(new) | set(hold)
                turn = sum(abs(new.get(k, 0.0) - hold.get(k, 0.0)) for k in keys if k != CASH)
                fee = turn * cost
                costs += fee
                total -= fee
                eq[j] = total
                new = {k: total * w for k, w in weights[target].items()}
                switches += 1
            else:
                fee = sum(v for k, v in new.items() if k != CASH) * cost
                costs += fee
                total -= fee
                eq[j] = total
                new = {k: total * w for k, w in weights[target].items()}
            hold, held_band = new, target
    return eq, switches, costs


def stats(days, eq, i0=0, i1=None):
    i1 = len(eq) - 1 if i1 is None else i1
    if i1 - i0 < 2:
        return None
    seg = eq[i0:i1 + 1]
    rets = [seg[k] / seg[k - 1] - 1 for k in range(1, len(seg))]
    years = (len(seg) - 1) / TRADING_DAYS
    cagr = (seg[-1] / seg[0]) ** (1 / years) - 1 if years > 0 else None
    peak, mdd, mdd_day, peak_day = seg[0], 0.0, days[i0], days[i0]
    for k, v in enumerate(seg):
        if v > peak:
            peak, peak_day = v, days[i0 + k]
        dd = v / peak - 1
        if dd < mdd:
            mdd, mdd_day = dd, days[i0 + k]
    vol = statistics.pstdev(rets) * math.sqrt(TRADING_DAYS) if len(rets) > 1 else None
    worst = min(range(len(rets)), key=lambda k: rets[k])
    return dict(start=str(days[i0]), end=str(days[i1]), total=r4(seg[-1] / seg[0] - 1), cagr=r4(cagr),
                max_drawdown=r4(mdd), max_drawdown_day=str(mdd_day), vol=r4(vol),
                worst_day=r4(rets[worst]), worst_day_date=str(days[i0 + worst + 1]))


def window_return(days, eq, a, b):
    idx = [k for k, d in enumerate(days) if a <= d <= b]
    if len(idx) < 2:
        return None
    i0 = max(idx[0] - 1, 0)
    return eq[idx[-1]] / eq[i0] - 1


def cmd_replay(args):
    cfg = load_config(args.config)
    rules, unknown = parse_rules(cfg.get("regimes"))
    variants_raw = cfg.get("variants")
    if not isinstance(variants_raw, list) or not variants_raw:
        fail("config.variants must be a non-empty list of {name, weights}")
    variants = []
    for k, v in enumerate(variants_raw):
        if not isinstance(v, dict) or not v.get("name"):
            fail(f"variants[{k}] needs a name")
        variants.append((str(v["name"]), parse_weights(v.get("weights"), f"variants[{k}]")))
    bench = None
    if cfg.get("benchmark"):
        b = cfg["benchmark"]
        w = b.get("weights") if isinstance(b, dict) else None
        if not isinstance(w, dict) or not w:
            fail("benchmark needs name and weights")
        bench = (str(b.get("name") or "基准"), parse_weights({x: w for x in BANDS}, "benchmark"))
    need = set()
    for _, w in variants + ([bench] if bench else []):
        for b in BANDS:
            need |= set(w[b])
    days, vix, ratio, px, warnings = aligned(cfg, args.config, sorted(need))
    if needs_ratio(rules) and ratio[0] is None:
        fail("rules use VIX / VIX3M but config.signal.vix3m is missing")
    if unknown:
        warnings.append("这些规则脚本还不会用：" + "、".join(unknown))
    lag = int(num(cfg.get("execution_lag_days", 1), "execution_lag_days", 0, 10))
    cost_bps = num(cfg.get("cost_bps", 5), "cost_bps", 0, 500)
    cost = cost_bps / 10000
    if lag == 0:
        warnings.append("当天信号当天成交：用到了收盘后才知道的数，结果偏乐观")
    if cost_bps == 0:
        warnings.append("没有扣交易成本，频繁换档时结果偏乐观")
    for name in sorted(need):
        if name in ETP_EVENTS:
            day, text = ETP_EVENTS[name]
            if days[0] <= parse_day(day) <= days[-1]:
                warnings.append(text)
    split = parse_day(cfg["split_date"]) if cfg.get("split_date") else None
    vix_all = load_series(resolve(cfg["signal"]["vix"], args.config), "VIX")
    if max(vix_all) > days[-1]:
        warnings.append(f"回测只到 {days[-1]}（有标的数据比 VIX 早结束），VIX 最新是 {max(vix_all)}")
    bands = band_path(vix, ratio, rules)

    share = {b: bands.count(b) / len(bands) for b in BANDS}
    years = (len(days) - 1) / TRADING_DAYS
    results = []
    stress = []
    for row in cfg.get("stress_windows") or DEFAULT_STRESS:
        if isinstance(row, dict):
            row = (row.get("start"), row.get("end"), row.get("label"))
        a, b, label = parse_day(row[0]), parse_day(row[1]), str(row[2])
        if days[0] <= a and b <= days[-1]:
            stress.append((a, b, label))
    split_i = None
    if split:
        cand = [k for k, d in enumerate(days) if d >= split]
        if cand and 2 < cand[0] < len(days) - 3:
            split_i = cand[0]
        else:
            warnings.append("split_date 不在样本中间，样本内外不分段")
    rows_main, rows_split, rows_stress = [], [], []
    for name, w in variants + ([bench] if bench else []):
        is_bench = bench is not None and w is bench[1]
        # The benchmark is bought once and held: no band switches, no rebalancing.
        eq, sw, costs = simulate(days, ["low"] * len(days) if is_bench else bands, px, w, lag, cost)
        st = stats(days, eq)
        res = dict(name=name, **st, switches=sw, switches_per_year=r4(sw / years) if years else None,
                   cost_share=r4(costs))
        if split_i:
            res["in_sample"] = stats(days, eq, 0, split_i - 1)
            res["out_of_sample"] = stats(days, eq, split_i - 1)
            rows_split.append([name, d_pct(res["in_sample"]["cagr"], True), d_pct(res["in_sample"]["max_drawdown"], True),
                               d_pct(res["out_of_sample"]["cagr"], True), d_pct(res["out_of_sample"]["max_drawdown"], True)])
        res["stress"] = {}
        srow = [name]
        for a, b, label in stress:
            wr = window_return(days, eq, a, b)
            res["stress"][label] = r4(wr)
            srow.append(d_pct(wr, True))
        rows_stress.append(srow)
        results.append(res)
        rows_main.append([name, d_pct(st["total"], True), d_pct(st["cagr"], True),
                          f"{d_pct(st['max_drawdown'], True)}（{st['max_drawdown_day']}）", d_pct(st["vol"]),
                          f"{d_pct(st['worst_day'], True)}（{st['worst_day_date']}）",
                          d2(res["switches_per_year"]) if name != (bench[0] if bench else None) else "—"])

    sens = cfg.get("sensitivity") or {}
    sens_md, sens_out = "", []
    if sens:
        xs = sens.get("vix_max") or ([rules["vix_max"]] if rules["vix_max"] is not None else [None])
        ys = sens.get("vix_min") or ([rules["vix_min"]] if rules["vix_min"] is not None else [None])
        name0, w0 = variants[0]
        header = ["低档阈值 ＼ 高档阈值"] + [("—" if y is None else f"VIX ≥ {y:g}") for y in ys]
        rows, cagrs = [], []
        for x in xs:
            row = ["—" if x is None else f"VIX ≤ {x:g}"]
            for y in ys:
                r2 = dict(rules, vix_max=None if x is None else num(x, "sensitivity.vix_max", 0),
                          vix_min=None if y is None else num(y, "sensitivity.vix_min", 0))
                if r2["vix_max"] is not None and r2["vix_min"] is not None and r2["vix_max"] >= r2["vix_min"]:
                    row.append("—")
                    continue
                eq, _, _ = simulate(days, band_path(vix, ratio, r2), px, w0, lag, cost)
                st = stats(days, eq)
                cagrs.append(st["cagr"])
                sens_out.append(dict(vix_max=x, vix_min=y, cagr=st["cagr"], max_drawdown=st["max_drawdown"]))
                row.append(f"{d_pct(st['cagr'], True)} / {d_pct(st['max_drawdown'], True)}")
            rows.append(row)
        sens_md = f"「{name0}」在不同阈值下的年化 / 最大回撤：\n\n" + md_table(header, rows)
        if len(cagrs) > 1 and max(cagrs) - min(cagrs) > 0.05:
            warnings.append("结果对阈值很敏感：阈值换一档，年化差了 5 个百分点以上，单组阈值的结果不能当真")

    lines = []
    for res in results:
        lines.append(f"「{res['name']}」{res['start']} 到 {res['end']}：年化 {d_pct(res['cagr'], True)}，"
                     f"最大回撤 {d_pct(res['max_drawdown'], True)}（{res['max_drawdown_day']}）。")
    notes = ["收盘出信号，" + (f"隔 {lag} 个交易日按收盘价换仓" if lag else "当天收盘换仓") +
             f"，每次换仓按换手扣 {cost_bps:g} 个基点",
             "基准一开始按比例买入后一直持有，不随档位再平衡"]
    if split_i:
        notes.append("只有阈值和方案在分界日之前就定好，分界后的结果才算样本外；否则只说明前后两段的表现")
    notes += [
             "价格用复权收盘价（含分红），没算融资成本和税",
             "历史重演不是预测；阈值是你给的，敏感性表看结果对阈值有多依赖"]
    stress_header = ["方案"] + [f"{label}（{a} 到 {b}）" for a, b, label in stress]
    out = dict(
        start=str(days[0]), end=str(days[-1]), trading_days=len(days), rules=rules, execution_lag_days=lag,
        cost_bps=cost_bps, band_share={b: r4(v) for b, v in share.items()}, results=results,
        sensitivity=sens_out, source=cfg.get("source"), warnings=warnings,
        display=dict(
            warnings_md=md_list(warnings),
            rules_md=md_table(["档位", "你的规则"], rules_text(rules)),
            allocation_md=md_table(["方案", "低档", "中档", "高档"],
                                   [[n] + ["、".join(f"{k} {v * 100:g}%" for k, v in w[b].items()) for b in BANDS]
                                    for n, w in variants]),
            share_md=md_table(["档位", "全样本时间占比"], [[BAND_CN[b], d_pct(share[b])] for b in BANDS]),
            result_md=md_table(["方案", "累计", "年化", "最大回撤（日期）", "年化波动", "最差单日（日期）", "每年换档"], rows_main),
            split_md=md_table(["方案", f"分界前年化（{days[0]} 起）", "分界前最大回撤",
                               f"分界后年化（{days[split_i]} 起）", "分界后最大回撤"], rows_split) if rows_split else "",
            stress_md=md_table(stress_header, rows_stress) if stress else "- 样本没有覆盖默认的压力区间",
            sensitivity_md=sens_md, notes_md=md_list(notes), lines=lines))
    print(json.dumps(out, ensure_ascii=False, allow_nan=False))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    a = sp.add_parser("regime")
    a.add_argument("--config", required=True)
    a.add_argument("--date")
    a = sp.add_parser("replay")
    a.add_argument("--config", required=True)
    args = ap.parse_args(argv)
    try:
        {"regime": cmd_regime, "replay": cmd_replay}[args.cmd](args)
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
