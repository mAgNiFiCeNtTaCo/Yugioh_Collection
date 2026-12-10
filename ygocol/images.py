"""Card pictures from YGOPRODeck: downloaded once, kept on disk, never hot-linked. Stdlib only.

    images.download_missing(conn, "small")       whole-card pictures, 268 x 391
    images.download_missing(conn, "cropped")     the artwork only
    images.job(progress)                         both, small first, as a background job

Files are <data>/img/<kind>/<image_id>.jpg. A file that is already there is never asked for again, so the
download can be stopped at any point and started again. At most 8 requests a second (net.py holds the gap).
"""
from __future__ import annotations

import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor

from . import db, net, paths
from .sources import status

URLS = {
    "small": "https://images.ygoprodeck.com/images/cards_small/%d.jpg",
    "cropped": "https://images.ygoprodeck.com/images/cards_cropped/%d.jpg",
}
FLAGS = {"small": "has_small", "cropped": "has_cropped"}
BATCH = 40                 # database flags are written every this many pictures
MAX_FAILS_IN_A_ROW = 8     # network trouble: stop instead of hammering
WORKERS = 4                # side-by-side downloads for the real job (each request opens its own connection)


def _is_jpeg(body: bytes) -> bool:
    return len(body) > 200 and body[:2] == b"\xff\xd8"


def _missing_list(conn) -> dict:
    try:
        return json.loads(status.meta_get(conn, "images_not_found") or "{}")
    except ValueError:
        return {}


def mark_existing(conn, kind) -> int:
    """Set the flag for pictures that are already on disk (e.g. fetched by another part of the app)."""
    flag = FLAGS[kind]
    folder = paths.img_dir(kind)
    have = set()
    for name in os.listdir(folder):
        stem, ext = os.path.splitext(name)
        if ext == ".jpg" and stem.isdigit():
            try:
                if os.path.getsize(os.path.join(folder, name)) > 200:
                    have.add(int(stem))
            except OSError:
                pass
    todo = [(i,) for (i,) in conn.execute("SELECT image_id FROM artworks WHERE %s = 0" % flag) if i in have]
    with db.tx(conn):
        conn.executemany("UPDATE artworks SET %s = 1 WHERE image_id = ?" % flag, todo)
    return len(todo)


def download_missing(conn, kind, client=None, progress=None, limit=None, stop=None, workers=1) -> dict:
    """Fetch every picture of one kind that is not on disk yet. Returns counts and how far it got.
    stop: a threading.Event; set it to end early (the work done so far is kept).
    workers: how many downloads run side by side; net.py still holds the 8-a-second limit for all of them."""
    if kind not in URLS:
        raise ValueError(kind)
    client = client or net.default_client()
    say = progress or (lambda fraction, message: None)
    flag = FLAGS[kind]
    folder = paths.img_dir(kind)
    already = mark_existing(conn, kind)
    not_found = _missing_list(conn)
    skip = set(not_found.get(kind, []))
    todo = [i for (i,) in conn.execute("SELECT image_id FROM artworks WHERE %s = 0 ORDER BY image_id" % flag)
            if i not in skip]
    total = conn.execute("SELECT COUNT(*) FROM artworks").fetchone()[0]
    if limit is not None:
        todo = todo[:max(0, int(limit))]
    out = {"kind": kind, "downloaded": 0, "already_on_disk": already, "not_found": 0, "failed": 0,
           "stopped": None}
    pending, fails = [], 0

    def flush():
        if pending:
            with db.tx(conn):
                conn.executemany("UPDATE artworks SET %s = 1 WHERE image_id = ?" % flag, pending)
            pending.clear()

    halt = threading.Event()

    def fetch(image_id):
        if halt.is_set() or (stop is not None and stop.is_set()):
            return image_id, None, None
        try:
            return image_id, client.get(URLS[kind] % image_id, timeout=30).body, None
        except net.NetError as e:
            return image_id, None, e

    blocked = None
    pool = ThreadPoolExecutor(max_workers=max(1, int(workers)), thread_name_prefix="pictures")
    try:
        for image_id, body, error in pool.map(fetch, todo):
            if blocked is not None or out["stopped"]:
                continue                                  # drain what is left; nothing more is asked
            if body is None and error is None:
                out["stopped"] = "stopped on request"
                halt.set()
                continue
            if isinstance(error, net.Blocked):
                blocked = error
                out["stopped"] = str(error)
                halt.set()
                continue
            if error is not None:
                if error.status == 404:
                    out["not_found"] += 1
                    skip.add(image_id)
                    fails = 0
                    continue
                out["failed"] += 1
                fails += 1
                if fails >= MAX_FAILS_IN_A_ROW:
                    out["stopped"] = "the picture server could not be reached; run it again later"
                    halt.set()
                continue
            if not _is_jpeg(body):
                out["failed"] += 1
                continue
            fails = 0
            dest = folder / ("%d.jpg" % image_id)
            tmp = dest.with_suffix(".tmp")
            tmp.write_bytes(body)
            os.replace(tmp, dest)
            pending.append((image_id,))
            out["downloaded"] += 1
            if len(pending) >= BATCH:
                flush()
                have = conn.execute("SELECT COUNT(*) FROM artworks WHERE %s = 1" % flag).fetchone()[0]
                say(have / max(1, total), "%s pictures: %d of %d" % (kind.capitalize(), have, total))
        if blocked is not None:
            raise blocked
    finally:
        halt.set()
        pool.shutdown(wait=True, cancel_futures=True)
        flush()
        not_found[kind] = sorted(skip)
        status.meta_set(conn, "images_not_found", json.dumps(not_found))
    out["on_disk"] = conn.execute("SELECT COUNT(*) FROM artworks WHERE %s = 1" % flag).fetchone()[0]
    out["total"] = total
    return out


def counts(conn) -> dict:
    row = conn.execute("SELECT COUNT(*), COALESCE(SUM(has_small), 0), COALESCE(SUM(has_cropped), 0) "
                       "FROM artworks").fetchone()
    return {"total": row[0], "small": row[1], "cropped": row[2]}


_stop = threading.Event()


def request_stop() -> None:
    _stop.set()


def job(progress, kinds=("small", "cropped"), limit=None, client=None) -> str:
    """The background job: small pictures first, then cropped. Opens its own database connection."""
    _stop.clear()
    conn = db.connect()
    try:
        status.tried(conn, "images")
        results = []
        try:
            for i, kind in enumerate(kinds):
                span = 1.0 / len(kinds)
                results.append(download_missing(
                    conn, kind, client=client, limit=limit, stop=_stop, workers=WORKERS,
                    progress=lambda f, m, i=i, span=span: progress(i * span + f * span, m)))
                if results[-1]["stopped"]:
                    break
        except net.NetError as e:
            status.failed(conn, "images", e)
            raise
        c = counts(conn)
        status.ok(conn, "images", c)
        stopped = next((r["stopped"] for r in results if r["stopped"]), None)
        text = "Pictures on disk: %d of %d small, %d of %d cropped." % (c["small"], c["total"], c["cropped"], c["total"])
        return text + (" Stopped early: %s." % stopped if stopped else "")
    finally:
        conn.close()
