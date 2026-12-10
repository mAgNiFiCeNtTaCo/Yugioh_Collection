"""Set codes, passcodes, edition words and the decision rules. No heavy packages needed."""
import unittest

from ygocol.scan import decide, printcode


class Folding(unittest.TestCase):
    CODES = ["LOB-001", "LOB-E001", "LOB-EN001", "RA01-EN008", "PHNI-ENSE1", "MVP1-ENG01", "PHSW-ENSP1",
             "BLAR-EN10K", "TKN4-EN001", "TLM-EN035K", "LDD-S001", "GLVI-EN001", "BODE-EN100"]

    def test_lookalikes_fold_to_one_key(self):
        self.assertEqual(printcode.key("RA01-EN008"), printcode.key("RAOI-ENOO8"))
        self.assertEqual(printcode.key("GLVI-EN001"), printcode.key("GI-VI-ENOOI".replace("I-V", "LV")))
        self.assertNotEqual(printcode.key("LOB-001"), printcode.key("LOB-E001"))

    def test_old_region_forms_stay_apart(self):
        for raw, want in (("LOB-OOI", "LOB-001"), ("LOB-EOOI", "LOB-E001"), ("LOB-ENOOI", "LOB-EN001"),
                          ("LOB-001", "LOB-001"), ("L0B-E001", "LOB-E001")):
            m = printcode.match(raw, self.CODES)
            self.assertIsNotNone(m, raw)
            self.assertEqual(m.code, want, raw)
            self.assertTrue(m.exact, raw)

    def test_windows_ocr_habits(self):
        for raw, want in (("RA01-ENOO8", "RA01-EN008"), ("BODE-ENIOO", "BODE-EN100"), ("PHNI-ENSEI", "PHNI-ENSE1"),
                          ("MVPI-EN6OI", "MVP1-ENG01"), ("PHSW-EN5PI", "PHSW-ENSP1"), ("BLAR-ENIOK", "BLAR-EN10K"),
                          ("TKN4-ENOOI", "TKN4-EN001"), ("TLM-ENO35K", "TLM-EN035K"), ("LDD-5OOI", "LDD-S001"),
                          ("RA01EN008", "RA01-EN008")):
            self.assertEqual(printcode.match(raw, self.CODES).code, want, raw)

    def test_one_edit_away_is_matched_but_not_exact(self):
        m = printcode.match("RA01-EN00", self.CODES)
        self.assertEqual((m.code, m.exact, m.distance), ("RA01-EN008", False, 1))
        self.assertIsNone(printcode.match("ZZZZ-EN999", self.CODES))
        self.assertIsNone(printcode.match("RA01-EN00", self.CODES, max_distance=0))

    def test_two_equally_near_codes_are_both_offered(self):
        m = printcode.match("LOB-X003", ["LOB-E003", "LOB-G003"])
        self.assertIsNone(m.code)
        self.assertEqual(m.options, ["LOB-E003", "LOB-G003"])

    def test_guess_folds_the_number_side_only(self):
        self.assertEqual(printcode.guess("XXXX-ENOOI"), "XXXX-EN001")
        self.assertEqual(printcode.guess("LOB-OOI"), "LOB-001")
        self.assertEqual(printcode.guess("ABCD-ENSEI"), "ABCD-ENSE1")
        self.assertEqual(printcode.guess("SOLD-EOO3"), "SOLD-E003")          # the set letters are left alone
        self.assertIsNone(printcode.guess("ATK-2500"))
        self.assertIsNone(printcode.guess("hello"))

    def test_extract_from_ocr_lines(self):
        got = printcode.extract(["RA01 - ENOO8", "LOB-OOI 1st Edition", "RA01EN008"])
        for want in ("RA01-ENOO8", "LOB-OOI", "RA01EN008"):
            self.assertIn(want, got)
        self.assertEqual(printcode.extract_strict(["RA01—EN008 x", "RA01 EN008"]), ["RA01-EN008"])

    def test_codebook(self):
        book = printcode.CodeBook([("LOB-001", 1), ("LOB-E001", 1), ("LOB-EN001", 1), ("RA01-EN008", 2)])
        self.assertEqual(book.lookup("LOB-ENOOI").code, "LOB-EN001")
        self.assertEqual(book.cards["RA01-EN008"], {2})
        self.assertIsNone(book.lookup("RA01-EN00"))
        self.assertEqual(book.lookup("RA01-EN00", 1).code, "RA01-EN008")


class PasscodeAndEdition(unittest.TestCase):
    def test_passcode(self):
        self.assertEqual(printcode.find_passcode(["46986414 1st Edition"]), ("46986414", True))
        self.assertEqual(printcode.find_passcode(["4698 6414"]), ("46986414", True))
        self.assertEqual(printcode.find_passcode(["4698641O"]), ("46986410", False))
        self.assertEqual(printcode.find_passcode(["123456789"]), (None, False))
        self.assertEqual(printcode.find_passcode(["ATK/2500 DEF/2100"]), (None, False))

    def test_edition(self):
        self.assertEqual(printcode.find_edition(["1st Edition"]), "1st Edition")
        self.assertEqual(printcode.find_edition(["lst Edition"]), "1st Edition")
        self.assertEqual(printcode.find_edition(["12345678 1 st Edition"]), "1st Edition")
        self.assertEqual(printcode.find_edition(["LIMITED EDITION"]), "Limited")
        self.assertEqual(printcode.find_edition(["LIMITED EDITI0N"]), "Limited")
        self.assertIsNone(printcode.find_edition(["Dragon / Effect", "RA01-EN008"]))
        self.assertTrue(printcode.edition_is_clean(["1st Edition"]))
        self.assertFalse(printcode.edition_is_clean(["lst Edltion"]))

    def test_unlimited_only_when_the_spot_was_clear(self):
        self.assertEqual(decide.edition("1st Edition", 2, False, False, None), {"value": "1st Edition", "confident": True})
        self.assertEqual(decide.edition("1st Edition", 1, False, False, None)["confident"], False)
        self.assertEqual(decide.edition(None, 0, False, True, "new")["value"], "Unlimited")
        self.assertIsNone(decide.edition(None, 0, True, False, "new")["value"])
        self.assertEqual(decide.edition(None, 0, True, False, "old")["value"], "Unlimited")
        self.assertIsNone(decide.edition(None, 0, True, False, None)["value"])
        self.assertFalse(decide.edition(None, 0, True, True, None)["confident"])


class FakeRef:
    """Three cards. Card 1 has two set codes, one of them in two rarities."""
    NAMES = {1: "Dark Test Mage", 2: "Blue Test Dragon", 3: "Test Pot"}
    PRINTS = {1: [{"printing_id": 11, "set_code": "RA01-EN008", "rarity": "Super Rare", "tcg_date": "2023-11-02"},
                  {"printing_id": 12, "set_code": "RA01-EN008", "rarity": "Secret Rare", "tcg_date": "2023-11-02"},
                  {"printing_id": 13, "set_code": "LOB-005", "rarity": "Ultra Rare", "tcg_date": "2002-03-08"}],
              2: [{"printing_id": 21, "set_code": "LOB-001", "rarity": "Ultra Rare", "tcg_date": "2002-03-08"}],
              3: [{"printing_id": 31, "set_code": "LOB-E001", "rarity": "Rare", "tcg_date": "2002-03-08"},
                  {"printing_id": 32, "set_code": "LOB-G001", "rarity": "Rare", "tcg_date": "2002-03-08"}]}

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


class Decisions(unittest.TestCase):
    ref = FakeRef()

    def test_picture_and_code_agree_is_confident(self):
        out = decide.decide([cand(2, 0.9), cand(1, 0.3)], ["LOB-OOI"], (None, False), [], self.ref)
        self.assertEqual(out["best"], {"card_id": 2, "printing_id": 21, "confident": True, "why": "picture and set code agree"})
        self.assertEqual(out["set_code"], {"text": "LOB-001", "raw": "LOB-OOI", "confident": True})
        self.assertEqual(out["printing_ids"], [21])

    def test_code_with_several_rarities_gives_no_single_printing(self):
        out = decide.decide([cand(1, 0.9)], ["RA01-ENOO8"], (None, False), [], self.ref)
        self.assertTrue(out["best"]["confident"])
        self.assertIsNone(out["best"]["printing_id"])
        self.assertEqual(out["printing_ids"], [11, 12])

    def test_clean_code_of_another_card_shows_both_and_is_not_confident(self):
        out = decide.decide([cand(1, 0.9)], ["LOB-001"], (None, False), [], self.ref)
        self.assertFalse(out["best"]["confident"])
        self.assertIsNone(out["best"]["card_id"])
        self.assertEqual([c["card_id"] for c in out["candidates"]], [1, 2])
        self.assertEqual(out["set_code"]["text"], "LOB-001")
        self.assertFalse(out["set_code"]["confident"])
        self.assertEqual(out["printing_ids"], [])
        self.assertIn("Blue Test Dragon", out["best"]["why"])

    def test_clean_code_of_a_lower_candidate_is_promoted_but_not_confident(self):
        out = decide.decide([cand(1, 0.9), cand(2, 0.5)], ["LOB-001"], (None, False), [], self.ref)
        self.assertEqual(out["best"]["card_id"], 2)
        self.assertFalse(out["best"]["confident"])
        self.assertEqual(out["candidates"][0]["card_id"], 2)

    def test_code_plus_passcode_outvote_the_picture(self):
        out = decide.decide([cand(1, 0.9), cand(2, 0.5)], ["LOB-001"], ("00000002", True), [], self.ref)
        self.assertEqual((out["best"]["card_id"], out["best"]["confident"], out["best"]["printing_id"]), (2, True, 21))
        self.assertEqual(out["passcode"], "00000002")

    def test_no_code_gives_the_card_and_its_printings_newest_first(self):
        out = decide.decide([cand(1, 0.9), cand(2, 0.3)], [], (None, False), [], self.ref)
        self.assertEqual(out["best"]["card_id"], 1)
        self.assertFalse(out["best"]["confident"])
        self.assertIsNone(out["best"]["printing_id"])
        self.assertEqual(out["printing_ids"], [11, 12, 13])
        self.assertEqual(out["set_code"], {"text": None, "raw": None, "confident": False})

    def test_weak_picture_and_no_code_leaves_the_card_blank(self):
        out = decide.decide([cand(1, 0.2), cand(2, 0.19)], [], (None, False), [], self.ref)
        self.assertIsNone(out["best"]["card_id"])
        self.assertEqual(out["printing_ids"], [])
        self.assertEqual(len(out["candidates"]), 2)

    # ---- the cut-offs tuned on 2026-12-09 (specs/SCAN-ACCURACY.md section 3)
    def test_a_middling_picture_alone_names_no_card(self):
        out = decide.decide([cand(1, 0.60), cand(2, 0.30)], [], (None, False), [], self.ref)   # wrong cards reach 0.5
        self.assertIsNone(out["best"]["card_id"])
        self.assertFalse(out["best"]["confident"])

    def test_a_strong_picture_alone_names_the_card_but_is_never_confident(self):
        out = decide.decide([cand(1, 0.90), cand(2, 0.30)], [], (None, False), [], self.ref)
        self.assertEqual((out["best"]["card_id"], out["best"]["confident"], out["best"]["printing_id"]), (1, False, None))

    def test_two_cards_that_look_alike_are_not_chosen_between(self):
        out = decide.decide([cand(1, 0.90), cand(2, 0.85)], [], (None, False), [], self.ref)
        self.assertIsNone(out["best"]["card_id"])
        self.assertIn("look almost the same", out["best"]["why"])
        out = decide.decide([cand(1, 0.90), cand(2, 0.85)], ["LOB-OOI"], (None, False), [], self.ref)   # the code decides
        self.assertEqual(out["best"]["card_id"], 2)

    def test_a_weak_picture_and_a_nearly_fitting_code_are_not_confident(self):
        sure = decide.decide([cand(2, 0.90)], ["LOB-007"], (None, False), [], self.ref)        # one character off LOB-001
        weak = decide.decide([cand(2, 0.30)], ["LOB-007"], (None, False), [], self.ref)
        self.assertTrue(sure["best"]["confident"])
        self.assertEqual((weak["best"]["card_id"], weak["best"]["confident"]), (2, False))
        self.assertEqual(weak["set_code"]["confident"], False)
        exact = decide.decide([cand(2, 0.30)], ["LOB-OOI"], (None, False), [], self.ref)      # an exact code still counts
        self.assertTrue(exact["best"]["confident"])

    def test_unlimited_is_never_offered_on_a_blurry_or_dark_photo(self):
        self.assertEqual(decide.edition(None, 0, True, True, "new")["value"], "Unlimited")
        for problem in ("blur", "dark"):
            self.assertIsNone(decide.edition(None, 0, True, True, "new", [problem])["value"])
        self.assertEqual(decide.edition("1st Edition", 2, False, False, "new", ["blur"])["value"], "1st Edition")

    def test_passcode_alone_names_the_card_but_never_the_printing(self):
        out = decide.decide([cand(1, 0.3)], [], ("00000002", True), [], self.ref)
        self.assertEqual(out["best"]["card_id"], 2)
        self.assertFalse(out["best"]["confident"])
        self.assertEqual(out["best"]["printing_id"], 21)                     # the card has a single printing
        self.assertEqual(out["candidates"][0]["card_id"], 2)

    def test_misread_passcode_that_is_no_card_is_dropped(self):
        out = decide.decide([cand(1, 0.9)], [], ("99999999", False), [], self.ref)
        self.assertIsNone(out["passcode"])

    def test_name_breaks_a_weak_picture(self):
        out = decide.decide([cand(1, 0.35), cand(2, 0.33)], [], (None, False), ["BLUE TEST DRAGON"], self.ref)
        self.assertEqual(out["best"]["card_id"], 2)

    def test_two_possible_codes_are_both_listed(self):
        out = decide.decide([cand(3, 0.9)], ["LOB-X001"], (None, False), [], self.ref)
        self.assertEqual(out["best"]["card_id"], 3)
        self.assertFalse(out["best"]["confident"])
        self.assertIsNone(out["set_code"]["text"])
        self.assertEqual(out["printing_ids"], [31, 32])

    def test_unknown_set_code_is_shown_as_a_guess_only(self):
        out = decide.decide([cand(1, 0.9)], ["NEWS-ENOOI"], (None, False), [], self.ref)
        self.assertEqual(out["set_code"], {"text": "NEWS-EN001", "raw": "NEWS-ENOOI", "confident": False})
        self.assertFalse(out["best"]["confident"])
        out = decide.decide([cand(1, 0.9)], ["NEWS-ENOOI"], (None, False), [], self.ref, guess_raws=[])
        self.assertIsNone(out["set_code"]["text"])

    def test_at_most_five_candidates(self):
        many = [dict(cand(1, 0.9), card_id=100 + i) for i in range(8)]
        ref = FakeRef()
        out = decide.decide(many, [], (None, False), [], ref)
        self.assertEqual(len(out["candidates"]), 5)

    def test_rarity_hints_only_order_what_is_allowed(self):
        self.assertEqual(decide.rarity_hints(["Secret Rare"], None), [{"rarity": "Secret Rare", "score": 1.0}])
        plain = decide.rarity_hints(["Secret Rare", "Common"], {"name": 0.05, "art": 0.0, "full": 0.0})
        self.assertEqual([h["rarity"] for h in plain], ["Common", "Secret Rare"])
        shiny = decide.rarity_hints(["Common", "Secret Rare"], {"name": 0.9, "art": 0.9, "full": 0.1})
        self.assertEqual([h["rarity"] for h in shiny], ["Secret Rare", "Common"])
        self.assertEqual(decide.rarity_hints([], None), [])


if __name__ == "__main__":
    unittest.main()
