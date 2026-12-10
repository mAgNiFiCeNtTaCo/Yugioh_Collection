"""The reading route: find the card from the text printed on it, without needing its outline.

The outline finder (detect.py) needs a card lying on a plain surface. A card in a toploader on a stand in
front of clutter, a card that fills the whole photo, or a card whose whole face is foil gives it nothing to
hold on to. But the print is still there. This module takes every text line read in the whole photo
(ocr.photo_lines), picks out the card NAME (names.NameBook, all card names), the card's TEXT (names.TextBook,
for full-art cards whose name is too faint to read), the set code, the passcode and the edition words, and
works out where the card is from where those lines sit:

    name line          top of the card, starting near the left edge
    [Spell Card] line  under the name, ending near the right edge
    set code           right under the picture, ending near the right edge
    type line          [Machine/Xyz/Effect], top of the text box (the first text line on a Spell or Trap)
    ATK / DEF line     bottom of the text box, ending near the right edge
    passcode           bottom left

Two of those at different heights give the card's height, a left one and a right one its width. The picture
box printed on the card (its inner frame) is then looked for near where it should be (find_frame) and gives
the exact place of the artwork. The strips with the small print are cut beside the lines that were found
(bands), not from the card's outline: a card leaning back on a stand is stretched towards its bottom, and
an outline worked out from a few lines would put the strips a little off.

Constants measured on 2026-12-09 on the owner's first phone photos (specs/SCAN-ACCURACY.md, section 1).
"""
from __future__ import annotations

import re

import cv2
import numpy as np

from . import detect, printcode

# Where the anchors sit on a card: v = share of the card's height (centre of the read line's box),
# u = share of its width (the box's left or right end). Measured on real photos, box padding included.
V_NAME, U_NAME_LEFT = 0.080, 0.055
V_KIND, U_KIND_RIGHT = 0.155, 0.895
V_CODE, U_CODE_RIGHT = 0.738, 0.885
U_CODE_RIGHT_LINK = 0.845
V_TYPE = 0.776
V_TEXT_FIRST, U_TEXT_LEFT = 0.785, 0.067
V_ATK, U_ATK_RIGHT = 0.932, 0.910
V_PASS, U_PASS_LEFT = 0.970, 0.035
NAME_HEIGHT = 0.062            # height of the name line's box as a share of the card's height (rough)
TEXT_MIN_KEY = 25              # a line this long is card text, not a name or a code
ASPECT_RANGE = (0.60, 0.80)    # width / height a card can show in a photo (0.686 seen straight on)
ART = (0.118, 0.181, 0.882, 0.705)      # the picture box of a normal card (x0, y0, x1, y1 shares)
FRAME_RIM = 0.012              # the printed rim around the picture box, as a share of the card's width
BAND_WIDTH = 2400              # the small-print strips are cut at this card width at most (faint codes on
                               # foil were read at 2400 and missed at 1600, measured 2026-12-09)
_ATK_RE = re.compile(r"ATK\s*/", re.I)
_TYPE_RE = re.compile(r"^\W*[A-Za-z][A-Za-z\- ]+(\s*/\s*[A-Za-z][A-Za-z\- ]+)+\W*$")      # [Machine/Xyz/Effect]
_KIND_RE = re.compile(r"(SPELL|TRAP)\s*CARD", re.I)                                         # [Spell Card]
_NOT_A_NAME = {"DARK", "LIGHT", "EARTH", "WATER", "FIRE", "WIND", "DIVINE", "SPELL", "TRAP", "SPELLCARD",
               "TRAPCARD", "EDITION", "1STEDITION", "LIMITEDEDITION", "KONAMI"}


def _ascii(text: str) -> str:
    return re.sub(r"\s+", " ", "".join(ch if 32 <= ord(ch) < 127 else " " for ch in str(text))).strip()


def _letters(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(text).upper())


def _geom(line):
    box = np.asarray(line["box"], np.float32)
    ex = box[1] - box[0]
    length = float(np.linalg.norm(ex))
    ex = ex / max(length, 1e-6)
    return {"centre": box.mean(axis=0), "left": (box[0] + box[3]) / 2, "right": (box[1] + box[2]) / 2,
            "ex": ex, "length": length, "height": float(np.linalg.norm(box[3] - box[0]))}


def merge_rows(lines):
    """The reader often cuts one printed line into pieces ('TAU-ZENET' + 'ADJAT', '09762295' + 'Edition').
    Pieces that stand side by side at the same height and letter size become one line again. Signs that are
    not plain letters (the attribute symbol) are dropped; a line of only such signs is dropped."""
    items = []
    for ln in lines:
        text = _ascii(ln["text"])
        if not _letters(text):
            continue
        items.append({"text": text, "score": float(ln.get("score", 0.0)), "box": np.asarray(ln["box"], np.float32)})
    items.sort(key=lambda it: float(it["box"][:, 0].min()))
    out = []
    used = [False] * len(items)
    for i, first in enumerate(items):
        if used[i]:
            continue
        used[i] = True
        cur = first
        grown = True
        while grown:
            grown = False
            g = _geom(cur)
            ey = np.array([-g["ex"][1], g["ex"][0]], np.float32)
            for j, b in enumerate(items):
                if used[j]:
                    continue
                h = _geom(b)
                gap = float((h["left"] - g["right"]) @ g["ex"])
                level = abs(float((h["centre"] - g["right"]) @ ey))
                ratio = max(g["height"], h["height"]) / max(1.0, min(g["height"], h["height"]))
                if -0.6 * g["height"] <= gap <= 0.8 * g["height"] and level <= 0.35 * g["height"] and ratio <= 1.45:
                    left, right = g["left"], h["right"]
                    ex = (right - left) / max(float(np.linalg.norm(right - left)), 1e-6)
                    n = np.array([-ex[1], ex[0]], np.float32) * max(g["height"], h["height"]) / 2
                    cur = {"text": cur["text"] + " " + b["text"], "score": min(cur["score"], b["score"]),
                           "box": np.array([left - n, right - n, right + n, left + n], np.float32)}
                    used[j] = True
                    grown = True
                    break
        out.append(cur)
    return out


def _code_like(raw: str) -> bool:
    """A read string with a dash that ends in digits (or their look-alikes), as a set code does."""
    tail = raw.rpartition("-")[2].translate(printcode._FOLD_TABLE)
    return printcode.guess(raw) is not None or sum(ch.isdigit() for ch in tail[-3:]) >= 2


def classify(lines, namebook):
    """Sort the read lines by what they are: indexes under 'name', 'kind', 'code', 'type', 'text', 'atk',
    'pass', 'edition', and the name hits under 'hits'."""
    out = {"name": [], "code": [], "pass": [], "atk": [], "text": [], "edition": [], "type": [], "kind": [], "hits": {}}
    for i, ln in enumerate(lines):
        text = ln["text"]
        k = _letters(text)
        if len(k) < 3:
            continue
        if printcode.find_edition([text]):
            out["edition"].append(i)
        digits, _plain = printcode.find_passcode([text])
        if digits and re.match(r"\s*[0-9OIlSBZ]{2}", text):
            out["pass"].append(i)
            continue
        if _ATK_RE.search(text):
            out["atk"].append(i)
            continue
        hit = namebook.match(text) if (namebook is not None and k not in _NOT_A_NAME) else None
        if hit is not None and hit.exact:
            out["name"].append(i)
            out["hits"][i] = hit
            continue
        if _KIND_RE.search(text) and len(k) <= 12:
            out["kind"].append(i)
            continue
        if _TYPE_RE.match(text) and len(k) <= 40:
            out["type"].append(i)
            continue
        if hit is not None and (len(k) < TEXT_MIN_KEY or " " not in text.strip() or hit.score >= 90):
            out["name"].append(i)
            out["hits"][i] = hit
            continue
        if len(k) <= 12 and any(_code_like(raw) for raw in printcode.extract_strict([text])):
            out["code"].append(i)
            continue
        if len(k) >= TEXT_MIN_KEY and text.count(" ") >= 3:
            out["text"].append(i)
    return out


def read(raw_lines, namebook, textbook=None, card_info=None):
    """What the read lines say and where the card is.

    raw_lines: ocr.photo_lines(). namebook: names.NameBook or None. textbook: names.TextBook or None.
    card_info(card_id) -> {"frame", "is_pendulum"} or None, used to leave out anchors that sit elsewhere on
    Pendulum and Link cards.

    Returns None when nothing useful was read, else a dict:
      "card": {"card_id", "exact", "source": 'name' | 'text' | 'name and text'} or None  (the reading's vote)
      "name_hit", "name_texts", "code_texts", "bottom_texts": what was read, for the decision
      "quad": 4x2 float32 in photo pixels, clockwise from the card's top-left; may reach outside the photo;
              None when the place could not be worked out
      "geo": the numbers bands() cuts the small-print strips with (None without a quad)
      "anchors": how many anchors placed the card; "shape": {"aspect", "side_ratio"} or None; "lines".
    """
    lines = merge_rows(raw_lines)
    if not lines:
        return None
    kinds = classify(lines, namebook)
    geo = [_geom(ln) for ln in lines]
    text_heights = [geo[i]["height"] for i in kinds["text"]]
    body = float(np.median(text_heights)) if text_heights else 0.0

    # the name line: the tallest line that is a card name (the name is the largest print on a card)
    name_i = None
    named = [i for i in kinds["name"] if geo[i]["height"] >= 1.3 * body]
    if named:
        name_i = max(named, key=lambda i: (kinds["hits"][i].sure or bool(kinds["hits"][i].options),
                                           geo[i]["height"] * kinds["hits"][i].score))
    name_hit = kinds["hits"].get(name_i) if name_i is not None else None

    text_hit = textbook.match([lines[i]["text"] for i in kinds["text"]]) if (textbook is not None and kinds["text"]) else None
    card = None
    if name_hit is not None and name_hit.sure:
        if text_hit is None or text_hit["card_id"] == name_hit.card_id:
            card = {"card_id": name_hit.card_id, "exact": bool(name_hit.exact),
                    "source": "name and text" if text_hit else "name"}
        elif name_hit.exact:
            card = {"card_id": name_hit.card_id, "exact": True, "source": "name"}
    elif name_hit is not None and name_hit.options and text_hit is not None and text_hit["card_id"] in name_hit.options:
        card = {"card_id": text_hit["card_id"], "exact": False, "source": "name and text"}
    elif text_hit is not None and name_hit is None:
        card = {"card_id": text_hit["card_id"], "exact": False, "source": "text"}

    lead = name_i
    if lead is None:
        pool = kinds["text"] + kinds["atk"] + kinds["pass"] + kinds["code"] + kinds["type"]
        if not pool:
            return None
        lead = max(pool, key=lambda i: geo[i]["length"])
    info = card_info(card["card_id"]) if (card_info and card) else None
    frame = str((info or {}).get("frame") or "").lower()
    pendulum = bool((info or {}).get("is_pendulum"))

    def place(ex):
        ey = np.array([-ex[1], ex[0]], np.float32)

        def xy(p):
            return float(p @ ex), float(p @ ey)

        def mine(i):
            """Does line i belong to the card the name line is on (not to clutter around it)?"""
            if name_i is None or i == name_i:
                return True
            h_rough = geo[name_i]["height"] / NAME_HEIGHT
            w_rough = max(h_rough * detect.CARD_ASPECT, geo[name_i]["length"] * 1.05)
            nx, ny = xy(geo[name_i]["left"])
            cx, cy = xy(geo[i]["centre"])
            return nx - 0.25 * w_rough <= cx <= nx + 1.25 * w_rough and ny - 0.05 * h_rough <= cy <= ny + 1.6 * h_rough

        def lowest(idx):
            return max(idx, key=lambda j: xy(geo[j]["centre"])[1])

        def span(i):
            """(centre y', box height) of a line."""
            return xy(geo[i]["centre"])[1], geo[i]["height"]

        v_pts, lefts, rights = [], [], []          # (v, y', weight), (u, x'), (u, x')
        marks = {"name": None, "code": None, "bottom": None, "text_top": None, "text_bottom": None, "atk": False}
        if name_i is not None:
            x, y = xy(geo[name_i]["left"])
            v_pts.append((V_NAME, y, 2.0))
            lefts.append((U_NAME_LEFT, x))
            marks["name"] = span(name_i)
        own = {k: [i for i in kinds[k] if mine(i)] for k in ("kind", "code", "type", "text", "atk", "pass", "edition")}
        if own["kind"] and name_i is not None:
            i = own["kind"][0]
            x, y = xy(geo[i]["right"])
            v_pts.append((V_KIND, y, 0.5))
            rights.append((U_KIND_RIGHT, x))
        if own["code"]:
            i = max(own["code"], key=lambda j: lines[j]["score"])
            marks["code"] = span(i)
            if not pendulum:
                x, y = xy(geo[i]["right"])
                v_pts.append((V_CODE, y, 1.0))
                rights.append((U_CODE_RIGHT_LINK if frame == "link" else U_CODE_RIGHT, x))
        box_lines = own["type"] + own["text"] + own["atk"]
        if box_lines:
            tops = [xy(geo[j]["centre"])[1] - geo[j]["height"] / 2 for j in box_lines]
            bottoms = [xy(geo[j]["centre"])[1] + geo[j]["height"] / 2 for j in box_lines]
            marks["text_top"], marks["text_bottom"] = float(min(tops)), float(max(bottoms))
        if not pendulum:
            if own["type"]:
                i = min(own["type"], key=lambda j: xy(geo[j]["centre"])[1])
                v_pts.append((V_TYPE, xy(geo[i]["centre"])[1], 1.0))
            elif own["text"]:
                # the top of the text box: less exact than the others (the first line may have been missed)
                i = min(own["text"], key=lambda j: xy(geo[j]["centre"])[1])
                v_pts.append((V_TEXT_FIRST, xy(geo[i]["centre"])[1], 0.5))
        if len(own["text"]) >= 2:
            lefts.append((U_TEXT_LEFT, float(np.median([xy(geo[j]["left"])[0] for j in own["text"]]))))
        if own["atk"]:
            i = lowest(own["atk"])
            x, y = xy(geo[i]["right"])
            v_pts.append((V_ATK, y, 1.0))
            rights.append((U_ATK_RIGHT, x))
            marks["atk"] = True
        if own["pass"]:
            i = lowest(own["pass"])
            x, y = xy(geo[i]["left"])
            v_pts.append((V_PASS, y, 1.0))
            lefts.append((U_PASS_LEFT, x))
            marks["bottom"] = span(i)
        elif own["edition"]:
            i = lowest(own["edition"])
            v_pts.append((V_PASS, xy(geo[i]["centre"])[1], 1.0))
            marks["bottom"] = span(i)
        return v_pts, lefts, rights, own, marks, ey

    ex = geo[lead]["ex"]
    quad, shape, anchors, cut = None, None, 0, None
    for _attempt in (0, 1):
        v_pts, lefts, rights, own, marks, ey = place(ex)
        anchors = len(v_pts)
        vs = np.array([p[0] for p in v_pts], np.float64)
        ys = np.array([p[1] for p in v_pts], np.float64)
        ws = np.array([p[2] for p in v_pts], np.float64)
        height = y0 = None
        if len(v_pts) >= 2 and float(vs.max() - vs.min()) >= 0.12:
            a = np.stack([np.ones_like(vs), vs], axis=1) * ws[:, None]
            (y0, height), *_ = np.linalg.lstsq(a, ys * ws, rcond=None)
            if height < 0:                         # the name is at the bottom: the card is upside-down
                ex = -ex
                continue
        elif name_i is not None:
            height = geo[name_i]["height"] / NAME_HEIGHT
            y0 = v_pts[0][1] - V_NAME * height
        if height is None or height < 60:
            break
        height, y0 = float(height), float(y0)
        width = height * detect.CARD_ASPECT
        spans = [(xr - xl) / (ur - ul) for ul, xl in lefts for ur, xr in rights]
        if spans:
            measured = float(np.median(spans))
            if ASPECT_RANGE[0] <= measured / height <= ASPECT_RANGE[1]:
                shape = {"aspect": round(measured / height, 4), "side_ratio": 1.0}
                width = measured
        ends = [x - u * width for u, x in lefts + rights]
        if not ends:
            break
        x0 = float(np.median(ends))
        o = ex * x0 + ey * y0
        quad = np.array([o, o + ex * width, o + ex * width + ey * height, o + ey * height], np.float32)
        cut = dict(marks, ex=ex, ey=ey, x0=x0, y0=y0, width=width, height=height)
        break

    name_texts = [lines[name_i]["text"]] if name_i is not None else []
    bottom = [lines[i]["text"] for i in own["pass"]] + [lines[i]["text"] for i in own["edition"] if i not in own["pass"]]
    out = {"card": card, "name_hit": name_hit, "name_texts": name_texts,
           "code_texts": [lines[i]["text"] for i in own["code"]], "bottom_texts": bottom,
           "quad": quad, "geo": cut, "anchors": anchors, "shape": shape, "lines": len(lines),
           "pendulum": pendulum, "frame": frame or None}
    if not (name_texts or out["code_texts"] or bottom or own["text"] or own["type"] or own["atk"]):
        return None
    return out


def bands(image, reading, max_width: int = BAND_WIDTH):
    """The three strips with the small print, cut straight from the photo beside the lines that were read:
    {"under_art", "bottom", "name", "width"} (BGR pictures; width = the card's width at the strips' scale).
    None when the card's place is not known."""
    g = reading.get("geo")
    if not g:
        return None
    ex, ey, x0, y0, w, h = g["ex"], g["ey"], g["x0"], g["y0"], g["width"], g["height"]
    scale = min(1.0, max_width / max(w, 1.0))

    def cut(ya, yb, xa=x0 + 0.01 * w, xb=x0 + 0.99 * w):
        src = np.array([ex * xa + ey * ya, ex * xb + ey * ya, ex * xb + ey * yb, ex * xa + ey * yb], np.float32)
        ow, oh = max(8, int(round((xb - xa) * scale))), max(8, int(round((yb - ya) * scale)))
        dst = np.array([[0, 0], [ow - 1, 0], [ow - 1, oh - 1], [0, oh - 1]], np.float32)
        return cv2.warpPerspective(image, cv2.getPerspectiveTransform(src, dst), (ow, oh),
                                   flags=cv2.INTER_AREA if scale < 0.7 else cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)

    if g["code"]:
        yc, lh = g["code"]
        under = cut(yc - 1.1 * lh, yc + 1.1 * lh)
    elif g["text_top"] is not None:
        under = cut(g["text_top"] - 0.080 * h, g["text_top"] + 0.005 * h)
    else:
        under = cut(y0 + 0.69 * h, y0 + 0.78 * h)
    if g["bottom"]:
        yc, lh = g["bottom"]
        bottom = cut(yc - 1.2 * lh, yc + 1.2 * lh)
    elif g["text_bottom"] is not None:
        ya = g["text_bottom"] - 0.005 * h
        yb = ya + 0.085 * h if g["atk"] else min(max(ya + 0.085 * h, y0 + 1.02 * h), ya + 0.22 * h)
        bottom = cut(ya, yb)
    else:
        bottom = cut(y0 + 0.88 * h, y0 + 0.995 * h)
    if g["name"]:
        yc, lh = g["name"]
        name = cut(yc - 0.75 * lh, yc + 0.75 * lh)
    else:
        name = cut(y0 + 0.022 * h, y0 + 0.118 * h)
    return {"under_art": under, "bottom": bottom, "name": name, "width": int(round(w * scale))}


# ------------------------------------------------------------------ the card's own inner frame

def _peak(profile, centre, reach):
    """Position of the strongest line in profile within reach of centre, and how far it stands out."""
    lo, hi = int(max(0, centre - reach)), int(min(len(profile), centre + reach + 1))
    if hi - lo < 5:
        return None, 0.0
    seg = profile[lo:hi]
    k = int(np.argmax(seg))
    return lo + k, float(seg[k]) / (float(np.median(seg)) + 1e-6)


def find_frame(image, quad, margin: float = 0.10, stand_out: float = 1.8):
    """Look for the picture box printed on the card (its inner frame) close to where a card outline worked
    out from text says it should be. All four edges must stand out; a full-art card has none.

    Returns the outline of a card whose picture box sits exactly on the found frame (4x2 float32, for cutting
    the artwork), or None."""
    q = np.asarray(quad, np.float32)
    cw, ch = 300, int(round(300 / detect.CARD_ASPECT))
    mx, my = int(margin * cw), int(margin * ch)
    dst = np.array([[mx, my], [mx + cw, my], [mx + cw, my + ch], [mx, my + ch]], np.float32)
    m = cv2.getPerspectiveTransform(q, dst)
    flat = cv2.warpPerspective(image, m, (cw + 2 * mx, ch + 2 * my), flags=cv2.INTER_AREA, borderMode=cv2.BORDER_REPLICATE)
    gray = cv2.cvtColor(flat, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(cv2.medianBlur(gray, 5), (5, 5), 0).astype(np.float32)   # foil dots out, edges kept
    gx = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3))
    gy = np.abs(cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3))
    x0, y0, x1, y1 = (mx + ART[0] * cw, my + ART[1] * ch, mx + ART[2] * cw, my + ART[3] * ch)
    inset_x, inset_y = int(0.12 * (x1 - x0)), int(0.12 * (y1 - y0))
    cols = gx[int(y0) + inset_y:int(y1) - inset_y, :].mean(axis=0)
    rows = gy[:, int(x0) + inset_x:int(x1) - inset_x].mean(axis=1)
    reach_x, reach_y = 0.075 * cw, 0.075 * ch
    fx0, sx0 = _peak(cols, x0, reach_x)
    fx1, sx1 = _peak(cols, x1, reach_x)
    fy0, sy0 = _peak(rows, y0, reach_y)
    fy1, sy1 = _peak(rows, y1, reach_y)
    if min(sx0, sx1, sy0, sy1) < stand_out:
        return None
    sx = (fx1 - fx0) / ((ART[2] - ART[0]) * cw)
    sy = (fy1 - fy0) / ((ART[3] - ART[1]) * ch)
    if not (0.85 <= sx <= 1.2 and 0.85 <= sy <= 1.2):
        return None
    rim = FRAME_RIM * cw * sx                   # step from the rim's outer edge to the artwork itself
    fx0, fx1, fy0, fy1 = fx0 + rim, fx1 - rim, fy0 + rim, fy1 - rim
    sx = (fx1 - fx0) / ((ART[2] - ART[0]) * cw)
    sy = (fy1 - fy0) / ((ART[3] - ART[1]) * ch)
    left, top = fx0 - ART[0] * cw * sx, fy0 - ART[1] * ch * sy
    pts = np.array([[left, top], [left + cw * sx, top], [left + cw * sx, top + ch * sy], [left, top + ch * sy]],
                   np.float32).reshape(-1, 1, 2)
    return cv2.perspectiveTransform(pts, np.linalg.inv(m)).reshape(4, 2).astype(np.float32)


def whole_photo_quad(image):
    h, w = image.shape[:2]
    return np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]], np.float32)
