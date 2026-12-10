"""The app's logo from real card art: Blue-Eyes White Dragon, the owner's choice (2026-12-10).

The art is Konami's, so it is never in the project: the icon is made at run time from the artwork already in the
data folder (img/cropped/<id>.jpg) and kept in the data folder's logo/ folder. When that picture is missing, the
app keeps its own drawn icon (assets/app.ico).

    ensure(data_dir) -> path of logo/<name>.ico, made once, or None when the art is not on this PC
"""
from __future__ import annotations

import os
import threading
from pathlib import Path

IMAGE_ID = 89631144                       # Blue-Eyes White Dragon, its first artwork
NAME = "blue-eyes-white-dragon-v1"        # a new design needs a new name: Windows keeps old icons by file name
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
GOLD = (214, 170, 72)
_lock = threading.Lock()


def art_path(data_dir) -> Path:
    return Path(data_dir) / "img" / "cropped" / ("%d.jpg" % IMAGE_ID)


def _square(img):
    """The middle square of the artwork."""
    w, h = img.size
    side = min(w, h)
    left, top = (w - side) // 2, (h - side) // 2
    return img.crop((left, top, left + side, top + side))


def _framed(art, size):
    """The art in a thin gold frame with round corners, so it reads as an app icon on any background."""
    from PIL import Image, ImageDraw
    scale = 4                                                    # draw big, shrink once: smooth edges
    big = size * scale
    pic = art.resize((big, big), Image.LANCZOS).convert("RGBA")
    radius = max(2, big // 7)
    mask = Image.new("L", (big, big), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, big - 1, big - 1), radius=radius, fill=255)
    out = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    out.paste(pic, (0, 0), mask)
    edge = max(scale, big // 32)
    ImageDraw.Draw(out).rounded_rectangle((0, 0, big - 1, big - 1), radius=radius, outline=GOLD + (255,), width=edge)
    return out.resize((size, size), Image.LANCZOS)


def ensure(data_dir):
    """The logo icon's path, making it the first time. None when the art or Pillow is missing."""
    src = art_path(data_dir)
    folder = Path(data_dir) / "logo"
    ico, png = folder / (NAME + ".ico"), folder / (NAME + ".png")
    if ico.is_file() and png.is_file():
        return str(ico)
    if not src.is_file():
        return None
    with _lock:
        if ico.is_file() and png.is_file():
            return str(ico)
        try:
            from PIL import Image
            with Image.open(src) as im:
                art = _square(im.convert("RGB"))
            folder.mkdir(parents=True, exist_ok=True)
            biggest = _framed(art, 256)
            tmp_ico, tmp_png = ico.with_suffix(".ico.tmp"), png.with_suffix(".png.tmp")
            biggest.save(tmp_ico, format="ICO", sizes=[(s, s) for s in SIZES])
            _framed(art, 512).save(tmp_png, format="PNG")
            os.replace(tmp_ico, ico)
            os.replace(tmp_png, png)
        except Exception:                                        # noqa: BLE001  a logo is never worth failing a start
            return None
    return str(ico)
