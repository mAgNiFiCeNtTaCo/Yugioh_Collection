"""The iPhone scan page: a second listener on 127.0.0.1:5681. Standard library only.

It is meant to sit behind  tailscale serve --bg --https=5681 http://127.0.0.1:5681  so only the owner's own
Tailscale devices reach it, over https. What it gives a phone:

- the phone page's own files (web/phone/*, web/js/phone*.js), nothing else from web/;
- a short allowlist of the app's API routes (ALLOW below) plus its own /api/phone/* routes;
- card pictures and scan photos by strict file name;
- everything else answers 404.

A phone signs in with a 6-digit PIN. The PIN lives in secrets.json (through secretstore, the one lock every
writer of that file shares), is made on the PC (POST /api/phone/pin/new on the PC port, shown once), is never
logged and is compared in constant time. A sign-in gives a 30-day HttpOnly Secure SameSite=Strict cookie; only
the SHA-256 of its random token is kept (phone_state.json in the data folder), so phones stay signed in across
a restart of the app. Requests must carry the PC's exact Tailscale name as Host.

Wrong PINs (the lock-out, counted per device so one device guessing does not lock the owner's phone):
- A device is the address Tailscale says the request came from (the last X-Forwarded-For entry, which the
  proxy in front of this listener writes; without one, the connection's own address).
- Five wrong tries from one device lock THAT device for 15 minutes. Each time the same device trips again
  the lock doubles (30 minutes, 1 hour, ... at most a day). Its count starts over when it signs in with the
  right PIN, or when a new PIN is made.
- All devices together: after 25 wrong tries with no right PIN in between, the PIN is switched off. Nobody
  can sign in with it any more; phones that are already signed in stay signed in; the owner presses New PIN
  on the PC. So one PIN can never be guessed at more than 25 times, whatever the guesser pretends to be.
- The counts are kept in phone_state.json, so a restart does not reset them, and the PC's phone panel shows
  how many wrong tries there were since the last good sign-in.

Money on the phone: every *_cents field (values, estimates, costs, gains) is taken out of the answers of the
app routes below before they leave this listener (no_money). The one exception is this module's own
GET /api/phone/cards (the owner said yes to prices on the phone, 2026-12-10): it is built from an explicit list
of fields (CARD_FIELDS) holding only the market price per copy with its source and date, the row total and
TCGplayer's lowest ask. What was paid, costs, gains, fees and sale figures never reach a phone.

The listener is its own small server and does not need server.py: it reads the same ROUTES lists
(CONTRACT.md section 6) and builds the same ctx, with ctx.via = "phone". server.py calls start(pc_server);
the phone listener then uses the PC server's already loaded route table. ROUTES at the bottom is for the PC
port only (server.py lists this module in its ROUTE_MODULES).
"""
from __future__ import annotations

import hashlib
import importlib
import json
import logging
import os
import re
import secrets
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlsplit

from . import __version__, db, paths, secretstore

log = logging.getLogger("ygocol.phone")

COOKIE = "ygocol_phone"
SESSION_DAYS = 30
PIN_TRIES = 5
PIN_LOCK_SECONDS = 15 * 60            # the first lock of a device; doubles each time that device trips again
PIN_LOCK_MAX_SECONDS = 24 * 3600
PIN_OFF_AFTER = 25                    # wrong tries from all devices together, with no right PIN in between
KEEP_DEVICES = 200
DEVICE_FORGET_SECONDS = 30 * 86400
MAX_BODY = 40 * 1024 * 1024
MAX_JSON = 8 * 1024 * 1024            # the same cap as the PC listener
MAX_OPEN_BODY = 1024                  # a request from a phone that is not signed in (the PIN) is tiny
RECHECK_SECONDS = 30
KEEP_UPLOAD_IDS = 5000
STATE_FILE = "phone_state.json"
SHELL_LOCK = "shell.lock.json"

# The route modules of the app (same list as server.py). A missing one is skipped.
ROUTE_MODULES = ["ygocol.api_collection", "ygocol.api_ref", "ygocol.api_prices", "ygocol.api_value",
                 "ygocol.api_scan", "ygocol.api_io"]

# The only app routes a phone may call. Path parameters are compared by position, not by name.
ALLOW = [
    ("POST", "/api/scan"),
    ("GET", "/api/scan/pending"),
    ("GET", "/api/scan/batch/{batch_id}"),
    ("GET", "/api/scan/{scan_id}"),
    ("POST", "/api/scan/{scan_id}/confirm"),
    ("POST", "/api/scan/{scan_id}/discard"),
    ("POST", "/api/scan/{scan_id}/code-photo"),   # a close-up of the set code, read against one card
    ("GET", "/api/ref/search"),
    ("GET", "/api/ref/card/{card_id}"),
    ("GET", "/api/ref/by-code"),
    ("GET", "/api/ref/rarities"),
    ("GET", "/api/lists"),
    ("GET", "/api/printing-photo"),          # Review's "Photo of this printing" tile (asked by printing only)
]

CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; "
       "connect-src 'self'; worker-src 'self'; manifest-src 'self'; object-src 'none'; base-uri 'none'; "
       "form-action 'self'; frame-ancestors 'none'")
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".js": "text/javascript; charset=utf-8", ".png": "image/png", ".svg": "image/svg+xml",
         ".webmanifest": "application/manifest+json", ".ico": "image/x-icon"}
PHOTO_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}\.(?:jpg|jpeg|png|webp)")
PICTURE_NAME = re.compile(r"[0-9]{1,12}\.jpg")
CLIENT_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")


class PhoneError(Exception):
    """A refusal in plain words. Same shape as server.ApiError (status, message)."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class _Reply:
    """An answer of this module's own routes that needs extra headers (the sign-in cookie)."""

    def __init__(self, status: int, obj, headers: dict | None = None):
        self.status, self.obj, self.headers = status, obj, headers or {}


def _api_error(status: int, message: str) -> Exception:
    """server.ApiError when the PC server is there (its handlers are called by it), else PhoneError."""
    try:
        from . import server  # noqa: PLC0415  (B1's module, may not exist yet)
        return server.ApiError(status, message)
    except Exception:
        return PhoneError(status, message)


# --------------------------------------------------------------------------------------------------
# PIN, sessions, lock-out, upload ids
# --------------------------------------------------------------------------------------------------
def _write_json(path: Path, obj) -> None:
    tmp = path.with_name("%s.%s.tmp" % (path.name, secrets.token_hex(4)))
    tmp.write_bytes(json.dumps(obj, separators=(",", ":")).encode("utf-8"))
    os.replace(tmp, path)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class PhoneState:
    """One per data folder (state()). Thread safe."""

    def __init__(self):
        self.lock = threading.Lock()
        self.dir = paths.data_dir()
        self.devices: dict[str, dict] = {}        # device -> {"fails", "trips", "until", "at"} (epoch seconds)
        self.wrong_total = 0                      # wrong tries from every device since the last right PIN
        self.pin_off = False                      # True: the PIN was guessed at too often; a new one is needed
        self.now = time.time                      # tests move the clock
        self.sessions: dict[str, float] = {}      # sha256(token) -> expiry (epoch seconds)
        self.uploads: dict[str, dict] = {}        # client id -> {"scan_id", "batch_id", "at"}
        self.busy: dict[str, threading.Event] = {}
        try:
            saved = json.loads((self.dir / STATE_FILE).read_text(encoding="utf-8"))
            now = self.now()
            for key, exp in (saved.get("sessions") or {}).items():
                if isinstance(key, str) and isinstance(exp, (int, float)) and exp > now:
                    self.sessions[key] = float(exp)
            for key, val in (saved.get("uploads") or {}).items():
                if isinstance(key, str) and isinstance(val, dict):
                    self.uploads[key] = val
            guard = saved.get("guard") or {}
            total = guard.get("wrong_total")
            self.wrong_total = total if isinstance(total, int) and not isinstance(total, bool) and total > 0 else 0
            self.pin_off = guard.get("pin_off") is True
            for key, val in (guard.get("devices") or {}).items():
                if not isinstance(key, str) or not isinstance(val, dict):
                    continue
                entry = {}
                for name in ("fails", "trips", "until", "at"):
                    number = val.get(name, 0)
                    entry[name] = number if isinstance(number, (int, float)) and not isinstance(number, bool) \
                        and number >= 0 else 0
                if entry["until"] > now or entry["at"] + DEVICE_FORGET_SECONDS > now:
                    self.devices[key] = entry
        except (OSError, ValueError, AttributeError):
            pass

    # ---- files
    def _save(self) -> None:
        if len(self.uploads) > KEEP_UPLOAD_IDS:
            for key in list(self.uploads)[:len(self.uploads) - KEEP_UPLOAD_IDS]:
                del self.uploads[key]
        if len(self.devices) > KEEP_DEVICES:      # the longest idle go first
            for key in sorted(self.devices, key=lambda k: self.devices[k]["at"])[:len(self.devices) - KEEP_DEVICES]:
                del self.devices[key]
        _write_json(self.dir / STATE_FILE, {"sessions": self.sessions, "uploads": self.uploads,
                                            "guard": {"devices": self.devices, "wrong_total": self.wrong_total,
                                                      "pin_off": self.pin_off}})

    def _secrets_file(self) -> Path:
        return self.dir / paths.secrets_path().name

    def _secrets(self) -> dict:
        return secretstore.read(self._secrets_file())    # a broken file raises: never overwrite it blind

    def _pin(self) -> str | None:
        try:
            pin = self._secrets().get("phone_pin")
        except (OSError, ValueError):
            return None
        return pin if isinstance(pin, str) and re.fullmatch(r"[0-9]{6}", pin) else None

    # ---- PIN
    def pin_exists(self) -> bool:
        with self.lock:
            return self._pin() is not None

    def new_pin(self) -> str:
        """Make a new PIN, sign every phone out and lift a lock-out. The caller shows it once."""
        with self.lock:
            pin = "%06d" % secrets.randbelow(10 ** 6)

            def put(data):
                data["phone_pin"] = pin

            secretstore.update(put, self._secrets_file())      # the shared lock; raises on a damaged file
            self.sessions.clear()
            self.devices.clear()
            self.wrong_total, self.pin_off = 0, False
            self._save()
            return pin

    def login(self, given, device: str = "local") -> tuple[str, object]:
        """('ok', token) | ('wrong', tries left) | ('locked', seconds left) | ('off', None) | ('nopin', None).
        device: who is asking (see the top of this file). Only that device's count and lock are touched."""
        with self.lock:
            now = self.now()
            if self.pin_off:
                return "off", None
            entry = self.devices.get(device)
            if entry is not None and now < entry["until"]:
                return "locked", int(entry["until"] - now) + 1
            pin = self._pin()
            if pin is None:
                return "nopin", None
            good = isinstance(given, str) and secrets.compare_digest(given.encode("utf-8"), pin.encode("utf-8"))
            if good:
                self.devices.pop(device, None)
                self.wrong_total = 0
                token = secrets.token_urlsafe(32)
                self.sessions[_hash(token)] = now + SESSION_DAYS * 86400
                self._save()
                return "ok", token
            if entry is None:
                entry = self.devices[device] = {"fails": 0, "trips": 0, "until": 0, "at": now}
            entry["fails"] += 1
            entry["at"] = now
            self.wrong_total += 1
            try:
                if self.wrong_total >= PIN_OFF_AFTER:
                    self.pin_off = True
                    return "off", None
                if entry["fails"] >= PIN_TRIES:
                    entry["fails"] = 0
                    entry["trips"] += 1
                    lock = min(PIN_LOCK_SECONDS * 2 ** min(entry["trips"] - 1, 20), PIN_LOCK_MAX_SECONDS)
                    entry["until"] = now + lock
                    return "locked", lock
                return "wrong", PIN_TRIES - entry["fails"]
            finally:
                self._save()

    def session_ok(self, token: str) -> bool:
        if not token or len(token) > 200:
            return False
        key = _hash(token)
        with self.lock:
            exp = self.sessions.get(key)
            if exp is None:
                return False
            if exp < self.now():
                del self.sessions[key]
                self._save()
                return False
            return True

    def logout(self, token: str) -> None:
        with self.lock:
            if self.sessions.pop(_hash(token or ""), None) is not None:
                self._save()

    def summary(self) -> dict:
        with self.lock:
            now = self.now()
            locked = [entry["until"] - now for entry in self.devices.values() if entry["until"] > now]
            return {"pin_set": self._pin() is not None, "locked": bool(locked) or self.pin_off,
                    "devices_locked": len(locked), "locked_seconds": int(max(locked)) + 1 if locked else 0,
                    "pin_off": self.pin_off, "wrong_tries": self.wrong_total,
                    "phones_signed_in": sum(1 for exp in self.sessions.values() if exp > now)}

    # ---- uploads: one photo id is taken in once
    def upload_once(self, client_id: str, run):
        """run() does the real upload and returns its answer (a dict with scan_id). The same client id
        again, even at the same moment, gets the first answer back and run() is not called."""
        while True:
            with self.lock:
                known = self.uploads.get(client_id)
                if known is not None:
                    return {"scan_id": known.get("scan_id"), "batch_id": known.get("batch_id"), "duplicate": True}
                waiting = self.busy.get(client_id)
                if waiting is None:
                    mine = self.busy[client_id] = threading.Event()
                    break
            waiting.wait(120)
        try:
            answer = run()
            if isinstance(answer, dict) and answer.get("scan_id") is not None:
                with self.lock:
                    self.uploads[client_id] = {"scan_id": answer.get("scan_id"),
                                               "batch_id": answer.get("batch_id"), "at": db.now_iso()}
                    self._save()
            return answer
        finally:
            with self.lock:
                self.busy.pop(client_id, None)
            mine.set()


_states: dict[str, PhoneState] = {}
_states_lock = threading.Lock()


def state() -> PhoneState:
    """The PhoneState of the current data folder (shared by the phone listener and the PC routes)."""
    key = str(paths.data_dir())
    with _states_lock:
        if key not in _states:
            _states[key] = PhoneState()
        return _states[key]


# --------------------------------------------------------------------------------------------------
# Tailscale (read only: this module never changes the serve list)
# --------------------------------------------------------------------------------------------------
def tailscale_exe() -> str | None:
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
        if base:
            cand = os.path.join(base, "Tailscale", "tailscale.exe")
            if os.path.isfile(cand):
                return cand
    return None


def _tailscale_json(*args: str):
    exe = tailscale_exe()
    if not exe:
        return None
    try:
        out = subprocess.run([exe, *args], capture_output=True, text=True, timeout=8,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        return json.loads(out or "{}")
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def tailnet_name(status: dict | None = None) -> str | None:
    """This PC's exact Tailscale name (Self.DNSName), lower case, no dot at the end. None when unknown."""
    data = status if status is not None else _tailscale_json("status", "--json")
    try:
        name = ((data or {}).get("Self") or {}).get("DNSName") or ""
    except AttributeError:
        return None
    name = str(name).strip().rstrip(".").lower()
    return name if re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", name) and name.endswith(".ts.net") else None


def serve_entry(name: str | None, port: int, conf: dict | None = None) -> dict:
    """What `tailscale serve status --json` says about this port.
    {"https": bool, "target": text or None, "ours": bool}; ours = https on and sent to 127.0.0.1:<port>."""
    data = conf if conf is not None else _tailscale_json("serve", "status", "--json")
    out = {"https": False, "target": None, "ours": False}
    if not isinstance(data, dict):
        return out
    tcp = (data.get("TCP") or {}).get(str(port)) or {}
    out["https"] = bool(isinstance(tcp, dict) and tcp.get("HTTPS"))
    web = (data.get("Web") or {}).get("%s:%d" % (name, port)) if name else None
    root = ((web or {}).get("Handlers") or {}).get("/") if isinstance(web, dict) else None
    if isinstance(root, dict):
        out["target"] = str(root.get("Proxy") or root.get("Path") or root.get("Text") or "") or None
    want = {"http://127.0.0.1:%d" % port, "http://localhost:%d" % port, "127.0.0.1:%d" % port,
            "localhost:%d" % port}
    out["ours"] = out["https"] and (out["target"] or "").rstrip("/") in want
    return out


# --------------------------------------------------------------------------------------------------
# The phone page's files, and the fingerprint the service-worker test checks
# --------------------------------------------------------------------------------------------------
def shell_files() -> dict[str, Path]:
    """URL path -> file, for every file of the phone page. Nothing else under web/ is served to a phone."""
    phone_dir, js_dir = paths.WEB_DIR / "phone", paths.WEB_DIR / "js"
    out: dict[str, Path] = {}
    if (phone_dir / "index.html").is_file():
        out["/"] = phone_dir / "index.html"
    if (phone_dir / "sw.js").is_file():
        out["/sw.js"] = phone_dir / "sw.js"
    if phone_dir.is_dir():
        for f in sorted(phone_dir.iterdir()):
            if f.is_file() and f.suffix in TYPES and f.name not in ("index.html", "sw.js", SHELL_LOCK):
                out["/phone/" + f.name] = f
    if js_dir.is_dir():
        for f in sorted(js_dir.glob("phone*.js")):
            if f.is_file():
                out["/js/" + f.name] = f
    return out


def shell_version() -> str | None:
    """The version constant in web/phone/sw.js."""
    try:
        text = (paths.WEB_DIR / "phone" / "sw.js").read_text(encoding="utf-8")
    except OSError:
        return None
    found = re.search(r"const VERSION = '([A-Za-z0-9._-]+)'", text)
    return found.group(1) if found else None


def shell_fingerprint() -> str:
    """SHA-256 over every phone page file (path and bytes). Changes when any of them changes."""
    digest = hashlib.sha256()
    for url, path in sorted(shell_files().items()):
        digest.update(url.encode("utf-8") + b"\0" + path.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return digest.hexdigest()


def shell_lock_path() -> Path:
    return paths.WEB_DIR / "phone" / SHELL_LOCK


# --------------------------------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------------------------------
def _shape(pattern: str) -> str:
    return re.sub(r"\{[^/{}]*\}", "{}", pattern)


def _compile(pattern: str):
    parts = []
    for piece in re.split(r"(\{[^/{}]*\})", pattern):
        if piece.startswith("{") and piece.endswith("}"):
            parts.append("(?P<%s>[^/]+)" % re.sub(r"\W", "_", piece[1:-1]))
        else:
            parts.append(re.escape(piece))
    return re.compile("".join(parts))


def load_routes(modules=None) -> list[tuple]:
    """Every (method, pattern, handler) of the app's route modules. A module that is missing or fails to
    import is skipped. modules: names or module objects (tests pass fakes)."""
    out = []
    for mod in (ROUTE_MODULES if modules is None else modules):
        if isinstance(mod, str):
            try:
                mod = importlib.import_module(mod)
            except Exception as e:      # missing or broken: carry on without it
                log.info("phone: route module %s not loaded (%s)", mod, type(e).__name__)
                continue
        for method, pattern, handler in getattr(mod, "ROUTES", []):
            out.append((str(method).upper(), str(pattern), handler))
    return out


class _Table:
    def __init__(self, routes):
        rows = [(m, p, h, _compile(p)) for m, p, h in routes]
        rows.sort(key=lambda r: (r[1].count("{"), -len(r[1])))     # exact paths before {parts}
        self.rows = rows

    def find(self, method: str, path: str):
        for m, pattern, handler, rx in self.rows:
            if m == method:
                hit = rx.fullmatch(path)
                if hit:
                    return pattern, handler, hit.groupdict()
        return None


# ---- this module's own phone routes
def _phone_ping(ctx):
    return {"app": "ygocol-phone", "version": __version__}


def _phone_login(ctx):
    data = ctx.json
    if not isinstance(data, dict) or not isinstance(data.get("pin"), str) or len(data["pin"]) > 20:
        raise PhoneError(400, "Type the 6-digit PIN.")
    verdict, extra = ctx.phone.login(data["pin"].strip(), getattr(ctx, "device", None) or "local")
    if verdict == "ok":
        cookie = "%s=%s; Path=/; Max-Age=%d; HttpOnly; Secure; SameSite=Strict" % (COOKIE, extra,
                                                                                 SESSION_DAYS * 86400)
        return _Reply(200, {"ok": True}, {"Set-Cookie": cookie})
    if verdict == "locked":
        return _Reply(429, {"error": "Too many wrong PINs from this phone. Wait about %s, or make a new PIN in "
                                     "the app on the PC." % wait_words(extra), "locked": True})
    if verdict == "off":
        return _Reply(429, {"error": "The PIN was switched off after %d wrong tries. In the app on the PC, open "
                                     "Backups and Settings, Phone scanning, and press New PIN." % PIN_OFF_AFTER,
                            "locked": True, "pin_off": True})
    if verdict == "nopin":
        return _Reply(409, {"error": "No PIN yet. In the app on the PC, open Backups and Settings, Phone scanning, "
                                     "and press New PIN."})
    tries = int(extra)
    return _Reply(401, {"error": "Wrong PIN. %d %s left." % (tries, "try" if tries == 1 else "tries")})


def wait_words(seconds) -> str:
    """'15 minutes', '1 hour', '8 hours': how long a lock still lasts, rounded."""
    minutes = max(1, round(int(seconds) / 60))
    if minutes < 90:
        return "%d minute%s" % (minutes, "" if minutes == 1 else "s")
    hours = round(minutes / 60)
    return "%d hour%s" % (hours, "" if hours == 1 else "s")


def no_money(obj):
    """A copy of an answer without any *_cents field, at any depth. What a phone gets from the app's own
    routes goes through here: names, set codes, rarities and counts stay; values, costs and gains do not."""
    if isinstance(obj, dict):
        return {k: no_money(v) for k, v in obj.items() if not (isinstance(k, str) and k.endswith("_cents"))}
    if isinstance(obj, list):
        return [no_money(v) for v in obj]
    if isinstance(obj, tuple) and len(obj) == 2 and isinstance(obj[0], int):
        return (obj[0], no_money(obj[1]))
    return obj


def _phone_logout(ctx):
    ctx.phone.logout(ctx.phone_token)
    gone = "%s=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Strict" % COOKIE
    return _Reply(200, {"ok": True}, {"Set-Cookie": gone})


def _phone_session(ctx):
    """Open to a phone that is not signed in: says only whether it is, and the app's version."""
    out = {"signed_in": bool(ctx.phone_signed_in), "version": __version__, "shell": shell_version()}
    if ctx.phone_signed_in:
        out["scanner"] = ctx.phone_server.scanner_state()
    return out


def _phone_recent(ctx):
    """The cards added or changed last, newest first. Names only: no costs, no prices (prices: _phone_cards).
    ?list=<list_id> keeps only that list's cards (the phone's chosen profile)."""
    try:
        limit = max(1, min(30, int(ctx.query.get("limit", "10"))))
    except ValueError:
        limit = 10
    where, args = "i.status = 'owned'", []
    raw_list = str(ctx.query.get("list", "")).strip()
    if raw_list:
        if not re.fullmatch(r"[0-9]{1,12}", raw_list):
            raise PhoneError(400, "That list is not valid.")
        where += " AND i.list_id = ?"
        args.append(int(raw_list))
    rows = ctx.conn.execute(
        "SELECT i.item_id, i.quantity, i.edition, i.condition, i.language, i.updated_at,"
        " COALESCE(c.name, m.name) AS name, COALESCE(p.set_code, m.set_code) AS set_code,"
        " COALESCE(p.rarity, m.rarity) AS rarity, i.list_id, l.name AS list_name"
        " FROM items i LEFT JOIN printings p ON p.printing_id = i.printing_id"
        " LEFT JOIN cards c ON c.card_id = p.card_id"
        " LEFT JOIN manual_cards m ON m.manual_id = i.manual_id"
        " LEFT JOIN lists l ON l.list_id = i.list_id"
        " WHERE " + where + " ORDER BY i.updated_at DESC, i.item_id DESC LIMIT ?", (*args, limit)).fetchall()
    return {"items": [dict(r) for r in rows]}


# ---- the priced card list (the owner said yes to prices on the phone, 2026-12-10; CONTRACT.md section 14)
# Every row of GET /api/phone/cards is built from these keys and nothing else. The only money in it: the
# market value of one copy (est_cents) with its source and date, the row total (total_value_cents) and
# TCGplayer's lowest ask (tcg_low_cents, tcg_low_on). Never what was paid, costs, gains, fees, sale figures,
# insurance or grading costs: those stay on the PC. A new key here is a decision, not a convenience.
CARD_FIELDS = ("item_id", "name", "set_code", "set_name", "rarity", "edition", "condition", "language", "quantity",
               "list_id", "list_name", "is_graded", "grader", "grade", "is_manual", "image_id", "picture",
               "est_cents", "total_value_cents", "price_source", "price_on", "stale", "confidence",
               "tcg_low_cents", "tcg_low_on")
CARD_MONEY = ("est_cents", "total_value_cents", "tcg_low_cents")      # the *_cents keys a row may carry
CARD_SORTS = {                 # sort -> (SQL, default direction); unpriced rows go last in a price sort
    "price": ("ic.est_cents", "desc"),
    "name": ("COALESCE(c.name, m.name) COLLATE NOCASE", "asc"),
    "added": ("i.created_at", "desc"),
}
CARD_PAGE = 50
CARD_PAGE_MAX = 100

# where a value came from, in the owner's words (never the observation's own label: some carry an amount)
_SOURCE_WORDS = {"tcgcsv": "TCGplayer", "seller_csv": "your TCGplayer seller export", "pricecharting": "PriceCharting",
                 "whatnot_own": "your Whatnot sales", "cardmarket": "Cardmarket", "manual": "a price you typed in"}


def _price_source(detail_json) -> str | None:
    """'TCGplayer market price', 'PriceCharting', ...: the sources the value rests on, from the estimate."""
    try:
        detail = json.loads(detail_json or "null") or {}
        rows = [s for s in detail.get("sources") or [] if isinstance(s, dict) and s.get("used")]
    except (ValueError, AttributeError, TypeError):
        return None
    if isinstance(detail, dict) and detail.get("projected"):
        return "Projected from similar sales"
    words = []
    for s in rows:
        src = str(s.get("source") or "")
        word = _SOURCE_WORDS.get(src, "another source")
        if src == "tcgcsv" and s.get("kind") == "market":
            word = "TCGplayer market price"
        if word not in words:
            words.append(word)
    return ", ".join(words) or None


def _phone_cards(ctx):
    """GET /api/phone/cards?list=&sort=price|name|added&dir=asc|desc&page=&limit=: the owned cards with their
    market price, one page at a time (50, at most 100). Only the keys in CARD_FIELDS leave this function."""
    from . import collection, tcgphoto  # noqa: PLC0415  (heavy; only this route needs them)
    q = ctx.query
    sort = str(q.get("sort") or "price")
    if sort not in CARD_SORTS:
        raise PhoneError(400, "That sort is not known.")
    expr, default_dir = CARD_SORTS[sort]
    direction = str(q.get("dir") or default_dir).lower()
    if direction not in ("asc", "desc"):
        raise PhoneError(400, "That sort is not known.")
    try:
        page = max(1, min(100_000, int(q.get("page") or 1)))
        limit = max(1, min(CARD_PAGE_MAX, int(q.get("limit") or CARD_PAGE)))
    except ValueError:
        raise PhoneError(400, "That page is not valid.") from None
    where, args = "i.status = 'owned'", []
    raw_list = str(q.get("list", "")).strip()
    if raw_list:
        if not re.fullmatch(r"[0-9]{1,12}", raw_list):
            raise PhoneError(400, "That list is not valid.")
        where += " AND i.list_id = ?"
        args.append(int(raw_list))
    source = ("FROM items i LEFT JOIN printings p ON p.printing_id = i.printing_id"
              " LEFT JOIN manual_cards m ON m.manual_id = i.manual_id"
              " LEFT JOIN cards c ON c.card_id = COALESCE(p.card_id, m.card_id)"
              " LEFT JOIN item_current ic ON ic.item_id = i.item_id WHERE " + where)
    # a price of 0 or less is no price (the page says "no price data", never $0)
    nulls = "(ic.est_cents IS NULL OR ic.est_cents <= 0), " if sort == "price" else ""
    order = " ORDER BY %s%s %s, i.item_id %s" % (nulls, expr, direction.upper(), direction.upper())
    total = ctx.conn.execute("SELECT COUNT(*) " + source, args).fetchone()[0]
    ids = [r[0] for r in ctx.conn.execute("SELECT i.item_id " + source + order + " LIMIT ? OFFSET ?",
                                          (*args, limit, (page - 1) * limit))]
    views = {}
    if ids:
        photos_on = tcgphoto.switch_on(ctx.conn)
        for r in ctx.conn.execute(collection._VIEW + ", ic.detail_json AS price_detail " + collection._VIEW_FROM
                                  + " WHERE i.item_id IN (%s)" % ", ".join("?" * len(ids)), ids):
            views[r["item_id"]] = (collection._view(r, photos_on), r["price_detail"])
    items = []
    for item_id in ids:
        if item_id not in views:
            continue
        view, detail = views[item_id]
        priced = view.get("est_cents") is not None and view["est_cents"] > 0
        row = {key: view.get(key) for key in CARD_FIELDS}
        row["is_graded"], row["stale"] = bool(row["is_graded"]), bool(row["stale"]) and priced
        if priced:
            row["price_source"] = _price_source(detail)
        else:
            row.update(est_cents=None, total_value_cents=None, price_source=None, price_on=None, confidence=None)
        if row["is_graded"] or not priced or not row["tcg_low_cents"] or row["tcg_low_cents"] <= 0:
            row["tcg_low_cents"] = row["tcg_low_on"] = None     # the PC's lowest-ask rules (collection.js askLine)
        items.append(row)
    return {"items": items, "total": total, "page": page, "page_size": limit,
            "more": page * limit < total, "sort": sort, "dir": direction}


def _phone_push(ctx):
    """GET: the key to sign up with and whether this phone is signed up (?endpoint=...).
    POST {endpoint, keys: {p256dh, auth}}: notifications on. POST {endpoint, off: true}: off."""
    from . import notify
    try:
        if ctx.method == "GET":
            endpoint = ctx.query.get("endpoint") or ""
            return {"key": notify.public_key(), "on": bool(endpoint) and notify.phone_known(endpoint)}
        data = ctx.json if isinstance(ctx.json, dict) else {}
        endpoint = data.get("endpoint")
        if data.get("off") is True:
            notify.drop_phone(endpoint)
            return {"ok": True, "on": False}
        keys = data.get("keys") if isinstance(data.get("keys"), dict) else {}
        notify.add_phone(endpoint, keys.get("p256dh"), keys.get("auth"))
        return {"ok": True, "on": True}
    except notify.NotifyError as exc:
        raise PhoneError(400, str(exc)) from None
    except (OSError, ValueError):
        raise PhoneError(500, "The secrets file in the data folder cannot be read or written.") from None


PHONE_ROUTES = [
    ("GET", "/api/phone/ping", _phone_ping),
    ("GET", "/api/phone/session", _phone_session),
    ("POST", "/api/phone/login", _phone_login),
    ("POST", "/api/phone/logout", _phone_logout),
    ("GET", "/api/phone/recent", _phone_recent),
    ("GET", "/api/phone/cards", _phone_cards),
    ("GET", "/api/phone/push", _phone_push),
    ("POST", "/api/phone/push", _phone_push),
]
OPEN_ROUTES = {("GET", "/api/phone/ping"), ("GET", "/api/phone/session"), ("POST", "/api/phone/login")}


# --------------------------------------------------------------------------------------------------
# The listener
# --------------------------------------------------------------------------------------------------
class PhoneServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False       # a second copy must fail loudly, never share the port
    request_queue_size = 64

    via = "phone"

    def __init__(self, port: int, *, tailnet: str | None = None, allow_loopback: bool = False,
                 route_modules=None, routes=None, scanner_fn=None, public_port: int | None = None):
        self.tailnet = tailnet.strip().rstrip(".").lower() if tailnet else None
        self.served = False
        self.tailscale_installed: bool | None = None
        self.allow_loopback = allow_loopback
        self.public_port = public_port or port
        self.phone = state()
        self.shell = shell_files()
        every = list(routes) if routes is not None else load_routes(route_modules)
        allowed = {(m, _shape(p)) for m, p in ALLOW}
        self.scanner_fn = scanner_fn
        self.table = _Table([r for r in every if (r[0], _shape(r[1])) in allowed] + PHONE_ROUTES)
        self._stop = threading.Event()
        super().__init__(("127.0.0.1", port), PhoneHandler)

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    # ---- who may talk to us
    def own_hosts(self) -> set[str]:
        port = self.server_address[1]
        hosts = set()
        if self.tailnet:
            hosts |= {"%s:%d" % (self.tailnet, self.public_port), self.tailnet}
        if self.allow_loopback:
            hosts.add("127.0.0.1:%d" % port)
        return hosts

    def own_origins(self) -> set[str]:
        port = self.server_address[1]
        origins = set()
        if self.tailnet:
            origins.add("https://%s:%d" % (self.tailnet, self.public_port))
            if self.public_port == 443:
                origins.add("https://%s" % self.tailnet)
        if self.allow_loopback:
            origins.add("http://127.0.0.1:%d" % port)
        return origins

    def address(self) -> str | None:
        """The https address for the phone, once tailscale serve sends this port to us."""
        if self.tailnet and self.served:
            return "https://%s:%d/" % (self.tailnet, self.public_port)
        return None

    def scanner_state(self) -> str:
        """'ready' | 'loading' | 'off' | 'unknown' (the app's own answer, refdata.scanner_state)."""
        if self.table.find("POST", "/api/scan") is None:
            return "off"
        fn = self.scanner_fn
        if fn is None:
            try:
                from . import refdata  # noqa: PLC0415  (B1's module)
                fn = refdata.scanner_state
            except Exception:
                return "unknown"
        try:
            value = fn()
        except Exception:
            return "unknown"
        return value if value in ("ready", "loading", "off") else "unknown"

    # ---- keeping the Tailscale name fresh (not in tests)
    def refresh_tailscale(self) -> None:
        self.tailscale_installed = tailscale_exe() is not None
        name = tailnet_name() if self.tailscale_installed else None
        self.tailnet = name
        self.served = bool(name and serve_entry(name, self.public_port)["ours"])

    def watch_tailscale(self) -> None:
        while not self._stop.is_set():
            try:
                self.refresh_tailscale()
            except Exception:
                log.exception("phone: could not ask Tailscale")
            self._stop.wait(RECHECK_SECONDS)

    def serve_forever(self, poll_interval=0.5):
        self._serving = True
        try:
            super().serve_forever(poll_interval)
        finally:
            self._serving = False

    def shutdown(self):
        self._stop.set()
        super().shutdown()

    def close(self) -> None:
        """Stop serving and free the port (server.py calls this when the PC server closes)."""
        global _running
        self._stop.set()
        if getattr(self, "_serving", False):
            super().shutdown()
        self.server_close()
        if _running is self:
            _running = None


class PhoneHandler(BaseHTTPRequestHandler):
    server_version = "YgocolPhone"
    sys_version = ""
    timeout = 60

    def log_message(self, fmt, *args):      # request lines only, at debug level; bodies and cookies never
        log.debug("phone %s " + fmt, self.client_address[0], *args)

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PUT(self):
        self._handle("PUT")

    def do_PATCH(self):
        self._handle("PATCH")

    def do_DELETE(self):
        self._handle("DELETE")

    def do_HEAD(self):
        self._handle("GET")

    def do_OPTIONS(self):
        self._handle("OPTIONS")

    # ---- sending
    def _send(self, status: int, body: bytes, ctype: str, headers: dict | None = None, cache: str = "no-store"):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Frame-Options", "DENY")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, obj, headers: dict | None = None):
        self._send(status, json.dumps(obj, separators=(",", ":")).encode("utf-8"),
                   "application/json; charset=utf-8", headers)

    def _not_found(self):
        self._json(404, {"error": "Not found."})

    def _token(self) -> str:
        for part in (self.headers.get("Cookie") or "").split(";"):
            key, _, value = part.strip().partition("=")
            if key == COOKIE:
                return value
        return ""

    def _device(self) -> str:
        """Who is asking, for the wrong-PIN count: the address the proxy in front of us (tailscale serve)
        saw, which it writes as the last X-Forwarded-For entry; else the connection's own address."""
        last = (self.headers.get("X-Forwarded-For") or "").split(",")[-1].strip()
        if re.fullmatch(r"[0-9A-Fa-f:.]{3,45}", last):
            return last.lower()
        return str(self.client_address[0])

    # ---- one request
    def _handle(self, method: str):
        try:
            self._handle_inner(method)
        except (ConnectionError, TimeoutError):
            pass
        except Exception:
            log.exception("phone: request failed")
            try:
                self._json(500, {"error": "Something went wrong on the PC. Try again."})
            except OSError:
                pass

    def _handle_inner(self, method: str):
        srv: PhoneServer = self.server
        self.close_connection = True
        host = (self.headers.get("Host") or "").strip().lower()
        if host not in srv.own_hosts():
            self._send(403, b"Not available at this address.", "text/plain; charset=utf-8")
            return
        parts = urlsplit(self.path)
        path = unquote(parts.path)
        if not path.startswith("/") or "\\" in path or "\0" in path or "/../" in path + "/" or "//" in path:
            self._not_found()
            return

        if method == "GET":
            file = srv.shell.get(path)
            if file is not None:
                self._file(file, cache="no-store" if path == "/sw.js" else "no-cache")
                return
            if path.startswith(("/img/", "/photo/")):
                self._picture(path)
                return

        hit = srv.table.find(method, path) if path.startswith("/api/") else None
        if hit is None:
            self._not_found()
            return
        pattern, handler, params = hit

        if method != "GET":
            origin = self.headers.get("Origin")
            site = self.headers.get("Sec-Fetch-Site")
            if (origin is not None and origin not in srv.own_origins()) or site not in (None, "same-origin"):
                self._json(403, {"error": "This request did not come from the phone page."})
                return

        token = self._token()
        signed_in = srv.phone.session_ok(token)
        if not signed_in and (method, pattern) not in OPEN_ROUTES:
            self._json(401, {"error": "Sign in with the PIN first.", "login": True})
            return

        body = b""
        if method in ("POST", "PUT", "PATCH"):
            raw_len = self.headers.get("Content-Length")
            if raw_len is None or not raw_len.strip().isdigit():
                self._json(411, {"error": "The request had no valid length."})
                return
            length = int(raw_len)
            if length > MAX_BODY:
                self._json(413, {"error": "That file is too big (40 MB at most)."})
                return
            if not signed_in and length > MAX_OPEN_BODY:        # before a byte of it is read
                self._json(413, {"error": "That is too much to send before signing in."})
                return
            while len(body) < length:
                chunk = self.rfile.read(min(1 << 20, length - len(body)))
                if not chunk:
                    self._json(400, {"error": "The upload was cut off. Try again."})
                    return
                body += chunk

        data = None
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if body and ctype == "application/json":
            if len(body) > MAX_JSON:
                self._json(413, {"error": "That is too much to send at once."})
                return
            try:
                data = json.loads(body.decode("utf-8"))
            except (ValueError, UnicodeDecodeError, RecursionError):
                self._json(400, {"error": "The request could not be read."})
                return

        query = {k: v[0] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
        conn = db.connect()
        try:
            ctx = SimpleNamespace(conn=conn, params=params, query=query,
                                  json=data, body=body, headers=self.headers, via="phone", server=srv,
                                  method=method, path=path, client=self.client_address, phone=srv.phone,
                                  phone_token=token, phone_signed_in=signed_in, phone_server=srv,
                                  device=self._device())
            try:
                if (method, _shape(pattern)) == ("POST", "/api/scan"):
                    answer = self._upload(handler, ctx)
                else:
                    answer = handler(ctx)
                if not pattern.startswith("/api/phone/"):       # an app route: no money figures to a phone
                    answer = no_money(answer)
            except Exception as e:
                status = getattr(e, "http_status", None) or getattr(e, "status", None)
                if isinstance(status, int) and 400 <= status <= 599:
                    self._json(status, {"error": str(getattr(e, "message", "") or e)})
                    return
                if type(e).__name__ == "ValidationError":
                    self._json(400, {"error": str(e)})
                    return
                raise
            self._answer(answer)
        finally:
            try:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
            except Exception:
                pass
            conn.close()

    def _upload(self, handler, ctx):
        """POST /api/scan from a phone: the same X-Client-Id is taken in once."""
        client_id = (self.headers.get("X-Client-Id") or "").strip()
        if not client_id:
            return handler(ctx)
        if not CLIENT_ID.fullmatch(client_id):
            raise PhoneError(400, "The photo's id is not valid.")

        def run():
            answer = handler(ctx)
            if isinstance(answer, tuple) and len(answer) == 2 and answer[0] == 200:
                answer = answer[1]
            return answer

        return self.server.phone.upload_once(client_id, run)

    def _answer(self, answer):
        if isinstance(answer, _Reply):
            self._json(answer.status, answer.obj, answer.headers)
        elif isinstance(answer, tuple) and len(answer) == 2 and isinstance(answer[0], int):
            self._json(answer[0], answer[1])
        elif isinstance(getattr(answer, "body", None), (bytes, bytearray)) and hasattr(answer, "content_type"):
            self._send(int(getattr(answer, "status", 200)), bytes(answer.body), str(answer.content_type),
                       dict(getattr(answer, "headers", None) or {}))
        else:
            self._json(200, answer)

    def _file(self, file: Path, cache: str):
        try:
            body = file.read_bytes()
        except OSError:
            self._not_found()
            return
        headers = {"Service-Worker-Allowed": "/"} if file.name == "sw.js" else None
        self._send(200, body, TYPES.get(file.suffix, "application/octet-stream"), headers, cache)

    def _picture(self, path: str):
        """/img/small/<digits>.jpg, /img/cropped/<digits>.jpg, /img/tcg/<digits>.jpg (a kept printing photo,
        only while the owner's switch is on), /photo/<name>: signed-in phones only."""
        srv: PhoneServer = self.server
        pieces = path.split("/")[1:]
        target = None
        if len(pieces) == 3 and pieces[0] == "img" and pieces[1] in ("small", "cropped", "tcg") \
                and PICTURE_NAME.fullmatch(pieces[2]):
            target = paths.img_dir(pieces[1]) / pieces[2]
        elif len(pieces) == 2 and pieces[0] == "photo" and PHOTO_NAME.fullmatch(pieces[1]):
            target = paths.photos_dir() / pieces[1]
        if target is None:
            self._not_found()
            return
        if not srv.phone.session_ok(self._token()):
            self._json(401, {"error": "Sign in with the PIN first.", "login": True})
            return
        if pieces[:2] == ["img", "tcg"]:
            from . import tcgphoto  # noqa: PLC0415
            if not tcgphoto.shown():
                self._not_found()
                return
        try:
            body = target.read_bytes()
        except OSError:
            self._not_found()
            return
        if body[:3] == b"\xff\xd8\xff":
            ctype = "image/jpeg"
        elif body[:8] == b"\x89PNG\r\n\x1a\n":
            ctype = "image/png"
        elif body[:4] == b"RIFF" and body[8:12] == b"WEBP":
            ctype = "image/webp"
        else:
            self._not_found()
            return
        self._send(200, body, ctype, cache="private, max-age=86400" if pieces[0] == "img" else "no-store")


# --------------------------------------------------------------------------------------------------
# Starting it
# --------------------------------------------------------------------------------------------------
_running: PhoneServer | None = None


def make_phone_server(port: int = paths.PHONE_PORT, data_dir=None, *, tailnet: str | None = None,
                      allow_loopback: bool = False, route_modules=None, scanner_fn=None,
                      public_port: int | None = None) -> PhoneServer:
    """A ready phone listener for tests (serve_forever() to run, close() to stop). It never asks Tailscale:
    tailnet is the one accepted name; allow_loopback also accepts Host 127.0.0.1:<port>; public_port is the
    port the phone sees in the address (5681 behind tailscale serve)."""
    if data_dir is not None:
        paths.set_data_dir(data_dir)
    return PhoneServer(port, tailnet=tailnet, allow_loopback=allow_loopback, route_modules=route_modules,
                       scanner_fn=scanner_fn, public_port=public_port)


def start(pc_server=None, port: int = paths.PHONE_PORT) -> PhoneServer:
    """Start the phone listener next to the PC server (server.py calls start(pc_server) once the PC port
    and the database are ready). Takes the port, serves in a background thread and keeps this PC's
    Tailscale name fresh. With a PC server given, its loaded route table is used and the listener closes
    with it. Raises OSError when the port is taken."""
    global _running
    routes = None
    table = getattr(pc_server, "table", None)
    if table is not None and hasattr(table, "routes"):
        routes = [(r.method, r.pattern, r.handler) for r in table.routes]
    srv = PhoneServer(port, routes=routes)
    threading.Thread(target=srv.serve_forever, name="phone-listener", daemon=True).start()
    threading.Thread(target=srv.watch_tailscale, name="phone-tailscale", daemon=True).start()
    if isinstance(getattr(pc_server, "listeners", None), list):
        pc_server.listeners.append(srv)
    _running = srv
    return srv


def stop() -> None:
    if _running is not None:
        _running.close()


# --------------------------------------------------------------------------------------------------
# PC port only ("ygocol.phone" is in the PC server's module list)
# --------------------------------------------------------------------------------------------------
def _pc_only(ctx) -> None:
    if getattr(ctx, "via", "pc") != "pc":
        raise _api_error(404, "Not found.")


def _lock_note(info) -> str | None:
    """One plain line about wrong PIN tries for the PC's phone panel (None when there were none)."""
    if info["pin_off"]:
        return ("The PIN was switched off after %d wrong tries in a row. Phones that were already signed in "
                "still work. Press New PIN to make a new one." % PIN_OFF_AFTER)
    if not info["wrong_tries"] and not info["devices_locked"]:
        return None
    text = "Wrong PIN tries since the last good sign-in: %d." % info["wrong_tries"]
    if info["devices_locked"]:
        text += (" %d device%s locked out for about %s more." % (
            info["devices_locked"], " is" if info["devices_locked"] == 1 else "s are",
            wait_words(info["locked_seconds"])))
    text += (" After %d wrong tries in a row the PIN is switched off. If this was not you, press New PIN."
             % PIN_OFF_AFTER)
    return text


def pc_status(ctx):
    """GET /api/phone/status: is the phone page on, its https address, whether a PIN exists. Never the PIN."""
    _pc_only(ctx)
    srv = _running
    info = state().summary()
    out = {"on": srv is not None, "port": srv.public_port if srv else paths.PHONE_PORT, "address": None,
           "pin_set": info["pin_set"], "locked": info["locked"], "phones_signed_in": info["phones_signed_in"],
           "pin_off": info["pin_off"], "wrong_tries": info["wrong_tries"], "devices_locked": info["devices_locked"],
           "lock_note": _lock_note(info),
           "tailscale": {"installed": None, "name": None, "served": False},
           "setup_command": "python tools\\phone_setup.py --print-commands"}
    if srv is None:
        out["note"] = "The phone page is not running."
        return out
    out["address"] = srv.address()
    out["tailscale"] = {"installed": srv.tailscale_installed, "name": srv.tailnet, "served": srv.served}
    if srv.tailscale_installed is False:
        out["note"] = "Tailscale is not installed on this PC, so the phone cannot reach the app."
    elif not srv.tailnet:
        out["note"] = "Tailscale is off or signed out on this PC, so the phone cannot reach the app."
    elif not srv.served:
        out["note"] = "One step left: run the set-up command once so Tailscale sends the phone to this app."
    elif info["pin_off"]:
        out["note"] = "The PIN is switched off. Press New PIN, then type the new PIN on the iPhone."
    elif not info["pin_set"]:
        out["note"] = "Press New PIN, then open the address on the iPhone and type the PIN."
    else:
        out["note"] = "Ready. Open the address on the iPhone and add it to the home screen."
    return out


def pc_new_pin(ctx):
    """POST /api/phone/pin/new: a new PIN, returned this once. Every phone has to sign in again."""
    _pc_only(ctx)
    try:
        pin = state().new_pin()
    except (OSError, ValueError):
        raise _api_error(500, "The PIN could not be saved: the secrets file in the data folder cannot be "
                              "read or written.") from None
    from . import notify
    notify.drop_phones()                 # a new PIN signs every phone out: their notifications stop too
    return {"pin": pin, "note": "Type this on the iPhone. It is shown only once: press New PIN again if "
                                "you lose it."}


ROUTES = [
    ("GET", "/api/phone/status", pc_status),
    ("POST", "/api/phone/pin/new", pc_new_pin),
]
