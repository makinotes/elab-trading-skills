"""Current, owner-only US market context. Call only after source authorization.

No account, contract book, persistent cache or alternate provider. Historical
requests use strategy_context.snapshot with their explicit business date.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
import math
from threading import Event

import edgelab_api as api
import strategy_context as sc


MAX_AGE_DAYS = 3
_AUTH = {"token_unavailable", "token_permissions", "token_invalid",
         "authentication_failed", "access_denied"}
_ERRORS = _AUTH | {"redirect_blocked", "rate_limited", "not_ready", "server_error",
                   "http_error", "network_error", "invalid_response"}
_MALFORMED = (TypeError, LookupError, AttributeError, ValueError, ArithmeticError)
_METRICS = {
    "trading_close": (("price_usd", "收盘时段快照价", "USD"),
                      ("change_fraction", "较前收涨跌", "%")),
    "options_radar": (("atm_iv_decimal", "平值 IV", "%"), ("vix_points", "VIX", "点")),
    "fear_card": (("drawdown_pct", "回撤", "%"), ("iv_rank_0_100", "IV Rank", "/100"),
                  ("earnings_days", "距财报", "天")),
}


def _report(metrics, dates, generated, detail):
    gaps = list(dict.fromkeys(code for codes in detail.values() for code in codes))
    return dict(provider="EdgeLab", access="member", contract_quotes=False,
                status=("partial" if gaps else "ok") if metrics else "unavailable",
                as_of=max(dates.values(), default=None), metrics=metrics, gaps=gaps,
                dataset_dates=dates, generated_at=generated, detail=detail,
                unsupported={"crowding": "schema_unverified"})


def _unavailable(code):
    return _report([], {}, {}, {"request": [code]})


def _read(fetch, endpoint, **params):
    """Return the data object or a fixed code. Never forward exceptions or bodies."""
    try:
        reply = fetch(endpoint, **params)
    except api.ClientError as exc:
        return exc.code if type(exc.code) is str and exc.code in _ERRORS else "client_error"
    except Exception:
        return "client_error"
    if isinstance(reply, dict) and reply.get("ok", True) is True:
        status = reply.get("http_status", 200)
        if type(status) is int and 200 <= status < 300 and isinstance(reply.get("data"), dict):
            return reply["data"]
    return "invalid_response"


def _latest(data, first, today):
    """Use only the newest unique entry. Never replace a bad latest row with an older one."""
    try:
        rows = data["entries"]
        if (not isinstance(rows, list) or type(data["count"]) is not int
                or data["count"] != len(rows) or len(rows) > MAX_AGE_DAYS + 1):
            return "invalid_response"
        if not rows:
            return "missing_snapshot"
        dates = [date.fromisoformat(r["date"]) for r in rows]
        if any(r["date"] != day.isoformat() for r, day in zip(rows, dates)):
            return "invalid_snapshot"
        day = max(dates)
        if day > today:
            return "future_snapshot"
        if min(dates) < first:
            return "stale_snapshot"
        if dates.count(day) != 1:
            return "duplicate_snapshot"
        return day, rows[dates.index(day)]
    except _MALFORMED:
        return "invalid_snapshot"


def _batch(fetch, first, today, datasets):
    directory = _read(fetch, "radars")
    if isinstance(directory, str):
        return directory
    rows = directory.get("radars")
    if not isinstance(rows, list) or not all(isinstance(r, dict) and isinstance(r.get("id"), str)
                                             for r in rows):
        return "invalid_response"
    listed = [r["id"] for r in rows]
    stop = Event()

    def load(name):
        if name not in listed:
            return "not_listed"
        if listed.count(name) != 1:
            return "invalid_directory"
        if stop.is_set():
            return "skipped"
        # The directory guarantees ids. Discover each latest business date via
        # the documented range query, independent of ordering or metadata keys.
        data = _read(fetch, "signals", dataset=name, since=first.isoformat(),
                     until=today.isoformat(), limit=MAX_AGE_DAYS + 2)
        if isinstance(data, str):
            if data in _AUTH or data == "rate_limited":
                stop.set()
            return data
        return _latest(data, first, today)

    # Only this invocation shares payloads. A batch never sends the user's symbols.
    with ThreadPoolExecutor(max_workers=len(datasets)) as pool:
        batch = dict(zip(datasets, pool.map(load, datasets)))
    for result in batch.values():
        if isinstance(result, str) and result in _AUTH:
            return result
    return batch


def _metrics(name, values, day, first):
    metrics, gaps = [], []
    for key, label, unit in _METRICS[name]:
        value, observed = values[key], day.isoformat()
        if key == "vix_points":
            # Do not attach market-wide VIX to an absent ticker's report.
            if values["atm_iv_decimal"] is None:
                continue
            observed = values["vix_as_of"]
            if observed is not None and observed < first.isoformat():
                gaps.append("stale_vix")
                continue
        if key in ("change_fraction", "atm_iv_decimal") and value is not None:
            value = round(value * 100, 8)
        if value is None or not math.isfinite(value):
            gaps.append("missing_fields")
            continue
        metrics.append([label, value, unit, observed])
    return metrics, list(dict.fromkeys(gaps))


def _project(symbol, batch, first, now):
    metrics, dates, generated, detail = [], {}, {}, {}
    for name, result in batch.items():
        if isinstance(result, str):
            detail[name] = [result]
            continue
        day, row = result
        try:
            subset = sc.project(dict(entries=[row], count=1), name, symbol, day)
            stamp = datetime.fromisoformat(subset["generated_at"]).astimezone(sc.BUSINESS_ZONE)
            if stamp > now:
                detail[name] = ["future_snapshot"]
                continue
            if stamp.date() != day:
                detail[name] = ["invalid_snapshot"]
                continue
            items, gaps = _metrics(name, subset["values"], day, first)
        except _MALFORMED:
            detail[name] = ["invalid_snapshot"]
            continue
        if items:
            dates[name] = day.isoformat()
            generated[name] = stamp.isoformat()
            metrics.extend(items)
        if gaps:
            detail[name] = gaps
    return _report(metrics, dates, generated, detail)


def enrich_many(symbols, *, now=None, fetch=None, datasets=None):
    """One directory call and at most three read-only calls for validated symbols.

    An invalid key rejects the batch before discovery. Never reflect arbitrary
    user input as a key in a report.
    """
    if datasets is None:
        datasets = tuple(_METRICS)
    elif (not isinstance(datasets, (tuple, list)) or not datasets
          or not all(isinstance(k, str) and k in _METRICS for k in datasets)
          or len(set(datasets)) != len(datasets)):
        raise ValueError("invalid_datasets")
    if isinstance(symbols, str):
        symbols = [symbols]
    try:
        names = dict.fromkeys(symbols)
    except TypeError:
        raise ValueError("invalid_symbol") from None
    if not all(map(sc.valid_symbol, names)):
        raise ValueError("invalid_symbol")
    if not names:
        return {}
    if now is None:
        now = datetime.now(sc.BUSINESS_ZONE)
    try:
        if not isinstance(now, datetime) or now.utcoffset() is None:
            raise ValueError
        now = now.astimezone(sc.BUSINESS_ZONE)
        first = now.date() - timedelta(days=MAX_AGE_DAYS)
    except _MALFORMED:
        return {s: _unavailable("invalid_time") for s in names}
    batch = _batch(api.fetch if fetch is None else fetch, first, now.date(), datasets)
    if isinstance(batch, str):
        return {s: _unavailable(batch) for s in names}
    return {s: _project(s, batch, first, now) for s in names}


def enrich(symbol, *, now=None, fetch=None):
    """Project only a single authorized symbol. The result contains no contract quotes."""
    if not sc.valid_symbol(symbol):
        return _unavailable("invalid_symbol")
    return enrich_many([symbol], now=now, fetch=fetch)[symbol]
