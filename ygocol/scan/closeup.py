"""The set code from a close-up photo of one card's code.

When the card photo's set code could not be read (small, low-contrast print on a shiny card), the owner can
photograph the code itself, close up. Only the set codes of the card being reviewed count, so a string that
was read only nearly right still settles it when it is near exactly one of them. A read that is two letters
off is offered as "not sure: check it against the card", never as read clearly.
"""
from __future__ import annotations

import re

from . import intake, ocr, printcode

_TOKEN = re.compile(r"[A-Z0-9][A-Z0-9 \-]{5,12}[A-Z0-9]")


def _near_only_one(raws, codes, max_distance):
    """The one code within max_distance of a read string, when every other code is at least two edits
    further away; else None. Returns (code, raw, distance)."""
    best = None
    for raw in raws:
        k = printcode.key(raw)
        if len(k) < 5:
            continue
        dists = sorted((printcode.edit_distance(k, printcode.key(c), max_distance + 3), c) for c in codes)
        d, code = dists[0]
        if d > max_distance:
            continue
        if len(dists) > 1 and dists[1][0] < d + 2:
            continue
        if best is None or d < best[2]:
            best = (code, raw, d)
    return best


def read_code(image, codes) -> dict:
    """image: an upright PIL picture or a BGR array; codes: the card's real set codes.
    Returns {"code", "raw", "confident", "raws"}: code None when nothing read is near only one of them."""
    codes = sorted({c for c in codes if c})
    out = {"code": None, "raw": None, "confident": False, "raws": []}
    if not codes:
        return out
    bgr = intake.to_bgr(image) if not hasattr(image, "shape") else image
    raws: list[str] = []
    loose: list[str] = []          # code-length pieces of text without a dash read, for the near match only
    for long_side in (1600, 2600):
        lines, _engine = ocr.photo_lines(bgr, long_side)
        texts = [ln["text"] for ln in lines]
        raws += printcode.extract(texts)
        loose += [t.replace(" ", "") for text in texts for t in _TOKEN.findall(printcode.clean(text))]
        hit = printcode.best_match(raws, codes, max_distance=1)
        if hit is not None and hit.code:
            out.update(code=hit.code, raw=hit.raw, confident=True, raws=raws)
            return out
    near = _near_only_one(raws + loose, codes, 2)
    if near is not None:
        out.update(code=near[0], raw=near[1], confident=False)
    out["raws"] = raws
    return out
