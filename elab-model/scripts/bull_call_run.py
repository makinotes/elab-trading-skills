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

from bull_call import calculate, calendar, check, Gap, unique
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


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--state-root", required=True, type=Path)
    parser.add_argument("--futu", nargs="+", help="explicitly request local OpenD quotes")
    parser.add_argument("--save", type=Path, help="validated, redacted session input (JSON)")
    parser.add_argument("--slug")
    parser.add_argument("--status", choices=("open", "resolved"))
    args = parser.parse_args()
    receipt = {}
    try:
        check((args.save is not None) == bool(args.slug) == bool(args.status), "incomplete_save_options")
        sys.path.insert(0, str(SUITE / "elab-save/scripts"))
        import session_store as notes
        cfg = json.load(sys.stdin, object_pairs_hook=unique)
        if args.save:
            payload = notes.load_input(str(args.save))
            notes._slug(args.slug)
            notes.validate_payload(payload, args.status)
            check("report" not in payload and payload["data_classification"] == "private",
                  "expected_private_session_without_attachment")
        if args.futu:
            check("snapshots" not in cfg and 0 < len(args.futu) <= 20
                  and len(set(args.futu)) == len(args.futu)
                  and all(re.fullmatch("[A-Z]{1,6}", s) for s in args.futu), "invalid_provider_request")
            calendar(cfg)
            cfg["snapshots"] = [read_calls(s, cfg) for s in args.futu]
        result = calculate(cfg, args.state_root)
        folder = Path(notes.update_journal(args.state_root, prepare=True)["reports"])
        path = folder / ("b01-" + datetime.now().strftime("%Y%m%d-%H%M%S-")
                         + secrets.token_hex(5) + ".html")
        write_report(result, path)
        receipt = {"report": str(path), "as_of": result["as_of"], "fees": result["fees"],
                   "mode": result["mode"], "budget": result["budget"],
                   "symbols": {s: {k: row[k] for k in ("source", "access", "total", "cut", "n",
                                                        "examples", "first", "last", "hv")}
                               for s, row in result["symbols"].items()}}
        if args.save:
            payload.update(report=path.name, symbols=list(result["symbols"]))
            receipt["saved"] = notes.save_snapshot(payload, args.state_root, args.slug, args.status)
        print(json.dumps(receipt, ensure_ascii=False, allow_nan=False))
        return 0
    except (Exception, KeyboardInterrupt) as exc:
        error = str(exc) if isinstance(exc, Gap) else "workflow_failed"
        # A report already written remains usable if a later archive step fails.
        if receipt:
            print(json.dumps({"error": "archive_unconfirmed", "report": receipt["report"]}), file=sys.stderr)
        else:
            print(json.dumps({"error": error}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
