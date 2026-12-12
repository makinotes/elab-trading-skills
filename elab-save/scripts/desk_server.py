#!/usr/bin/env python3
"""Foreground, loopback-only interactive strategy viewer. No account or order routes."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import sys
import time
import webbrowser

import journal
import desk_store
import session_store

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "elab-model/scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "elab-research/scripts"))
import spread_report
import strategy_refresh


class Handler(BaseHTTPRequestHandler):
    server_version = "EdgeLab"
    sys_version = ""

    def log_message(self, *_):
        # Never log the ephemeral session path or any inputs.
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(12)

    def send(self, content, status=200, kind="text/html"):
        self.send_response(status)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def route(self):
        prefix = self.server.prefix
        if (self.headers.get_all("Host") != [self.server.host] or
                not secrets.compare_digest(self.path[:len(prefix)].encode(), prefix.encode())):
            return None
        return self.path[len(prefix):]

    def do_GET(self):
        route = self.route()
        if route is None:
            return self.send(b"", 404)
        self.server.last = time.monotonic()
        try:
            if route in ("", "desk", "desk.html"):
                return self.send(desk_store.render())
            if route == "index.html":
                # Rebuild from the local source, never serve arbitrary on-disk HTML.
                session_store.update_journal(self.server.root, rebuild=True)
                with journal._dir(self.server.folder) as fd:
                    page = journal._read(fd, journal.INDEX)
                return self.send(page)
            if route.startswith("reports/") and journal.REPORT.fullmatch(route[8:]):
                name = route[8:]
                with journal._dir(self.server.folder / "reports") as fd:
                    journal._private(fd)
                    page = journal._read(fd, name)
                if not page or not page.startswith(journal.MARK):
                    raise ValueError
                tag = b'<script type="application/json" id="report">'
                if page.count(tag) != 1:
                    raise ValueError
                data = json.loads(page.split(tag, 1)[1].split(b"</script>", 1)[0])
                return self.send(spread_report.render(data).encode())
        except (OSError, ValueError, TypeError, LookupError, session_store.StoreError):
            return self.send(b"Local view unavailable.", 409, "text/plain")
        self.send(b"", 404)

    def do_POST(self):
        if (self.route() != "api" or self.headers.get_all("Origin") != ["http://" + self.server.host]
                or self.headers.get_all("X-EdgeLab") != ["desk"]
                or self.headers.get_content_type() != "application/json"
                or "Transfer-Encoding" in self.headers or len(self.headers.get_all("Content-Length", [])) != 1):
            return self.send(b"", 403)
        self.server.last = time.monotonic()
        try:
            n = int(self.headers["Content-Length"])
            if not 0 < n <= 4 * 1024 * 1024:
                raise ValueError
            data = json.loads(self.rfile.read(n), object_pairs_hook=session_store._unique_object,
                              parse_constant=session_store._invalid_constant)
            response = desk_store.request(journal, strategy_refresh, self.server.root,
                                          data, self.server.futu, session_store._reject_credentials,
                                          cboe=self.server.cboe)
            response["cboe"] = self.server.cboe
        except strategy_refresh.RefreshError as e:
            response = {"error": str(e)}
        except (OSError, ValueError, KeyError, TypeError, RecursionError, session_store.StoreError):
            response = {"error": "invalid_request"}
        self.send(json.dumps(response, ensure_ascii=False, allow_nan=False).encode(), kind="application/json")


class Desk(ThreadingHTTPServer):
    request_queue_size = 8

    def __init__(self, root, futu, cboe=False):
        self.root, self.folder = journal._paths(root)
        session_store.update_journal(root, prepare=True)
        session_store.update_journal(root)
        self.futu = futu
        self.cboe = cboe
        self.prefix = "/" + secrets.token_urlsafe(32) + "/"
        super().__init__(("127.0.0.1", 0), Handler)
        self.host = "127.0.0.1:" + str(self.server_port)
        self.last = time.monotonic()
        self.timeout = 1

    def handle_error(self, *args):
        # Local protocol failure. Do not print requests or tracebacks.
        print("Local desk request failed.", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--state-root", required=True, type=Path)
    parser.add_argument("--futu", action="store_true", help="enable explicit, read-only OpenD refreshes")
    parser.add_argument("--cboe", action="store_true", help="enable on-demand public VIX and VIX3M downloads")
    parser.add_argument("--open", action="store_true", help="open in the default browser")
    opts = parser.parse_args()
    try:
        with Desk(opts.state_root, opts.futu, opts.cboe) as server:
            url = "http://" + server.host + server.prefix + "desk"
            if not opts.open or not webbrowser.open(url):
                print(url, flush=True)
            while time.monotonic() - server.last < 3600:
                server.handle_request()
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, session_store.StoreError):
        print("Unable to open the local desk.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
