"""The owner's own photo as a card's picture: the card cut out of the scan photo and turned upright.

Used when the scanner cannot tell which of a card's artworks is on the photo, or when the owner says "use my
photo". A cut-out is a small JPEG (about 420 pixels wide, pixels only, no metadata) with a random name, kept
in the photo folder beside the photo it was cut from. It is private like the photo: never in git, part of a
backup the same way, deleted when its photo is deleted.

The heavy libraries are loaded inside the functions, so importing this file costs nothing.
"""
from __future__ import annotations

import json
import re
import secrets
from pathlib import Path

WIDTH = 420
HEIGHT = 612                           # a card is 59 x 86 mm
QUALITY = 82
NAME_RE = re.compile(r"[0-9a-f]{32}\.jpg")


def valid_name(name) -> bool:
    return isinstance(name, str) and NAME_RE.fullmatch(name) is not None


def _four(corners):
    """The four corners as numbers, or None when they are not four points."""
    try:
        pts = [(float(x), float(y)) for x, y in corners]
    except (TypeError, ValueError):
        return None
    return pts if len(pts) == 4 else None


def _is_whole_photo(pts, width, height) -> bool:
    """Corners that are the photo's own corners: the card's place is not known (pipeline.READ_NOTE)."""
    want = [(0, 0), (width - 1, 0), (width - 1, height - 1), (0, height - 1)]
    return all(abs(p[0] - w[0]) <= 2 and abs(p[1] - w[1]) <= 2 for p, w in zip(pts, want))


def cut(image, corners=None) -> bytes:
    """JPEG bytes of the card. image: the upright photo as a BGR array. corners: the card's top-left,
    top-right, bottom-right and bottom-left in photo pixels (a scan result's "corners"). Without usable
    corners the whole photo is scaled down instead."""
    import cv2
    import numpy as np
    h, w = image.shape[:2]
    pts = _four(corners) if corners is not None else None
    if pts is not None and not _is_whole_photo(pts, w, h):
        src = np.array(pts, np.float32)
        side = float(np.linalg.norm(src[1] - src[0]))
        if side >= 8 and cv2.contourArea(src.reshape(-1, 1, 2)) >= 64:
            dst = np.array([[0, 0], [WIDTH - 1, 0], [WIDTH - 1, HEIGHT - 1], [0, HEIGHT - 1]], np.float32)
            m = cv2.getPerspectiveTransform(src, dst)
            interp = cv2.INTER_AREA if side > 1.5 * WIDTH else cv2.INTER_LINEAR
            out = cv2.warpPerspective(image, m, (WIDTH, HEIGHT), flags=interp, borderMode=cv2.BORDER_REPLICATE)
            return _jpeg(out)
    scale = WIDTH / float(w)
    out = cv2.resize(image, (WIDTH, max(1, int(round(h * scale)))),
                     interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
    return _jpeg(out)


def _jpeg(bgr) -> bytes:
    import cv2
    ok, buf = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, QUALITY])     # pixels only: no metadata
    if not ok:
        raise ValueError("the cut-out could not be written")
    return buf.tobytes()


def store(data: bytes, folder) -> str:
    """Save a cut-out under folder with a random name. Returns the name."""
    folder = Path(folder)
    for _ in range(5):
        name = secrets.token_hex(16) + ".jpg"
        target = folder / name
        if target.exists():
            continue
        tmp = folder / (name + ".part")
        tmp.write_bytes(data)
        tmp.replace(target)
        return name
    raise OSError("no free name for the cut-out")


def for_scan(result: dict, photo_path, folder) -> int:
    """Cut every card of a finished scan out of its photo and note the file's name in the card's entry
    ("cutout"). Never raises: a scan is not lost because a cut-out could not be made. Returns how many."""
    made = 0
    try:
        cards = [c for c in (result.get("cards") or []) if isinstance(c, dict) and _four(c.get("corners"))]
        if not cards:
            return 0
        from . import intake
        image = intake.read_file(photo_path)
        for card in cards:
            try:
                card["cutout"] = store(cut(image, card["corners"]), folder)
                made += 1
            except Exception:
                card.pop("cutout", None)
    except Exception:
        pass
    return made


def for_card(photo_path, folder, corners=None) -> str | None:
    """One cut-out made now, from a stored photo. None when the photo cannot be opened."""
    try:
        from . import intake
        return store(cut(intake.read_file(photo_path), corners), folder)
    except Exception:
        return None


def scan_card(conn, photo: str, item_id=None, card_index=None) -> dict | None:
    """The card entry of the scan that read this photo: the one added as item_id, else the one at
    card_index, else the photo's only card. None when no scan of the photo is known or it is not clear."""
    rows = conn.execute("SELECT result_json FROM scans WHERE photo = ? AND result_json IS NOT NULL "
                        "ORDER BY scan_id DESC", (photo,)).fetchall()
    for row in rows:
        try:
            cards = json.loads(row["result_json"]).get("cards") or []
        except (ValueError, AttributeError):
            continue
        cards = [c for c in cards if isinstance(c, dict)]
        if item_id is not None:
            for card in cards:
                if card.get("item_id") == item_id:
                    return card
        if card_index is not None and 0 <= card_index < len(cards):
            return cards[card_index]
        if item_id is None and card_index is None and len(cards) == 1:
            return cards[0]
    if item_id is not None:                      # added before the scan noted the item, or the note is gone
        return scan_card(conn, photo) if rows else None
    return None


def ensure(conn, folder, photo, cutout=None, item_id=None) -> str | None:
    """The name of a cut-out that is on disk for this photo: the one given, else the one its scan made, else
    one made now (cut to the card when the scan's corners are still known, otherwise the whole photo scaled
    down). None when there is no photo to make it from."""
    folder = Path(folder)
    if valid_name(cutout) and (folder / cutout).is_file():
        return cutout
    if not isinstance(photo, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}\.(?:jpg|jpeg|png|heic|heif|webp)", photo):
        return None
    if not (folder / photo).is_file():
        return None
    card = scan_card(conn, photo, item_id=item_id)
    if card is not None and valid_name(card.get("cutout")) and (folder / card["cutout"]).is_file():
        return card["cutout"]
    return for_card(folder / photo, folder, card.get("corners") if card else None)


def drop_unused(conn, folder, result) -> int:
    """Delete the cut-outs a scan made that no card in the collection points to (its photo was deleted)."""
    gone = 0
    for card in (result or {}).get("cards") or []:
        name = card.get("cutout") if isinstance(card, dict) else None
        if not valid_name(name):
            continue
        try:
            if conn.execute("SELECT 1 FROM items WHERE cutout = ? LIMIT 1", (name,)).fetchone():
                continue
            (Path(folder) / name).unlink()
            gone += 1
        except Exception:
            pass
    return gone
