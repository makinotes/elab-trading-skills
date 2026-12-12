#!/usr/bin/env python3
"""Render one private, offline B01 report from bull_call.py JSON on stdin."""
import argparse
import base64
from datetime import date
import hashlib
import json
import math
import os
from pathlib import Path
import stat
import sys


def _require(ok):
    if not ok:
        raise ValueError("invalid_report_input")


def _number(value, minimum=0):
    _require(type(value) in (int, float) and math.isfinite(value) and value >= minimum)
    return value


def _day(value):
    _require(date.fromisoformat(value).isoformat() == value)
    return value


def _object(pairs):
    item = dict(pairs)
    _require(len(pairs) == len(item))
    return item


def _check(data):
    """Validate the engine interface before embedding it in a private report."""
    _require(set(data) == set((
        "version id mode as_of currency entries h holidays contracts budget fees shocks "
        "expiry_start expiry_end vix v3 symbols").split()))
    _require(data["version"] == 1 and data["id"] == "B01" and data["mode"] == "reference"
             and data["currency"] == "USD" and data["contracts"] == 1)
    _require(_day(data["as_of"]) <= _day(data["expiry_start"]) <= _day(data["expiry_end"]))
    _require(isinstance(data["holidays"], list) and isinstance(data["shocks"], list))
    for day in data["holidays"]:
        _day(day)
    _require(_number(data["budget"]) > 0)
    if data["fees"] is not None:
        _number(data["fees"])
    _require(isinstance(data["entries"], list) and data["entries"]
             and isinstance(data["symbols"], dict) and data["symbols"])
    for day in data["entries"]:
        _require(type(data["h"][_day(day)]) is int)
    for shift in data["shocks"]:
        _require(_number(shift, -100) <= 1000)
    for symbol, item in data["symbols"].items():
        _require(set(item) == set((
            "price time chains total cut n b examples source access past first last hv reg "
            "history_source basis").split()))
        _require(isinstance(item["source"], str) and item["access"] in ("public", "private", "member"))
        _require(isinstance(symbol, str) and symbol and type(item["price"]) is int
                 and item["price"] > 0 and isinstance(item["time"], str))
        _require(len(item["past"]) == len(item["reg"]) and len(item["hv"]) == 2)
        _require(all(group in (-2, -1, 0, 1) for group in item["reg"]))
        _require(set(item["n"]) == set(item["chains"]))
        _require(set(item["cut"]) == {"otherday", "null", "cross", "depth", "invalid"})
        for vol in item["hv"]:
            if vol is not None:
                _number(vol)
        for px in item["past"]:
            _require(_number(px) > 0)
        for e, rows in item["chains"].items():
            _require(type(data["h"][_day(e)]) is int and type(item["n"][e]) is int)
            previous = 0
            for k, bid, ask, nb, na, stamp, iv in rows:
                _require(all(type(x) is int and x > 0 for x in (k, bid, ask, nb, na))
                         and k > previous and bid <= ask and isinstance(stamp, str))
                if iv is not None:
                    _number(iv)
                previous = k
        for example in item["examples"]:
            _require(len(example["strikes"]) == 2 and example["entry"] in data["entries"])
            _day(example["expiry"])
            base = {"entry", "expiry", "strikes", "reason"}
            if example["reason"] is not None:
                _require(set(example) == base)
            else:
                _require(set(example) == base | set((
                    "debit loss profit be need left within_budget vs_mid scenarios horizon history").split()))
                for key in ("loss", "profit", "be", "need", "left"):
                    _number(example[key], -math.inf)


def render(result):
    """Return standalone UTF-8 HTML. Data is inert JSON, never interpolated into JS."""
    try:
        _check(result)
    except (TypeError, ValueError, ArithmeticError, LookupError, AttributeError) as exc:
        raise ValueError("invalid_report_input") from exc
    payload = json.dumps(result, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    payload = payload.replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026")
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf-8")
    _require(template.count("__REPORT_JSON__") == template.count("__SCRIPT_HASH__") == 1)
    code = template.split("<script>", 1)[1].split("</script>", 1)[0]
    digest = base64.b64encode(hashlib.sha256(code.encode("utf-8")).digest()).decode("ascii")
    return template.replace("__SCRIPT_HASH__", digest).replace("__REPORT_JSON__", payload)


def write_report(result, path):
    """Write a new owner-only file, refusing an occupied name or a symlink parent."""
    path = Path(path).expanduser()
    _require(path.suffix.lower() == ".html" and not path.parent.is_symlink())
    raw = render(result).encode("utf-8")
    parent = path.parent.resolve(strict=True)
    directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(path.name, os.O_CREAT | os.O_RDWR | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=directory)
        with os.fdopen(fd, "w+b") as f:
            info = os.fstat(fd)
            try:
                os.fchmod(fd, 0o600)
                _require(f.write(raw) == len(raw))
                f.flush()
                os.fsync(fd)
                f.seek(0)
                _require(f.read(len(raw) + 1) == raw)
                current = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
                _require(os.path.samestat(current, info) and stat.S_ISREG(current.st_mode))
            except BaseException:
                if os.path.samestat(os.stat(path.name, dir_fd=directory, follow_symlinks=False), info):
                    os.unlink(path.name, dir_fd=directory)
                raise
    finally:
        os.close(directory)
    return parent / path.name


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--output", type=Path, required=True, help="New .html in an existing directory")
    args = parser.parse_args()
    try:
        data = json.load(sys.stdin, object_pairs_hook=_object)
        saved = write_report(data, args.output)
        print(json.dumps({"path": str(saved), "access": "private"}, ensure_ascii=False))
        return 0
    except FileExistsError:
        print('{"error":"report_name_in_use"}', file=sys.stderr)
    except (OSError, LookupError, TypeError, ValueError, ArithmeticError, AttributeError, RuntimeError):
        print('{"error":"invalid_report_input_or_output"}', file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
