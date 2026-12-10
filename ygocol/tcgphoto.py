"""TCGplayer's stock photo of one exact printing: fetched one at a time, kept on disk. Stdlib only.

Why: the card pictures from YGOPRODeck do not have every artwork (the owner's Blue-Eyes White Dragon
MP22-EN266 showed a wrong picture). TCGplayer has a photo of each exact product. The owner approved fetching
those photos on 2026-12-09, as a standing choice, for product photos only. RESEARCH.md has the facts.

The limits, all enforced here and in net.py (do not soften them):
- Only https://tcgplayer-cdn.tcgplayer.com/product/<digits>_in_1000x1000.jpg, and <digits>_200w.jpg when
  the large one is missing. net.py refuses every other address at tcgplayer.com.
- The app's own honest program name (net.USER_AGENT). No cookies, no referrer.
- Never the whole catalogue: a photo is asked for only through want(): a card the owner owns, or one they
  are looking at in Review or on a card page.
- One request at a time (one worker thread), at most one every 2 seconds (net.HOSTS holds the gap).
- A photo is fetched once and kept: <data>/img/tcg/<product_id>.jpg. Not in git, not in backups (a download,
  like the other card pictures), served only by this app to the PC page and a signed-in phone.
- No photo there (404): remembered, not asked again for 30 days.
- The server refuses (403, 429, a page instead of a photo, an answer the app does not expect): nothing more
  is asked for the rest of the day, the reason is kept for Settings, nothing is retried around it.
- The setting "tcg_photos" off: nothing is fetched and no kept photo is shown.
- Offline (net.OFFLINE / YGOCOL_OFFLINE): nothing is fetched.
- Nothing is fetched at all until start() was called. Only the real app calls it (server.main on the real
  port), so a test copy of the server never reaches the web.

    tcgphoto.start()                         the real app, once
    tcgphoto.want(conn, [product_id])        ask for photos (returns at once; the worker fetches)
    tcgphoto.want_owned(conn)                every card the owner owns, once a day per run
    tcgphoto.info(conn, product_id)          {"product_id", "state": ready|getting|none|off, "url"}
    tcgphoto.status(conn)                    what Settings shows
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from collections import OrderedDict
from datetime import date, timedelta

from . import db, net, paths, settings
from .sources import status as source_status

URL_LARGE = "https://tcgplayer-cdn.tcgplayer.com/product/%d_in_1000x1000.jpg"
URL_SMALL = "https://tcgplayer-cdn.tcgplayer.com/product/%d_200w.jpg"
MISS_DAYS = 30                  # a product without a photo is not asked again for this long
MAX_PHOTO_BYTES = 4 * 1024 * 1024
MAX_QUEUE = 20000
SOFT_FAILS_IN_A_ROW = 3         # the network is down: pause instead of knocking
SOFT_PAUSE_SECONDS = 15 * 60
ASIDE_SECONDS = 3600            # one product that could not be reached is left alone this long
META_MISSING = "tcgphoto_missing"       # JSON {product_id: day it was found missing}
META_STOPPED = "tcgphoto_stopped"       # JSON {"day": ..., "reason": ...}

_lock = threading.RLock()
_wake = threading.Event()
_queue: OrderedDict = OrderedDict()     # product ids waiting, the next one first
_busy = None                            # the product being fetched right now
_started = False
_client = None                          # tests plug in a client with fake replies
_thread = None
_generation = 0
_owned_done = None                      # (data folder, day) the owner's cards were last queued for
_aside: dict = {}                       # product_id -> clock time it may be tried again
_soft_fails = 0
_pause_until = 0.0
clock = time.monotonic


# ------------------------------------------------------------------------------------------ small helpers

def _log(message: str) -> None:
    try:
        print("%s printing photos: %s" % (db.now_iso(), message), file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass


def _whole(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value < 10 ** 12


def folder():
    return paths.img_dir("tcg")


def photo_path(product_id):
    return folder() / ("%d.jpg" % product_id)


def have(product_id) -> bool:
    """Is this product's photo on disk?"""
    if not _whole(product_id):
        return False
    try:
        return os.path.getsize(photo_path(product_id)) > 500
    except OSError:
        return False


def url_of(product_id) -> str:
    """Where this app serves the kept photo (never TCGplayer's address: the page never hot-links)."""
    return "/img/tcg/%d.jpg" % product_id


def switch_on(conn) -> bool:
    """The owner's setting "Show TCGplayer's photo of the exact printing"."""
    try:
        return settings.get_value(conn, "tcg_photos") is True
    except Exception:                                                   # noqa: BLE001
        return False


def shown() -> bool:
    """The same switch, for the routes that serve the kept files (they have no connection of their own)."""
    try:
        conn = db.connect()
    except Exception:                                                   # noqa: BLE001
        return False
    try:
        return switch_on(conn)
    finally:
        conn.close()


def offline() -> bool:
    return _client is None and bool(net.OFFLINE or os.environ.get("YGOCOL_OFFLINE"))


def _json_meta(conn, key) -> dict:
    try:
        value = json.loads(source_status.meta_get(conn, key) or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def stopped(conn) -> str | None:
    """Why nothing is asked for the rest of today, or None. A refusal from an earlier day no longer counts."""
    note = _json_meta(conn, META_STOPPED)
    if note.get("day") == db.today() and note.get("reason"):
        return str(note["reason"])
    return None


def missing(conn) -> set:
    """Products found to have no photo in the last 30 days."""
    limit = (date.today() - timedelta(days=MISS_DAYS)).isoformat()
    out = set()
    for key, day in _json_meta(conn, META_MISSING).items():
        if isinstance(day, str) and day > limit and str(key).isdigit():
            out.add(int(key))
    return out


def _remember_missing(conn, product_id) -> None:
    limit = (date.today() - timedelta(days=MISS_DAYS)).isoformat()
    notes = {k: d for k, d in _json_meta(conn, META_MISSING).items() if isinstance(d, str) and d > limit}
    notes[str(product_id)] = db.today()
    source_status.meta_set(conn, META_MISSING, json.dumps(notes, sort_keys=True))


def may_fetch(conn) -> bool:
    """Everything that must hold before a single request goes out."""
    return _started and not offline() and switch_on(conn) and stopped(conn) is None


# ------------------------------------------------------------------------------------------ which product

def product_for(conn, printing_id, product_id=None):
    """The TCGplayer product whose photo stands for a printing: the given one when it belongs to the
    printing (the owner's pick of a version), else the printing's main product, the same rule the price
    uses (CONTRACT.md section 12). None when the printing has no product."""
    if not _whole(printing_id):
        return None
    if product_id is not None:
        if not _whole(product_id):
            return None
        hit = conn.execute("SELECT 1 FROM printings p JOIN tcg_products t ON t.number = p.set_code AND "
                           "t.printing_id = p.printing_id WHERE p.printing_id = ? AND t.product_id = ?",
                           (printing_id, product_id)).fetchone()
        return product_id if hit else None
    row = conn.execute("SELECT t.product_id FROM printings p JOIN tcg_products t ON t.product_id = "
                       "p.tcg_product_id WHERE p.printing_id = ?", (printing_id,)).fetchone()
    return row[0] if row else None


def product_of_item(conn, item_id):
    """The product an item is priced from (its own pick, else its printing's main product), or None."""
    if not _whole(item_id):
        return None
    row = conn.execute("SELECT t.product_id FROM items i JOIN printings p ON p.printing_id = i.printing_id "
                       "JOIN tcg_products t ON t.product_id = COALESCE(i.tcg_product_id, p.tcg_product_id) "
                       "WHERE i.item_id = ?", (item_id,)).fetchone()
    return row[0] if row else None


# ------------------------------------------------------------------------------------------ asking

def want(conn, product_ids, front=False) -> int:
    """Queue these products' photos. front=True: the owner is looking at them now, so they go first.
    Returns how many were queued. Returns at once; nothing is fetched in the caller's thread."""
    ids = [p for p in dict.fromkeys(product_ids or []) if _whole(p)]
    if not ids or not may_fetch(conn):
        return 0
    gone = missing(conn)
    now = clock()
    added = 0
    with _lock:
        for product_id in (reversed(ids) if front else ids):
            if product_id in gone or _aside.get(product_id, 0) > now or have(product_id):
                continue
            if product_id == _busy:
                continue
            if product_id in _queue:
                if front:
                    _queue.move_to_end(product_id, last=False)
                continue
            if len(_queue) >= MAX_QUEUE:
                break
            _queue[product_id] = None
            if front:
                _queue.move_to_end(product_id, last=False)
            added += 1
    if added:
        _wake.set()
    return added


def want_owned(conn) -> int:
    """The photos of every card the owner owns: queued the first time the collection is opened after the
    start (and once more on a later day, for what a stopped day left over). Never the whole catalogue."""
    global _owned_done
    key = (str(paths.data_dir()), db.today())
    if _owned_done == key or not may_fetch(conn):
        return 0
    _owned_done = key
    rows = conn.execute(
        "SELECT DISTINCT t.product_id FROM items i JOIN printings p ON p.printing_id = i.printing_id "
        "JOIN tcg_products t ON t.product_id = COALESCE(i.tcg_product_id, p.tcg_product_id) "
        "WHERE i.status = 'owned' ORDER BY i.item_id DESC").fetchall()
    return want(conn, [r[0] for r in rows])


def state(conn, product_id, on=None) -> str:
    """'ready' (on disk), 'getting' (queued or being fetched), 'none' (no product, no photo, or nothing is
    being fetched), 'off' (the owner's switch is off)."""
    if on is None:
        on = switch_on(conn)
    if not on:
        return "off"
    if not _whole(product_id):
        return "none"
    if have(product_id):
        return "ready"
    with _lock:
        if product_id in _queue or product_id == _busy:
            return "getting"
    return "none"


def info(conn, product_id, ask=True) -> dict:
    """What a page needs for the "Photo of this printing" tile. ask=True also queues the photo, first in
    line: the owner is looking at this card."""
    if ask and product_id is not None:
        want(conn, [product_id], front=True)
    now = state(conn, product_id)
    return {"product_id": product_id if _whole(product_id) else None, "state": now,
            "url": url_of(product_id) if now == "ready" else None}


def waiting() -> int:
    with _lock:
        return len(_queue) + (1 if _busy is not None else 0)


def kept() -> int:
    try:
        return sum(1 for name in os.listdir(folder()) if name.endswith(".jpg") and name[:-4].isdigit())
    except OSError:
        return 0


def status(conn) -> dict:
    """For Settings: the switch, how many photos are kept, how many wait, and why it stopped (if it did)."""
    on = switch_on(conn)
    reason = stopped(conn) if on else None
    count, queue = kept(), waiting()
    if not on:
        words = "Switched off: no photo is fetched and none is shown."
        if count:
            words += " %d photo%s fetched earlier %s still on this PC." % (count, "" if count == 1 else "s",
                                                                           "is" if count == 1 else "are")
    elif reason:
        words = reason
    elif not _started or offline():
        words = "This copy of the app is not fetching photos (the network is switched off, or it is a test copy)."
    else:
        words = "%d photo%s kept on this PC." % (count, "" if count == 1 else "s")
        if queue:
            words += " %d more %s being fetched, one every 2 seconds." % (queue, "is" if queue == 1 else "are")
    return {"on": on, "kept": count, "waiting": queue if on else 0, "stopped": reason, "sentence": words}


# ------------------------------------------------------------------------------------------ fetching

def _is_photo(reply) -> bool:
    body = reply.body
    kind = str((reply.headers or {}).get("content-type") or "").lower()
    if kind and not kind.startswith("image/jpeg") and not kind.startswith("image/jpg"):
        return False
    return 500 < len(body) <= MAX_PHOTO_BYTES and body[:3] == b"\xff\xd8\xff"


def _stop_today(conn, what) -> str:
    """The picture server refused: nothing more is asked today, and Settings says why."""
    reason = ("TCGplayer's picture server %s. The app stopped asking for photos for today and asks again "
              "tomorrow. Nothing was forced." % what)
    source_status.meta_set(conn, META_STOPPED, json.dumps({"day": db.today(), "reason": reason}))
    with _lock:
        _queue.clear()
    _log("stopped for today: the picture server %s" % what)
    return "stopped"


def _soft(product_id) -> str:
    """The server could not be reached (no connection, its own trouble): this product waits an hour, and
    after three in a row everything waits a quarter of an hour."""
    global _soft_fails, _pause_until
    with _lock:
        _aside[product_id] = clock() + ASIDE_SECONDS
        _soft_fails += 1
        if _soft_fails >= SOFT_FAILS_IN_A_ROW:
            _pause_until = clock() + SOFT_PAUSE_SECONDS
            _soft_fails = 0
    return "failed"


def _fetch(conn, product_id) -> str:
    global _soft_fails
    client = _client or net.default_client()
    for url in (URL_LARGE % product_id, URL_SMALL % product_id):
        try:
            reply = client.get(url, timeout=30)
        except net.Blocked as e:
            return _stop_today(conn, "refused the request (its code 403)" if e.status == 403
                               else "asked the app to slow down (its code 429)")
        except net.Refused:
            return _stop_today(conn, "sent the app on to an address it never asks")
        except net.NetError as e:
            if e.status == 404:
                continue                                    # no large photo: try the small one; then: none
            if e.status is None or e.status in net.RETRY_STATUSES:
                return _soft(product_id)
            return _stop_today(conn, "gave an answer the app did not expect (its code %d)" % e.status)
        if not _is_photo(reply):
            return _stop_today(conn, "sent something that is not a photo")
        dest = photo_path(product_id)
        tmp = dest.with_suffix(".tmp")
        tmp.write_bytes(reply.body)
        os.replace(tmp, dest)
        with _lock:
            _soft_fails = 0
        return "saved"
    _remember_missing(conn, product_id)
    with _lock:
        _soft_fails = 0
    return "missing"


def run_one(conn) -> str | None:
    """Fetch the next photo in line. Returns 'saved', 'kept' (it was on disk already), 'missing', 'failed',
    'stopped', or None when there is nothing to do (an empty line, or fetching is not allowed right now)."""
    global _busy
    with _lock:
        if not _queue or clock() < _pause_until:
            return None
        if not may_fetch(conn):
            _queue.clear()
            return None
        product_id, _ = _queue.popitem(last=False)
        _busy = product_id
    try:
        if have(product_id):
            return "kept"
        return _fetch(conn, product_id)
    finally:
        with _lock:
            _busy = None


def run_all(conn, limit=None) -> list:
    """Tests: empty the line in this thread. Returns the outcomes in order."""
    out = []
    while limit is None or len(out) < limit:
        got = run_one(conn)
        if got is None:
            break
        out.append(got)
    return out


def _loop(generation) -> None:
    while generation == _generation:
        _wake.wait(timeout=30)
        _wake.clear()
        if generation != _generation:
            return
        with _lock:
            if not _queue or clock() < _pause_until:
                continue
        try:
            conn = db.connect()
        except Exception as exc:                                        # noqa: BLE001
            _log("the database could not be opened (%s)" % type(exc).__name__)
            continue
        try:
            while generation == _generation and run_one(conn) is not None:
                pass
        except Exception as exc:                                        # noqa: BLE001  never kill the worker
            _log("a photo could not be fetched (%s: %s)" % (type(exc).__name__, exc))
        finally:
            conn.close()


def start(client=None, thread=True) -> None:
    """Allow fetching and start the one worker thread. The real app calls this once (server.main, real port).
    client: a net.Client with fake replies (tests). thread=False: no worker; a test calls run_all()."""
    global _started, _client, _thread, _generation
    stop()
    with _lock:
        _client = client
        _started = True
        _generation += 1
        if thread:
            _thread = threading.Thread(target=_loop, args=(_generation,), name="printing-photos", daemon=True)
            _thread.start()


def stop() -> None:
    """Stop fetching and forget the line (tests, and before a restart of the worker)."""
    global _started, _client, _thread, _generation, _owned_done, _soft_fails, _pause_until, _busy
    with _lock:
        _started = False
        _generation += 1
        _queue.clear()
        _aside.clear()
        _client = None
        _owned_done = None
        _soft_fails = 0
        _pause_until = 0.0
        old, _thread = _thread, None
    _wake.set()
    if old is not None and old is not threading.current_thread():
        old.join(timeout=10)
    _wake.clear()
