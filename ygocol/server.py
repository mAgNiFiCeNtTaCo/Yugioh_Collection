"""The app's web server (Python standard library only). CONTRACT.md section 6.

    python run.py [--port 5680] [--data DIR]

What it does:
  1. Serves the page (web/) and the JSON API on http://127.0.0.1:<port> (this PC only).
  2. Loads the route modules in ROUTE_MODULES by name. One that is missing or fails to import is skipped and
     the reason is logged, so the rest of the app keeps working.
  3. Serves card pictures (/img/small/<id>.jpg, /img/cropped/<id>.jpg), kept printing photos
     (/img/tcg/<product_id>.jpg, only while the owner's switch is on), small copies of the artwork for
     the page's backgrounds (/img/art/<id>-<width>.jpg, PC page only, only while that switch is on) and
     scan photos (/photo/<name>) from the data folder. Names are checked against a strict pattern; a
     request can never name a path.

A route module exports ROUTES = [(method, pattern, handler)], pattern like "/api/items/{item_id}".
handler(ctx) returns a JSON-able object (200), or (status, object), or Raw(status, bytes, content_type).
Raise ApiError(status, "plain words") to refuse. Any exception with an integer `http_status` attribute
(collection.ValidationError, settings.SettingsError) is answered the same way: {"error": message}.

How a changing request is recognised as coming from our own page:
  - the Host header must be exactly ours (stops DNS rebinding),
  - an Origin header, when the browser sends one (it does on every POST / PUT / PATCH / DELETE), must be ours,
  - Sec-Fetch-Site, when sent, must be same-origin or none,
  and no CORS header is ever sent, so another site's page can neither read an answer nor pass a preflight.

A second listener (the phone's) shares the route table but answers only an allowlist of route patterns:
    phone = pc_server.listener(5681, allow=["/api/scan", "GET /api/lists"], via="phone", hosts=[...], gate=fn)
See Server.listener().
"""
from __future__ import annotations

import argparse
import importlib
import json
import os
import re
import socket
import sqlite3
import sys
import threading
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__, db, paths

ROUTE_MODULES = ["ygocol.api_collection", "ygocol.api_ref", "ygocol.api_prices", "ygocol.api_value",
                 "ygocol.api_scan", "ygocol.api_io", "ygocol.phone", "ygocol.api_art",
                 "ygocol.api_guide", "ygocol.api_setup"]
SERVER_NAME = "YugiohCollection/" + __version__
BODY_MAX = 40 * 1024 * 1024           # photos
JSON_MAX = 8 * 1024 * 1024
BODY_METHODS = ("POST", "PUT", "PATCH")
METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE")

TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".webmanifest": "application/manifest+json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".ico": "image/x-icon",
    ".heic": "image/heic",
    ".heif": "image/heif",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
    ".txt": "text/plain; charset=utf-8",
}
CSP = ("default-src 'self'; img-src 'self' data: blob:; script-src 'self'; style-src 'self'; connect-src 'self'; "
       "font-src 'self'; media-src 'self' blob:; worker-src 'self'; manifest-src 'self'; frame-ancestors 'none'; "
       "base-uri 'none'; form-action 'self'; object-src 'none'")
NO_PAGE = ("<!doctype html><html lang=en><meta charset=utf-8><title>Yu-Gi-Oh! Collection</title><body>"
           "<h1>Yu-Gi-Oh! Collection</h1><p>The server is running, but the screens (the web folder) are not "
           "installed yet.</p></body></html>")

_WEB_PART = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*")
_PICTURE = re.compile(r"/img/(small|cropped|tcg)/(\d{1,12})\.jpg")
_ART = re.compile(r"/img/art/(\d{1,12})-(\d{2,4})\.jpg")
_PHOTO = re.compile(r"/photo/([A-Za-z0-9][A-Za-z0-9_-]{0,79}\.(?:jpg|jpeg|png|heic|heif|webp))")
# Routes of a module that could not be loaded answer 503 with these words instead of a bare 404.
MISSING_WORDS = {
    "ygocol.api_scan": ("/api/scan", "The scanner is not available right now. You can still look cards up and "
                                     "add them by hand."),
}
_log_lock = threading.Lock()


def log(message: str) -> None:
    """One line to the log (stderr; launch.pyw points it at server.log in the data folder)."""
    with _log_lock:
        try:
            print("%s %s" % (db.now_iso(), message), file=sys.stderr, flush=True)
        except (OSError, ValueError):
            pass


def _printing_photos_shown() -> bool:
    try:
        from . import tcgphoto
        return tcgphoto.shown()
    except Exception:                                                   # noqa: BLE001
        return False


class ApiError(Exception):
    """Refuse a request: the client gets {"error": message} with this status."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = self.http_status = int(status)
        self.message = message


class Raw:
    """A file-like answer: Raw(200, body_bytes, "text/csv; charset=utf-8", {"Content-Disposition": ...})."""

    def __init__(self, status, body, content_type, headers=None):
        self.status, self.body, self.content_type, self.headers = int(status), bytes(body), content_type, headers


class Ctx:
    """What a handler gets. `conn` is opened on first use and closed by the server after the request."""

    def __init__(self, server, method, path, query, headers):
        self.server = server
        self.method = method
        self.path = path
        self.query = query
        self.headers = headers
        self.params = {}
        self.json = None
        self.body = b""
        self.via = server.via
        self.client = None             # (ip, port) of the connection; a proxy in front shows as 127.0.0.1
        self._conn = None

    @property
    def conn(self):
        if self._conn is None:
            self._conn = db.connect()
        return self._conn

    def close(self):
        if self._conn is not None:
            try:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                self._conn.close()
            except sqlite3.Error:
                pass
            self._conn = None


def need_object(ctx) -> dict:
    """The JSON object a handler was sent ({} when the body is empty). Refuses anything else in plain words."""
    if ctx.json is None:
        if ctx.body:
            raise ApiError(400, "Send JSON (Content-Type: application/json).")
        return {}
    if not isinstance(ctx.json, dict):
        raise ApiError(400, "Send one JSON object.")
    return ctx.json


# ---------------------------------------------------------------------------------------------- routes

class Route:
    __slots__ = ("method", "pattern", "regex", "handler", "module", "weight")

    def __init__(self, method, pattern, handler, module=None):
        if method not in METHODS or not isinstance(pattern, str) or not pattern.startswith("/") or not callable(handler):
            raise ValueError("bad route %r %r" % (method, pattern))
        parts, names = [], 0
        for piece in re.split(r"(\{[A-Za-z_][A-Za-z0-9_]*\})", pattern):
            if piece.startswith("{") and piece.endswith("}"):
                parts.append("(?P<%s>[^/]+)" % piece[1:-1])
                names += 1
            else:
                parts.append(re.escape(piece))
        self.method, self.pattern, self.handler, self.module = method, pattern, handler, module
        self.regex = re.compile("".join(parts))
        self.weight = names                # fewer {name} parts = more exact; "/api/items/move" beats "/api/items/{id}"


class RouteTable:
    """Every route of every module that loaded. Shared by the PC listener and the phone listener."""

    def __init__(self):
        self.routes = []
        self.loaded = []
        self.failed = {}                   # module name -> why it was skipped

    def load(self, modules) -> None:
        for name in modules:
            try:
                module = importlib.import_module(name)
                self.add(getattr(module, "ROUTES"), name)
                self.loaded.append(name)
            except Exception as exc:                                    # noqa: BLE001  any route module
                self.failed[name] = "%s: %s" % (type(exc).__name__, exc)
                if isinstance(exc, ModuleNotFoundError) and exc.name == name:
                    log("route module %s is not there yet: skipped" % name)
                else:
                    log("route module %s could not be loaded and was skipped:\n%s" % (
                        name, traceback.format_exc(limit=6)))

    def add(self, routes, module=None) -> None:
        built = [Route(m, p, h, module) for m, p, h in routes]         # all or nothing for one module
        self.routes.extend(built)

    def match(self, method, path, extra=()):
        """(route, params) for the best match, or (None, other) where other says another method would match."""
        best, best_hit, other = None, None, False
        for route in list(extra) + self.routes:
            hit = route.regex.fullmatch(path)
            if hit is None:
                continue
            if route.method != method:
                other = True
                continue
            if best is None or route.weight < best.weight:
                best, best_hit = route, hit
        if best is None:
            return None, other
        return best, {k: urllib.parse.unquote(v) for k, v in best_hit.groupdict().items()}


# ---------------------------------------------------------------------------------------------- the server

class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False        # a second copy must fail loudly, never share the port
    allow_reuse_port = False
    request_queue_size = 64

    def __init__(self, port, table=None, *, via="pc", allow=None, hosts=None, gate=None, routes=None,
                 static_allow=None, index="index.html"):
        self.table = table if table is not None else RouteTable()
        self.via = via
        self.allow = None if allow is None else _allow_set(allow)
        self._hosts = hosts
        self.gate = gate
        self.own_routes = [Route(m, p, h) for m, p, h in (routes or [])]
        self.static_allow = None if static_allow is None else tuple(static_allow)
        self.index = index
        self.listeners = []
        self.is_main = False
        super().__init__(("127.0.0.1", port), Handler)

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def handle_error(self, request, client_address):
        pass          # a client that dropped its connection mid-answer is not worth a traceback in the log

    @property
    def port(self) -> int:
        return self.server_address[1]

    def hosts(self) -> set:
        """The exact Host values this listener answers to."""
        given = self._hosts() if callable(self._hosts) else self._hosts
        if given is not None:
            return {str(h).lower() for h in given}
        return {"127.0.0.1:%d" % self.port, "localhost:%d" % self.port}

    def origins(self) -> set:
        own = self.hosts()
        if self._hosts is None:
            return {"http://" + h for h in own}
        return {scheme + h for h in own for scheme in ("http://", "https://")}

    def allowed(self, route) -> bool:
        if route in self.own_routes or self.allow is None:
            return True
        return route.pattern in self.allow or (route.method + " " + route.pattern) in self.allow

    def listener(self, port, *, allow, via="phone", hosts=None, gate=None, routes=None, static_allow=(),
                 index="index.html"):
        """A second listener on 127.0.0.1:<port> that shares this server's route table.

        allow         route patterns it may answer, exactly as the route modules write them: "/api/scan/{scan_id}"
                      (any method) or "GET /api/lists" (one method). Every other route answers 404.
        via           what handlers see as ctx.via ("phone").
        hosts         the exact Host header values accepted (a list, or a function that returns one, so a changed
                      Tailscale name is picked up). Default: 127.0.0.1:<port> and localhost:<port>. With hosts
                      given, a changing request's Origin may be http:// or https:// + one of them.
        gate          gate(ctx) runs on every request after the Host and Origin checks and before anything is
                      read or served (ctx.json and ctx.body are not filled yet). Return None to carry on, or an
                      answer (object, (status, object) or Raw) to send instead. It may raise ApiError.
        routes        extra (method, pattern, handler) routes only this listener has (its sign-in).
        static_allow  which files of web/ it serves: path prefixes such as "phone/" or "js/phone". Empty = none.
        index         the file of web/ sent for "/".
        The caller runs it: threading.Thread(target=listener.serve_forever, daemon=True).start().
        It is closed together with this server by close().
        """
        other = make_listener(self.table, port, allow=allow, via=via, hosts=hosts, gate=gate, routes=routes,
                              static_allow=static_allow, index=index)
        self.listeners.append(other)
        return other

    def close(self) -> None:
        """Stop serving and free the port (this listener and the ones made from it)."""
        for other in self.listeners:
            other.close()
        self.listeners = []
        if getattr(self, "_serving", False):
            self.shutdown()
        self.server_close()

    def serve_forever(self, poll_interval=0.5):
        self._serving = True
        try:
            super().serve_forever(poll_interval)
        finally:
            self._serving = False


def make_listener(table, port, *, allow, via="phone", hosts=None, gate=None, routes=None, static_allow=(),
                  index="index.html") -> Server:
    """The same as Server.listener(), for a caller that holds a RouteTable and no PC server (tests)."""
    return Server(port, table, via=via, allow=allow, hosts=hosts, gate=gate, routes=routes,
                  static_allow=static_allow, index=index)


def _allow_set(allow) -> set:
    out = set()
    for entry in allow:
        if not isinstance(entry, str) or "/" not in entry:
            raise ValueError("bad allow entry %r" % (entry,))
        out.add(" ".join(entry.split()))
    return out


class Handler(BaseHTTPRequestHandler):
    server_version = SERVER_NAME
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 30                       # a half-sent request cannot hold a thread forever
    _unread = False

    def log_message(self, fmt, *args):
        pass                           # quiet: the log is for starts and problems

    # -- answers -------------------------------------------------------------------------------------
    def _send(self, status, body, ctype, headers=None, cache="no-store"):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        # same-origin, not no-referrer: with no-referrer a browser sends "Origin: null" on our own page's POSTs
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", CSP)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        if self._unread or status >= 500:
            # a refused request may leave its body unread: never read that as the next request
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, status, obj, headers=None):
        try:
            body = json.dumps(obj, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError):
            log("an answer for %s could not be written as JSON" % self.path.split("?")[0])
            status, body = 500, json.dumps({"error": "The app worked out something it cannot show. Nothing was "
                                                     "lost; try again."}).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8", headers)

    def send_error_json(self, status, message):
        self.send_json(status, {"error": message})

    def send_answer(self, answer):
        if isinstance(answer, Raw):
            return self._send(answer.status, answer.body, answer.content_type, answer.headers)
        if isinstance(answer, tuple) and len(answer) == 2 and isinstance(answer[0], int):
            return self.send_json(answer[0], answer[1])
        self.send_json(200, answer)

    def send_file(self, full, cache):
        ctype = TYPES.get(full.suffix.lower())
        try:
            if ctype is None or not full.is_file():
                return self.send_error_json(404, "Not found")
            body = full.read_bytes()
        except OSError:
            return self.send_error_json(404, "Not found")
        self._send(200, body, ctype, cache=cache)

    # -- who is asking -------------------------------------------------------------------------------
    def host_ok(self) -> bool:
        return (self.headers.get("Host") or "").strip().lower() in self.server.hosts()

    def write_ok(self) -> bool:
        origin = self.headers.get("Origin")
        if origin is not None and origin.strip().lower() not in self.server.origins():
            return False
        site = self.headers.get("Sec-Fetch-Site")
        return site is None or site.strip().lower() in ("same-origin", "none")

    # -- entry points --------------------------------------------------------------------------------
    def do_GET(self):
        self.handle_request("GET")

    def do_HEAD(self):
        self.handle_request("GET")

    def do_POST(self):
        self.handle_request("POST")

    def do_PUT(self):
        self.handle_request("PUT")

    def do_PATCH(self):
        self.handle_request("PATCH")

    def do_DELETE(self):
        self.handle_request("DELETE")

    def handle_request(self, method):
        ctx = None
        # a body that was announced and not read yet: any early answer must close the connection
        self._unread = bool(self.headers.get("Content-Length") not in (None, "0") or
                            self.headers.get("Transfer-Encoding"))
        try:
            if not self.host_ok():
                return self._send(403, b"Forbidden", "text/plain; charset=utf-8")
            split = urllib.parse.urlsplit(self.path)
            path = split.path
            if not path.startswith("/") or "\\" in path or "\x00" in path:
                return self.send_error_json(400, "That address is not valid.")
            if method != "GET" and not self.write_ok():
                return self.send_error_json(403, "That request did not come from the app's own page.")
            query = {k: v[-1] for k, v in urllib.parse.parse_qs(split.query, keep_blank_values=True,
                                                                max_num_fields=100).items()}
            ctx = Ctx(self.server, method, path, query, self.headers)
            ctx.client = self.client_address
            if self.server.gate is not None:
                answer = self.server.gate(ctx)
                if answer is not None:
                    return self.send_answer(answer)
            if path.startswith("/api/"):
                return self.api(ctx)
            if method != "GET":
                return self.send_error_json(404, "Not found")
            self.static(path)
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except Exception as exc:                                        # noqa: BLE001
            self.fail(method, exc)
        finally:
            if ctx is not None:
                ctx.close()

    def fail(self, method, exc):
        status = getattr(exc, "http_status", None)
        try:
            if isinstance(status, int) and not isinstance(status, bool) and 400 <= status <= 599:
                return self.send_error_json(status, str(exc) or "That cannot be done.")
            if isinstance(exc, sqlite3.OperationalError) and ("locked" in str(exc) or "busy" in str(exc)):
                log("database busy on %s %s: %s" % (method, self.path.split("?")[0], exc))
                return self.send_error_json(503, "The database is busy. Nothing was saved; try again in a moment.")
            log("unexpected problem on %s %s:\n%s" % (method, self.path.split("?")[0], traceback.format_exc(limit=8)))
            self.send_error_json(500, "Something went wrong inside the app. Nothing was lost; try again.")
        except Exception:                                               # noqa: BLE001
            self.close_connection = True

    # -- files ---------------------------------------------------------------------------------------
    def art(self, image_id, width):
        """A small copy of one artwork for a background: the PC page only, and only while the switch is on."""
        full = None
        if self.server.via == "pc":
            try:
                from . import artback
                full = artback.file_for(image_id, width)
            except Exception:                                           # noqa: BLE001  art is never worth a 500
                full = None
        if full is None:
            return self.send_error_json(404, "Not found")
        self.send_file(full, "private, max-age=86400")

    def static(self, path):
        hit = _ART.fullmatch(path)
        if hit:
            return self.art(int(hit.group(1)), int(hit.group(2)))
        hit = _PICTURE.fullmatch(path)
        if hit:
            if hit.group(1) == "tcg" and not _printing_photos_shown():
                return self.send_error_json(404, "Not found")          # switched off: no kept photo is shown
            return self.send_file(paths.img_dir(hit.group(1)) / (hit.group(2) + ".jpg"), "private, max-age=86400")
        hit = _PHOTO.fullmatch(path)
        if hit:
            return self.send_file(paths.photos_dir() / hit.group(1), "private, no-cache")
        if path.startswith(("/img/", "/photo/")):
            return self.send_error_json(404, "Not found")
        rel = path.lstrip("/") if path != "/" else self.server.index
        parts = rel.split("/")
        if len(parts) > 6 or not all(_WEB_PART.fullmatch(part) for part in parts):
            return self.send_error_json(404, "Not found")              # also: no folder listing, no dot files
        allow = self.server.static_allow
        if allow is not None and path != "/" and not rel.startswith(allow):
            return self.send_error_json(404, "Not found")
        full = paths.WEB_DIR.joinpath(*parts)
        if rel == "index.html" and not full.is_file():
            return self._send(200, NO_PAGE.encode("utf-8"), TYPES[".html"])
        self.send_file(full, "no-cache")

    # -- the API -------------------------------------------------------------------------------------
    def read_body(self, method) -> bytes:
        if self.headers.get("Transfer-Encoding"):
            raise ApiError(411, "Send the request with a plain length (no chunked sending).")
        given = self.headers.get("Content-Length")
        if given is None:
            if method in BODY_METHODS:
                raise ApiError(411, "The request has no length, so it was refused.")
            return b""
        if not re.fullmatch(r"\d{1,12}", given.strip()):
            raise ApiError(400, "The request's length is not valid, so it was refused.")
        length = int(given)
        if length > BODY_MAX:
            raise ApiError(413, "That is too big to send (the limit is 40 MB).")
        body = self.rfile.read(length) if length else b""
        if len(body) != length:
            raise ConnectionError("short body")
        self._unread = False
        return body

    def api(self, ctx):
        server, method, path = self.server, ctx.method, ctx.path
        if server.is_main and path == "/api/quit" and method == "POST":
            self.read_body(method)
            self.send_json(200, {"ok": True})
            threading.Thread(target=server.close, daemon=True).start()
            return
        route, params = server.table.match(method, path, server.own_routes)
        if route is None or not server.allowed(route):
            for module, (prefix, words) in MISSING_WORDS.items():
                if module in server.table.failed and path.startswith(prefix):
                    return self.send_error_json(503, words)
            if route is None and params:
                return self.send_error_json(405, "That address does not take this kind of request.")
            return self.send_error_json(404, "Not found")
        ctx.params = params
        ctx.body = self.read_body(method)
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctx.body and ctype == "application/json":
            if len(ctx.body) > JSON_MAX:
                raise ApiError(413, "That is too much to send at once.")

            def no_constant(name):
                raise ValueError(name)
            try:
                ctx.json = json.loads(ctx.body.decode("utf-8"), parse_constant=no_constant)
            except (UnicodeDecodeError, ValueError, RecursionError):
                raise ApiError(400, "That was not valid JSON.") from None
        self.send_answer(route.handler(ctx))


# ---------------------------------------------------------------------------------------------- start

def make_server(port=paths.PC_PORT, data_dir=None, modules=None) -> Server:
    """A ready server on 127.0.0.1:<port>: serve_forever() to run, close() (or shutdown()) to stop.

    The port is taken BEFORE the database is opened or migrated, so a second copy fails on the port and never
    touches the data. data_dir points the whole app at another data folder (tests: a temp folder).
    """
    server = Server(port)                          # the port first: a second copy stops here
    server.is_main = True
    try:
        if data_dir is not None:
            paths.set_data_dir(data_dir)
        db.connect().close()                       # create or upgrade the database now, once
        server.table.load(ROUTE_MODULES if modules is None else modules)
    except BaseException:
        server.server_close()
        raise
    return server


def start_phone(server) -> None:
    """Start the phone listener when B6's module is there and offers start(pc_server). Never stops the PC page."""
    try:
        phone = importlib.import_module("ygocol.phone")
    except Exception:                                                   # noqa: BLE001
        return
    start = getattr(phone, "start", None)
    if not callable(start):
        return
    try:
        start(server)
    except Exception:                                                   # noqa: BLE001
        log("the phone listener did not start:\n%s" % traceback.format_exc(limit=6))


def start_auto_backup() -> None:
    """Start B7's once-per-run automatic backup when that module is there. Never stops the PC page."""
    try:
        backup = importlib.import_module("ygocol.backup")
        start = getattr(backup, "start_auto_backup", None)
        if callable(start):
            start()
    except Exception:                                                   # noqa: BLE001
        log("the automatic backup did not start:\n%s" % traceback.format_exc(limit=6))


def start_scheduler() -> None:
    """Start B2's daily price refresh when that module is there (real data folder only)."""
    try:
        jobs = importlib.import_module("ygocol.jobs")
        start = getattr(jobs, "start_scheduler", None)       # main() only calls this on the real port
        if callable(start) and not os.environ.get("YGOCOL_OFFLINE"):
            start()
    except Exception:                                                   # noqa: BLE001
        log("the daily price refresh did not start:\n%s" % traceback.format_exc(limit=6))


def start_printing_photos() -> None:
    """Let the app fetch TCGplayer's photo of a printing the owner owns or looks at (real app only; a copy
    on a test port never fetches). Never stops the PC page."""
    try:
        tcgphoto = importlib.import_module("ygocol.tcgphoto")
        if not os.environ.get("YGOCOL_OFFLINE"):
            tcgphoto.start()
    except Exception:                                                   # noqa: BLE001
        log("the printing photos did not start:\n%s" % traceback.format_exc(limit=6))


def start_notifications() -> None:
    """Let new alerts reach the owner (pop-up, phone, Discord): the real app only."""
    try:
        importlib.import_module("ygocol.notify").start()
    except Exception:                                                   # noqa: BLE001
        log("alert notifications did not start:\n%s" % traceback.format_exc(limit=6))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Yu-Gi-Oh! Collection server (this PC only).")
    parser.add_argument("--port", type=int, default=paths.PC_PORT)
    parser.add_argument("--data", default=None, help="data folder (default: the app's own)")
    parser.add_argument("--no-phone", action="store_true", help="do not start the phone listener")
    args = parser.parse_args(argv)
    try:
        server = make_server(args.port, args.data)
    except OSError as exc:
        log("port %d is already in use (is the app already open?): %s" % (args.port, exc))
        return 2
    if args.port == paths.PC_PORT:                 # only the real app; a copy on a test port stays on its own
        if not args.no_phone:
            start_phone(server)
        start_auto_backup()
        start_notifications()
        start_scheduler()
        start_printing_photos()
    log("%s listening on http://127.0.0.1:%d/ (data: %s; routes from: %s; skipped: %s)" % (
        SERVER_NAME, server.port, paths.data_dir(), ", ".join(server.table.loaded) or "none",
        ", ".join(sorted(server.table.failed)) or "none"))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            server.close()
        except OSError:
            pass
    log("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
