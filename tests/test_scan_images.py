"""Photo intake, the card finder, the warp and the quality tips, on pictures drawn by code.
Skipped as a whole when the picture packages are not installed."""
import importlib.util
import io
import unittest

HAVE = all(importlib.util.find_spec(m) is not None for m in ("numpy", "cv2", "PIL"))
HAVE_HEIF = HAVE and importlib.util.find_spec("pillow_heif") is not None

if HAVE:
    import cv2
    import numpy as np
    from PIL import Image

    from ygocol.scan import detect, intake, quality


def drawn_card(w=420, h=612):
    """A made-up card face: dark border, coloured frame, a picture box of blobs, a text box, a name."""
    rng = np.random.default_rng(3)
    card = np.zeros((h, w, 3), np.uint8)
    card[:] = (25, 25, 25)
    cv2.rectangle(card, (8, 8), (w - 9, h - 9), (60, 120, 200), -1)
    art = np.zeros((int(0.524 * h), int(0.764 * w), 3), np.uint8)
    art[:] = (150, 90, 60)
    for _ in range(25):
        cv2.circle(art, (int(rng.integers(0, art.shape[1])), int(rng.integers(0, art.shape[0]))), int(rng.integers(8, 40)),
                   tuple(int(v) for v in rng.integers(0, 255, 3)), -1)
    y0, x0 = int(0.181 * h), int(0.118 * w)
    card[y0:y0 + art.shape[0], x0:x0 + art.shape[1]] = art
    cv2.rectangle(card, (int(0.065 * w), int(0.765 * h)), (int(0.935 * w), int(0.945 * h)), (200, 225, 235), -1)
    for i in range(5):
        cv2.line(card, (int(0.09 * w), int((0.79 + 0.028 * i) * h)), (int(0.88 * w), int((0.79 + 0.028 * i) * h)), (60, 60, 60), 2)
    cv2.putText(card, "MADE UP CARD", (int(0.08 * w), int(0.085 * h)), cv2.FONT_HERSHEY_SIMPLEX, w / 520, (15, 15, 15), 2, cv2.LINE_AA)
    cv2.circle(card, (int(0.15 * w), int(0.74 * h)), int(0.02 * w), (0, 0, 255), -1)      # a mark near the art's bottom-left
    return card


def photo_with(cards, size=(1200, 1600), colour=(70, 95, 80)):
    """cards: [(centre_x, centre_y, width_px, degrees)]. Returns (photo, [true corners])."""
    w, h = size
    photo = np.zeros((h, w, 3), np.uint8)
    photo[:] = colour
    photo = np.clip(photo + np.random.default_rng(1).normal(0, 3, photo.shape), 0, 255).astype(np.uint8)
    flat = drawn_card(840, 1224)
    quads = []
    for cx, cy, width, deg in cards:
        s = width / flat.shape[1]
        m = cv2.getRotationMatrix2D((flat.shape[1] / 2, flat.shape[0] / 2), -deg, s)
        m[:, 2] += (cx - flat.shape[1] / 2, cy - flat.shape[0] / 2)
        warped = cv2.warpAffine(flat, m, (w, h), flags=cv2.INTER_AREA)
        mask = cv2.warpAffine(np.full(flat.shape[:2], 255, np.uint8), m, (w, h))
        photo[mask > 127] = warped[mask > 127]
        src = np.array([[0, 0], [flat.shape[1], 0], [flat.shape[1], flat.shape[0]], [0, flat.shape[0]]], np.float32)
        quads.append(cv2.transform(src.reshape(-1, 1, 2), m).reshape(4, 2))
    return photo, quads


def encode(img, fmt, **kw):
    buf = io.BytesIO()
    img.save(buf, fmt, **kw)
    return buf.getvalue()


@unittest.skipUnless(HAVE, "numpy, OpenCV or Pillow is not installed")
class Intake(unittest.TestCase):
    def picture(self, size=(400, 300)):
        img = Image.new("RGB", size, (200, 30, 30))
        img.paste((30, 30, 200), (0, 0, size[0] // 2, size[1] // 2))        # blue block top-left
        return img

    def test_sniffs_bytes_not_names(self):
        self.assertEqual(intake.sniff(encode(self.picture(), "JPEG")), "jpeg")
        self.assertEqual(intake.sniff(encode(self.picture(), "PNG")), "png")
        self.assertIsNone(intake.sniff(b"GIF89a" + b"\0" * 40))
        self.assertIsNone(intake.sniff(b"<html>not a photo</html>"))

    def test_jpeg_and_png_load_as_rgb(self):
        for fmt in ("JPEG", "PNG"):
            img = intake.load(encode(self.picture(), fmt))
            self.assertEqual((img.mode, img.size), ("RGB", (400, 300)))
        rgba = self.picture().convert("RGBA")
        self.assertEqual(intake.load(encode(rgba, "PNG")).mode, "RGB")

    @unittest.skipUnless(HAVE_HEIF, "pillow-heif is not installed")
    def test_heic_loads(self):
        import pillow_heif
        pillow_heif.register_heif_opener()
        data = encode(self.picture(), "HEIF", quality=90)
        self.assertEqual(intake.sniff(data), "heic")
        img = intake.load(data)
        self.assertEqual((img.mode, img.size), ("RGB", (400, 300)))
        r, g, b = img.getpixel((300, 200))
        self.assertGreater(r, 150)

    def test_clear_errors(self):
        for data, status in ((b"", 400), (b"hello there, not a picture at all", 415),
                             (encode(self.picture((120, 90)), "JPEG"), 400), (b"\xff\xd8\xff" + b"junk" * 50, 415)):
            with self.assertRaises(intake.IntakeError) as caught:
                intake.load(data)
            self.assertEqual(caught.exception.status, status)
            self.assertTrue(caught.exception.message)

    def test_exif_turn_is_applied_and_gps_is_gone_from_the_stored_file(self):
        import tempfile
        img = self.picture()
        exif = Image.Exif()
        exif[0x0112] = 6                                    # "turn 90 degrees clockwise to view"
        exif[0x010F] = "PhoneMaker"
        gps = exif.get_ifd(0x8825)
        gps[1], gps[2] = "N", (41.0, 30.0, 0.0)
        gps[3], gps[4] = "W", (87.0, 30.0, 0.0)
        data = encode(img, "JPEG", exif=exif.tobytes())
        self.assertTrue(Image.open(io.BytesIO(data)).getexif().get_ifd(0x8825))      # the test photo really has GPS
        upright = intake.load(data)
        self.assertEqual(upright.size, (300, 400))
        r, g, b = upright.getpixel((290, 10))               # the blue block moved to the top-right
        self.assertGreater(b, 150)
        with tempfile.TemporaryDirectory() as folder:
            name = intake.store(upright, folder)
            self.assertTrue(intake.valid_photo_name(name))
            with open(f"{folder}/{name}", "rb") as fh:
                raw = fh.read()
            saved = Image.open(io.BytesIO(raw))
            self.assertEqual(saved.size, (300, 400))
            self.assertEqual(len(saved.getexif()), 0)
            self.assertFalse(saved.getexif().get_ifd(0x8825))
            self.assertNotIn(b"Exif", raw)
            self.assertNotIn(b"PhoneMaker", raw)
        for bad in ("../x.jpg", "a.jpg", "0" * 32 + ".png", "0" * 32 + ".jpg/..", ""):
            self.assertFalse(intake.valid_photo_name(bad))


@unittest.skipUnless(HAVE, "numpy, OpenCV or Pillow is not installed")
class Finder(unittest.TestCase):
    def test_corner_order(self):
        pts = [[300, 400], [100, 100], [300, 100], [100, 400]]
        got = detect.order_corners(pts).tolist()
        self.assertEqual(got, [[100, 100], [300, 100], [300, 400], [100, 400]])
        side = detect.portrait_corners([[0, 0], [400, 0], [400, 200], [0, 200]])      # a card lying on its side
        w = np.linalg.norm(side[1] - side[0])
        h = np.linalg.norm(side[3] - side[0])
        self.assertLess(w, h)

    def test_one_card_is_found_and_straightened(self):
        photo, quads = photo_with([(600, 800, 620, 8)])
        found = detect.find_cards(photo)
        self.assertEqual(len(found), 1)
        want = detect.order_corners(quads[0])
        got = detect.order_corners(found[0]["quad"])
        self.assertLess(float(np.abs(want - got).max()), 12.0)
        flat = detect.warp(photo, found[0]["quad"])
        self.assertEqual(flat.shape[:2], (detect.SMALL_H, detect.SMALL_W))
        b, g, r = flat[int(0.74 * detect.SMALL_H), int(0.15 * detect.SMALL_W)]
        self.assertTrue(r > 180 and g < 90 and b < 90, "the red mark is where it belongs")
        turned = detect.warp(photo, found[0]["quad"], flip=True)
        b, g, r = turned[int(0.26 * detect.SMALL_H), int(0.85 * detect.SMALL_W)]
        self.assertTrue(r > 180 and g < 90 and b < 90)
        self.assertEqual(detect.large_size(found[0]["quad"])[0], round(detect.card_width_px(found[0]["quad"])))

    def test_corners_map_back_to_a_big_photo(self):
        photo, quads = photo_with([(1500, 2000, 1500, -5)], size=(3000, 4000))
        found = detect.find_cards(photo)
        self.assertEqual(len(found), 1)
        self.assertLess(float(np.abs(detect.order_corners(quads[0]) - detect.order_corners(found[0]["quad"])).max()), 25.0)
        self.assertEqual(detect.large_size(found[0]["quad"])[0], detect.LARGE_W)

    def test_several_cards_in_reading_order(self):
        spots = [(250 + 350 * (i % 3), 280 + 500 * (i // 3), 280, (-4, 3, 0, 5, -2, 1, 0, 2, -3)[i]) for i in range(9)]
        photo, quads = photo_with(spots)
        found = detect.find_cards(photo)
        self.assertEqual(len(found), 9)
        for card, quad in zip(found, quads):
            self.assertLess(float(np.linalg.norm(card["quad"].mean(axis=0) - quad.mean(axis=0))), 15.0)

    def test_nothing_found_on_an_empty_table(self):
        photo, _ = photo_with([])
        self.assertEqual(detect.find_cards(photo), [])
        self.assertEqual(quality.none_found()["tips"], [])          # said once, as the result's message


@unittest.skipUnless(HAVE, "numpy, OpenCV or Pillow is not installed")
class QualityTips(unittest.TestCase):
    square = [[100, 100], [900, 100], [900, 1266], [100, 1266]]

    def test_good_card_has_no_tip(self):
        q = quality.check(drawn_card(), self.square)
        self.assertTrue(q["ok"], q)
        self.assertEqual(q["tips"], [])

    def test_blurry(self):
        q = quality.check(cv2.GaussianBlur(drawn_card(), (0, 0), 6), self.square)
        self.assertEqual(q["problems"], ["blur"])
        self.assertIn("hold still", q["tips"][0])

    def test_a_sharp_but_dark_photo_is_not_also_called_blurry(self):
        numbers = {"glare_code": 0.0, "glare_art": 0.0}
        self.assertEqual(quality.problems(dict(numbers, sharpness=150.0, brightness=40.0)), ["dark"])
        self.assertEqual(quality.problems(dict(numbers, sharpness=300.0, brightness=160.0)), ["blur"])
        self.assertEqual(quality.problems(dict(numbers, sharpness=30.0, brightness=40.0)), ["blur", "dark"])
        self.assertEqual(quality.problems(dict(numbers, sharpness=1200.0, brightness=160.0)), [])

    def test_dark(self):
        q = quality.check((drawn_card() * 0.15).astype(np.uint8), self.square)
        self.assertIn("dark", q["problems"])
        self.assertIn("more light", " ".join(q["tips"]))

    def test_glare_on_the_code_strip(self):
        card = drawn_card()
        cv2.ellipse(card, (300, 448), (110, 30), 0, 0, 360, (255, 255, 255), -1)
        q = quality.check(card, self.square)
        self.assertEqual(q["problems"], ["glare"])
        self.assertIn("toploader", q["tips"][0])

    def test_foil_sparkle_is_not_glare(self):
        card = drawn_card()
        dots = np.random.default_rng(5).random(card.shape[:2]) > 0.97
        card[dots] = 255
        q = quality.check(card, self.square)
        self.assertNotIn("glare", q["problems"])
        self.assertLess(q["glare"], 0.01)

    def test_angle_and_small(self):
        slanted = np.array([[100, 100], [900, 160], [900, 1100], [100, 1266]], np.float32)
        self.assertIn("angle", quality.check(drawn_card(), slanted)["problems"])
        tiny = np.array([[0, 0], [300, 0], [300, 437], [0, 437]], np.float32)
        q = quality.check(drawn_card(), tiny)
        self.assertEqual(q["problems"], ["small"])
        self.assertIn("closer", q["tips"][0])

    def test_photo_level_summary(self):
        good = quality.check(drawn_card(), self.square)
        dark = quality.check((drawn_card() * 0.15).astype(np.uint8), self.square)
        both = quality.combine([good, dark])
        self.assertFalse(both["ok"])
        self.assertEqual(both["tips"], dark["tips"])
        self.assertEqual(both["brightness"], dark["brightness"])


if __name__ == "__main__":
    unittest.main()
