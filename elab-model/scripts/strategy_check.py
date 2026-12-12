#!/usr/bin/env python3
"""One intent per invocation. No data connection until both intent and source are explicit."""
import argparse
import json
from pathlib import Path
import re
import sys

SUITE = Path(__file__).resolve().parents[2]
QUICK = SUITE / "elab-strategy/references/quick.json"
QUESTION = "想先了解策略，还是用最新行情算一遍？"
CHOICES = ["先了解策略", "用最新行情算", "用我给的数据算"]


class RequestError(ValueError):
    """Only short fixed codes can leave the request boundary."""


def require(test, code="invalid_request"):
    if not test:
        raise RequestError(code)


def _unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def _invalid(_):
    raise RequestError("invalid_request")


def _path(name):
    path = str(SUITE / name / "scripts")
    if path not in sys.path:
        sys.path.insert(0, path)


def lookup(code):
    cards = json.loads(QUICK.read_text(encoding="utf-8"))
    require(isinstance(code, str) and code in cards, "use_strategy_index")
    return dict(mode="concept", source="local_card", strategy=code, **cards[code])


def _market(spec, snapshot, source, root):
    _path("elab-research")
    _path("elab-save")
    import strategy_refresh as engine
    try:
        spec = engine.validate(spec)
        signal = spec.get("strategy") == "F02"
        if snapshot is not None:
            require(source is None and isinstance(snapshot, dict))
            q = engine.refresh(spec, snapshot)["quote"]
        elif signal:
            require(source in ("local", "cboe"), "choose_close_source")
            import journal
            import desk_sources
            folder = None
            if source == "local":
                require(root is not None, "state_root_required")
                folder = journal._paths(Path(root))[0]
            data = desk_sources.pair(source, folder, journal, engine)
            q = engine.refresh(spec, feed=data)["quote"]
        else:
            require(source == "futu", "quote_source_required")
            q = engine.refresh(spec)["quote"]
        return dict(mode="snapshot" if snapshot is not None else "market", spec=spec,
                    provider=q["provider"], access=q["access"], as_of=q["as_of"],
                    freshness=q["freshness"], calculation="regime" if signal else "opening_reference",
                    quote=q)
    except engine.RefreshError as exc:
        raise RequestError(str(exc)) from None


def run(data, *, source=None, root=None):
    require(isinstance(data, dict))
    mode = data.get("mode", "ask")
    if mode == "ask":
        # A provider capability is never itself a request for live data.
        return dict(mode="ask", question=QUESTION, choices=CHOICES)
    if mode == "concept":
        require(data.keys() == {"mode", "strategy"})
        return lookup(data["strategy"])
    if mode == "scenario":
        require(data.keys() == {"mode", "case"} and isinstance(data["case"], dict))
        import scenario
        try:
            return dict(mode=mode, source="hypothetical", result=scenario.evaluate(data["case"]))
        except (KeyError, ValueError, TypeError, IndexError, ArithmeticError, scenario.desk.InputError):
            raise RequestError("invalid_scenario") from None
    if mode == "snapshot":
        require(data.keys() == {"mode", "spec", "snapshot"} and isinstance(data["snapshot"], dict))
        return _market(data["spec"], data["snapshot"], None, None)
    if mode == "market":
        require(data.keys() == {"mode", "spec"})
        return _market(data["spec"], None, source, root)
    if mode == "member":
        require(source == "member", "member_not_enabled")
        require(set(data) in ({"mode", "symbols"}, {"mode", "symbols", "datasets"}))
        if "datasets" in data:
            require(isinstance(data["datasets"], list) and bool(data["datasets"]), "invalid_datasets")
        symbols = data["symbols"]
        require(isinstance(symbols, list) and 0 < len(symbols) <= 20 and
                all(isinstance(s, str) and re.fullmatch("[A-Z]{1,6}", s) for s in symbols))
        _path("elab-research")
        from member_context import enrich_many
        try:
            reports = enrich_many(list(dict.fromkeys(symbols)), datasets=data.get("datasets"))
        except ValueError:
            raise RequestError("invalid_datasets") from None
        return dict(mode=mode, access="member", provider="EdgeLab", contract_quotes=False,
                    reports=reports)
    raise RequestError("invalid_mode")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", choices=("futu", "cboe", "local", "member"))
    parser.add_argument("--state-root", type=Path)
    args = parser.parse_args()
    try:
        raw = sys.stdin.buffer.read(4194305)
        require(len(raw) <= 4194304, "too_large")
        result = run(json.loads(raw, object_pairs_hook=_unique, parse_constant=_invalid),
                     source=args.source, root=args.state_root)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return 0
    except (TypeError, ValueError, KeyError, RecursionError, OSError, ImportError, ArithmeticError) as exc:
        code = str(exc) if isinstance(exc, RequestError) else "invalid_request"
        print(json.dumps({"error": code}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
