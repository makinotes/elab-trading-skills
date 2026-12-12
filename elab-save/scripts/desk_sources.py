"""Read only fixed data sources. Browser input never supplies a path or URL."""
import csv
from http.client import HTTPSConnection, HTTPException
import os
import re

import desk_history

_LIMIT = 4 * 1024 * 1024


def _public_pair():
    result = []
    for symbol in ("VIX", "VIX3M"):
        conn = HTTPSConnection("cdn-api.cboe.com", timeout=12)
        try:
            conn.request("GET", "/api/global/us_indices/daily_prices/" + symbol + "_History.csv")
            with conn.getresponse() as response:
                if response.status != 200:
                    raise ValueError
                data = response.read(_LIMIT + 1)
                if len(data) > _LIMIT or not data.startswith(b"DATE,OPEN,HIGH,LOW,CLOSE"):
                    raise ValueError
                result.append(data)
        finally:
            conn.close()
    return ("cboe", *result)


def _local(folder, journal, *stems):
    # Only inspect file names in the chosen data directory. Require a matched
    # filename suffix for pairs, then align on actual observation dates.
    with journal._dir(folder / "strategy" / "data") as fd:
        names = set(os.listdir(fd))
        suffixes = [{name[len(stem):] for name in names
                     if re.fullmatch(re.escape(stem) + r"(?:_[0-9]{8})?\.csv", name)}
                    for stem in stems]
        tail = max(set.intersection(*suffixes))
        data = [journal._read(fd, stem + tail, _LIMIT) for stem in stems]
        if not all(data):
            raise ValueError
        return data


def pair(source, folder, journal, engine):
    try:
        if source == "cboe":
            return _public_pair()
        if source == "local":
            return ("local", *_local(folder, journal, "VIX_History", "VIX3M_History"))
    except (HTTPException, OSError, ValueError, OverflowError):
        raise engine.RefreshError("cboe_unavailable" if source == "cboe" else "missing_series") from None
    raise engine.RefreshError("invalid_request")


def context(spec, quote, folder, journal, engine):
    # Missing or corrupt optional history never prevents a valid options quote.
    try:
        data, = _local(folder, journal, spec["symbol"] + "_yahoo")
        quote["volatility"] = desk_history.volatility(data, quote["as_of"], engine)
    except (ValueError, OSError, ArithmeticError, csv.Error):
        quote["volatility"] = None
