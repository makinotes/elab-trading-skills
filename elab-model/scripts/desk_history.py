"""Close-only F02 signals and optional, prior-session HV context for fixed quotes."""
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from price_windows import read_series, iso_day
from realized_history import summarize
import vol_regime as vol


def validate(spec):
    keys = {"strategy", "name", "vix_max", "ratio_max", "vix_min", "ratio_min", "confirm_days"}
    if spec.keys() != keys or type(spec["confirm_days"]) is not int or not 1 <= spec["confirm_days"] <= 60:
        raise ValueError("invalid_spec")
    for key in ("vix_max", "ratio_max", "vix_min", "ratio_min"):
        n = spec[key]
        if type(n) not in (int, float) or not 0 < n <= 1000 or n != round(n, 6):
            raise ValueError("invalid_spec")
    if spec["vix_min"] <= spec["vix_max"] or spec["ratio_min"] <= spec["ratio_max"]:
        raise ValueError("invalid_spec")
    return dict(spec)


def _series(data):
    days, values = read_series(data, "raw", date.min, date.max)
    if not days or len(days) > 30000 or any(v * 1_000_000 < 1 or v > 1000 for v in values):
        raise ValueError("invalid_snapshot")
    return dict(zip(days, map(float, values)))


def _manual(snap):
    if (not isinstance(snap, dict) or snap.keys() != {"rows", "access", "source"}
            or snap["source"] not in ("manual", "synthetic")
            or snap["access"] not in ("public", "private", "member")
            or not isinstance(snap["rows"], list) or not 1 <= len(snap["rows"]) <= 30000):
        raise ValueError("invalid_snapshot")
    near, far = {}, {}
    prev = ""
    for row in snap["rows"]:
        if not isinstance(row, list) or len(row) != 3:
            raise ValueError("invalid_snapshot")
        day, a, b = row
        if (iso_day(day).isoformat() <= prev or
                not all(type(x) in (int, float) and 0.000001 <= x <= 1000 for x in (a, b))):
            raise ValueError("invalid_snapshot")
        near[day], far[day], prev = a, b, day
    return near, far


def _continuous(days, calendar):
    """Use only the uninterrupted suffix. Gaps cannot count toward confirmation."""
    start = len(days) - 1
    while start > 0:
        prior = iso_day(days[start]) - timedelta(days=1)
        while not calendar._trading_day(prior):
            prior -= timedelta(days=1)
        if prior.isoformat() != days[start - 1]:
            break
        start -= 1
    return days[start:]


def regime(spec, snapshot, now, calendar, feed=None):
    """An explicit file pair or public CSV pair arrives as bytes, never as client paths."""
    if feed is None:
        near, far = _manual(snapshot)
        provider, source, access = "manual", snapshot["source"], snapshot["access"]
    else:
        provider, a, b = feed
        near, far = _series(a), _series(b)
        source = "Cboe" if provider == "cboe" else "local_csv"
        access = "public" if provider == "cboe" else "private"
    cutoff = now.date() - timedelta(days=int(now.time() < time(16, 15)))
    overlap = sorted(near.keys() & far.keys())
    if feed is None and any(iso_day(d) > cutoff or not calendar._trading_day(iso_day(d)) for d in overlap):
        raise ValueError("invalid_snapshot")
    # Vendor files may include partial days, unmatched tails and non-equity sessions.
    days = [d for d in overlap if d <= cutoff.isoformat() and calendar._trading_day(iso_day(d))]
    if not days:
        raise ValueError("missing_overlap")
    common = _continuous(days[-2520:], calendar)
    rules = {k: spec[k] for k in ("vix_max", "vix_min", "ratio_max", "ratio_min", "confirm_days")}
    if len(common) < rules["confirm_days"]:
        raise ValueError("insufficient_days")
    ratios = [float(Decimal(str(near[d])) / Decimal(str(far[d]))) for d in common]
    levels = [near[d] for d in common]
    raw = [vol.raw_band(v, r, rules) for v, r in zip(levels, ratios)]
    # Establish the initial regime only after a full run. A single first
    # observation must not masquerade as a multi-day confirmation.
    n = rules["confirm_days"]
    first = next((i for i in range(n-1, len(raw)) if len(set(raw[i-n+1:i+1])) == 1), None)
    if first is None:
        raise ValueError("insufficient_days")
    bands = vol.band_path(levels[first:], ratios[first:], rules)
    last = len(bands) - 1
    while last and bands[last-1] == bands[-1]:
        last -= 1
    day = common[-1]
    end = iso_day(day)
    notes = ["两列按同一美股交易日对齐。最近连续区间从 " + common[0] +
             " 起，最多取 2,520 个共同收盘。首档和换档都要连续满足确认天数。",
             "档位描述这组规则下的市场状态，不代表持仓或交易指令。"]
    if max(near) != day or max(far) != day:
        notes.insert(0, "两列末日分别为 " + max(near) + " 和 " + max(far) +
                     "。仅采用已收盘的共同日期，不用另一日的数据补齐。")
    metrics = [["确认档位", vol.BAND_CN[bands[-1]], ""], ["VIX", near[day], ""],
               ["VIX3M", far[day], ""], ["期限比值", round(ratios[-1], 6), ""],
               ["当日原始档位", vol.BAND_CN[raw[-1]], ""], ["本档持续", len(bands)-last, "日"],
               ["最近确认日", common[first+last], ""], ["连续样本", len(common), "日"]]
    return dict(strategy="F02", provider=provider, source=source, access=access,
                as_of=day, spot_time=datetime.combine(end, time(16, 15), now.tzinfo).isoformat(),
                freshness=calendar._freshness(end, now), notes=notes, metrics=metrics,
                legs=[], scenarios=[], within_budget=None)


def volatility(data, as_of, calendar):
    """Strictly prior adjusted daily closes only. Never infer a price from the quote."""
    days, closes = read_series(data, "adjusted", date.min, iso_day(as_of) - timedelta(days=1))
    if not days or not calendar._trading_day(iso_day(days[-1])):
        raise ValueError("missing_history")
    days = _continuous(days[-273:], calendar)
    if len(days) < 21:
        raise ValueError("missing_history")
    w = summarize(days, closes[-len(days):], [20])["windows"][0]
    return dict(as_of=days[-1], hv=round(100*w["hv"], 4), windows=w["history_count"],
                percentile=round(100*w["percentile"], 2) if w["percentile"] is not None else None)
