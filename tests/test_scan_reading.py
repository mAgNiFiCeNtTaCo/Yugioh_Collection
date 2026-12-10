"""Reading first (added 2026-12-09): the name matcher, the card-text matcher, the decision rules that use
what was read, the angle measure, and whole scans of drawn photos in which the outline finder finds nothing.
Made-up cards only. The drawn-photo tests read real text with RapidOCR and are skipped without it."""
import importlib.util
import sqlite3
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HAVE_FUZZ = importlib.util.find_spec("rapidfuzz") is not None
HAVE_PICS = all(importlib.util.find_spec(m) is not None for m in ("numpy", "cv2", "PIL"))
HAVE_OCR = HAVE_PICS and HAVE_FUZZ and importlib.util.find_spec("rapidocr") is not None

from ygocol.scan import decide, printcode  # noqa: E402

if HAVE_FUZZ:
    from ygocol.scan import names
if HAVE_PICS:
    import cv2
    import numpy as np

    from ygocol.scan import quality

LANTERN, LANTERN_GIRL, POT_G, POT_C, OTHER = 11111111, 22222222, 33333333, 44444444, 55555555
NAMES = [(LANTERN, "Clockwork Lantern"), (LANTERN_GIRL, "Clockwork Lantern Keeper"),
         (POT_G, "Vessel of Graceful Tides"), (POT_C, "Vessel of Grateful Tides"), (OTHER, "Marsh Heron of the Ninth Bell")]
TEXTS = [
    (LANTERN, "When this card is Normal Summoned: You can target 1 Spell in your Graveyard; add that target to your hand."),
    (LANTERN_GIRL, "Cannot be destroyed by battle. Once per turn, during your Standby Phase: You can banish 1 Machine "
                   "monster from your Graveyard; draw 1 card, then shuffle 1 lantern counter from your field into the Deck."),
    (OTHER, "If this card is sent from the field to the Graveyard: You can Special Summon 2 Winged Beast Tokens "
            "in Defense Position. They cannot be Tributed for a Tribute Summon during the turn they arrive."),
]


@unittest.skipUnless(HAVE_FUZZ, "rapidfuzz is not installed")
class Names(unittest.TestCase):
    def setUp(self):
        self.book = names.NameBook(NAMES)

    def test_exact_whatever_the_case_and_signs(self):
        hit = self.book.match("MARSH HERON OF THE NINTH BELL")
        self.assertEqual((hit.card_id, hit.exact, hit.sure), (OTHER, True, True))
        self.assertEqual(self.book.match("marsh-heron of the ninth bell.").card_id, OTHER)

    def test_one_wrong_letter(self):
        hit = self.book.match("MARSH HERQN OF THE NINTH BELL")
        self.assertEqual((hit.card_id, hit.exact), (OTHER, False))
        self.assertGreaterEqual(hit.score, names.SCORE_MIN)

    def test_a_name_that_is_the_start_of_another_name(self):
        self.assertEqual(self.book.match("CLOCKWORK LANTERN").card_id, LANTERN)
        self.assertEqual(self.book.match("CLOCKWORK LANTERN KEEPER").card_id, LANTERN_GIRL)
        self.assertTrue(self.book.match("CLOCKWORK LANTERN").exact)

    def test_two_nearly_equal_names_are_told_apart_only_letter_for_letter(self):
        self.assertEqual(self.book.match("VESSEL OF GRACEFUL TIDES").card_id, POT_G)
        self.assertEqual(self.book.match("VESSEL OF GRATEFUL TIDES").card_id, POT_C)
        hit = self.book.match("VESSEL OF GRAXEFUL TIDES")          # fits both equally: not sure, both offered
        self.assertFalse(hit is not None and hit.sure)
        if hit is not None:
            self.assertEqual(sorted(hit.options), [POT_G, POT_C])

    def test_short_words_and_other_text_name_no_card(self):
        for text in ("", "ATK", "F9", "You can only use this effect once per turn", "LANTERN"):
            hit = self.book.match(text)
            self.assertFalse(hit is not None and hit.sure, text)

    def test_best_of_several_lines(self):
        hit = self.book.best_of(["[MACHINE/EFFECT]", "CLOCKWORK LANTERN KEEPER", "ATK/1200"])
        self.assertEqual(hit.card_id, LANTERN_GIRL)


@unittest.skipUnless(HAVE_FUZZ, "rapidfuzz is not installed")
class CardText(unittest.TestCase):
    def setUp(self):
        self.book = names.TextBook(TEXTS)

    def test_text_names_its_card(self):
        got = self.book.match(["Cannot be destroyed by battle. Once per turn, during your",
                               "Standby Phase: You can banish 1 Machine monster from your",
                               "Graveyard; draw 1 card, then shuffle 1 lantern counter"])
        self.assertIsNotNone(got)
        self.assertEqual(got["card_id"], LANTERN_GIRL)

    def test_a_few_common_words_name_nothing(self):
        self.assertIsNone(self.book.match(["You can target your card"]))
        self.assertIsNone(self.book.match([]))

    def test_two_cards_with_the_same_text_are_not_chosen_between(self):
        twin = names.TextBook(TEXTS + [(POT_G, TEXTS[1][1])])
        self.assertIsNone(twin.match([TEXTS[1][1]]))


class FakeRef:
    """Card 1 has one set code in two rarities, card 2 one set code, card 3 two set codes."""
    NAMES = {1: "Clockwork Lantern", 2: "Marsh Heron of the Ninth Bell", 3: "Vessel of Graceful Tides"}
    PRINTS = {1: [{"printing_id": 11, "set_code": "GLVI-EN003", "rarity": "Ultra Rare", "tcg_date": "2026-01-01"},
                  {"printing_id": 12, "set_code": "GLVI-EN003", "rarity": "Starlight Rare", "tcg_date": "2026-01-01"}],
              2: [{"printing_id": 21, "set_code": "BETB-EN048", "rarity": "Ultra Rare", "tcg_date": "2026-01-01"}],
              3: [{"printing_id": 31, "set_code": "MAMS-EN052", "rarity": "Rare", "tcg_date": "2026-01-01"},
                  {"printing_id": 32, "set_code": "RA01-EN052", "rarity": "Rare", "tcg_date": "2023-01-01"}]}

    def printings(self, card_id):
        return self.PRINTS.get(card_id, [])

    def codes_of(self, card_id):
        out = []
        for p in self.printings(card_id):
            if p["set_code"] not in out:
                out.append(p["set_code"])
        return out

    def codebook(self):
        return printcode.CodeBook((p["set_code"], cid) for cid, ps in self.PRINTS.items() for p in ps)

    def card_name(self, card_id):
        return self.NAMES.get(card_id, "")

    def image_of(self, card_id):
        return card_id * 100

    def card_of_passcode(self, digits):
        return {"00000001": 1, "00000002": 2, "00000003": 3}.get(digits)


def cand(card_id, score):
    return {"card_id": card_id, "image_id": card_id * 100, "name": FakeRef.NAMES[card_id], "score": score}


def said(card_id, exact=True, source="name"):
    return {"card_id": card_id, "exact": exact, "source": source}


class DecisionsWithReading(unittest.TestCase):
    ref = FakeRef()

    def test_printed_name_alone_names_the_card_but_is_never_confident(self):
        out = decide.decide([], [], (None, False), [], self.ref, reading=said(2))
        self.assertEqual(out["best"]["card_id"], 2)
        self.assertFalse(out["best"]["confident"])
        self.assertIn("printed name", out["best"]["why"])
        self.assertIsNone(out["set_code"]["text"])
        self.assertEqual(out["printing_ids"], [21])

    def test_set_code_and_printed_name_agree_without_any_picture(self):
        out = decide.decide([], ["BETB-EN048"], (None, False), [], self.ref, reading=said(2))
        self.assertEqual((out["best"]["card_id"], out["best"]["confident"]), (2, True))
        self.assertEqual(out["best"]["why"], "set code and printed name agree")
        self.assertEqual(out["set_code"]["text"], "BETB-EN048")

    def test_set_code_and_passcode_agree_when_the_picture_is_useless(self):
        out = decide.decide([cand(3, 0.31)], ["BETB-EN048"], ("00000002", True), [], self.ref)
        self.assertEqual((out["best"]["card_id"], out["best"]["confident"]), (2, True))
        self.assertEqual(out["best"]["why"], "set code and passcode agree")

    def test_a_strong_picture_of_another_card_is_shown_beside_the_printed_name(self):
        out = decide.decide([cand(3, 0.93)], [], (None, False), [], self.ref, reading=said(2))
        self.assertFalse(out["best"]["confident"])
        self.assertIn("Pick the right one", out["best"]["why"])
        self.assertEqual({c["card_id"] for c in out["candidates"][:2]}, {2, 3})

    def test_a_misread_of_the_cards_only_set_code_is_put_right_but_a_far_one_is_not(self):
        for raw in ("GINF-EN003", "GLV1EN003"):
            out = decide.decide([], [raw], (None, False), [], self.ref, reading=said(1))
            self.assertEqual(out["set_code"]["text"], "GLVI-EN003", raw)
            self.assertEqual(out["best"]["card_id"], 1)
        out = decide.decide([], ["GINF-EN004"], (None, False), [], self.ref, reading=said(1))
        self.assertIsNone(out["set_code"]["text"])                 # another number: not this card's code
        self.assertFalse(out["best"]["confident"])

    def test_a_near_code_of_a_named_card_is_not_shown_as_an_unknown_set(self):
        out = decide.decide([], ["GLXX-EN003"], (None, False), [], self.ref, reading=said(3))
        self.assertNotEqual(out["set_code"]["text"], "GLVI-EN003")  # that code belongs to card 1
        self.assertFalse(out["best"]["confident"])

    def test_digits_that_are_no_cards_number_are_not_shown(self):
        out = decide.decide([], [], ("97482690", False), [], self.ref, reading=said(2))
        self.assertIsNone(out["passcode"])
        self.assertEqual(out["best"]["card_id"], 2)

    def test_whole_face_foil_needs_a_stronger_picture(self):
        plain = decide.decide([cand(2, 0.70)], [], (None, False), [], self.ref, foil=0.0)
        shiny = decide.decide([cand(2, 0.70)], [], (None, False), [], self.ref, foil=1.0)
        self.assertEqual(plain["best"]["card_id"], 2)
        self.assertIsNone(shiny["best"]["card_id"])
        self.assertFalse(plain["best"]["confident"])

    def test_the_word_edition_alone(self):
        self.assertEqual(printcode.edition_word(["79791695 1t Edition"]), "mixed")
        self.assertEqual(printcode.edition_word(["Edition"]), "mixed")
        self.assertEqual(printcode.edition_word(["LIMITED EDITION"]), "some")
        self.assertEqual(printcode.edition_word(["1Edit1on"]), "some")
        self.assertIsNone(printcode.edition_word(["09762295", "©2020 Studio Dice"]))


@unittest.skipUnless(HAVE_PICS, "numpy or OpenCV is not installed")
class AngleMeasure(unittest.TestCase):
    """The angle tip comes from the card's own shape, never from the photo's border."""
    size = (3024, 4032)

    def card(self):
        img = np.full((612, 420, 3), 140, np.uint8)
        cv2.putText(img, "MADE UP", (30, 60), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (10, 10, 10), 3)
        for y in range(100, 600, 14):
            cv2.line(img, (30, y), (390, y), (int(y) % 200, 30, 200 - int(y) % 200), 3)
        return img

    def test_a_straight_card_keeps_its_shape_wherever_it_is(self):
        for dx, dy in ((200, 200), (1500, 100), (900, 1900)):
            quad = np.array([[dx, dy], [dx + 1000, dy], [dx + 1000, dy + 1458], [dx, dy + 1458]], np.float32)
            shape = quality.shape_of(quad, self.size)
            self.assertGreater(shape["side_ratio"], 0.98)
            self.assertAlmostEqual(shape["aspect"], 1000 / 1458, places=2)
            self.assertNotIn("angle", quality.check(self.card(), quad, self.size)["problems"])

    def test_a_turned_card_is_still_straight_on(self):
        c, s = np.cos(np.radians(30)), np.sin(np.radians(30))
        base = np.array([[-500, -729], [500, -729], [500, 729], [-500, 729]], np.float32)
        quad = base @ np.array([[c, s], [-s, c]], np.float32) + np.array([1500, 2000], np.float32)
        self.assertGreater(quality.shape_of(quad, self.size)["side_ratio"], 0.98)
        self.assertNotIn("angle", quality.check(self.card(), quad, self.size)["problems"])

    def test_a_leaning_card_gets_the_tip(self):
        quad = np.array([[600, 500], [2400, 700], [2400, 3000], [600, 3500]], np.float32)
        self.assertLess(quality.shape_of(quad, self.size)["side_ratio"], 0.85)
        self.assertIn("angle", quality.check(self.card(), quad, self.size)["problems"])

    def test_an_outline_on_the_photo_border_says_nothing_about_the_angle(self):
        # the owner's first real photos: the card filled the frame, the "outline" was partly the photo's own edge
        quad = np.array([[0, 0], [3023, 310], [3023, 4031], [0, 3600]], np.float32)
        self.assertIsNone(quality.shape_of(quad, self.size))
        self.assertNotIn("angle", quality.check(self.card(), quad, self.size)["problems"])
        self.assertIsNotNone(quality.shape_of(quad))               # without the photo's size the shape is measured
        outside = np.array([[-80, -90], [3100, -90], [3100, 4100], [-80, 4100]], np.float32)
        self.assertIsNone(quality.shape_of(outside, self.size))

    def test_a_shape_measured_another_way_is_used_as_given(self):
        quad = np.array([[0, 0], [3023, 0], [3023, 4031], [0, 4031]], np.float32)
        lean = quality.check(self.card(), quad, None, {"side_ratio": 0.6, "aspect": 0.69})
        self.assertIn("angle", lean["problems"])
        self.assertNotIn("angle", quality.check(self.card(), quad, None, "unknown")["problems"])


CARD = {"card_id": 12345678, "name": "Clockwork Lantern Keeper", "frame": "effect", "is_pendulum": 0,
        "card_text": "Cannot be destroyed by battle. Once per turn, during your Standby Phase: You can banish 1 Machine "
                     "monster from your Graveyard; draw 1 card, then shuffle 1 lantern counter from your field into the "
                     "Deck. You can only use this effect of Clockwork Lantern Keeper once per turn."}
CODE = "TEST-EN001"


def card_data():
    """The app's own tables in memory, holding three made-up cards."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript((ROOT / "ygocol" / "schema.sql").read_text(encoding="utf-8"))
    rows = [(CARD["card_id"], CARD["name"], CARD["card_text"], CODE)] + \
           [(cid, name, dict(TEXTS).get(cid, ""), f"TEST-EN{n:03d}") for n, (cid, name) in enumerate(NAMES[3:], 2)]
    for cid, name, text, code in rows:
        conn.execute("INSERT INTO cards (card_id, name, kind, frame, is_pendulum, card_text, updated_at) "
                     "VALUES (?, ?, 'Monster', 'effect', 0, ?, '2026-12-09')", (cid, name, text))
        conn.execute("INSERT INTO artworks (image_id, card_id) VALUES (?, ?)", (cid, cid))
        conn.execute("INSERT INTO printings (card_id, set_code, rarity, region, source) VALUES (?, ?, 'Common', 'EN', 'manual')",
                     (cid, code))
    conn.commit()
    return conn


class NoPictures:
    """A picture index with nothing in it: these tests are about the reading."""

    def __len__(self):
        return 0


if HAVE_PICS:
    from ygocol.scan import ocr
    from ygocol.scan.pipeline import READ_NOTE, Pipeline

    class ReadingPipeline(Pipeline):
        def load(self):
            self.index = NoPictures()


def line(text, x, y, width, height=40):
    return {"text": text, "score": 0.9, "box": [[x, y], [x + width, y], [x + width, y + height], [x, y + height]]}


@unittest.skipUnless(HAVE_PICS and HAVE_FUZZ, "numpy, OpenCV or rapidfuzz is not installed")
class TextOnlyResult(unittest.TestCase):
    """No outline in the photo. What the scan answers depends on the text alone (the reader is a stand-in)."""

    def setUp(self):
        self.conn = card_data()
        self.addCleanup(self.conn.close)
        self.pipe = ReadingPipeline()
        self.plain = np.full((2016, 1512, 3), 120, np.uint8)       # nothing to outline
        self._real = ocr.photo_lines
        self.addCleanup(lambda: setattr(ocr, "photo_lines", self._real))

    def scan(self, lines):
        ocr.photo_lines = lambda image, long_side=1600: (lines, "stand-in")
        return self.pipe.scan(self.plain, self.conn, debug=True)

    def test_no_outline_and_no_text_is_no_card_found(self):
        out = self.scan([])
        self.assertEqual(out["cards"], [])
        self.assertEqual(out["message"], quality.TIPS["none"])

    def test_a_read_name_gives_one_card_that_is_not_confident(self):
        out = self.scan([line("CLOCKWORK LANTERN KEEPER", 120, 130, 900, 90)])
        self.assertEqual(len(out["cards"]), 1)
        card = out["cards"][0]
        self.assertEqual(card["best"]["card_id"], CARD["card_id"])
        self.assertFalse(card["best"]["confident"])
        self.assertIsNone(card["set_code"]["text"])
        self.assertEqual(len(card["corners"]), 4)
        self.assertEqual(card["candidates"][0]["card_id"], CARD["card_id"])
        self.assertEqual(out["debug"]["route"], "text")
        for x, y in card["corners"]:
            self.assertTrue(0 <= x < 1512 and 0 <= y < 2016)

    def test_text_that_names_no_card_still_is_not_no_card_found(self):
        out = self.scan([line("If this card is sent from somewhere to somewhere else entirely", 100, 1500, 1200),
                         line("ATK/1200 DEF/1000", 800, 1800, 500)])
        self.assertEqual(len(out["cards"]), 1)
        self.assertIsNone(out["cards"][0]["best"]["card_id"])
        self.assertFalse(out["cards"][0]["best"]["confident"])
        self.assertNotEqual(out["message"], quality.TIPS["none"])

    def test_the_note_says_the_edge_was_not_found(self):
        self.assertIn("edge was not found", READ_NOTE)
        self.assertNotIn("—", READ_NOTE)


@unittest.skipUnless(HAVE_OCR, "RapidOCR, rapidfuzz, numpy, OpenCV or Pillow is not installed")
class DrawnPhotos(unittest.TestCase):
    """Whole scans of drawn photos of a made-up card, read with the real reader."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT / "tools"))
        import make_test_photos as mk
        cls.mk = mk
        rng = np.random.default_rng(7)
        art = np.zeros((624, 624, 3), np.uint8)
        art[:] = (150, 90, 60)
        for _ in range(40):
            cv2.circle(art, (int(rng.integers(0, 624)), int(rng.integers(0, 624))), int(rng.integers(10, 70)),
                       tuple(int(v) for v in rng.integers(0, 255, 3)), -1)
        cls.flat = mk.compose_card(art, CARD, CODE, "1st Edition", "new", rng)
        cls.conn = card_data()
        cls.pipe = ReadingPipeline()

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()

    def test_a_card_that_fills_the_frame(self):
        photo, _quad = self.mk.make_filling(self.flat)
        out = self.pipe.scan(photo, self.conn, debug=True)
        self.assertEqual(len(out["cards"]), 1, out["message"])
        card = out["cards"][0]
        self.assertEqual(card["best"]["card_id"], CARD["card_id"])
        self.assertEqual(card["set_code"]["text"], CODE)
        self.assertNotIn("angle", card["debug"]["problems"])
        self.assertNotIn(quality.TIPS["angle"], out["quality"]["tips"])
        self.assertNotEqual(card["edition"]["value"], "Unlimited")

    def test_a_sparkling_card_in_a_clear_holder_on_a_busy_desk(self):
        photo, quad = self.mk.make_holder(self.flat, np.random.default_rng(11))
        out = self.pipe.scan(photo, self.conn, debug=True)
        self.assertGreaterEqual(len(out["cards"]), 1, out["message"])
        card = out["cards"][0]
        self.assertEqual(card["best"]["card_id"], CARD["card_id"])
        self.assertIn(card["set_code"]["text"], (CODE, None))       # right or left open, never another code
        self.assertNotIn("glare", card["debug"]["problems"])        # sparkle is not glare
        self.assertNotIn("angle", card["debug"]["problems"])        # the holder's edge is not the card's shape
        self.assertNotEqual(card["edition"]["value"], "Unlimited")
        got = np.asarray(card["corners"], np.float32)
        self.assertLess(float(np.abs(got.mean(axis=0) - quad.mean(axis=0)).max()), 0.12 * 1512)


if __name__ == "__main__":
    unittest.main()
