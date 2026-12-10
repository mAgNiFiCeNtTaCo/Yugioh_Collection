"""Draw the installer's pictures: the tall one on the Welcome and Finish pages and the small one at the top
right of the other pages, at every size Inno Setup 6.7 asks for (100 % to 250 % display scaling).

    .venv\\Scripts\\python.exe tools\\make_installer_art.py [--out build\\art]

Everything is the project's own drawing (tools/make_icon.py: an upright card with a gold edge, a dark blue
face and a gold four-point star) on the app's dark navy, with a few gold sparkles. No card art, no logo of
anyone else: the installer is public. Needs Pillow.
"""
from __future__ import annotations

import argparse
import math
import os
import random
import sys

from PIL import Image, ImageDraw, ImageFilter

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import make_icon  # noqa: E402

ROOT = os.path.dirname(HERE)
# Inno Setup 6.7: the image areas at 100, 125, 150, 175, 200, 225 and 250 % (WizardImageFile and
# WizardSmallImageFile help pages). Setup picks the file that fits best.
LARGE = [(202, 386), (269, 515), (336, 643), (403, 772), (430, 824), (498, 953), (534, 1022)]
SMALL = [58, 77, 97, 116, 124, 143, 159]
NAVY_TOP, NAVY_BOTTOM = (27, 31, 69), (12, 15, 29)          # the app's header glow (#1b1f45) and page (#0c0f1d)
PURPLE = (42, 28, 61)                                       # the app's second glow (#2a1c3d)
GOLD = (220, 184, 94)                                       # --gold


def background(w, h):
    """The app's navy, lighter at the top, with a soft purple glow at the bottom right."""
    img = Image.new("RGB", (w, h))
    px = img.load()
    for y in range(h):
        t = y / max(1, h - 1)
        base = [NAVY_TOP[i] + (NAVY_BOTTOM[i] - NAVY_TOP[i]) * t for i in range(3)]
        for x in range(w):
            d = math.hypot((x - w * 0.95) / w, (y - h * 0.92) / h)
            glow = max(0.0, 1.0 - d / 0.55) ** 2
            px[x, y] = tuple(round(base[i] + (PURPLE[i] - base[i]) * glow * 0.9) for i in range(3))
    return img


def sparkle(draw, cx, cy, r, alpha):
    pts = make_icon.star_points(cx, cy, r, r * 0.22)
    draw.polygon(pts, fill=GOLD + (alpha,))


def large(w, h):
    """The tall picture: three of the app's cards fanned out, a gold glow behind them, sparkles above."""
    scale = 3                                               # drawn bigger, then shrunk: smooth edges
    W, H = w * scale, h * scale
    img = background(W, H).convert("RGBA")

    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    r = W * 0.55
    cx, cy = W * 0.5, H * 0.44
    gd.ellipse((cx - r, cy - r, cx + r, cy + r), fill=GOLD + (60,))
    img.alpha_composite(glow.filter(ImageFilter.GaussianBlur(W * 0.16)))

    card = make_icon.draw(512)
    size = int(W * 0.78)
    for angle, dx, dy, shade in ((14, -0.16, 0.02, 120), (-14, 0.16, 0.02, 120), (0, 0.0, -0.02, 255)):
        c = card.resize((size, size), Image.LANCZOS)
        if shade < 255:                                     # the two behind are a little darker
            dark = Image.new("RGBA", c.size, (8, 10, 24, 255 - shade))
            mask = c.getchannel("A")
            c = Image.composite(Image.alpha_composite(c, dark), c, mask)
            c.putalpha(mask)
        c = c.rotate(angle, resample=Image.BICUBIC, expand=True)
        x = int(cx - c.width / 2 + dx * W)
        y = int(cy - c.height / 2 + dy * H)
        img.alpha_composite(c, (max(-c.width, x), max(-c.height, y)))

    rnd = random.Random(7)                                  # the same sparkles on every build
    over = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(over)
    for _ in range(14):
        x, y = rnd.uniform(0.06, 0.94) * W, rnd.uniform(0.04, 0.96) * H
        if abs(y - cy) < H * 0.2 and abs(x - cx) < W * 0.45:
            continue                                        # not on top of the cards
        sparkle(od, x, y, W * rnd.uniform(0.018, 0.045), rnd.randint(110, 220))
    img.alpha_composite(over)

    line = ImageDraw.Draw(img)                              # a thin gold edge on the right, like the app's panels
    line.rectangle((W - scale * 2, 0, W, H), fill=GOLD + (255,))
    return img.convert("RGB").resize((w, h), Image.LANCZOS)


def small(n):
    """The small picture: the app's icon on the navy, with a little room around it."""
    img = background(n * 4, n * 4).convert("RGBA")
    icon = make_icon.draw(512).resize((int(n * 4 * 0.86), int(n * 4 * 0.86)), Image.LANCZOS)
    img.alpha_composite(icon, ((img.width - icon.width) // 2, (img.height - icon.height) // 2))
    return img.convert("RGB").resize((n, n), Image.LANCZOS)


def make(out):
    os.makedirs(out, exist_ok=True)
    made = {"large": [], "small": []}
    for w, h in LARGE:
        path = os.path.join(out, "wizard-%dx%d.bmp" % (w, h))
        large(w, h).save(path)
        made["large"].append(path)
    for n in SMALL:
        path = os.path.join(out, "wizard-small-%d.bmp" % n)
        small(n).save(path)
        made["small"].append(path)
    return made


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Draw the installer's pictures.")
    ap.add_argument("--out", default=os.path.join(ROOT, "build", "art"))
    for kind, paths in make(ap.parse_args().out).items():
        print(kind, len(paths), "pictures")
