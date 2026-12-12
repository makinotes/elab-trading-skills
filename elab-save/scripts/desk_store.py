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
OFFLINE = "desk.html"
MARK = b"<!doctype html>\n<!-- EdgeLab Strategies v1 -->\n"


def _state(journal, fd):
    prior = journal._read(fd, DATA)
    if prior is None:
        return [], None
    data = json.loads(prior)
    if data.get("format") != "edgelab-strategies-v1" or not isinstance(data["items"], list):
        raise ValueError
    return data["items"], prior


def render(offline=None):
    html = Path(__file__).with_name("desk.html").read_text(encoding="utf-8")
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


def request(journal, engine, root, data, futu, reject):
    """All market inputs come from the user or the explicitly enabled local provider."""
    if not isinstance(data, dict):
        raise ValueError
    action = data.get("action")
    allowed = {"list": set(), "save": {"id", "spec"}, "refresh": {"id", "snapshot"}}
    if action not in allowed or set(data) - {"action"} - allowed[action]:
        raise ValueError
    ident = data.get("id")
    if ident is not None and (not isinstance(ident, str) or not re.fullmatch("[a-f0-9]{24}", ident)):
        raise ValueError
    _, directory = journal._paths(root)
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
                items.insert(0, dict(id=ident, spec=spec, history=[]))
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
            if snapshot is None and not futu:
                raise engine.RefreshError("provider_disabled")
            # Release the view lock during I/O. Re-check the strategy after reacquiring it.
            spec = current["spec"]
            fcntl.flock(fd, fcntl.LOCK_UN)
            quote = engine.refresh(spec, snapshot)["quote"]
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
                if datetime.fromisoformat(quote["spot_time"]) < datetime.fromisoformat(last["spot_time"]):
                    raise engine.RefreshError("stale_snapshot")
            quote["refreshed_at"] = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
            history.insert(0, quote)
        encoded = json.dumps({"format": "edgelab-strategies-v1", "items": items},
                             ensure_ascii=False, allow_nan=False).encode()
        journal._atomic(fd, DATA, encoded, old)
        response = dict(items=items, futu=futu, id=ident)
        try:
            publish(journal, fd)
        except (OSError, TypeError, ValueError):
            response["warning"] = "offline_view_failed"
        return response
