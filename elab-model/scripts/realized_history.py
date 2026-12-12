"""Close-to-close historical volatility (HV), never implied volatility (IV).

Each adjacent pair of observations supplies one log return. HV and percentile
are decimals. The caller selects the price basis and checks calendar gaps.
"""

from datetime import date
from fractions import Fraction
import math
from numbers import Number
from sys import float_info


def _number(value, name):
    if isinstance(value, bool) or not isinstance(value, Number):
        raise ValueError(f"{name} must be numeric")
    try:
        value = float(value)
    except (OverflowError, ValueError, TypeError):
        raise ValueError(f"{name} must be a finite real number") from None
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite")
    return value


def _log_returns(days, closes):
    if len(days) != len(closes):
        raise ValueError("days and closes must have the same length")
    returns = []
    previous = None
    for i, (day, close) in enumerate(zip(days, closes)):
        if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day:
            raise ValueError("expected YYYY-MM-DD")
        if i and day <= days[i - 1]:
            raise ValueError("dates must be strictly increasing")
        price = _number(close, "close")
        if price <= 0:
            raise ValueError("closes must be positive")
        # Keep exact CSV fractions through division so equal returns stay tied.
        if isinstance(close, Fraction):
            price = close
        if previous is not None:
            ratio = price / previous
            # Extreme finite prices can overflow or underflow their ratio.
            returns.append(math.log(ratio) if float_info.min <= ratio <= float_info.max
                           else math.log(price) - math.log(previous))
        previous = price
    return returns


def _check_lookback(lookback):
    if not isinstance(lookback, int) or lookback < 2:
        raise ValueError("lookback must be an integer of at least 2")


def _rolling_hv(returns, lookback, annualization):
    """First value ends at close index N, using only returns [0, N)."""
    if annualization <= 0:
        raise ValueError("annualization must be positive")
    scale = math.sqrt(annualization)
    for end in range(lookback, len(returns) + 1):
        sample = returns[end - lookback:end]
        # Avoid cancellation in E[x²] - E[x]² and drift across rolling windows.
        if min(sample) == max(sample):
            yield 0.0
            continue
        mean = math.fsum(sample) / lookback
        variance = math.fsum((x - mean) ** 2 for x in sample) / (lookback - 1)
        yield math.sqrt(variance) * scale


def summarize(days, closes, lookbacks, annualization=252):
    """Compare the last complete HV with strictly earlier rolling windows."""
    returns = _log_returns(days, closes)
    annualization = _number(annualization, "annualization")
    windows = []
    seen = set()
    for n in lookbacks:
        _check_lookback(n)
        if n in seen:
            raise ValueError("lookbacks must be distinct")
        seen.add(n)
        values = list(_rolling_hv(returns, n, annualization))
        current = values.pop() if values else None
        windows.append({
            "lookback": n, "as_of": days[-1] if days else None,
            "hv": current, "return_count": min(n, len(returns)),
            "history_count": len(values),
            "percentile": sum(v < current for v in values) / len(values) if values else None,
            "missing_closes": max(0, n + 1 - len(days)),
            "missing_closes_for_percentile": max(0, n + 2 - len(days)),
        })
    if not windows:
        raise ValueError("at least one lookback is required")
    return {
        "annualization": annualization, "unit": "decimal",
        "observations": len(days), "windows": windows,
    }


def regime_groups(days, closes, lookback, threshold, annualization=252):
    """Label each close using HV through that close and a fixed decimal cutoff."""
    _check_lookback(lookback)
    threshold = _number(threshold, "threshold")
    if threshold < 0:
        raise ValueError("threshold must be non-negative")
    annualization = _number(annualization, "annualization")
    returns = _log_returns(days, closes)
    groups = ["missing"] * len(days)
    for i, hv in enumerate(_rolling_hv(returns, lookback, annualization), lookback):
        groups[i] = "below" if hv < threshold else "at_or_above"
    return groups


def from_rows(data):
    """Standalone calculation for dated examples, without a fictitious spot or expiry."""
    if not isinstance(data, dict) or set(data) - {"through", "closes", "lookbacks", "annualization"}:
        raise ValueError("unknown fields")
    cutoff = data["through"]
    if date.fromisoformat(cutoff).isoformat() != cutoff or not isinstance(data["closes"], list):
        raise ValueError("invalid cutoff or series")
    days, closes, previous = [], [], None
    for pair in data["closes"]:
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError("expected date, close pairs")
        day, value = pair
        if date.fromisoformat(day).isoformat() != day or (previous and day <= previous):
            raise ValueError("expected ascending, unique dates")
        previous = day
        if day <= cutoff:
            days.append(day)
            closes.append(value)
    out = summarize(days, closes, data["lookbacks"], data.get("annualization", 252))
    out.update(through=cutoff, excluded=len(data["closes"])-len(days))
    returns = _log_returns(days, closes)
    for window in out["windows"]:
        if window["hv"] is not None:
            sample = returns[-window["lookback"]:]
            window.update(mean_log_return=math.fsum(sample)/len(sample),
                          daily_sd=window["hv"]/math.sqrt(out["annualization"]))
            if len(sample) <= 20:
                window["log_returns"] = sample
    return out


if __name__ == "__main__":
    import json
    import sys
    try:
        print(json.dumps(from_rows(json.load(sys.stdin)), allow_nan=False))
    except (KeyError, ArithmeticError, TypeError, ValueError):
        sys.exit("Invalid closes, cutoff or lookbacks")
