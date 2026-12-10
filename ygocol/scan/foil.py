"""A light foil check on one straightened card photo: does the name look like foil, does the artwork, does
the whole face? Three rough numbers between 0 and 1, used only to ORDER the rarities a set code allows.

The region measurements follow the idea of the Whatnot_Overlays rarity reader (MIT, same owner); its trained
six-class model is not used. One flat photo shows far less of a foil than a tilted burst does, so these
numbers are weak on purpose: the owner always picks the rarity.
"""
from __future__ import annotations

import cv2
import numpy as np

from . import detect, quality

NAME = (0.045, 0.030, 0.840, 0.100)
ART = (0.120, 0.180, 0.880, 0.665)
TEXT = (0.065, 0.700, 0.935, 0.925)
FRAME_L = (0.030, 0.200, 0.100, 0.640)
FRAME_R = (0.900, 0.200, 0.970, 0.640)
WHITE_NAME_FRAMES = {"spell", "trap", "xyz", "link", "xyz_pendulum"}   # printed white names: brightness says nothing


def _crop(img, box):
    h, w = img.shape[:2]
    x0, y0, x1, y1 = box
    return img[int(y0 * h):int(y1 * h), int(x0 * w):int(x1 * w)]


def _clamp(v):
    return float(max(0.0, min(1.0, v)))


def _sparkle(region, glare):
    """Share of tiny bright colourless dots that are not part of a glare patch."""
    hsv = cv2.cvtColor(region, cv2.COLOR_BGR2HSV)
    dots = (hsv[..., 2] > 235) & (hsv[..., 1] < 60) & (glare == 0)
    return float(dots.mean()) if dots.size else 0.0


def speckle(region) -> float:
    """Fine COLOURED grain of a region: how much neighbouring pixels differ in colour (not in brightness).
    A printed frame is one flat colour (0.4 to 1.6 on the owner's first real photos); the sparkle pattern of a
    Starlight Rare breaks it into coloured dots (2.5 to 4.5)."""
    if region.size == 0:
        return 0.0
    lab = cv2.cvtColor(region, cv2.COLOR_BGR2LAB).astype(np.float32)
    grain = lab[..., 1:] - cv2.GaussianBlur(lab[..., 1:], (0, 0), 2.0)
    return float(np.abs(grain).mean())


def measure(card_small, frame: str | None = None):
    """{"name", "art", "full"} for a 420x612 straightened card. frame: the matched card's frame type."""
    card = card_small if card_small.shape[1] == detect.SMALL_W else cv2.resize(card_small, (detect.SMALL_W, detect.SMALL_H))
    glare = quality.glare_mask(card)

    lab = cv2.cvtColor(_crop(card, NAME), cv2.COLOR_BGR2LAB).reshape(-1, 3).astype(np.float32)
    lab[:, 0] *= 100.0 / 255.0
    lab[:, 1:] -= 128.0
    med = np.median(lab, axis=0)
    dist = np.linalg.norm(lab - med, axis=1)
    letters = lab[dist >= np.percentile(dist, 75)]
    lightness = float(letters[:, 0].mean())
    chroma = float(np.hypot(letters[:, 1], letters[:, 2]).mean())
    hue = np.arctan2(letters[:, 2], letters[:, 1])
    coloured = np.hypot(letters[:, 1], letters[:, 2]) > 8
    rainbow = 1.0 - float(np.hypot(np.cos(hue[coloured]).mean(), np.sin(hue[coloured]).mean())) if coloured.sum() > 20 else 0.0
    colour_cue = _clamp(max((chroma - 10) / 20, rainbow * 1.5 - 0.3))
    if (frame or "").lower() in WHITE_NAME_FRAMES:
        name = max(0.5, colour_cue) if colour_cue > 0.5 else 0.5
    else:
        name = max(_clamp((lightness - 35) / 35), colour_cue)

    art = _clamp(_sparkle(_crop(card, ART), _crop(glare, ART)) / 0.008)
    # the whole face: coloured grain on the frame's side strips, where a card that is not foil all over is
    # plain. (Until 2026-12-09 this counted bright dots in the text box and the strips; on real photos that
    # said 1.0 for plain cards with a light text box and 0.03 for Starlight Rares.)
    full = _clamp((max(speckle(_crop(card, FRAME_L)), speckle(_crop(card, FRAME_R))) - 1.4) / 1.4)
    return {"name": round(name, 3), "art": round(art, 3), "full": round(full, 3)}
