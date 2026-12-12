"""Local strategy definitions and immutable observations, separate from session Markdown."""
import base64
from datetime import datetime, timezone
import fcntl
import hashlib
import json
from pathlib import Path
import re
import secrets


DATA = "strategies.json"
MODELS = "models.json"
ADDITIONAL = "additional.json"
FORMATS = {DATA: "edgelab-strategies-v1", MODELS: "edgelab-models-v1",
           ADDITIONAL: "edgelab-additional-v1"}
LEGACY_MODELS = frozenset("A04 A05 A06 B02 C06 C11 C12 F02 F03".split())
OFFLINE = "desk.html"


def _target(spec):
    if "strategy" not in spec:
        return DATA
    return MODELS if spec["strategy"] in LEGACY_MODELS else ADDITIONAL


MARK = b"<!doctype html>\n<!-- EdgeLab Strategies v1 -->\n"


def _state(journal, fd):
    items, prior = [], {}
    for name, version in FORMATS.items():
        prior[name] = journal._read(fd, name)
        if prior[name] is None:
            continue
        data = json.loads(prior[name])
        if not isinstance(data, dict) or data.get("format") != version or not isinstance(data.get("items"), list):
            raise ValueError
        for item in data["items"]:
            if (not isinstance(item, dict) or not isinstance(item.get("spec"), dict)
                    or not isinstance(item.get("id"), str) or not isinstance(item.get("history"), list)
                    or not isinstance(item.get("created_at", ""), str)
                    or _target(item["spec"]) != name):
                raise ValueError
            items.append(item)
    if len(set(it["id"] for it in items)) != len(items):
        raise ValueError
    items.sort(key=lambda it: it.get("created_at", ""), reverse=True)
    return items, prior


def render(offline=None):
    html = Path(__file__).with_name("desk.html").read_text(encoding="utf-8")
    index = Path(__file__).resolve().parents[2] / "elab-strategy/references/quick.json"
    try:
        cards = json.loads(index.read_text(encoding="utf-8"))
        if not isinstance(cards, dict):
            raise ValueError
        entries = json.dumps(cards, ensure_ascii=True, allow_nan=False)
    except (OSError, ValueError):
        entries = "{}"
    entries = entries.replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026")
    html = html.replace("@@CONCEPTS@@", entries)
    code = html.split("<script>", 1)[1].split("</script>", 1)[0]
    sha = base64.b64encode(hashlib.sha256(code.encode()).digest()).decode()
    if html.count("@@SCRIPT_HASH@@") != 1:
        raise ValueError
    html = html.replace("@@SCRIPT_HASH@@", sha)
    if offline is not None:
        payload = json.dumps({"items": offline, "futu": False}, ensure_ascii=True, allow_nan=False)
        payload = payload.replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026")
        html = html.replace("<script>", '<script id="offline" type="application/json">' +
                            payload + '</script>\n<script>', 1)
    return MARK + html.removeprefix("<!doctype html>").lstrip().encode("utf-8")


def publish(journal, fd):
    items, _ = _state(journal, fd)
    previous = journal._read(fd, OFFLINE)
    if previous is not None and not previous.startswith(MARK):
        raise ValueError("Unmanaged offline workbench")
    page = render(items)
    if page != previous:
        journal._atomic(fd, OFFLINE, page, previous)
    return len(items)


def request(journal, engine, root, data, futu, reject, *, cboe=False):
    """All market inputs come from the user or the explicitly enabled local provider."""
    if not isinstance(data, dict):
        raise ValueError
    action = data.get("action")
    allowed = {"list": set(), "save": {"id", "spec"}, "refresh": {"id", "snapshot", "feed"}}
    if action not in allowed or set(data) - {"action"} - allowed[action]:
        raise ValueError
    ident = data.get("id")
    if ident is not None and (not isinstance(ident, str) or not re.fullmatch("[a-f0-9]{24}", ident)):
        raise ValueError
    folder, directory = journal._paths(root)
    with journal._dir(directory) as fd:
        journal._private(fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        items, old = _state(journal, fd)
        if action == "list":
            return dict(items=items, futu=futu, id=None)
        current = next((r for r in items if r["id"] == ident), None)
        if ident is not None and current is None:
            raise ValueError
        if action == "save":
            spec = engine.validate(data["spec"])
            reject(spec)
            if current is None:
                if any(r["spec"] == spec for r in items):
                    raise engine.RefreshError("duplicate_strategy")
                ident = secrets.token_hex(12)
                items.insert(0, dict(id=ident, spec=spec, history=[],
                                     created_at=datetime.now(timezone.utc).isoformat()))
            else:
                if dict(current["spec"], name=spec["name"]) != spec:
                    raise engine.RefreshError("save_as_new")
                current["spec"] = spec
        else:
            if current is None:
                raise ValueError
            snapshot = data.get("snapshot")
            if "snapshot" in data and not isinstance(snapshot, dict):
                raise engine.RefreshError("invalid_snapshot")
            spec = engine.validate(current["spec"])
            signal = spec.get("strategy") == "F02"
            if "feed" in data and (not signal or snapshot is not None or data["feed"] not in ("local", "cboe")):
                raise engine.RefreshError("invalid_request")
            if data.get("feed") == "cboe" and not cboe:
                raise engine.RefreshError("provider_disabled")
            if snapshot is None and not signal and not futu:
                raise engine.RefreshError("provider_disabled")
            # Release the view lock during I/O. Re-check the strategy after reacquiring it.
            fcntl.flock(fd, fcntl.LOCK_UN)
            if signal and snapshot is None:
                import desk_sources
                pair = desk_sources.pair(data.get("feed", "local"), folder, journal, engine)
                quote = engine.refresh(spec, feed=pair)["quote"]
            else:
                quote = engine.refresh(spec, snapshot)["quote"]
            if "strategy" in spec and not signal:
                import desk_sources
                desk_sources.context(spec, quote, folder, journal, engine)
            reject(quote)
            fcntl.flock(fd, fcntl.LOCK_EX)
            items, old = _state(journal, fd)
            current = next((r for r in items if r["id"] == ident), None)
            if current is None or current["spec"] != spec:
                raise engine.RefreshError("strategy_changed")
            history = current["history"]
            if history:
                last = history[0]
                def comparable(snapshot):
                    return {k: v for k, v in snapshot.items()
                            if k not in ("refreshed_at", "age_seconds", "freshness", "expired", "name")}
                if comparable(quote) == comparable(last):
                    return dict(items=items, futu=futu, id=ident, unchanged=True)
                def timestamps(q):
                    return [datetime.fromisoformat(t) for t in
                            [q["spot_time"]] + [leg["stamp"] for leg in q.get("legs", [])]]
                if any(a < b for a, b in zip(timestamps(quote), timestamps(last))):
                    raise engine.RefreshError("stale_snapshot")
            quote["refreshed_at"] = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
            history.insert(0, quote)
        # Old readers only see models they understand, even after a rollback.
        filename = _target(spec)
        version = FORMATS[filename]
        subset = [it for it in items if _target(it["spec"]) == filename]
        encoded = json.dumps({"format": version, "items": subset},
                             ensure_ascii=False, allow_nan=False).encode()
        journal._atomic(fd, filename, encoded, old[filename])
        response = dict(items=items, futu=futu, id=ident)
        try:
            publish(journal, fd)
        except (OSError, TypeError, ValueError):
            response["warning"] = "offline_view_failed"
        return response
