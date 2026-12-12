"""Derived, local-only research journal. The immutable Markdown files are authoritative."""
from __future__ import annotations

import base64
from contextlib import contextmanager, ExitStack
from datetime import datetime
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys


INDEX = "index.html"
AUTO = "auto-archive"
LIMIT = 128 * 1024 * 1024
DIRECTORY = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
ENTRY = re.compile(r"[0-9]{8}-.+\.md")
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
REPORT = re.compile(r"b01-[A-Za-z0-9_-]{1,140}\.html")
MARK = b"<!doctype html>\n<!-- EdgeLab B01 report v1 -->"
TAG = '<script id="entries" type="application/json">'
SCHEMA = 2


def digest(data):
    return hashlib.sha256(data).hexdigest()


def _paths(root):
    if ".." in root.parts or not root.name or root.is_symlink():
        raise ValueError("Resolve the chosen state root first")
    root = root.absolute()
    root = root.parent.resolve(strict=True) / root.name
    if root == (Path.home() / ".elab").resolve():
        # A private Git checkout or cloud symlink must not gain an extra copy
        # of all projects. Keep the default view outside the synced state.
        local = (Path.home() / "Library/Application Support" if sys.platform == "darwin"
                 else Path.home() / ".local/share")
        return root, local / "EdgeLab/Journal"
    return root, root / "journal"


@contextmanager
def _dir(path, create=False):
    """Traverse only real directory components. Leave existing ancestors alone."""
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError
    with ExitStack() as stack:
        fd = os.open(path.anchor, DIRECTORY)
        stack.callback(os.close, fd)
        for name in path.parts[1:]:
            if create:
                try:
                    os.mkdir(name, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            fd = os.open(name, DIRECTORY, dir_fd=fd)
            stack.callback(os.close, fd)
        yield fd


def _private(fd):
    meta = os.fstat(fd)
    if meta.st_uid != os.geteuid() or stat.S_IMODE(meta.st_mode) & 0o077:
        raise PermissionError("Journal folder must be private")


def _read(fd, name, limit=LIMIT):
    try:
        f = os.open(name, READ, dir_fd=fd)
    except FileNotFoundError:
        return None
    with os.fdopen(f, "rb") as handle:
        st = os.fstat(f)
        if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != os.geteuid()
                or st.st_size > limit):
            raise ValueError
        content = handle.read(limit + 1)
        if len(content) > limit:
            raise ValueError
        return content


def _atomic(fd, name, data, prior):
    if len(data) > LIMIT:
        raise ValueError("Journal size limit exceeded")
    temp = ".pending-" + secrets.token_hex(16)
    raw = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    try:
        with os.fdopen(raw, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if _read(fd, temp) != data or _read(fd, name) != prior:
            raise ValueError
        os.replace(temp, name, src_dir_fd=fd, dst_dir_fd=fd)
    finally:
        try:
            os.unlink(temp, dir_fd=fd)
        except FileNotFoundError:
            pass


class _LocalFiles:
    _read = staticmethod(_read)
    _atomic = staticmethod(_atomic)


def _item(record, slug, signature):
    """Parse just the supported header subset. Never evaluate Markdown or YAML."""
    name = record["name"]
    header, body = record["text"][4:].split("\n---\n", 1)
    fields, sources = {}, []
    for line in header.splitlines():
        key, _, value = line.partition(":")
        key = key.strip(" -")
        value = value.strip()
        if not value:
            continue
        if value.startswith('"') or key in ("discussion", "symbols"):
            value = json.loads(value)
        elif value.startswith("'") and value.endswith("'"):
            value = value[1:-1].replace("''", "'")
        if key == "id":
            sources.append({"id": value})
        elif key in ("classification", "reference") and sources:
            sources[-1][key] = value
        elif not line.startswith((" ", "-")):
            fields[key] = value
    stamp = name[:15] if re.match(r"[0-9]{8}-[0-9]{6}-", name) else name[:8]
    item = dict(id=digest((slug + "/" + name).encode())[:24], slug=slug, name=name,
                signature=signature, sha=record["sha256"], access=record["classification"],
                stamp=stamp, status=record["status"], body=body.strip(), sources=sources,
                previous=record["previous_snapshot"], expected=record["previous_sha256"])
    for key in ("title", "source_skill", "question", "summary", "report"):
        item[key] = fields.get(key, "")
        if not isinstance(item[key], str):
            raise ValueError
    for key in ("symbols", "discussion"):
        values = fields.get(key, [])
        if not isinstance(values, list) or any(not isinstance(v, str) for v in values):
            raise ValueError
        item[key] = values
    if not item["title"].strip():
        item["title"] = name[len(stamp)+1:-3]
    if len(stamp) == 8:
        item["report"] = ""
    if not item["body"] or not isinstance(item["previous"], (str, type(None))):
        raise ValueError
    return item


def _report(folder, name):
    if not REPORT.fullmatch(name):
        return False
    try:
        sub = os.open("reports", DIRECTORY, dir_fd=folder)
        try:
            _private(sub)
            with os.fdopen(os.open(name, READ, dir_fd=sub), "rb") as f:
                meta = os.fstat(f.fileno())
                return (stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1
                        and meta.st_uid == os.geteuid() and f.read(len(MARK)) == MARK)
        finally:
            os.close(sub)
    except OSError:
        return False


def _scan(root, view, cached, reader, invalid):
    items = []
    skipped = reused = size = 0
    with _dir(root / "sessions") as sessions:
        for slug in sorted(os.listdir(sessions)):
            if not SLUG.fullmatch(slug) or len(slug) > 80:
                continue
            try:
                project = os.open(slug, DIRECTORY, dir_fd=sessions)
            except OSError:
                skipped += 1
                continue
            try:
                for name in sorted(os.listdir(project)):
                    if not ENTRY.fullmatch(name):
                        continue
                    try:
                        st = os.stat(name, dir_fd=project, follow_symlinks=False)
                        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                            raise ValueError
                        signature = [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]
                        item = cached.get((slug, name))
                        if item is not None and item.get("signature") == signature:
                            reused += 1
                        else:
                            item = _item(reader(project, name, slug), slug, signature)
                    except (OSError, ValueError, RecursionError, TypeError, invalid):
                        skipped += 1
                        continue
                    size += st.st_size
                    if size > LIMIT:
                        raise ValueError("Index too large")
                    items.append(item)
            finally:
                os.close(project)
    by_name = {(r["slug"], r["name"]): r for r in items}
    for r in items:
        prev = by_name.get((r["slug"], r["previous"]))
        r["parent"] = None
        r["link"] = ""
        if r["previous"]:
            if prev is None or prev["status"] == "unknown":
                r["link"] = "前档缺失"
            elif not r["expected"]:
                r["link"] = "旧档未核验"
            elif prev["sha"] != r["expected"]:
                r["link"] = "前档内容有变"
            else:
                r["link"], r["parent"] = "已核对前档", prev["id"]
        r["attached"] = bool(r["report"]) and _report(view, r["report"])
    items.sort(key=lambda r: r["stamp"], reverse=True)
    return items, skipped, reused


def _prior(page, prefix, rebuild):
    if page is None:
        return {}
    if not page.startswith(prefix):
        raise ValueError("Refuse to replace a foreign file")
    if rebuild:
        return {}
    try:
        body = page[len(prefix):]
        checksum, html = body.split(b" -->\n", 1)
        if digest(html).encode() != checksum:
            return {}
        data = json.loads(html.split(TAG.encode(), 1)[1].split(b"</script>", 1)[0])
        if data["schema"] == SCHEMA:
            return {(r["slug"], r["name"]): r for r in data["items"]}
    except (ValueError, KeyError, IndexError, TypeError, RecursionError):
        pass
    return {}


def _release():
    """Missing or inconsistent local notes must never prevent archiving."""
    shared = Path(__file__).resolve().parents[2] / "_shared"
    try:
        with _dir(shared) as fd:
            version = (_read(fd, "SUITE_VERSION", 64) or b"").decode().strip()
            lines = (_read(fd, "WHATS_NEW.md", 8192) or b"").decode().splitlines()
        if (re.fullmatch(r"[0-9]+[.][0-9]+[.][0-9]+", version) and lines
                and lines[0] == "# EdgeLab Trading Skills " + version):
            changes = [line[2:] for line in lines[1:] if line.startswith("- ")]
            if changes:
                return dict(version=version, changes=changes)
    except (OSError, ValueError):
        pass
    return None


def _render(rows, skipped, prefix, updated, custom):
    base = Path(__file__).resolve().with_name("journal.html").read_text(encoding="utf-8")
    code = base.split("<script>", 1)[1].split("</script>", 1)[0]
    integrity = base64.b64encode(hashlib.sha256(code.encode()).digest()).decode()
    blob = json.dumps(dict(schema=SCHEMA, library=digest(prefix)[:20], updated=updated, skipped=skipped, custom=custom, release=_release(), items=rows),
                      ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    blob = blob.replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026")
    html = base.replace("@@SCRIPT_HASH@@", integrity).replace("@@JOURNAL@@", blob).encode()
    return prefix + digest(html).encode() + b" -->\n" + html


def run(root, reader, invalid, *, rebuild=False, auto=None, preferences=False, prepare=False):
    root, target = _paths(root)
    key = digest(os.fsencode(root))
    prefix = ("<!doctype html>\n<!-- EdgeLab Journal " + key + " ").encode()
    result = dict(path=str(target / INDEX), reports=str(target / "reports"))
    marker = ("EdgeLab auto-archive " + key + "\n").encode()
    if preferences:
        try:
            with _dir(target) as view:
                _private(view)
                active = _read(view, AUTO, 256) == marker
        except FileNotFoundError:
            active = False
        return dict(result, auto=active, status="preferences")
    with _dir(target, create=True) as view:
        _private(view)
        # Advisory lock on the directory serializes publishers across processes.
        fcntl.flock(view, fcntl.LOCK_EX)
        if auto is not None:
            old = _read(view, AUTO, 256)
            if old not in (None, marker):
                raise ValueError
            if auto == "on" and old is None:
                _atomic(view, AUTO, marker, None)
            elif auto == "off" and old is not None:
                os.unlink(AUTO, dir_fd=view)
            return dict(result, auto=auto == "on", status="preferences")
        if prepare:
            with _dir(target / "reports", create=True) as reports:
                _private(reports)
            return dict(result, status="prepared")
        prior = _read(view, INDEX)
        cached = _prior(prior, prefix, rebuild)
        if not root.exists() or not (root / "sessions").exists():
            if ((prior is not None and b'"items":[]}</script>' not in prior)
                    or (root / "sessions").is_symlink()):
                raise ValueError("Do not replace history when storage is unavailable")
            items, skipped, reused = [], 0, 0
        else:
            items, skipped, reused = _scan(root, view, cached, reader, invalid)
        updated = datetime.now().astimezone().isoformat(timespec="seconds")
        page = _render(items, skipped, prefix, updated, target == root / "journal")
        _atomic(view, INDEX, page, prior)
        # The secondary offline view can be rebuilt separately. Its absence does
        # not invalidate a successful primary journal update.
        try:
            path = Path(__file__).with_name("desk_store.py")
            spec = importlib.util.spec_from_file_location("elab_desk_store", path)
            desk = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(desk)
            result["strategies"] = desk.publish(_LocalFiles(), view)
            result["desk"] = str(target / desk.OFFLINE)
        except Exception:
            result["desk_error"] = "offline_view_failed"
        return dict(result, status="partial" if skipped else "ready", updated=updated,
                    count=len(items), indexed=len(items)-reused, reused=reused, skipped=skipped,
                    legacy=sum(r["status"] == "unknown" for r in items),
                    missing_reports=sum(bool(r["report"]) and not r["attached"] for r in items))
