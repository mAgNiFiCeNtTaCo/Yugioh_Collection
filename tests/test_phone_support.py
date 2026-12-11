"""Shared helpers for the phone tests (no tests in here): a fake set of app routes with a fake scan
pipeline, a small HTTP helper that can send any Host header, and a tiny DevTools client for headless Edge.
Standard library only. Port 5687, temp data folders."""
from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
import urllib.request
import zlib
from pathlib import Path
from types import SimpleNamespace

from ygocol import paths, phone

PORT = 5687
TAILNET = "testpc.tail0000.ts.net"


def png(width: int, height: int, rgb=(200, 160, 60)) -> bytes:
    """A real one-colour PNG, drawn by code."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    row = b"\x00" + bytes(rgb) * width
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(row * height)) + chunk(b"IEND", b""))


class FakeError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


class FakeApp:
    """Stands in for the other stations' route modules: made-up cards, a scan pipeline that only counts."""

    def __init__(self):
        self.lock = threading.Lock()
        self.uploads = []            # {"client_id", "batch", "size", "sha"}
        self.scans = {}              # scan_id -> scan dict
        self.confirms = []
        self.code_photos = []         # close-ups of a set code: {scan_id, card, card_id, size}
        self.two_sets = False         # the made-up card in two sets (TEST-EN001 and DEMO-EN050)
        self.discards = []
        self.pc_only_calls = []
        self.delay = 0.0
        self.scanner = "ready"       # "off" makes uploads answer 503
        self.next_id = 0
        self.ROUTES = [
            ("POST", "/api/scan", self.scan_post),
            ("GET", "/api/scan/pending", self.scan_pending),
            ("GET", "/api/scan/batch/{batch_id}", self.scan_batch),
            ("GET", "/api/scan/{scan_id}", self.scan_get),
            ("POST", "/api/scan/{scan_id}/confirm", self.scan_confirm),
            ("POST", "/api/scan/{scan_id}/discard", self.scan_discard),
            ("POST", "/api/scan/{scan_id}/code-photo", self.scan_code_photo),
            ("GET", "/api/ref/search", self.ref_search),
            ("GET", "/api/ref/card/{card_id}", self.ref_card),
            ("GET", "/api/ref/by-code", self.ref_by_code),
            ("GET", "/api/ref/rarities", self.ref_rarities),
            ("GET", "/api/lists", self.lists),
        ] + [(m, p, self.pc_only) for m, p in PC_ONLY]

    # ---- scan
    def scan_post(self, ctx):
        if self.scanner == "off":
            raise FakeError(503, "The scanner is not available right now.")
        if self.delay:
            time.sleep(self.delay)
        with self.lock:
            self.next_id += 1
            scan_id = self.next_id
            batch = ctx.headers.get("X-Batch-Id") or "b1"
            self.uploads.append({"client_id": ctx.headers.get("X-Client-Id"), "batch": batch,
                                 "size": len(ctx.body), "sha": hashlib.sha256(ctx.body).hexdigest(),
                                 "source": ctx.headers.get("X-Scan-Source"), "via": ctx.via})
            self.scans[scan_id] = {"scan_id": scan_id, "batch_id": batch, "status": "queued", "photo": None,
                                   "result": None, "error": None}
        return {"scan_id": scan_id, "batch_id": batch}

    def scan_pending(self, ctx):
        with self.lock:
            return {"scans": [s for s in self.scans.values() if s["status"] == "ready"]}

    def scan_batch(self, ctx):
        with self.lock:
            return {"scans": [s for s in self.scans.values() if s["batch_id"] == ctx.params["batch_id"]]}

    def scan_get(self, ctx):
        with self.lock:
            scan = self.scans.get(int(ctx.params["scan_id"]))
        if scan is None:
            raise FakeError(404, "No such scan.")
        return scan

    def scan_confirm(self, ctx):
        with self.lock:
            scan = self.scans[int(ctx.params["scan_id"])]
            scan["status"] = "confirmed"
            self.confirms.append({"scan_id": scan["scan_id"], **ctx.json})
        return {"item_id": 1, "name": "Test Dragon"}

    def scan_discard(self, ctx):
        with self.lock:
            self.scans[int(ctx.params["scan_id"])]["status"] = "discarded"
            self.discards.append(int(ctx.params["scan_id"]))
        return {"ok": True}

    def scan_code_photo(self, ctx):
        """Reads every close-up as DEMO-EN050 and notes it on the card, as the app does."""
        with self.lock:
            scan = self.scans[int(ctx.params["scan_id"])]
            index = int(ctx.query["card"])
            self.code_photos.append({"scan_id": scan["scan_id"], "card": index, "card_id": int(ctx.query["card_id"]),
                                     "size": len(ctx.body)})
            scan["result"]["cards"][index]["set_code"] = {"text": "DEMO-EN050", "raw": "DEM0-EN05O", "confident": True,
                                                          "from": "close-up"}
            return {"found": True, "set_code": "DEMO-EN050", "confident": True, "scan": scan,
                    "message": "Read DEMO-EN050 from the close-up."}

    def add_ready_scan(self, photo: str) -> int:
        """One read photo waiting for review: a made-up card with two rarities under one set code."""
        with self.lock:
            self.next_id += 1
            scan_id = self.next_id
            self.scans[scan_id] = {
                "scan_id": scan_id, "batch_id": "ready", "status": "ready", "photo": photo, "error": None,
                "result": {"photo": photo, "quality": {"ok": True, "tips": ["Tilt the card away from the light"]},
                           "message": None, "took_ms": 5,
                           "cards": [{"corners": [[1, 1], [7, 1], [7, 11], [1, 11]],
                                      "candidates": [{"card_id": 1001, "image_id": 1001, "name": "Test Dragon",
                                                      "score": 0.9},
                                                     {"card_id": 1002, "image_id": 1002, "name": "Test Wizard",
                                                      "score": 0.4}],
                                      "set_code": {"text": "TEST-EN001", "raw": "TEST-ENOO1", "confident": True},
                                      "passcode": None,
                                      "edition": {"value": "1st Edition", "confident": True},
                                      "printing_ids": [1, 2],
                                      "best": {"card_id": 1001, "printing_id": None, "confident": True,
                                               "why": "picture and set code agree"},
                                      "rarity_hints": [{"rarity": "Secret Rare", "score": 0.6}]}]}}
            return scan_id

    # ---- reference
    PRINTINGS = [
        {"printing_id": 1, "card_id": 1001, "name": "Test Dragon", "set_code": "TEST-EN001", "set_name": "Test Set",
         "rarity": "Super Rare", "region": "EN", "source": "manual", "editions": ["1st Edition", "Unlimited"],
         "tcg_product_id": None, "tcg_date": "2026-01-01", "image_id": 1001},
        {"printing_id": 2, "card_id": 1001, "name": "Test Dragon", "set_code": "TEST-EN001", "set_name": "Test Set",
         "rarity": "Secret Rare", "region": "EN", "source": "manual", "editions": ["1st Edition", "Unlimited"],
         "tcg_product_id": None, "tcg_date": "2026-01-01", "image_id": 1001},
    ]

    def ref_search(self, ctx):
        return {"cards": [{"card_id": 1001, "name": "Test Dragon", "kind": "Monster", "frame": "effect",
                           "image_id": 1001, "printings_count": 2}], "printings": self.PRINTINGS}

    DEMO = {"printing_id": 3, "card_id": 1001, "name": "Test Dragon", "set_code": "DEMO-EN050", "set_name": "Demo Set",
            "rarity": "Ultra Rare", "region": "EN", "source": "manual", "editions": ["1st Edition", "Unlimited"],
            "tcg_product_id": None, "tcg_date": "2026-05-01", "image_id": 1001}

    def ref_card(self, ctx):
        sets = [{"set_code": "TEST-EN001", "set_name": "Test Set", "tcg_date": "2026-01-01", "printings": self.PRINTINGS}]
        if self.two_sets:
            sets.append({"set_code": "DEMO-EN050", "set_name": "Demo Set", "tcg_date": "2026-05-01", "printings": [self.DEMO]})
        return {"card": {"card_id": int(ctx.params["card_id"]), "name": "Test Dragon"}, "artworks": [1001], "sets": sets}

    def ref_by_code(self, ctx):
        return {"printings": self.PRINTINGS}

    def ref_rarities(self, ctx):
        return {"rarities": [{"name": "Super Rare", "how_to_tell": "Shiny picture, plain name."},
                             {"name": "Secret Rare", "how_to_tell": "Rainbow name, sparkly picture."}]}

    def lists(self, ctx):
        return {"lists": [{"list_id": 1, "name": "Binder", "cards": 0}, {"list_id": 2, "name": "For sale", "cards": 0}]}

    def pc_only(self, ctx):
        self.pc_only_calls.append(getattr(ctx, "path", "?"))
        return {"secret": "pc only"}


# Routes that exist in the app and must never answer on the phone port.
PC_ONLY = [
    ("GET", "/api/export.csv"), ("GET", "/api/backups"), ("POST", "/api/backups"),
    ("POST", "/api/backups/restore"), ("GET", "/api/backups/settings"), ("GET", "/api/settings"),
    ("PUT", "/api/settings"), ("GET", "/api/items"), ("POST", "/api/items"), ("GET", "/api/items/{item_id}"),
    ("PATCH", "/api/items/{item_id}"), ("DELETE", "/api/items/{item_id}"), ("POST", "/api/undo"),
    ("POST", "/api/sources/pricecharting/key"), ("GET", "/api/status"), ("POST", "/api/import/csv"),
    ("DELETE", "/api/lists/{list_id}"), ("POST", "/api/lists"), ("GET", "/api/value/summary"),
    ("POST", "/api/prices/refresh"), ("GET", "/api/ref/printing/{printing_id}"),
]


class Running:
    """A phone listener on port 5687 with the fake app behind it."""

    def __init__(self, data_dir, fake=None, *, tailnet=TAILNET, allow_loopback=False, scanner_fn=None):
        self.fake = fake or FakeApp()
        self.data_dir = data_dir
        self.server = phone.make_phone_server(
            PORT, data_dir, tailnet=tailnet, allow_loopback=allow_loopback,
            route_modules=[self.fake, SimpleNamespace(ROUTES=phone.ROUTES)],
            scanner_fn=scanner_fn or (lambda: self.fake.scanner))
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.state = self.server.phone

    def close(self):
        self.server.close()
        self.thread.join(5)


def temp_data() -> str:
    return tempfile.mkdtemp(prefix="ygocol-phone-test-")


def forget(data_dir) -> None:
    """Drop the in-memory phone state (as a restart of the app would) and the temp folder override."""
    phone._states.clear()
    paths.set_data_dir(None)
    if data_dir:
        shutil.rmtree(data_dir, ignore_errors=True)


def call(method, path, *, host=TAILNET + ":%d" % PORT, cookie=None, body=None, json_body=None, headers=None,
         raw_headers=None):
    """One request to the phone port. Returns (status, headers dict, parsed JSON or bytes)."""
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=20)
    try:
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        if host is not None:
            conn.putheader("Host", host)
        if cookie:
            conn.putheader("Cookie", cookie)
        if json_body is not None:
            body = json.dumps(json_body).encode("utf-8")
            conn.putheader("Content-Type", "application/json")
        for key, value in (headers or {}).items():
            conn.putheader(key, value)
        if raw_headers is None and (body is not None or method in ("POST", "PUT", "PATCH")):
            conn.putheader("Content-Length", str(len(body or b"")))
        for key, value in (raw_headers or {}).items():
            conn.putheader(key, value)
        conn.endheaders()
        if body:
            conn.send(body)
        res = conn.getresponse()
        data = res.read()
        heads = {k.lower(): v for k, v in res.getheaders()}
        if heads.get("content-type", "").startswith("application/json"):
            data = json.loads(data.decode("utf-8"))
        return res.status, heads, data
    finally:
        conn.close()


def sign_in(running: Running):
    """Make a PIN, sign in, return (cookie header value, token, pin)."""
    pin = running.state.new_pin()
    status, heads, data = call("POST", "/api/phone/login", json_body={"pin": pin})
    assert status == 200, (status, data)
    first = heads["set-cookie"].split(";")[0]
    return first, first.split("=", 1)[1], pin


# --------------------------------------------------------------------------------------------------
# Headless Edge through the DevTools protocol (a minimal WebSocket client)
# --------------------------------------------------------------------------------------------------
def edge_path() -> str | None:
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
        if base:
            cand = os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe")
            if os.path.isfile(cand):
                return cand
    return None


class Edge:
    def __init__(self):
        self.profile = tempfile.mkdtemp(prefix="ygocol-phone-edge-")
        # port 0: Edge picks a free loopback port for its own DevTools pipe and writes it to the profile
        self.proc = subprocess.Popen(
            [edge_path(), "--headless=new", "--remote-debugging-port=0", "--user-data-dir=" + self.profile,
             "--no-first-run", "--no-default-browser-check", "--disable-extensions", "--disable-gpu",
             "--disable-sync", "--window-size=390,844", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        port_file = Path(self.profile) / "DevToolsActivePort"
        deadline = time.time() + 30
        while not port_file.exists() or not port_file.read_text().strip():
            if time.time() > deadline:
                raise RuntimeError("Edge did not start")
            time.sleep(0.1)
        self.port = int(port_file.read_text().split()[0])
        target = None
        while target is None and time.time() < deadline:
            with urllib.request.urlopen("http://127.0.0.1:%d/json/list" % self.port, timeout=5) as res:
                pages = [t for t in json.loads(res.read()) if t.get("type") == "page"]
            target = pages[0] if pages else None
            if target is None:
                time.sleep(0.1)
        self.sock = socket.create_connection(("127.0.0.1", self.port), timeout=60)
        path = target["webSocketDebuggerUrl"].split("%d" % self.port, 1)[1]
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall(("GET %s HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n" % (path, self.port, key)).encode())
        self.buf = b""
        while b"\r\n\r\n" not in self.buf:
            self.buf += self.sock.recv(4096)
        head, self.buf = self.buf.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise RuntimeError("DevTools refused the connection")
        self.next = 0
        self.cmd("Page.enable")
        self.cmd("Runtime.enable")

    def _send(self, text: str):
        data = text.encode("utf-8")
        mask = os.urandom(4)
        head = b"\x81"
        if len(data) < 126:
            head += bytes([0x80 | len(data)])
        elif len(data) < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", len(data))
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", len(data))
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def _need(self, n: int) -> bytes:
        while len(self.buf) < n:
            more = self.sock.recv(65536)
            if not more:
                raise RuntimeError("Edge closed the connection")
            self.buf += more
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _recv(self) -> str:
        message = b""
        while True:
            b0, b1 = self._need(2)
            length = b1 & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._need(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._need(8))[0]
            data = self._need(length)
            opcode = b0 & 0x0F
            if opcode == 8:
                raise RuntimeError("Edge closed the connection")
            if opcode in (9, 10):
                continue
            message += data
            if b0 & 0x80:
                return message.decode("utf-8")

    def cmd(self, method: str, **params):
        self.next += 1
        mine = self.next
        self._send(json.dumps({"id": mine, "method": method, "params": params}))
        while True:
            msg = json.loads(self._recv())
            if msg.get("id") == mine:
                if "error" in msg:
                    raise RuntimeError("%s: %s" % (method, msg["error"]))
                return msg.get("result", {})

    def js(self, expression: str):
        """Run JavaScript in the page (promises are awaited) and return its value."""
        out = self.cmd("Runtime.evaluate", expression=expression, awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in out:
            raise RuntimeError("page script failed: %s" % json.dumps(out["exceptionDetails"])[:600])
        return out["result"].get("value")

    def wait(self, expression: str, seconds: float = 30, what: str = ""):
        deadline = time.time() + seconds
        last = None
        while time.time() < deadline:
            try:
                last = self.js(expression)
            except RuntimeError as e:        # the page is between two loads
                last = e
            if last and not isinstance(last, Exception):
                return last
            time.sleep(0.2)
        raise AssertionError("timed out waiting for %s (last: %r)" % (what or expression, last))

    def close(self):
        try:
            self.cmd("Browser.close")
        except Exception:
            pass
        try:
            self.sock.close()
        except OSError:
            pass
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        for _ in range(20):                  # the temp profile goes away after the run
            shutil.rmtree(self.profile, ignore_errors=True)
            if not os.path.exists(self.profile):
                break
            time.sleep(0.25)
