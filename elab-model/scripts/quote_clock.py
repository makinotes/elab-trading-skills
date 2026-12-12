"""Reference-only US equity and option quote times. No provider or desk imports."""
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
import re
from zoneinfo import ZoneInfo


MARKET = ZoneInfo("America/New_York")
OPEN = time(9, 30)
MAX_AGE_SECONDS = 300
MAX_SKEW_SECONDS = 120


class ClockError(ValueError):
    """Fixed public time validation codes only."""


def _observed(d):
    return d + timedelta(days={5: -1, 6: 1}.get(d.weekday(), 0))


def _good_friday(year):
    # Gregorian Easter computus, minus two days.
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19*a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2*e + 2*i - h - k) % 7
    m = (a + 11*h + 22*l) // 451
    month, offset = divmod(h + l - 7*m + 114, 31)
    return date(year, month, offset + 1) - timedelta(days=2)


@lru_cache(maxsize=32)
def holidays(year):
    """Regular US equity closures. Exceptional halts are not inferred from prices."""
    def nth(month, weekday, n):
        start = date(year, month, 1)
        return start + timedelta(days=(weekday - start.weekday()) % 7 + (n - 1) * 7)

    may_end = date(year, 5, 31)
    days = {_observed(date(year, 1, 1)), nth(1, 0, 3), nth(2, 0, 3), _good_friday(year),
            may_end - timedelta(days=may_end.weekday()), _observed(date(year, 7, 4)),
            nth(9, 0, 1), nth(11, 3, 4), _observed(date(year, 12, 25))}
    if year >= 2022:
        days.add(_observed(date(year, 6, 19)))
    if year == 2025:
        days.add(date(year, 1, 9))
    # No prior-year US equities closure for a Saturday New Year's Day.
    return frozenset(d for d in days if d.year == year)


def trading_day(d):
    return d.weekday() < 5 and d not in holidays(d.year)


def close(d):
    shortened = ((d.month, d.day) in ((7, 3), (12, 24)) or
                 (d.month == 11 and d.weekday() == 4 and 23 <= d.day <= 29))
    return time(13) if shortened else time(16)


def timestamp(value):
    """Parse ISO times consistently on Python 3.9+, rejecting normalized bad offsets."""
    if isinstance(value, str):
        match = re.fullmatch(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,6}))?"
                             r"(Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)", value, re.ASCII)
        if match:
            base, fraction, zone = match.groups()
            raw = base + "." + (fraction or "").ljust(6, "0") + zone.replace("Z", "+00:00")
            try:
                return datetime.fromisoformat(raw).astimezone(MARKET)
            except (ValueError, OverflowError):
                pass
    raise ClockError("invalid_snapshot")


def _eastern(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ClockError("invalid_snapshot")
    return value.astimezone(MARKET)


def _reference(now):
    """The open session up to now, or the most recently completed session."""
    day = now.date()
    if trading_day(day) and now.time() >= OPEN:
        if now.time() < close(day):
            return "same_day", now
    else:
        day -= timedelta(days=1)
        while not trading_day(day):
            day -= timedelta(days=1)
    return "previous_close", datetime.combine(day, close(day), MARKET)


def assess(spot, legs, now, *, manual=False):
    """Check the underlying and every selected leg together at the end of the read.

    Manual observations can be old or asynchronous but remain historical. For
    OpenD the age limit applies relative to now during the session and to the
    close outside it. Never pair an extended-hours stock print with option quotes.
    """
    now = _eastern(now)
    stamps = [_eastern(spot)] + [_eastern(ts) for ts in legs]
    oldest, newest = min(stamps), max(stamps)
    if newest > now or not trading_day(stamps[0].date()):
        raise ClockError("invalid_snapshot")
    if oldest.date() != newest.date():
        raise ClockError("stale_snapshot")
    skew = (newest - oldest).total_seconds()
    freshness = "historical"
    if not manual:
        freshness, cutoff = _reference(now)
        if (oldest.date() != cutoff.date() or oldest.time() < OPEN or newest > cutoff
                or (cutoff - oldest).total_seconds() > MAX_AGE_SECONDS):
            raise ClockError("stale_snapshot")
        if skew > MAX_SKEW_SECONDS:
            raise ClockError("asynchronous_snapshot")
    # Subtract UTC instants so weekends crossing DST do not gain or lose an hour.
    age = now.astimezone(timezone.utc) - oldest.astimezone(timezone.utc)
    return dict(freshness=freshness, age_seconds=round(age.total_seconds(), 3),
                skew_seconds=round(skew, 3))
