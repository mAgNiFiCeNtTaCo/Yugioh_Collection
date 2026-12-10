"""Draw the app's icon: assets/app.ico (16 to 256 pixels) and assets/app.png (512 pixels).

    .venv\\Scripts\\python.exe tools\\make_icon.py [--out DIR]

The picture is this project's own drawing: an upright card with a gold edge, a dark blue face and a gold
four-point star. Nothing is copied from a card, a card back or a logo. Needs Pillow.
"""
import argparse
import math
import os

from PIL import Image, ImageChops, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SIZES = [16, 20, 24, 32, 40, 48, 64, 128, 256]
GOLD_TOP, GOLD_BOTTOM = (246, 214, 120), (176, 122, 34)
FACE_TOP, FACE_BOTTOM = (38, 50, 104), (14, 18, 44)
STAR_TOP, STAR_BOTTOM = (255, 236, 170), (226, 170, 60)


def blend(size, top, bottom):
    """A square picture going from one colour at the top to another at the bottom."""
    column = Image.new("RGB", (1, size))
    for y in range(size):
        t = y / max(1, size - 1)
        column.putpixel((0, y), tuple(round(top[i] + (bottom[i] - top[i]) * t) for i in range(3)))
    return column.resize((size, size))


def star_points(cx, cy, long_arm, short_arm):
    """A four-point star: long arms up, down, left and right, pinched in between."""
    points = []
    for i in range(8):
        radius = long_arm if i % 2 == 0 else short_arm
        angle = math.radians(i * 45 - 90)
        points.append((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
    return points


def draw(size):
    """The icon at one size. Small sizes get a thicker edge and a bigger star so they stay readable."""
    big = 8 if size <= 64 else 4
    s = size * big
    small = size <= 24
    card_h = s * 0.94
    card_w = card_h * (0.76 if small else 0.72)
    left, top = (s - card_w) / 2, (s - card_h) / 2
    edge = s * (0.105 if small else 0.07)
    corner = s * (0.13 if small else 0.10)

    def mask(box, radius):
        m = Image.new("L", (s, s), 0)
        ImageDraw.Draw(m).rounded_rectangle(box, radius=radius, fill=255)
        return m

    outer = (left, top, left + card_w, top + card_h)
    inner = (left + edge, top + edge, left + card_w - edge, top + card_h - edge)
    picture = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    picture.paste(blend(s, GOLD_TOP, GOLD_BOTTOM), (0, 0), mask(outer, corner))
    picture.paste(blend(s, FACE_TOP, FACE_BOTTOM), (0, 0), mask(inner, max(1, corner - edge)))

    star = Image.new("L", (s, s), 0)
    reach = (card_w - 2 * edge) * (0.46 if small else 0.40)
    ImageDraw.Draw(star).polygon(star_points(s / 2, s / 2, reach, reach * (0.34 if small else 0.28)), fill=255)
    if not small:                                   # a thin gold ring round the star, only where it can be seen
        ring = Image.new("L", (s, s), 0)
        d = ImageDraw.Draw(ring)
        r_out, r_in = reach * 0.66, reach * 0.66 - s * 0.018
        d.ellipse((s / 2 - r_out, s / 2 - r_out, s / 2 + r_out, s / 2 + r_out), fill=150)
        d.ellipse((s / 2 - r_in, s / 2 - r_in, s / 2 + r_in, s / 2 + r_in), fill=0)
        star = ImageChops.lighter(star, ring)
    picture.paste(blend(s, STAR_TOP, STAR_BOTTOM), (0, 0), star)
    return picture.resize((size, size), Image.LANCZOS)


def make(out_dir):
    os.makedirs(out_dir, exist_ok=True)
    pictures = [draw(size) for size in SIZES]
    ico = os.path.join(out_dir, "app.ico")
    pictures[-1].save(ico, format="ICO", sizes=[(n, n) for n in SIZES], append_images=pictures[:-1])
    png = os.path.join(out_dir, "app.png")
    draw(512).save(png, format="PNG")
    return ico, png


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Draw the app icon.")
    parser.add_argument("--out", default=os.path.join(ROOT, "assets"))
    for path in make(parser.parse_args().out):
        print("wrote", path)
