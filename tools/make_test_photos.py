"""Make synthetic test photos for the scanner from the reference artwork pictures.

    .venv\\Scripts\\python.exe tools\\make_test_photos.py --data DIR [--per 30] [--seed 1]
    .venv\\Scripts\\python.exe tools\\make_test_photos.py --out FOLDER --mix 300
        about 300 different cards from the app's real card data, spread over card frames, years and Pendulum
        cards, with alternate artworks and cards printed in many sets. --out is needed: nothing is ever
        written into the real data folder. The card database is only read.

Each photo is a card drawn by code around a real reference artwork (frame, name, text box), with a real-format
set code, an edition line and a passcode DRAWN on in the right places (the reference pictures carry none),
pasted on a random background and then spoiled the way phone photos are: perspective up to 25 degrees,
rotation (also upside-down), blur, darkness, colour shift, JPEG, glare streaks, a sleeve, a toploader, a
rainbow foil overlay, several cards per photo.

The photos contain card art, so they are written under the data folder (DIR/scan_test/synth), never into the
project. truth.json beside them says what each photo shows. Synthetic foil is not real foil.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sqlite3
import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ygocol import paths  # noqa: E402
from ygocol.scan import embed  # noqa: E402

CW, CH = 813, 1185
SITUATIONS = ["bare", "sleeve", "toploader", "glare", "angle", "blur", "dark", "upside_down", "foil", "colour"]
FRAME_COLOURS = {  # BGR
    "normal": (120, 180, 215), "effect": (70, 125, 200), "fusion": (150, 90, 140), "ritual": (190, 130, 90),
    "synchro": (225, 225, 225), "xyz": (40, 40, 40), "link": (150, 90, 30), "spell": (140, 150, 30),
    "trap": (130, 50, 170), "effect_pendulum": (70, 125, 200), "skill": (160, 110, 40), "token": (140, 140, 140),
}
LIGHT_TEXT = {"xyz", "link", "spell", "trap"}


def _font(size: int, bold: bool = True):
    for name in (("arialbd.ttf", "arial.ttf") if bold else ("arial.ttf",)):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def compose_card(art, card, code, edition, layout, rng):
    """A flat 813x1185 card (BGR) around a reference artwork. layout: 'new' (edition at the bottom, 2014+)
    or 'old' (edition under the art on the left)."""
    frame = card["frame"] or "effect"
    pend = bool(card["is_pendulum"])
    base = np.zeros((CH, CW, 3), np.uint8)
    base[:] = (25, 25, 25)
    colour = np.array(FRAME_COLOURS.get(frame, FRAME_COLOURS["effect"]), np.float32)
    inner = base[14:CH - 14, 14:CW - 14]
    noise = rng.normal(0, 5, inner.shape[:2] + (1,))
    inner[:] = np.clip(colour[None, None, :] + noise, 0, 255).astype(np.uint8)
    if pend:
        inner[CH // 2:] = np.clip(np.array(FRAME_COLOURS["spell"], np.float32)[None, None, :] + noise[CH // 2:], 0, 255)
    win = embed.PEND_WIN if pend else embed.NORMAL_WIN
    x0, y0, x1, y1 = int(win[0] * CW), int(win[1] * CH), int(win[2] * CW), int(win[3] * CH)
    shown, _ = embed.ref_window(art)
    base[y0:y1, x0:x1] = cv2.resize(shown, (x1 - x0, y1 - y0), interpolation=cv2.INTER_AREA)
    cv2.rectangle(base, (x0 - 3, y0 - 3), (x1 + 2, y1 + 2), (60, 60, 60), 3)
    tb = (int(0.065 * CW), int((0.655 if pend else 0.765) * CH), int(0.935 * CW), int((0.895 if pend else 0.945) * CH))
    cv2.rectangle(base, (tb[0], tb[1]), (tb[2], tb[3]), (205, 225, 235), -1)
    cv2.rectangle(base, (tb[0], tb[1]), (tb[2], tb[3]), (60, 90, 120), 3)
    cv2.rectangle(base, (int(0.055 * CW), int(0.040 * CH)), (int(0.945 * CW), int(0.105 * CH)), (40, 40, 40), 2)

    img = Image.fromarray(cv2.cvtColor(base, cv2.COLOR_BGR2RGB))
    draw = ImageDraw.Draw(img)
    ink = (245, 245, 245) if frame in LIGHT_TEXT else (15, 15, 15)
    name = card["name"]
    size = 46
    while size > 22 and draw.textlength(name, font=_font(size)) > 0.74 * CW:
        size -= 2
    draw.text((0.075 * CW, 0.072 * CH), name, font=_font(size), fill=ink, anchor="lm")
    small = _font(23)
    words, line, y = (card["card_text"] or "").replace("\n", " ").split(), "", tb[1] + 14
    body = _font(19, bold=False)
    for word in words:
        if draw.textlength(line + " " + word, font=body) > (tb[2] - tb[0] - 24):
            draw.text((tb[0] + 12, y), line, font=body, fill=(20, 20, 20))
            line, y = word, y + 23
            if y > tb[3] - 30:
                line = ""
                break
        else:
            line = (line + " " + word).strip()
    if line:
        draw.text((tb[0] + 12, y), line, font=body, fill=(20, 20, 20))
    if pend:
        draw.text((0.07 * CW, 0.915 * CH), code, font=small, fill=ink if frame in LIGHT_TEXT else (15, 15, 15), anchor="lm")
    else:
        draw.text((0.90 * CW, 0.729 * CH), code, font=small, fill=ink, anchor="rm")
    words_ed = {"1st Edition": "1st Edition", "Limited": "LIMITED EDITION"}.get(edition)
    passcode = f"{card.get('image_id') or card['card_id']:08d}"     # an alternate artwork carries its own number
    draw.text((0.045 * CW, 0.967 * CH), passcode, font=small, fill=ink, anchor="lm")
    if words_ed:
        if layout == "old" and not pend:
            draw.text((0.10 * CW, 0.729 * CH), words_ed, font=small, fill=ink, anchor="lm")
        else:
            draw.text((0.24 * CW, 0.967 * CH), words_ed, font=small, fill=ink, anchor="lm")
    return cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR)


def add_foil(card, rng):
    """A rainbow sheen with diagonal lines over name and art, and sparkles: a stand-in, not real foil."""
    h, w = card.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    phase = (xx + yy) / rng.uniform(60, 140) + rng.uniform(0, 6)
    hsv = np.zeros((h, w, 3), np.uint8)
    hsv[..., 0] = ((phase * 30) % 180).astype(np.uint8)
    hsv[..., 1] = 200
    hsv[..., 2] = 255
    rainbow = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR).astype(np.float32)
    mask = np.zeros((h, w), np.float32)
    mask[int(0.03 * h):int(0.11 * h)] = 0.30
    mask[int(0.18 * h):int(0.70 * h), int(0.12 * w):int(0.88 * w)] = 0.28
    stripes = 0.6 + 0.4 * np.sin((xx - yy) / 5.0)
    out = card.astype(np.float32) * (1 - mask[..., None] * stripes[..., None]) + rainbow * (mask * stripes)[..., None]
    dots = rng.random((h, w)) > 0.992
    out[dots & (mask > 0)] = 255
    return np.clip(out, 0, 255).astype(np.uint8)


def sparkle_all(card, rng, share: float = 0.05):
    """Coloured dots over the WHOLE face, frame and text box included, the way a Starlight Rare or a
    Quarter Century Secret Rare sparkles. A stand-in, not real foil."""
    h, w = card.shape[:2]
    out = card.copy()
    dots = rng.random((h // 2 + 1, w // 2 + 1)) < share
    dots = cv2.resize(dots.astype(np.uint8), (w, h), interpolation=cv2.INTER_NEAREST).astype(bool)
    hsv = np.zeros((h, w, 3), np.uint8)
    hsv[..., 0] = rng.integers(0, 180, (h, w), dtype=np.uint8)
    hsv[..., 1] = 170
    hsv[..., 2] = 255
    colours = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
    mixed = (out.astype(np.float32) * 0.45 + colours.astype(np.float32) * 0.55).astype(np.uint8)
    out[dots] = mixed[dots]
    return out


def clutter(w, h, rng):
    """A busy desk: boxes, lines and a row of keys behind the card, none of them card-shaped."""
    photo = background(w, h, rng)
    for _ in range(14):
        x, y = int(rng.integers(0, w)), int(rng.integers(0, h))
        bw, bh = int(rng.integers(w // 14, w // 4)), int(rng.integers(h // 30, h // 10))
        colour = tuple(int(v) for v in rng.integers(20, 235, 3))
        cv2.rectangle(photo, (x, y), (x + bw, y + bh), colour, -1 if rng.random() < 0.6 else 4)
    for i in range(12):                                    # keys
        x = int(w * 0.02 + i * w * 0.082)
        cv2.rectangle(photo, (x, int(h * 0.01)), (x + int(w * 0.07), int(h * 0.055)), (38, 38, 38), -1)
        cv2.rectangle(photo, (x, int(h * 0.01)), (x + int(w * 0.07), int(h * 0.055)), (90, 90, 90), 3)
    for _ in range(8):
        a = (int(rng.integers(0, w)), int(rng.integers(0, h)))
        b = (int(rng.integers(0, w)), int(rng.integers(0, h)))
        cv2.line(photo, a, b, tuple(int(v) for v in rng.integers(20, 235, 3)), int(rng.integers(2, 9)))
    return photo


def make_filling(flat, width: int = 1512, over: float = 0.03):
    """The card fills the whole photo and a little more: its own edge is outside the picture, so there is no
    outline to find. The photo has the card's own proportions. Returns (photo, the card's corners, which lie
    outside the photo)."""
    w = width
    h = int(round(w * flat.shape[0] / flat.shape[1]))
    big = cv2.resize(flat, (int(w * (1 + 2 * over)), int(h * (1 + 2 * over))), interpolation=cv2.INTER_AREA)
    x0, y0 = int(w * over), int(h * over)
    photo = big[y0:y0 + h, x0:x0 + w].copy()
    quad = np.array([[-x0, -y0], [big.shape[1] - x0, -y0], [big.shape[1] - x0, big.shape[0] - y0],
                     [-x0, big.shape[0] - y0]], np.float32)
    return photo, quad


def make_holder(flat, rng, size=(1512, 2016)):
    """A card that sparkles all over, inside a clear holder, on a busy desk, photographed straight on.
    Returns (photo, the card's corners)."""
    w, h = size
    pic, inner, alpha = in_plastic(sparkle_all(flat, rng), "toploader", rng)
    photo = clutter(w, h, rng)
    m = paste(photo, pic, alpha, (w / 2, h / 2), 0.86 * w, 0.0, 0.0, math.radians(1.5))
    return finish(photo, rng), cv2.perspectiveTransform(inner.reshape(-1, 1, 2), m).reshape(4, 2)


def in_plastic(card, kind, rng):
    """The card behind a sleeve or inside a toploader: a clear margin, haze, gloss and edge lines.
    Returns (picture, card corners inside it, alpha mask of the plastic)."""
    if kind == "sleeve":
        left = right = int(0.026 * CW)
        top, bottom = int(0.020 * CH), int(0.016 * CH)
        haze, edge = 0.05, 2
    else:
        left = right = int(0.145 * CW)
        top, bottom = int(0.150 * CH), int(0.030 * CH)
        haze, edge = 0.09, 5
    h, w = CH + top + bottom, CW + left + right
    pic = np.zeros((h, w, 3), np.uint8)
    alpha = np.full((h, w), 0.22 if kind == "toploader" else 0.12, np.float32)   # how much the plastic hides the table
    pic[:] = (235, 235, 235)
    pic[top:top + CH, left:left + CW] = card
    alpha[top:top + CH, left:left + CW] = 1.0
    region = pic[top:top + CH, left:left + CW].astype(np.float32)
    gloss = np.linspace(0, 1, CW, dtype=np.float32)[None, :, None] * rng.uniform(10, 28)
    pic[top:top + CH, left:left + CW] = np.clip(region * (1 - haze) + 255 * haze + gloss, 0, 255).astype(np.uint8)
    cv2.rectangle(pic, (0, 0), (w - 1, h - 1), (250, 250, 250), edge)
    alpha[:edge] = alpha[-edge:] = 0.9
    alpha[:, :edge] = alpha[:, -edge:] = 0.9
    corners = np.array([[left, top], [left + CW, top], [left + CW, top + CH], [left, top + CH]], np.float32)
    return pic, corners, alpha


def background(w, h, rng):
    kind = rng.integers(0, 3)
    base = rng.integers(20, 230, 3).astype(np.float32)
    if kind == 1:
        base = np.array([rng.integers(40, 110)] * 3, np.float32) + rng.integers(-10, 10, 3)
    bg = np.empty((h, w, 3), np.float32)
    grad = np.linspace(-1, 1, w, dtype=np.float32)[None, :] * rng.uniform(-18, 18) + \
        np.linspace(-1, 1, h, dtype=np.float32)[:, None] * rng.uniform(-18, 18)
    bg[:] = base[None, None, :] + grad[..., None]
    if kind == 2:                                   # wood-like grain
        rows = np.cumsum(rng.normal(0, 1.2, h)).astype(np.float32)
        bg += (rows - rows.mean())[:, None, None] * 2.0
    small = rng.normal(0, 6, (h // 4 + 1, w // 4 + 1, 1)).astype(np.float32)
    bg += cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)[..., None]
    return np.clip(bg, 0, 255).astype(np.uint8)


def project(points, centre, size_px, yaw, pitch, roll, focal):
    """Flat picture points (pixels, origin at the picture's centre, scaled so its width is size_px) ->
    photo pixels after turning the picture by yaw/pitch (tilt) and roll (in-plane), seen by a camera."""
    cy, sy, cp, sp, cr, sr = math.cos(yaw), math.sin(yaw), math.cos(pitch), math.sin(pitch), math.cos(roll), math.sin(roll)
    rot = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]]) @ np.array([[1, 0, 0], [0, cp, -sp], [0, sp, cp]]) \
        @ np.array([[cr, -sr, 0], [sr, cr, 0], [0, 0, 1]])
    p3 = np.concatenate([points, np.zeros((len(points), 1))], axis=1) @ rot.T
    z = focal + p3[:, 2]
    return np.stack([centre[0] + p3[:, 0] * focal / z, centre[1] + p3[:, 1] * focal / z], axis=1).astype(np.float32)


def paste(photo, pic, alpha, centre, width_px, yaw, pitch, roll):
    """Paste a flat picture into the photo. Returns the 3x3 matrix from picture pixels to photo pixels."""
    h, w = pic.shape[:2]
    scale = width_px / w
    src = np.array([[0, 0], [w, 0], [w, h], [0, h]], np.float32)
    flat = (src - np.array([w / 2, h / 2], np.float32)) * scale
    dst = project(flat, centre, width_px, yaw, pitch, roll, focal=2.2 * max(photo.shape[:2]))
    m = cv2.getPerspectiveTransform(src, dst)
    size = (photo.shape[1], photo.shape[0])
    warped = cv2.warpPerspective(pic, m, size, flags=cv2.INTER_AREA if scale < 0.7 else cv2.INTER_LINEAR)
    a = cv2.warpPerspective(alpha if alpha is not None else np.ones((h, w), np.float32), m, size)[..., None]
    shadow = cv2.GaussianBlur(a[..., 0], (0, 0), 9)[..., None] * 0.25
    photo[:] = np.clip(photo.astype(np.float32) * (1 - shadow) * (1 - a) + warped.astype(np.float32) * a, 0, 255).astype(np.uint8)
    return m


def glare(photo, quad, rng):
    """A soft white streak across part of the card."""
    layer = np.zeros(photo.shape[:2], np.float32)
    c = quad.mean(axis=0) + rng.normal(0, 0.12, 2) * np.linalg.norm(quad[2] - quad[0])
    length = np.linalg.norm(quad[2] - quad[0]) * rng.uniform(0.25, 0.6)
    ang = rng.uniform(0, math.pi)
    d = np.array([math.cos(ang), math.sin(ang)]) * length / 2
    cv2.line(layer, tuple(int(v) for v in c - d), tuple(int(v) for v in c + d), 1.0, int(length * rng.uniform(0.08, 0.2)))
    layer = cv2.GaussianBlur(layer, (0, 0), length * 0.05)[..., None] * rng.uniform(0.7, 1.0)
    photo[:] = np.clip(photo.astype(np.float32) * (1 - layer) + 255 * layer, 0, 255).astype(np.uint8)


def finish(photo, rng, blur=0.0, dark=1.0, colour=False):
    out = photo.astype(np.float32)
    if colour:
        out *= rng.uniform(0.78, 1.22, 3)[None, None, :]
        out = 255 * (np.clip(out, 0, 255) / 255) ** rng.uniform(0.8, 1.25)
    out *= dark
    out = np.clip(out + rng.normal(0, 2.0 if dark == 1.0 else 3.5, out.shape), 0, 255).astype(np.uint8)
    if blur > 0:
        if rng.random() < 0.5:
            out = cv2.GaussianBlur(out, (0, 0), blur)
        else:
            k = int(blur * 4) | 1
            kernel = np.zeros((k, k), np.float32)
            kernel[k // 2] = 1.0 / k
            out = cv2.filter2D(out, -1, kernel)
    return out


def pick_print(conn, card, rng):
    rows = conn.execute("SELECT p.set_code, s.tcg_date FROM printings p LEFT JOIN sets s ON s.set_name = p.set_name "
                        "WHERE p.card_id = ? ORDER BY p.printing_id", (card["card_id"],)).fetchall()
    codes = sorted({(r["set_code"], r["tcg_date"] or "") for r in rows})
    code, date = codes[int(rng.integers(0, len(codes)))]
    layout = "old" if date and date < "2014-08-01" else "new"
    edition = rng.choice(["1st Edition", "Unlimited", "Limited"], p=[0.45, 0.40, 0.15])
    return code, str(edition), layout


def make_single(situation, card, art, code, edition, layout, rng, size=(2268, 3024)):
    w, h = size
    flat = compose_card(art, card, code, edition, layout, rng)
    if situation == "foil":
        flat = add_foil(flat, rng)
    alpha, inner = None, np.array([[0, 0], [CW, 0], [CW, CH], [0, CH]], np.float32)
    if situation in ("sleeve", "toploader"):
        flat, inner, alpha = in_plastic(flat, situation, rng)
    photo = background(w, h, rng)
    tilt = math.radians(25 if situation == "angle" else 7)
    yaw, pitch = rng.uniform(-tilt, tilt), rng.uniform(-tilt, tilt)
    if situation == "angle":
        if rng.random() < 0.5:
            yaw = math.copysign(rng.uniform(math.radians(14), tilt), yaw)
        else:
            pitch = math.copysign(rng.uniform(math.radians(14), tilt), pitch)
    roll = math.radians(rng.uniform(-9, 9)) + (math.pi if situation == "upside_down" else 0.0)
    card_w = w * rng.uniform(0.50, 0.68) * (flat.shape[1] / CW if situation == "toploader" else 1.0)
    card_w = min(card_w, 0.82 * w)
    centre = (w / 2 + rng.uniform(-0.06, 0.06) * w, h / 2 + rng.uniform(-0.06, 0.06) * h)
    m = paste(photo, flat, alpha, centre, card_w, yaw, pitch, roll)
    quad = cv2.perspectiveTransform(inner.reshape(-1, 1, 2), m).reshape(4, 2)
    if situation == "glare":
        glare(photo, quad, rng)
    photo = finish(photo, rng, blur=rng.uniform(2.0, 4.5) if situation == "blur" else 0.0,
                   dark=rng.uniform(0.18, 0.34) if situation == "dark" else 1.0, colour=situation == "colour")
    return photo, [quad]


def make_multi(kind, picks, rng, size=(3024, 4032)):
    """kind 'binder': a 3x3 page of nine pockets. kind 'loose': four to six cards laid on a table."""
    w, h = size
    photo = background(w, h, rng)
    quads = []
    if kind == "binder":
        page_w = 0.86 * w
        cell_w, cell_h = page_w / 3, page_w / 3 * 1.36
        x0, y0 = (w - page_w) / 2, (h - 3 * cell_h) / 2
        cv2.rectangle(photo, (int(x0 - 20), int(y0 - 20)), (int(x0 + page_w + 20), int(y0 + 3 * cell_h + 20)), (28, 28, 30), -1)
        for i, flat in enumerate(picks):
            cx, cy = x0 + (i % 3 + 0.5) * cell_w, y0 + (i // 3 + 0.5) * cell_h
            m = paste(photo, flat, None, (cx + rng.uniform(-6, 6), cy + rng.uniform(-6, 6)), cell_w * 0.88,
                      0.0, 0.0, math.radians(rng.uniform(-1.5, 1.5)))
            quads.append(cv2.perspectiveTransform(np.array([[0, 0], [CW, 0], [CW, CH], [0, CH]], np.float32).reshape(-1, 1, 2), m).reshape(4, 2))
        for k in range(4):                           # pocket seams and a little plastic shine
            cv2.line(photo, (int(x0 + k * cell_w), int(y0)), (int(x0 + k * cell_w), int(y0 + 3 * cell_h)), (70, 70, 74), 3)
            cv2.line(photo, (int(x0), int(y0 + k * cell_h)), (int(x0 + page_w), int(y0 + k * cell_h)), (70, 70, 74), 3)
    else:
        cols = 3
        cell_w, cell_h = w / cols, h / 2
        for i, flat in enumerate(picks):
            cx, cy = (i % cols + 0.5) * cell_w, (i // cols + 0.5) * cell_h
            m = paste(photo, flat, None, (cx + rng.uniform(-40, 40), cy + rng.uniform(-60, 60)), cell_w * rng.uniform(0.66, 0.78),
                      math.radians(rng.uniform(-4, 4)), math.radians(rng.uniform(-4, 4)), math.radians(rng.uniform(-12, 12)))
            quads.append(cv2.perspectiveTransform(np.array([[0, 0], [CW, 0], [CW, CH], [0, CH]], np.float32).reshape(-1, 1, 2), m).reshape(4, 2))
    return finish(photo, rng), quads


ERAS = (("2004-12-31", "2002-2004"), ("2009-12-31", "2005-2009"), ("2014-07-31", "2010 to mid 2014"),
        ("2019-12-31", "mid 2014-2019"), ("9999", "2020 on"))


def pick_mix(conn, cards, n, rng):
    """About n different cards spread over frames and years, with a fixed share of Pendulum cards, alternate
    artworks and cards printed in many sets. cards: rows of (card, artwork) that have a picture on disk.
    Returns [card dict with the artwork to draw and 'tags'], in random order."""
    by_card = {}
    for c in cards:
        by_card.setdefault(c["card_id"], []).append(c)
    facts = {}
    for r in conn.execute("SELECT p.card_id, COUNT(DISTINCT p.set_code) AS n, MIN(s.tcg_date) AS first FROM printings p "
                          "LEFT JOIN sets s ON s.set_name = p.set_name GROUP BY p.card_id"):
        facts[r["card_id"]] = (r["n"], r["first"] or "")
    first_art = {r["card_id"]: r["i"] for r in conn.execute("SELECT card_id, MIN(image_id) AS i FROM artworks GROUP BY card_id")}

    def era(card_id):
        first = facts[card_id][1]
        return next(name for limit, name in ERAS if first <= limit) if first else "year not known"

    def frame(c):
        return "Pendulum" if c["is_pendulum"] else (c["frame"] or "effect")

    def entry(card_id, alt=False):
        rows = by_card[card_id]
        others = [r for r in rows if r["image_id"] != first_art.get(card_id)]
        row = dict(others[int(rng.integers(0, len(others)))] if (alt and others) else
                   next((r for r in rows if r["image_id"] == first_art.get(card_id)), rows[0]))
        codes = facts[card_id][0]
        row["tags"] = ["frame: " + frame(row), "first printed: " + era(card_id),
                       "printed in " + ("1 set" if codes == 1 else "2-3 sets" if codes <= 3 else "4 or more sets")]
        if row["image_id"] != first_art.get(card_id):
            row["tags"].append("alternate artwork")
        return row

    ids = [cid for cid in by_card if cid in facts]
    order = [ids[i] for i in rng.permutation(len(ids))]
    picked, out = set(), []

    def take(card_ids, most, alt=False):
        k = 0
        for cid in card_ids:
            if k >= most or len(out) >= n:
                break
            if cid not in picked:
                picked.add(cid)
                out.append(entry(cid, alt))
                k += 1

    take([cid for cid in order if len({r["image_id"] for r in by_card[cid]}) > 1], round(n * 0.10), alt=True)
    take([cid for cid in order if by_card[cid][0]["is_pendulum"]], round(n * 0.10))
    take([cid for cid in order if facts[cid][0] >= 4], round(n * 0.20))
    cells = {}
    for cid in order:                                  # the rest: turn by turn through frames, then years
        cells.setdefault(frame(by_card[cid][0]), {}).setdefault(era(cid), []).append(cid)
    turn = 0
    while len(out) < n and any(lst for eras in cells.values() for lst in eras.values()):
        for name in sorted(cells):
            eras = sorted(k for k, lst in cells[name].items() if lst)
            if eras and len(out) < n:
                take([cells[name][eras[turn % len(eras)]].pop()], 1)
        turn += 1
    return [out[i] for i in rng.permutation(len(out))]


def open_ro(path) -> sqlite3.Connection:
    """The card database, read only."""
    conn = sqlite3.connect("file:" + Path(path).as_posix() + "?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def main() -> int:
    ap = argparse.ArgumentParser(description="Make synthetic scanner test photos.")
    ap.add_argument("--data", help="data folder holding the cards and pictures (default: the app's own, read only)")
    ap.add_argument("--out", help="where the photos go (default: DATA/scan_test/synth; needed for the app's own data folder)")
    ap.add_argument("--mix", type=int, default=0, metavar="N",
                    help="about N different cards spread over frames, years, Pendulum, alternate artworks and reprints")
    ap.add_argument("--per", type=int, default=30, help="photos per single-card situation")
    ap.add_argument("--multi", type=int, default=8, help="binder pages and loose-card photos, each")
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    real = (Path(local) / paths.APP_NAME / "data").resolve()
    if args.data:
        paths.set_data_dir(args.data)
    data = paths.data_dir().resolve()
    out = Path(args.out) if args.out else data / "scan_test" / "synth"
    if out.resolve() == real or real in out.resolve().parents:
        print("Give --out with a folder outside the app's data folder: test photos are never written into it.")
        return 2
    out.mkdir(parents=True, exist_ok=True)
    conn = open_ro(data / "collection.db")
    cards = [dict(r) for r in conn.execute(
        "SELECT c.card_id, c.name, c.frame, c.is_pendulum, c.card_text, a.image_id FROM cards c JOIN artworks a "
        "ON a.card_id = c.card_id WHERE EXISTS (SELECT 1 FROM printings p WHERE p.card_id = c.card_id) ORDER BY c.card_id")]
    cropped = paths.img_dir("cropped")
    cards = [c for c in cards if (cropped / f"{c['image_id']}.jpg").exists()]
    if not cards:
        print("No cards with pictures in that data folder.")
        return 1
    rng = np.random.default_rng(args.seed)
    truth = []

    def one(card):
        art = embed.read_image(cropped / f"{card['image_id']}.jpg")
        code, edition, layout = pick_print(conn, card, rng)
        info = {"card_id": card["card_id"], "image_id": card["image_id"], "name": card["name"], "set_code": code,
                "edition": edition, "layout": layout, "pendulum": bool(card["is_pendulum"])}
        if card.get("tags"):
            info["tags"] = list(card["tags"])
        return art, info, layout

    mix = pick_mix(conn, cards, args.mix, rng) if args.mix else None
    if mix is not None:
        args.per = max(1, int(len(mix) * 0.73 / len(SITUATIONS)))
        print(f"{len(mix)} different cards chosen; {args.per} photos per one-card situation.")

    def next_card():
        return mix.pop() if mix is not None else cards[int(rng.integers(0, len(cards)))]

    n = 0
    for situation in SITUATIONS:
        for _ in range(args.per):
            card = next_card()
            art, info, layout = one(card)
            photo, quads = make_single(situation, card, art, info["set_code"], info["edition"], layout, rng)
            name = f"{situation}-{n:04d}.jpg"
            cv2.imwrite(str(out / name), photo, [cv2.IMWRITE_JPEG_QUALITY, int(rng.integers(72, 93))])
            info["corners"] = [[round(float(x), 1), round(float(y), 1)] for x, y in quads[0]]
            truth.append({"photo": name, "situation": situation, "cards": [info]})
            n += 1
        print(f"{situation}: {args.per} photos")
    made = {}
    for kind, count in (("binder", 9), ("loose", None)):
        made[kind] = 0
        for page in range(args.multi if mix is None else 10 ** 6):
            k = count or int(rng.integers(4, 7))
            if mix is not None:
                if kind == "binder" and (page >= 4 or len(mix) < 9):
                    break
                if kind == "loose":
                    if len(mix) < 4:
                        break
                    k = len(mix) if len(mix) - k < 4 and len(mix) <= 6 else min(k, len(mix))
                chosen = [mix.pop() for _ in range(k)]
            else:
                chosen = [cards[int(idx)] for idx in rng.choice(len(cards), k, replace=False)]
            flats, infos = [], []
            for card in chosen:
                art, info, layout = one(card)
                flats.append(compose_card(art, card, info["set_code"], info["edition"], layout, rng))
                infos.append(info)
            made[kind] += 1
            photo, quads = make_multi(kind, flats, rng)
            for info, quad in zip(infos, quads):
                info["corners"] = [[round(float(x), 1), round(float(y), 1)] for x, y in quad]
            name = f"{kind}-{n:04d}.jpg"
            cv2.imwrite(str(out / name), photo, [cv2.IMWRITE_JPEG_QUALITY, 88])
            truth.append({"photo": name, "situation": kind, "cards": infos})
            n += 1
        print(f"{kind}: {made[kind]} photos")
    (out / "truth.json").write_bytes(json.dumps({"seed": args.seed, "photos": truth}, indent=1).encode("utf-8"))
    print(f"{n} photos and truth.json written to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
