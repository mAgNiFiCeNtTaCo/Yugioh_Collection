"""Scan routes (CONTRACT.md section 6, Scan). Light at import: the heavy scanner loads in its own thread.

POST /api/scan stores the photo (random name, no metadata) and queues it; the answer comes at once. When the
scanner's packages cannot load, POST answers 503 with a plain message; the review queue of earlier scans
(GET, confirm, discard) keeps working, because it only reads the database.
"""
from __future__ import annotations

import json
import re
import sys
import uuid

from . import db, paths
from . import scan as scanner

_BATCH_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_PHOTO_RE = re.compile(r"[0-9a-f]{32}\.jpg")          # the names intake.store() gives
_SOURCES = ("phone", "upload", "camera")
_COLUMNS = "scan_id, batch_id, source, photo, status, result_json, error, created_at, updated_at"


class _LocalApiError(Exception):
    """Stand-in used only when ygocol.server is not loaded (tests of this module alone)."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def _error(status: int, message: str) -> Exception:
    server = sys.modules.get("ygocol.server")
    cls = getattr(server, "ApiError", None) or _LocalApiError
    return cls(status, message)


def scanner_state() -> str:
    """'ready' | 'loading' | 'off' for /api/status."""
    return scanner.status()


def _view(row) -> dict:
    result = None
    if row["result_json"]:
        try:
            result = json.loads(row["result_json"])
        except ValueError:
            result = None
    return {"scan_id": row["scan_id"], "status": row["status"], "photo": row["photo"], "result": result,
            "error": row["error"], "batch_id": row["batch_id"], "source": row["source"],
            "created_at": row["created_at"], "updated_at": row["updated_at"]}


def _scan_row(ctx):
    raw = ctx.params.get("scan_id", "")
    if not (raw.isascii() and raw.isdigit() and len(raw) <= 12):
        raise _error(404, "That scan does not exist.")
    row = ctx.conn.execute(f"SELECT {_COLUMNS} FROM scans WHERE scan_id = ?", (int(raw),)).fetchone()
    if row is None:
        raise _error(404, "That scan does not exist.")
    return row


def _header(ctx, name: str) -> str:
    headers = ctx.headers or {}
    try:
        value = headers.get(name)
    except AttributeError:
        value = None
    if value is None:
        for k in headers:
            if str(k).lower() == name.lower():
                value = headers[k]
                break
    return (value or "").strip()


def _keep_photos(conn) -> bool:
    """The owner's "Keep scan photos" setting. Anything unclear counts as keep: a kept file can still be
    deleted later, a deleted one is gone."""
    try:
        from . import settings
        return settings.get_value(conn, "keep_scan_photos") is not False
    except Exception:
        return True


def _drop_photo(conn, photo, result=None) -> bool:
    """Delete a finished scan's photo file when "Keep scan photos" is off. Never when a card in the
    collection has it as its photo (also a removed card: it can be put back), never while another scan of
    the same file is still open, and only a file with a scan photo's own kind of name in the photo folder.
    result: the scan's result; the cut-outs it made go with the photo, except one a card points to."""
    if _keep_photos(conn) or not isinstance(photo, str) or not _PHOTO_RE.fullmatch(photo):
        return False
    try:
        if conn.execute("SELECT 1 FROM items WHERE photo = ? LIMIT 1", (photo,)).fetchone():
            return False
        if conn.execute("SELECT 1 FROM scans WHERE photo = ? AND status IN ('queued', 'processing', 'ready') LIMIT 1",
                        (photo,)).fetchone():
            return False
        (paths.photos_dir() / photo).unlink()
    except Exception:
        return False
    try:
        from .scan import cutout
        cutout.drop_unused(conn, paths.photos_dir(), result)
    except Exception:
        pass
    return True


def _picture_fields(conn, fields: dict, row, card, index: int, keep: bool) -> None:
    """Which picture the new row gets (CONTRACT.md section 12, the picture order rule).
    - image_id sent as a number: the owner's pick. Sent as null: "None of these: use my photo".
    - image_id not sent: the scanner's artwork when it was sure and this is the card it named.
    - "use_printing_photo": true: the owner chose "Photo of this printing" (TCGplayer's photo).
    - the cut-out is noted on the row when the photo is kept and the card has several artworks or none (or
      the owner chose their photo for a card with one artwork), so a row without an artwork shows the
      owner's own photo instead of a guessed one.
    picture_pick is set only for a choice the owner made themselves; the app's own defaults leave it empty,
    so the order rule (collection._picture) can show the printing photo when it arrives."""
    fields.pop("cutout", None)
    fields.pop("use_photo", None)
    fields.pop("picture_pick", None)
    use_printing = fields.pop("use_printing_photo", None) is True
    own_photo = "image_id" in fields and fields["image_id"] is None and not use_printing
    pick = None
    if use_printing:
        fields.pop("image_id", None)
        try:
            from . import tcgphoto
            if tcgphoto.switch_on(conn) and tcgphoto.product_for(
                    conn, fields.get("printing_id"), fields.get("tcg_product_id")) is not None:
                pick = "tcg"
        except Exception:
            pass
    elif fields.get("image_id") is not None:
        pick = "art"
    card_id = None
    if isinstance(fields.get("printing_id"), int):
        hit = conn.execute("SELECT card_id FROM printings WHERE printing_id = ?", (fields["printing_id"],)).fetchone()
        card_id = hit["card_id"] if hit else None
    elif isinstance(fields.get("manual_id"), int):
        hit = conn.execute("SELECT card_id FROM manual_cards WHERE manual_id = ?", (fields["manual_id"],)).fetchone()
        card_id = hit["card_id"] if hit else None
    arts = conn.execute("SELECT COUNT(*) AS n FROM artworks WHERE card_id = ?", (card_id,)).fetchone()["n"] \
        if card_id is not None else 0
    best = (card or {}).get("best") or {}
    if "image_id" not in fields and card_id is not None and best.get("card_id") == card_id \
            and best.get("art_sure") and best.get("image_id") is not None and arts > 1:
        fields["image_id"] = best["image_id"]
    if pick:
        fields["picture_pick"] = pick
    if not keep or card is None or (arts == 1 and not own_photo):
        return
    try:
        from .scan import cutout
        name = card.get("cutout")
        if not (cutout.valid_name(name) and (paths.photos_dir() / name).is_file()):
            name = None
            if fields.get("image_id") is None:        # the cut-out is the picture: make it now if it is gone
                name = cutout.for_card(paths.photos_dir() / row["photo"], paths.photos_dir(), card.get("corners"))
                if name:
                    card["cutout"] = name
        if name:
            fields["cutout"] = name
            if own_photo:
                fields["picture_pick"] = "photo"
    except Exception:
        pass


def post_scan(ctx):
    ok, why = scanner.available()
    worker = None
    if ok:
        from .scan import worker as worker_mod
        worker = worker_mod.get_worker()
        if worker.state() == "off":
            ok, why = False, worker.error or "The scanner could not start on this PC."
    if not ok:
        raise _error(503, why)
    body = ctx.body or b""
    try:
        from .scan import intake
    except Exception:
        raise _error(503, "The scanner is switched off: this PC cannot open photos.") from None
    try:
        img = intake.load(body)
        photo = intake.store(img, paths.photos_dir())
    except intake.IntakeError as exc:
        raise _error(exc.status, exc.message) from None

    batch_id = _header(ctx, "X-Batch-Id")
    if not _BATCH_RE.match(batch_id):
        batch_id = uuid.uuid4().hex
    source = _header(ctx, "X-Scan-Source").lower()
    if source not in _SOURCES:
        source = "phone" if getattr(ctx, "via", "pc") == "phone" else "upload"
    now = db.now_iso()
    with db.tx(ctx.conn):
        cur = ctx.conn.execute(
            "INSERT INTO scans (batch_id, source, photo, status, created_at, updated_at) VALUES (?, ?, ?, 'queued', ?, ?)",
            (batch_id, source, photo, now, now))
        scan_id = cur.lastrowid
    worker.submit(scan_id)
    return {"scan_id": scan_id, "batch_id": batch_id}


def get_scan(ctx):
    return _view(_scan_row(ctx))


def get_batch(ctx):
    batch_id = ctx.params.get("batch_id", "")
    if not _BATCH_RE.match(batch_id):
        raise _error(404, "That batch does not exist.")
    rows = ctx.conn.execute(f"SELECT {_COLUMNS} FROM scans WHERE batch_id = ? ORDER BY scan_id", (batch_id,)).fetchall()
    return {"scans": [_view(r) for r in rows]}


def get_pending(ctx):
    if scanner.available()[0]:
        scanner.status()                       # wakes the worker, which picks up photos left from before a restart
    rows = ctx.conn.execute(f"SELECT {_COLUMNS} FROM scans WHERE status = 'ready' ORDER BY scan_id").fetchall()
    waiting = ctx.conn.execute("SELECT COUNT(*) AS n FROM scans WHERE status IN ('queued', 'processing')").fetchone()["n"]
    # keep_photos: "Keep scan photos". When off, a confirmed card keeps no photo, so the pages do not offer
    # "use my photo" as its picture.
    return {"scans": [_view(r) for r in rows], "waiting": waiting, "keep_photos": _keep_photos(ctx.conn)}


def confirm_scan(ctx):
    row = _scan_row(ctx)
    if row["status"] != "ready":
        words = {"queued": "is still being read", "processing": "is still being read",
                 "confirmed": "was already added", "discarded": "was thrown away", "failed": "could not be read"}
        raise _error(409, "This scan " + words.get(row["status"], "cannot be added") + ".")
    data = ctx.json if isinstance(ctx.json, dict) else None
    if data is None or not isinstance(data.get("item"), dict):
        raise _error(400, "Say which card to add.")
    result = json.loads(row["result_json"] or "{}")
    cards = result.get("cards") or []
    index = data.get("card_index", 0)
    if isinstance(index, bool) or not isinstance(index, int) or index < 0 or index >= max(1, len(cards)):
        raise _error(400, "That card is not in this photo.")
    if cards and cards[index].get("item_id") is not None:
        raise _error(409, "This card was already added from this photo.")
    try:
        from . import collection
    except Exception:
        raise _error(503, "The collection part of the app is not ready yet.") from None
    fields = dict(data["item"])
    # "Keep scan photos" off: the card is added without the photo, unless the request itself asks for it
    keep = _keep_photos(ctx.conn) or fields.get("photo") == row["photo"]
    fields["photo"] = row["photo"] if keep else None
    _picture_fields(ctx.conn, fields, row, cards[index] if cards else None, index, keep)
    try:
        added = collection.add_item(ctx.conn, fields, action="add")
    except collection.ValidationError as exc:
        raise _error(400, str(getattr(exc, "message", None) or exc)) from None
    item = added.get("item", added) if isinstance(added, dict) else added
    try:                                              # the card is the owner's now: its printing photo is wanted
        from . import tcgphoto
        tcgphoto.want(ctx.conn, [item.get("price_product_id")])
    except Exception:
        pass
    if cards:
        cards[index]["item_id"] = item.get("item_id") if isinstance(item, dict) else None
    done = all(c.get("item_id") is not None for c in cards) if cards else True
    with db.tx(ctx.conn):
        ctx.conn.execute("UPDATE scans SET result_json = ?, status = ?, updated_at = ? WHERE scan_id = ?",
                         (json.dumps(result, ensure_ascii=False, separators=(",", ":")),
                          "confirmed" if done else "ready", db.now_iso(), row["scan_id"]))
    if done:
        _drop_photo(ctx.conn, row["photo"], result)
    return item


def post_code_photo(ctx):
    """POST /api/scan/{scan_id}/code-photo?card=<index>&card_id=<id>, body: a close-up photo of the set code.
    Reads the code against the set codes of card_id (the card the owner is reviewing) and, when one fits,
    notes it on that card of the scan, so both Review pages show it. The close-up itself is not kept.
    Answers {"found": bool, "set_code", "confident", "message", "scan"}."""
    row = _scan_row(ctx)
    if row["status"] != "ready":
        raise _error(409, "This photo is no longer waiting in Review.")
    result = json.loads(row["result_json"] or "{}")
    cards = result.get("cards") or []
    raw_index, raw_card = str(ctx.query.get("card", "")), str(ctx.query.get("card_id", ""))
    if not (raw_index.isascii() and raw_index.isdigit() and int(raw_index) < len(cards)):
        raise _error(400, "That card is not in this photo.")
    if not (raw_card.isascii() and raw_card.isdigit() and len(raw_card) <= 12):
        raise _error(400, "Say which card this is first.")
    index, card_id = int(raw_index), int(raw_card)
    if cards[index].get("item_id") is not None:
        raise _error(409, "This card was already added from this photo.")
    codes = [r[0] for r in ctx.conn.execute(
        "SELECT DISTINCT set_code FROM printings WHERE card_id = ? AND set_code IS NOT NULL", (card_id,))]
    if not codes:
        raise _error(404, "No set codes are listed for that card.")
    ok, why = scanner.available()
    if not ok:
        raise _error(503, why)
    try:
        from .scan import closeup, intake
        img = intake.load(ctx.body or b"")
    except ImportError:
        raise _error(503, "The scanner is switched off: this PC cannot read photos.") from None
    except intake.IntakeError as exc:
        raise _error(exc.status, exc.message) from None
    got = closeup.read_code(img, codes)
    if not got["code"]:
        return {"found": False, "set_code": None, "confident": False, "scan": _view(row),
                "message": "The set code could not be read in the close-up. Try again closer, with no reflection "
                           "on the code, or choose it from the list."}
    card = cards[index]
    card["set_code"] = {"text": got["code"], "raw": got["raw"], "confident": bool(got["confident"]), "from": "close-up"}
    card["printing_ids"] = [r[0] for r in ctx.conn.execute(
        "SELECT printing_id FROM printings WHERE card_id = ? AND set_code = ? ORDER BY printing_id", (card_id, got["code"]))]
    now = db.now_iso()
    with db.tx(ctx.conn):
        ctx.conn.execute("UPDATE scans SET result_json = ?, updated_at = ? WHERE scan_id = ? AND status = 'ready'",
                         (json.dumps(result, ensure_ascii=False, separators=(",", ":")), now, row["scan_id"]))
    fresh = ctx.conn.execute(f"SELECT {_COLUMNS} FROM scans WHERE scan_id = ?", (row["scan_id"],)).fetchone()
    note = "" if got["confident"] else " Not sure: check it against the card."
    return {"found": True, "set_code": got["code"], "confident": bool(got["confident"]), "scan": _view(fresh),
            "message": "Read " + got["code"] + " from the close-up." + note}


def discard_scan(ctx):
    row = _scan_row(ctx)
    if row["status"] == "discarded":
        return {"scan_id": row["scan_id"], "status": "discarded"}
    if row["status"] == "confirmed":
        raise _error(409, "This scan was already added to the collection.")
    used = False
    if row["result_json"]:
        try:
            used = any(c.get("item_id") is not None for c in json.loads(row["result_json"]).get("cards") or [])
        except ValueError:
            used = False
    status = "confirmed" if used else "discarded"     # some cards of the photo were added: the rest are dropped
    with db.tx(ctx.conn):
        ctx.conn.execute("UPDATE scans SET status = ?, updated_at = ? WHERE scan_id = ?",
                         (status, db.now_iso(), row["scan_id"]))
    result = None
    if row["result_json"]:
        try:
            result = json.loads(row["result_json"])
        except ValueError:
            result = None
    _drop_photo(ctx.conn, row["photo"], result)    # only when "Keep scan photos" is off and no card uses the photo
    return {"scan_id": row["scan_id"], "status": status}


ROUTES = [
    ("POST", "/api/scan", post_scan),
    ("GET", "/api/scan/pending", get_pending),
    ("GET", "/api/scan/batch/{batch_id}", get_batch),
    ("GET", "/api/scan/{scan_id}", get_scan),
    ("POST", "/api/scan/{scan_id}/confirm", confirm_scan),
    ("POST", "/api/scan/{scan_id}/discard", discard_scan),
    ("POST", "/api/scan/{scan_id}/code-photo", post_code_photo),
]
