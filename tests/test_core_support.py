"""Shared helpers for the core tests (no tests in this file). Made-up cards only, temp data folder, port 5682."""
import http.client
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from ygocol import db, paths  # noqa: E402

PORT = 5682
HOST = "127.0.0.1:%d" % PORT
_MISSING = object()


def temp_data(prefix="ygocol_core_"):
    """A fresh temp data folder; the whole app points at it until drop_data()."""
    folder = tempfile.mkdtemp(prefix=prefix)
    paths.set_data_dir(folder)
    return folder


def drop_data(folder):
    paths.set_data_dir(None)
    shutil.rmtree(folder, ignore_errors=True)


class NoValuation:
    """Keep another station's valuation module out of these tests (or put a fake in its place)."""

    def __init__(self, fake=None):
        self.fake = fake

    def __enter__(self):
        import ygocol
        self.old_module = sys.modules.get("ygocol.valuation", _MISSING)
        self.old_attr = getattr(ygocol, "valuation", _MISSING)
        sys.modules["ygocol.valuation"] = self.fake           # None makes the import fail, as if it were not there
        if self.fake is not None:
            ygocol.valuation = self.fake
        elif self.old_attr is not _MISSING:
            del ygocol.valuation
        return self

    def __exit__(self, *exc):
        import ygocol
        if self.old_module is _MISSING:
            sys.modules.pop("ygocol.valuation", None)
        else:
            sys.modules["ygocol.valuation"] = self.old_module
        if self.old_attr is _MISSING:
            if hasattr(ygocol, "valuation"):
                del ygocol.valuation
        else:
            ygocol.valuation = self.old_attr


def seed(conn) -> dict:
    """A few made-up cards, sets and printings. Returns the printing ids by a short name."""
    now = db.now_iso()
    cards = [
        # id, name, type, kind, frame, is_pendulum, attribute, level, archetype
        (900001, "Azure Test Wyrm", "Effect Monster", "Monster", "effect", 0, "LIGHT", 8, "Testwyrm"),
        (900002, "Crimson Test Wyrm", "Fusion Monster", "Monster", "fusion", 0, "DARK", 7, "Testwyrm"),
        (900003, "Practice Spell of Sorting", "Spell Card", "Spell", "spell", 0, None, None, None),
        (900004, "Mock Trap Door", "Trap Card", "Trap", "trap", 0, None, None, "Mockery"),
        (900005, "Sample Pendulum Sage", "Pendulum Effect Monster", "Monster", "effect_pendulum", 1, "WIND", 4, None),
    ]
    sets = [("Test Legends", "TSTL", "2024-05-01", 60), ("Mock Origins", "MOCK", "2026-02-10", 100),
            ("Old Box", "OIO", "2019-07-04", 50)]
    printings = [
        ("ultra", 900001, "TSTL-EN001", "Test Legends", "Ultra Rare", "EN"),
        ("secret", 900001, "TSTL-EN001", "Test Legends", "Secret Rare", "EN"),
        ("common", 900001, "MOCK-EN010", "Mock Origins", "Common", "EN"),
        ("fusion", 900002, "TSTL-EN002", "Test Legends", "Super Rare", "EN"),
        ("spell", 900003, "MOCK-EN020", "Mock Origins", "Common", "EN"),
        ("trap", 900004, "OIO-EN001", "Old Box", "Rare", "EN"),
        ("pendulum", 900005, "OIO-001", "Old Box", "Common", ""),
    ]
    ids = {}
    with db.tx(conn):
        for c in cards:
            conn.execute("INSERT INTO cards (card_id, name, type, kind, frame, is_pendulum, attribute, level, "
                         "archetype, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", c + (now,))
        for image_id, card_id, small in ((900001, 900001, 1), (900091, 900001, 0), (900002, 900002, 1),
                                         (900003, 900003, 0)):
            conn.execute("INSERT INTO artworks (image_id, card_id, has_small) VALUES (?, ?, ?)",
                         (image_id, card_id, small))
        for s in sets:
            conn.execute("INSERT INTO sets (set_name, set_prefix, tcg_date, num_cards) VALUES (?, ?, ?, ?)", s)
        for key, card_id, code, set_name, rarity, region in printings:
            ids[key] = conn.execute(
                "INSERT INTO printings (card_id, set_code, set_name, rarity, region, source) VALUES (?, ?, ?, ?, ?, "
                "'manual')", (card_id, code, set_name, rarity, region)).lastrowid
        for key, edition in (("ultra", "1st Edition"), ("ultra", "Unlimited"), ("common", "Unlimited")):
            conn.execute("INSERT INTO printing_editions (printing_id, edition) VALUES (?, ?)", (ids[key], edition))
    return ids


def price(conn, item_id, est_cents):
    """Give an item an estimate the way valuation would (est_cents None = no price data)."""
    with db.tx(conn):
        conn.execute("INSERT OR REPLACE INTO item_current (item_id, est_cents, low_cents, high_cents, confidence, "
                     "basis, as_of) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (item_id, est_cents, est_cents, est_cents, "low" if est_cents is not None else None,
                      "test" if est_cents is not None else "no price data", db.now_iso()))


def start(make, attempts=40):
    """Bind port 5682 (waiting a little when the last test's listener is still letting go) and serve."""
    last = None
    for _ in range(attempts):
        try:
            server = make()
            break
        except OSError as exc:
            last = exc
            time.sleep(0.25)
    else:
        raise last
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    for _ in range(100):
        if getattr(server, "_serving", False):
            break
        time.sleep(0.02)
    return server


def call(method, path, body=None, headers=None, raw=None, host=HOST, port=PORT):
    """One request. Returns (status, headers dict in lower case, parsed JSON or bytes)."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    send = {"Host": host}
    data = None
    if raw is not None:
        data = raw
    elif body is not None:
        data = json.dumps(body).encode("utf-8")
        send["Content-Type"] = "application/json"
    elif method in ("POST", "PUT", "PATCH"):
        data = b""
    send.update(headers or {})
    conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    if data is not None and "Content-Length" not in send:
        send["Content-Length"] = str(len(data))
    for key, value in send.items():
        if value is not None:
            conn.putheader(key, value)
    conn.endheaders()
    if data:
        conn.send(data)
    reply = conn.getresponse()
    payload = reply.read()
    got = {k.lower(): v for k, v in reply.getheaders()}
    conn.close()
    if got.get("content-type", "").startswith("application/json") and payload:
        payload = json.loads(payload.decode("utf-8"))
    return reply.status, got, payload


def raw_request(text: bytes, port=PORT):
    """Send bytes exactly as given and return the status code of the answer (0 when the server just hung up)."""
    sock = socket.create_connection(("127.0.0.1", port), timeout=10)
    try:
        sock.sendall(text)
        data = b""
        while b"\r\n" not in data:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk
    finally:
        sock.close()
    parts = data.split(b" ", 2)
    return int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
