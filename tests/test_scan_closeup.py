"""Close-up of the set code: closeup.read_code (with a fake reader) and POST /api/scan/{id}/code-photo.
No model, no network, a temp data folder."""
import json
import unittest
from unittest import mock

from test_scan_worker import HAVE_PIL, Base, Ctx, fake_result, jpeg

from ygocol import api_scan, db
from ygocol.scan import closeup, ocr

ALBION = ["RA05-EN037", "MP24-EN082", "MZMU-EN101", "CYAC-EN035"]


def reads(*texts):
    """A fake whole-photo reader that 'reads' these lines."""
    return mock.patch.object(ocr, "photo_lines", lambda image, long_side=1600: ([{"text": t} for t in texts], "fake"))


@unittest.skipUnless(HAVE_PIL, "Pillow is needed")
class ReadCode(unittest.TestCase):
    def setUp(self):
        import numpy as np
        self.img = np.zeros((300, 400, 3), np.uint8)

    def test_a_clean_read_of_one_of_the_cards_codes_is_sure(self):
        with reads("[DRAGON/FUSION/EFFECT]", "RA0S-EN037"):
            got = closeup.read_code(self.img, ALBION)
        self.assertEqual((got["code"], got["confident"]), ("RA05-EN037", True))

    def test_two_letters_off_but_near_only_one_code_is_offered_as_not_sure(self):
        with reads("Special Summon", "RAU5-FN037"):          # 2 edits from RA05-EN037, far from the others
            got = closeup.read_code(self.img, ALBION)
        self.assertEqual((got["code"], got["confident"]), ("RA05-EN037", False))

    def test_a_read_between_two_codes_settles_nothing(self):
        with reads("RA05-EN03"):
            got = closeup.read_code(self.img, ["RA05-EN037", "RA05-EN038"])
        self.assertIsNone(got["code"])

    def test_text_without_any_code_gives_none_never_a_guess(self):
        with reads("You can Special Summon this card", "ATK/3000 DEF/2500"):
            got = closeup.read_code(self.img, ALBION)
        self.assertIsNone(got["code"])
        self.assertIsNone(closeup.read_code(self.img, [])["code"])

    def test_another_cards_code_is_not_taken(self):
        with reads("BETB-EN081"):
            got = closeup.read_code(self.img, ALBION)
        self.assertIsNone(got["code"])


@unittest.skipUnless(HAVE_PIL, "Pillow is needed")
class CodePhotoRoute(Base):
    def setUp(self):
        super().setUp()
        now = db.now_iso()
        with db.tx(self.conn):
            self.conn.execute("INSERT INTO cards (card_id, name, kind, updated_at) VALUES (7, 'Made Up Dragon', 'Monster', ?)", (now,))
            self.pids = {}
            for code, rarity in (("TEST-EN001", "Ultra Rare"), ("TEST-EN001", "Secret Rare"), ("DEMO-EN050", "Common")):
                self.pids[(code, rarity)] = self.conn.execute(
                    "INSERT INTO printings (card_id, set_code, set_name, rarity, source) VALUES (7, ?, 'Test Set', ?, 'manual')",
                    (code, rarity)).lastrowid
        self.photo = "0123456789abcdef0123456789abcdef.jpg"
        self.scan_id = self.add_row(self.photo, "ready")
        with db.tx(self.conn):
            self.conn.execute("UPDATE scans SET result_json = ? WHERE scan_id = ?",
                              (json.dumps(fake_result(self.photo, 2)), self.scan_id))

    def post(self, card="1", card_id="7", body=None, scan_id=None):
        ctx = Ctx(self.conn, body=jpeg() if body is None else body, params={"scan_id": str(scan_id or self.scan_id)}, via="phone")
        ctx.query = {"card": card, "card_id": card_id}
        return api_scan.post_code_photo(ctx)

    def test_a_read_code_is_noted_on_that_card_of_the_scan(self):
        with reads("TEST-ENOO1"):
            out = self.post()
        self.assertTrue(out["found"])
        self.assertEqual((out["set_code"], out["confident"]), ("TEST-EN001", True))
        stored = json.loads(self.row(self.scan_id)["result_json"])["cards"]
        self.assertEqual(stored[1]["set_code"]["text"], "TEST-EN001")
        self.assertEqual(stored[1]["set_code"]["from"], "close-up")
        self.assertEqual(sorted(stored[1]["printing_ids"]),
                         sorted([self.pids[("TEST-EN001", "Ultra Rare")], self.pids[("TEST-EN001", "Secret Rare")]]))
        self.assertIsNone(stored[0]["set_code"]["text"])                     # the other card is untouched
        self.assertEqual(self.row(self.scan_id)["status"], "ready")
        self.assertEqual(out["scan"]["result"]["cards"][1]["set_code"]["text"], "TEST-EN001")

    def test_nothing_read_changes_nothing_and_says_what_to_do(self):
        before = self.row(self.scan_id)["result_json"]
        with reads("Special Summon"):
            out = self.post()
        self.assertFalse(out["found"])
        self.assertIn("could not be read", out["message"])
        self.assertEqual(self.row(self.scan_id)["result_json"], before)

    def test_refusals(self):
        with reads("TEST-EN001"):
            for kwargs, status in ((dict(card="5"), 400), (dict(card="x"), 400), (dict(card_id=""), 400),
                                   (dict(card_id="999"), 404), (dict(body=b"not a picture"), 415)):
                with self.subTest(kwargs=kwargs), self.assertRaises(Exception) as caught:
                    self.post(**kwargs)
                self.assertEqual(self.status_of(caught.exception), status)
            with db.tx(self.conn):
                self.conn.execute("UPDATE scans SET status = 'confirmed' WHERE scan_id = ?", (self.scan_id,))
            with self.assertRaises(Exception) as caught:
                self.post()
            self.assertEqual(self.status_of(caught.exception), 409)

    def test_the_phone_may_call_it(self):
        from ygocol import phone
        self.assertIn(("POST", "/api/scan/{scan_id}/code-photo"), phone.ALLOW)
        self.assertIn(("POST", "/api/scan/{scan_id}/code-photo", api_scan.post_code_photo), api_scan.ROUTES)


if __name__ == "__main__":
    unittest.main()
