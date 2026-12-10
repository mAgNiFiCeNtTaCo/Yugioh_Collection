"""Is the photo good enough? Measured on the found, straightened card, with a plain retake tip per problem.

All thresholds are in THRESHOLDS so they can be tuned in one place. They were set on 2026-12-09 against
synthetic photos (specs/SCAN-ACCURACY.md) and checked against the sharpness of real camera crops; tune them
again once the owner's real photos exist.
"""
from __future__ import annotations

import cv2
import numpy as np

from . import detect

THRESHOLDS = {
    "sharp_min": 500.0,       # variance of the Laplacian on the 420x612 copy (lifted for dark photos, see
                              # sharpness_for_tip); below = blurry. Was 45 until 2026-12-09: it fired on 1 of 30
                              # blurred test photos, and under 500 the set code was read on only 6 in 10.
    "bright_min": 60.0,       # mean brightness 0-255; below = too dark
    "glare_code_max": 0.25,   # share of the set-code strip under a blown-out patch
    "glare_art_max": 0.50,    # share of the art under a blown-out patch ("most of the art")
    "glare_patch_px": 7,      # blown-out areas smaller than this (at 420 px card width) are foil sparkle
    "side_ratio_min": 0.86,   # opposite sides of the outline; below = photographed at an angle
    "aspect_off_max": 0.055,  # how far the outline's shape may be from a card's before the angle tip
    "width_min_px": 600,      # card width in the photo; below = too small to read the set code safely
    "close_x_max": 0.78,      # the card takes more than this share of the photo's width: taken too close.
    "close_y_max": 0.86,      # ... or of its height. The owner's first 13 photos (2026-12-09, the iPhone's soft
                              # close-up lens): 11 are over these (0.80 to 0.90 wide), 2 are under (0.53, 0.73).
    "close_edge_min": 0.60,   # an outline on or over the photo's border counts as too close from this share on
}

TIPS = {
    "blur": "Blurry: hold still and tap the card to focus.",
    "dark": "Too dark: use more light.",
    "glare": "Glare: tilt the card away from the light, or take it out of the toploader.",
    "angle": "Taken at an angle: hold the phone flat above the card.",
    "small": "The card is small in the photo: move closer, or put fewer cards in one photo.",
    "none": "No card found: put the card on a plain surface and try again.",
}

# Advice that is not a fault of the photo: it never lowers `ok` and is never in `problems`, so it cannot
# lower the confidence either. It is added to `tips` after the problems' tips.
ADVICE = {
    "close": "Taken very close: hold the phone further back so the card fills about half the picture. "
             "The small print comes out sharper.",
}

# Regions of the straightened card, as shares (x0, y0, x1, y1).
ART = (0.118, 0.181, 0.882, 0.705)
CODE_STRIP = (0.45, 0.700, 0.97, 0.765)


def _region(img, box):
    h, w = img.shape[:2]
    x0, y0, x1, y1 = box
    return img[int(y0 * h):int(y1 * h), int(x0 * w):int(x1 * w)]


def glare_mask(card):
    """Blown-out, colourless PATCHES of a straightened card (uint8 mask). Single sparkling foil dots are
    removed: foil glitter is not glare."""
    small = cv2.resize(card, (detect.SMALL_W, detect.SMALL_H), interpolation=cv2.INTER_AREA) \
        if card.shape[1] != detect.SMALL_W else card
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    blown = ((hsv[..., 2] > 245) & (hsv[..., 1] < 40)).astype(np.uint8) * 255
    k = THRESHOLDS["glare_patch_px"]
    return cv2.morphologyEx(blown, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))


def shape_of(quad, photo_size=None, margin: float = 3.0):
    """How the card's outline is shaped in the photo: {"side_ratio", "aspect"}, or None when the outline
    cannot say (a corner lies on the photo's border or outside it: the card is cut off or fills the frame,
    so the outline there is the photo's edge, not the card's). photo_size: (width, height).

    The angle tip is judged from this alone: a card photographed straight on keeps its own shape wherever it
    is in the photo, and the photo's own border must never count as a card edge."""
    q = detect.order_corners(quad)
    if photo_size is not None:
        w, h = photo_size
        on_border = (q[:, 0] <= margin) | (q[:, 0] >= w - 1 - margin) | (q[:, 1] <= margin) | (q[:, 1] >= h - 1 - margin)
        if bool(on_border.any()):
            return None
    side = [float(np.linalg.norm(q[(i + 1) % 4] - q[i])) for i in range(4)]
    ratio = min(min(side[0], side[2]) / max(side[0], side[2], 1e-6), min(side[1], side[3]) / max(side[1], side[3], 1e-6))
    w, h = min(side[0] + side[2], side[1] + side[3]) / 2, max(side[0] + side[2], side[1] + side[3]) / 2
    return {"side_ratio": round(ratio, 3), "aspect": round(w / max(h, 1e-6), 4)}


def too_close(quad, photo_size=None, margin: float = 3.0) -> bool:
    """Was the photo clearly taken too close? quad: the card's corners in photo pixels (from its outline or
    from its text; corners from text may lie outside the photo). photo_size: (width, height).

    Yes when the card takes most of the photo's width or height, or when its outline lies on or over the
    photo's border while it takes a good part of the photo. Without the photo's size only a corner left of
    or above the photo can be seen, which is enough to say yes."""
    q = np.asarray(quad, np.float32).reshape(-1, 2)
    if photo_size is None:
        return bool((q < -margin).any())
    w, h = float(photo_size[0]), float(photo_size[1])
    if w <= 1 or h <= 1:
        return False
    over = bool(((q[:, 0] <= margin) | (q[:, 0] >= w - 1 - margin) | (q[:, 1] <= margin) | (q[:, 1] >= h - 1 - margin)).any())
    xs, ys = np.clip(q[:, 0], 0, w - 1), np.clip(q[:, 1], 0, h - 1)
    x_span, y_span = float(xs.max() - xs.min()) / w, float(ys.max() - ys.min()) / h
    t = THRESHOLDS
    if x_span > t["close_x_max"] or y_span > t["close_y_max"]:
        return True
    return over and max(x_span, y_span) >= t["close_edge_min"]


def measure(card_small, quad=None, photo_size=None, shape=None):
    """Numbers for one straightened card (the 420x612 copy) and, when given, its outline in the photo.
    shape: the card's shape when it was measured another way (the reading route measures it from the
    printed lines); "unknown" when the outline says nothing about it."""
    gray = cv2.cvtColor(card_small, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(card_small, cv2.COLOR_BGR2HSV)
    mask = glare_mask(card_small)
    out = {
        "sharpness": round(float(cv2.Laplacian(gray, cv2.CV_64F).var()), 1),
        "brightness": round(float(hsv[..., 2].mean()), 1),
        "glare": round(float(np.count_nonzero(mask)) / mask.size, 4),
        "glare_art": round(float(np.count_nonzero(_region(mask, ART))) / max(1, _region(mask, ART).size), 4),
        "glare_code": round(float(np.count_nonzero(_region(mask, CODE_STRIP))) / max(1, _region(mask, CODE_STRIP).size), 4),
    }
    if quad is not None:
        out["width_px"] = round(float(detect.card_width_px(quad)), 1)
        if shape is None:
            shape = shape_of(quad, photo_size)
        if isinstance(shape, dict):
            out["side_ratio"] = shape["side_ratio"]
            out["aspect"] = shape["aspect"]
    return out


def sharpness_for_tip(m) -> float:
    """The sharpness number the blur tip looks at. A dark photo has low contrast and so a low number even
    when it is sharp: it is lifted to what it would be at middle brightness, so 'dark' does not also say
    'blurry'."""
    b = max(float(m["brightness"]), 16.0)
    return float(m["sharpness"]) * ((128.0 / b) ** 2 if b < 128.0 else 1.0)


def problems(m):
    """Which problems the numbers show: a list of keys of TIPS, worst first."""
    t = THRESHOLDS
    found = []
    if sharpness_for_tip(m) < t["sharp_min"]:
        found.append("blur")
    if m["brightness"] < t["bright_min"]:
        found.append("dark")
    if m["glare_code"] > t["glare_code_max"] or m["glare_art"] > t["glare_art_max"]:
        found.append("glare")
    if "side_ratio" in m and (m["side_ratio"] < t["side_ratio_min"]
                              or abs(m["aspect"] - detect.CARD_ASPECT) > t["aspect_off_max"]):
        found.append("angle")
    if "width_px" in m and m["width_px"] < t["width_min_px"]:
        found.append("small")
    return found


def check(card_small, quad=None, photo_size=None, shape=None):
    """The quality block for one card: {"ok", "sharpness", "brightness", "glare", "tips", "problems", ...}."""
    m = measure(card_small, quad, photo_size, shape)
    found = problems(m)
    m["problems"] = found
    m["tips"] = [TIPS[p] for p in found]
    m["ok"] = not found
    m["advice"] = ["close"] if (quad is not None and too_close(quad, photo_size)) else []
    m["tips"] += [ADVICE[a] for a in m["advice"]]
    return m


def none_found():
    """The quality block when no card was found in the photo. No tip here: the scan result's `message`
    already says TIPS["none"], and the same sentence twice on one screen helps nobody."""
    return {"ok": False, "sharpness": None, "brightness": None, "glare": None,
            "problems": ["none"], "tips": []}


def combine(per_card):
    """One quality block for the whole photo from the blocks of its cards: the worst numbers and every
    tip once."""
    if not per_card:
        return none_found()
    tips, probs, advice = [], [], []
    for q in per_card:
        for p, tip in zip(q["problems"], q["tips"]):
            if p not in probs:
                probs.append(p)
                tips.append(tip)
        for a in q.get("advice") or []:
            if a not in advice:
                advice.append(a)
    tips += [ADVICE[a] for a in advice]
    return {"ok": all(q["ok"] for q in per_card),
            "sharpness": min(q["sharpness"] for q in per_card),
            "brightness": min(q["brightness"] for q in per_card),
            "glare": max(q["glare"] for q in per_card),
            "problems": probs, "tips": tips, "advice": advice}
