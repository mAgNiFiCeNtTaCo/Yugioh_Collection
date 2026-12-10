"""The 'taken very close' advice (ygocol/scan/quality.py): when it is given, and that it never counts as a
problem of the photo (so it cannot lower `ok` or the confidence)."""
from __future__ import annotations

import unittest

import numpy as np

from ygocol.scan import detect, quality

PHOTO = (3024, 4032)                      # an upright 12-megapixel phone photo


def card(width_share: float, photo=PHOTO, dx: float = 0.0, dy: float = 0.0):
    """Corners of an upright card in the middle of the photo, this share of the photo's width."""
    w = photo[0] * width_share
    h = w / detect.CARD_ASPECT
    x0, y0 = (photo[0] - w) / 2 + dx, (photo[1] - h) / 2 + dy
    return np.array([[x0, y0], [x0 + w, y0], [x0 + w, y0 + h], [x0, y0 + h]], np.float32)


def drawn_card():
    """A straightened made-up card with sharp print, bright enough: no problem of its own."""
    rng = np.random.default_rng(5)
    img = np.full((detect.SMALL_H, detect.SMALL_W, 3), 150, np.uint8)
    img[rng.random((detect.SMALL_H, detect.SMALL_W)) < 0.3] = (30, 30, 30)
    return img


class TooCloseTests(unittest.TestCase):
    def test_half_the_picture_is_fine_and_most_of_it_is_too_close(self):
        for share in (0.30, 0.50, 0.60, 0.70):
            self.assertFalse(quality.too_close(card(share), PHOTO), share)
        for share in (0.80, 0.85, 0.90, 0.97):
            self.assertTrue(quality.too_close(card(share), PHOTO), share)

    def test_the_owners_first_photos(self):
        """Shares of the photo's width and height the cards took in the 13 photos of 2026-12-09."""
        spans = [(0.732, 0.825, False), (0.878, 0.961, True), (0.886, 0.949, True), (0.528, 0.564, False),
                 (0.800, 0.870, True), (0.840, 0.933, True), (0.808, 0.864, True), (0.883, 0.957, True),
                 (0.846, 0.919, True), (0.904, 0.957, True), (0.834, 0.940, True), (0.819, 0.908, True)]
        for xs, ys, want in spans:
            w, h = PHOTO[0] * xs, PHOTO[1] * ys
            x0, y0 = (PHOTO[0] - w) / 2, (PHOTO[1] - h) / 2
            quad = [[x0, y0], [x0 + w, y0], [x0 + w, y0 + h], [x0, y0 + h]]
            self.assertEqual(quality.too_close(quad, PHOTO), want, (xs, ys))

    def test_a_sideways_photo_is_judged_by_its_height(self):
        wide = (4032, 3024)
        self.assertTrue(quality.too_close(card(0.48, wide), wide))       # the card fills the height
        self.assertFalse(quality.too_close(card(0.30, wide), wide))

    def test_an_outline_on_the_border(self):
        self.assertTrue(quality.too_close(card(0.70, dx=-460), PHOTO))   # big and cut off by the photo's edge
        self.assertFalse(quality.too_close(card(0.30, dx=-1060), PHOTO))  # a small card at the edge is not close

    def test_corners_from_text_outside_the_photo(self):
        quad = card(0.75)
        quad[:, 1] -= 700                                                 # the top edge lies above the photo
        self.assertTrue(quality.too_close(quad, PHOTO))
        self.assertTrue(quality.too_close(quad, None))                    # seen even without the photo's size
        self.assertFalse(quality.too_close(card(0.90), None))             # nothing can be said without it

    def test_it_is_advice_and_never_a_problem(self):
        small = drawn_card()
        far = quality.check(small, card(0.50), PHOTO)
        near = quality.check(small, card(0.90), PHOTO)
        self.assertEqual(far["problems"], [])
        self.assertTrue(far["ok"])
        self.assertEqual((far["tips"], far["advice"]), ([], []))
        self.assertEqual(near["problems"], [])                            # decide.py sees no problem
        self.assertTrue(near["ok"])
        self.assertEqual(near["advice"], ["close"])
        self.assertEqual(near["tips"], [quality.ADVICE["close"]])
        self.assertIn("further back", near["tips"][0])
        self.assertIn("half the picture", near["tips"][0])
        for key in ("sharpness", "brightness", "glare"):
            self.assertEqual(far[key], near[key])

    def test_it_comes_after_the_real_tips_and_once_per_photo(self):
        dark = (drawn_card() * 0.2).astype(np.uint8)
        one = quality.check(dark, card(0.90), PHOTO)
        self.assertIn("dark", one["problems"])
        self.assertFalse(one["ok"])
        self.assertEqual(one["tips"][-1], quality.ADVICE["close"])
        self.assertEqual(len(one["tips"]), len(one["problems"]) + 1)
        both = quality.combine([one, quality.check(drawn_card(), card(0.90), PHOTO)])
        self.assertEqual(both["tips"].count(quality.ADVICE["close"]), 1)
        self.assertEqual(both["tips"][-1], quality.ADVICE["close"])
        self.assertNotIn("close", both["problems"])
        fine = quality.combine([quality.check(drawn_card(), card(0.90), PHOTO)])
        self.assertTrue(fine["ok"])
        self.assertEqual(fine["tips"], [quality.ADVICE["close"]])
        self.assertEqual(quality.combine([quality.check(drawn_card(), card(0.5), PHOTO)])["tips"], [])


if __name__ == "__main__":
    unittest.main()
