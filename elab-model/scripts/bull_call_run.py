#!/usr/bin/env python3
"""One local B01 workflow. Reads a JSON request. Only --futu enables a live quote query."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys

from bull_call import calculate, calendar, check, Gap, screen_row, unique
import quote_clock
from spread_report import write_report

SUITE = Path(__file__).resolve().parents[2]


def read_calls(symbol, cfg):
    run = subprocess.run([sys.executable, "-B", str(SUITE / "elab-research/scripts/call_chain.py"),
                          "--symbol", symbol, "--expiry-start", cfg["expiry_start"],
                          "--expiry-end", cfg["expiry_end"]], capture_output=True, timeout=120)
    if run.returncode:
        try:
            code = json.loads(run.stderr)["error"]
        except (KeyError, TypeError, ValueError):
            code = ""
        raise Gap(code if code in ("sdk_unavailable", "chain_unavailable", "no_standard_calls",
                                    "snapshot_unavailable", "missing_snapshot") else "provider_error")
    response = json.loads(run.stdout)
    check(response["symbol"] == symbol, "provider_instrument_mismatch")
    return response


def _synchronized(group):
    """Keep the largest mutually coherent set of strikes, newest on ties.

    Each leg is already within the stock's skew limit. Strikes on opposite
    sides of that instant may still be too far apart to form a spread.
    """
    group.sort()
    start = best = length = 0
    for end, (stamp, _) in enumerate(group):
        while (stamp - group[start][0]).total_seconds() > quote_clock.MAX_SKEW_SECONDS:
            start += 1
        if end - start + 1 >= length:
            best, length = start, end - start + 1
    return {idx for _, idx in group[best:best + length]}


def _screen_clock(snap, now, at):
    """Filter OpenD legs before pricing. Preserve the ordinary report's cut totals."""
    check(snap["source"] == "futu_snapshot" and snap["access"] == "private", "invalid_snapshot")
    spot = quote_clock.timestamp(snap["spot_time"])
    timing = quote_clock.assess(spot, [], now)
    quotes = snap["quotes"]
    check(isinstance(quotes, list) and len(quotes) <= 30000, "invalid_quotes")
    excluded = snap.get("excluded_contracts", 0)
    check(type(excluded) is int and excluded >= 0, "invalid_exclusions")
    cut = dict(stale_snapshot=0, asynchronous_snapshot=0, invalid_snapshot=0)
    seen, groups = set(), {}
    rows = []
    for row in quotes:
        # Do not turn an ambiguous contract into a unique one by dropping a stale duplicate.
        key = row["expiry"], row["strike"]
        check(key not in seen, "duplicate_contract")
        seen.add(key)
        try:
            stamp = quote_clock.timestamp(row.get("stamp"))
            row = dict(row, stamp=stamp.isoformat())
            if stamp.date() != spot.date():
                cut["stale_snapshot"] += 1
                rows.append(row)  # engine accounts for this under cut.otherday
                continue
            quote_clock.assess(spot, [stamp], now)
        except quote_clock.ClockError as exc:
            cut[str(exc)] += 1
            continue
        idx = len(rows)
        rows.append(row)
        # A crossed or incomplete book cannot displace a usable strike. The
        # engine still records the original price/depth/cutoff rejection reason.
        try:
            if isinstance(screen_row(row, spot.date().isoformat(), at), str):
                continue
        except (ValueError, TypeError, ArithmeticError):
            continue
        groups.setdefault(row["expiry"], []).append((stamp, idx))
    outliers = set()
    for group in groups.values():
        selected = _synchronized(group)
        outliers.update(idx for _, idx in group if idx not in selected)
    cut["asynchronous_snapshot"] += len(outliers)
    kept = [row for i, row in enumerate(rows) if i not in outliers]
    filtered = dict(snap, spot_time=spot.isoformat(), quotes=kept,
                    excluded_contracts=excluded + len(quotes) - len(kept))
    return filtered, dict(provider="futu", freshness=timing["freshness"] if groups else "unavailable",
                          clock_cut=cut)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--state-root", type=Path)
    parser.add_argument("--summary-only", action="store_true", help="No report or journal writes")
    parser.add_argument("--futu", nargs="+", help="explicitly request local OpenD quotes")
    parser.add_argument("--save", type=Path, help="validated, redacted session input (JSON)")
    parser.add_argument("--slug")
    parser.add_argument("--status", choices=("open", "resolved"))
    args = parser.parse_args()
    receipt = {}
    try:
        check((args.save is not None) == bool(args.slug) == bool(args.status), "incomplete_save_options")
        check(not (args.summary_only and args.save), "incompatible_save")
        check(args.summary_only or args.state_root is not None, "state_root_required")
        if not args.summary_only:
            sys.path.insert(0, str(SUITE / "elab-save/scripts"))
            import session_store as notes
        cfg = json.load(sys.stdin, object_pairs_hook=unique)
        if args.save:
            payload = notes.load_input(str(args.save))
            notes._slug(args.slug)
            notes.validate_payload(payload, args.status)
            check("report" not in payload and payload["data_classification"] == "private",
                  "expected_private_session_without_attachment")
        clocks = {}
        if args.futu:
            check("snapshots" not in cfg and 0 < len(args.futu) <= 20
                  and len(set(args.futu)) == len(args.futu)
                  and all(re.fullmatch("[A-Z]{1,6}", s) for s in args.futu), "invalid_provider_request")
            calendar(cfg)
            books = [read_calls(s, cfg) for s in args.futu]
            # A slow final read can age earlier books out. A caller's optional
            # historical cutoff must never replace the provider validation time.
            now = datetime.now(quote_clock.MARKET)
            at = quote_clock.timestamp(cfg["at"]) if "at" in cfg else now
            if "at" in cfg:
                cfg["at"] = at.isoformat()
            cfg["snapshots"] = []
            for book in books:
                filtered, clocks[book["symbol"]] = _screen_clock(book, now, at)
                cfg["snapshots"].append(filtered)
        result = calculate(cfg, args.state_root)
        if not args.summary_only:
            folder = Path(notes.update_journal(args.state_root, prepare=True)["reports"])
            path = folder / ("b01-" + datetime.now().strftime("%Y%m%d-%H%M%S-")
                             + secrets.token_hex(5) + ".html")
            write_report(result, path)
        receipt = {"as_of": result["as_of"], "fees": result["fees"],
                   "mode": result["mode"], "budget": result["budget"],
                   "symbols": {s: {k: row[k] for k in ("source", "access", "total", "cut", "n",
                                                        "examples", "first", "last", "hv")}
                               for s, row in result["symbols"].items()}}
        if not args.summary_only:
            receipt["report"] = str(path)
        for symbol, row in receipt["symbols"].items():
            book = result["symbols"][symbol]
            row["spot_time_et"] = book["time"]
            row["quote_times_et"] = {}
            for expiry, legs in book["chains"].items():
                times = [leg[5] for leg in legs]
                if times:
                    row["quote_times_et"][expiry] = [min(times), max(times)]
            row.update(clocks.get(symbol, dict(provider="manual", freshness="historical")))
        if args.save:
            payload.update(report=path.name, symbols=list(result["symbols"]))
            receipt["saved"] = notes.save_snapshot(payload, args.state_root, args.slug, args.status)
        print(json.dumps(receipt, ensure_ascii=False, allow_nan=False))
        return 0
    except (Exception, KeyboardInterrupt) as exc:
        error = str(exc) if isinstance(exc, (Gap, quote_clock.ClockError)) else "workflow_failed"
        # A report already written remains usable if a later archive step fails.
        if "report" in receipt:
            print(json.dumps({"error": "archive_unconfirmed", "report": receipt["report"]}), file=sys.stderr)
        else:
            print(json.dumps({"error": error}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
