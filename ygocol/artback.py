"""Card art behind parts of the PC page (brief F8). Stdlib only; Pillow is used when it is there.

    artback.pick(conn, count) -> {"on", "from", "images"}   which artworks to show, best first
    artback.file_for(image_id, width) -> Path | None        a small copy of one artwork, made on first use

The art is Konami's. It is only ever read from the pictures the app already keeps in the data folder
(<data>/img/cropped/<image_id>.jpg, downloaded once from YGOPRODeck) and shown by the app's own page on this
PC. The small copies live in <data>/cache/art/. Nothing here downloads anything, and nothing is written
into the project folder.

Which artworks: the owner's own cards first (the most valuable, then the newest), one entry per picture.
The whole card list is used only when the owner has no cards at all. Only pictures that are on disk are
named, so a data folder without pictures answers an empty list and the page looks as it did before.

The owner's switch is the setting "card_art_background" (on by default). Off: pick() answers no pictures
and file_for() answers None.
"""
from __future__ import annotations

import os
import threading
import time
from datetime import date

from . import db, paths, settings

WIDTHS = (160, 320)            # the only sizes served: collage tiles and bands, and the blurred backdrops
MAX_COUNT = 24
DEFAULT_COUNT = 8
QUALITY = 78
_LOOK_AT = 400                 # owned rows read at most, best first (several rows can share one picture)
_make_lock = threading.Lock()
_disk_lock = threading.Lock()
_disk = {"key": None, "at": 0.0, "ids": frozenset()}
_DISK_SECONDS = 60           # the list of pictures on disk is read again after this, or when the folder changes

_OWNED = """
SELECT COALESCE(i.image_id, (SELECT a.image_id FROM artworks a WHERE a.card_id = c.card_id
                             ORDER BY (a.image_id <> a.card_id), a.image_id LIMIT 1)) AS image_id
FROM items i
LEFT JOIN printings p ON p.printing_id = i.printing_id
LEFT JOIN manual_cards m ON m.manual_id = i.manual_id
LEFT JOIN cards c ON c.card_id = COALESCE(p.card_id, m.card_id)
LEFT JOIN item_current ic ON ic.item_id = i.item_id
WHERE i.status = 'owned'
ORDER BY (ic.est_cents IS NULL), ic.est_cents DESC, i.created_at DESC, i.item_id DESC
LIMIT ?
"""


def switch_on(conn) -> bool:
    try:
        return settings.get_value(conn, "card_art_background") is True
    except Exception:                                                   # noqa: BLE001
        return False


def _source(image_id: int):
    return paths.img_dir("cropped") / ("%d.jpg" % int(image_id))


def have(image_id) -> bool:
    """The artwork's picture is on disk (and is not an empty or cut-off file)."""
    try:
        return os.path.getsize(_source(image_id)) > 200
    except (OSError, ValueError, TypeError):
        return False


def on_disk() -> frozenset:
    """The image ids whose artwork is on disk, read from the folder in one go (checking hundreds of files one
    by one is slow on Windows). Kept until the folder changes, and never longer than a minute."""
    folder = paths.img_dir("cropped")
    try:
        key = (str(folder), folder.stat().st_mtime_ns)
    except OSError:
        return frozenset()
    with _disk_lock:
        if _disk["key"] == key and time.monotonic() - _disk["at"] < _DISK_SECONDS:
            return _disk["ids"]
    ids = set()
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                stem, dot, ext = entry.name.partition(".")
                if ext != "jpg" or not stem.isascii() or not stem.isdigit() or len(stem) > 12:
                    continue
                try:
                    if entry.stat().st_size > 200:
                        ids.add(int(stem))
                except OSError:
                    continue
    except OSError:
        return frozenset()
    found = frozenset(ids)
    with _disk_lock:
        _disk.update(key=key, at=time.monotonic(), ids=found)
    return found


def _count(value) -> int:
    text = str(value if value is not None else "")
    if not text.isascii() or not text.isdigit() or len(text) > 4:
        return DEFAULT_COUNT
    return max(1, min(MAX_COUNT, int(text)))


def _from_collection(conn, count) -> list:
    out, seen, there = [], set(), on_disk()
    for (image_id,) in conn.execute(_OWNED, (_LOOK_AT,)):
        if image_id is None or image_id in seen:
            continue
        seen.add(image_id)
        if image_id in there:
            out.append(image_id)
            if len(out) >= count:
                break
    return out


def _from_card_list(conn, count, day=None) -> list:
    """A handful of artworks from the whole card list: the same ones all day, others the next day."""
    total = conn.execute("SELECT COUNT(*) FROM artworks WHERE has_cropped = 1").fetchone()[0]
    if not total:
        return []
    seed = (day or date.today()).toordinal()
    out, seen, there = [], set(), on_disk()
    for n in range(count * 4):                       # a few spare tries for files that are gone
        offset = (seed * 7919 + n * 104729) % total
        row = conn.execute("SELECT image_id FROM artworks WHERE has_cropped = 1 ORDER BY image_id "
                           "LIMIT 1 OFFSET ?", (offset,)).fetchone()
        if row is None or row[0] in seen:
            continue
        seen.add(row[0])
        if row[0] in there:
            out.append(row[0])
            if len(out) >= count:
                break
    return out


def pick(conn, count=DEFAULT_COUNT) -> dict:
    """Which artworks the page may put in its backgrounds, best first.
    "from" is "collection" (the owner's own cards), "catalogue" (the owner has no cards yet), or "none"."""
    count = _count(count)
    if not switch_on(conn):
        return {"on": False, "from": "none", "images": []}
    owned = conn.execute("SELECT 1 FROM items WHERE status = 'owned' LIMIT 1").fetchone() is not None
    images = _from_collection(conn, count) if owned else _from_card_list(conn, count)
    return {"on": True, "from": ("collection" if owned else "catalogue") if images else "none", "images": images}


def _small_copy(source, dest, width) -> bool:
    """Write a copy of the picture `width` pixels wide. False when Pillow is not there or the file is odd."""
    try:
        from PIL import Image                         # noqa: PLC0415  only when a copy is really made
    except Exception:                                                   # noqa: BLE001
        return False
    tmp = dest.with_name("%s.%d.%d.tmp" % (dest.name, os.getpid(), threading.get_ident()))
    try:
        with Image.open(source) as img:
            img.draft("RGB", (width * 2, width * 2))
            img = img.convert("RGB")
            w, h = img.size
            if w > width:
                img = img.resize((width, max(1, round(h * width / w))), Image.LANCZOS)
            img.save(tmp, "JPEG", quality=QUALITY, optimize=True)
        os.replace(tmp, dest)
        return True
    except Exception:                                                   # noqa: BLE001
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False


def file_for(image_id, width, conn=None):
    """The file to send for /img/art/<image_id>-<width>.jpg, or None (switch off, a size that is not
    offered, no picture on disk). The small copy is made once and kept in the data folder's cache; when it
    cannot be made (no Pillow) the kept picture itself is sent."""
    if isinstance(image_id, bool) or not isinstance(image_id, int) or image_id < 0 or width not in WIDTHS:
        return None
    own = conn is None
    if own:
        conn = db.connect()
    try:
        if not switch_on(conn):
            return None
    finally:
        if own:
            conn.close()
    if not have(image_id):
        return None
    source = _source(image_id)
    folder = paths.cache_dir() / "art"
    dest = folder / ("%d-%d.jpg" % (image_id, width))
    try:
        if dest.stat().st_size > 200 and dest.stat().st_mtime >= source.stat().st_mtime:
            return dest
    except OSError:
        pass
    with _make_lock:
        folder.mkdir(parents=True, exist_ok=True)
        return dest if _small_copy(source, dest, width) else source


__all__ = ["WIDTHS", "MAX_COUNT", "pick", "file_for", "have", "on_disk", "switch_on"]
