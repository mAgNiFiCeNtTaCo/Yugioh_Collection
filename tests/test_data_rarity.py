"""rarity.py, value by value. The 47 YGOPRODeck spellings are the ones measured in research/R1-card-data.md."""
from __future__ import annotations

import unittest

import test_data_helpers  # noqa: F401  (path set-up)

from ygocol import rarity

# spelling as YGOPRODeck has it -> what the app stores (None = junk, the row is dropped)
YGOPRODECK_47 = {
    "Common": "Common",
    "Ultra Rare": "Ultra Rare",
    "Super Rare": "Super Rare",
    "Rare": "Rare",
    "Secret Rare": "Secret Rare",
    "Ultimate Rare": "Ultimate Rare",
    "Quarter Century Secret Rare": "Quarter Century Secret Rare",
    "Platinum Secret Rare": "Platinum Secret Rare",
    "Starlight Rare": "Starlight Rare",
    "Collector's Rare": "Collector's Rare",
    "Duel Terminal Normal Parallel Rare": "Duel Terminal Normal Parallel Rare",
    "Short Print": "Short Print",
    "Prismatic Secret Rare": "Prismatic Secret Rare",
    "Starfoil Rare": "Starfoil Rare",
    "Gold Rare": "Gold Rare",
    "Shatterfoil Rare": "Shatterfoil Rare",
    "Mosaic Rare": "Mosaic Rare",
    "Duel Terminal Rare Parallel Rare": "Duel Terminal Rare Parallel Rare",
    "New": None,
    "Premium Gold Rare": "Premium Gold Rare",
    "Gold Secret Rare": "Gold Secret Rare",
    "Duel Terminal Super Parallel Rare": "Duel Terminal Super Parallel Rare",
    "Duel Terminal Ultra Parallel Rare": "Duel Terminal Ultra Parallel Rare",
    "PLatinum Secret Rare": "Platinum Secret Rare",
    "Ghost Rare": "Ghost Rare",
    "2": None,
    "Ultra Parallel Rare": "Ultra Parallel Rare",
    "Starfoil": "Starfoil Rare",
    "Platinum Rare": "Platinum Rare",
    "3": None,
    "Grand Master Rare": "Grand Master Rare",
    "Super Short Print": "Super Short Print",
    "Ultra Rare (Pharaoh's Rare)": "Ultra Pharaoh's Rare",
    "Normal Parallel Rare": "Normal Parallel Rare",
    "Reprint": None,
    "New artwork": None,
    "Extra Secret Rare": "Extra Secret Rare",
    "Ghost/Gold Rare": "Ghost/Gold Rare",
    "European & Oceanian debut": None,
    "Super Parallel Rare": "Super Parallel Rare",
    "Extra Secret": "Extra Secret Rare",
    "Cr": None,
    "Ultra Secret Rare": "Ultra Secret Rare",
    "force-SMW": None,
    "European debut": None,
    "Duel Terminal Normal Rare Parallel Rare": "Duel Terminal Rare Parallel Rare",
    "10000 Secret Rare": "10000 Secret Rare",
    "Oceanian debut": None,
}

# TCGplayer names seen in research/R1 (27), with the curly apostrophes TCGplayer uses
TCGPLAYER = {
    "Common": "Common", "Ultra Rare": "Ultra Rare", "Secret Rare": "Secret Rare", "Rare": "Rare",
    "Starlight Rare": "Starlight Rare", "Shatterfoil Rare": "Shatterfoil Rare", "Super Rare": "Super Rare",
    "Mosaic Rare": "Mosaic Rare", "Prismatic Collector’s Rare": "Prismatic Collector's Rare",
    "Prismatic Collector's Rare": "Prismatic Collector's Rare",
    "Platinum Secret Rare": "Platinum Secret Rare", "Prismatic Ultimate Rare": "Prismatic Ultimate Rare",
    "Quarter Century Secret Rare": "Quarter Century Secret Rare",
    "Prismatic Secret Rare": "Prismatic Secret Rare", "Gold Rare": "Gold Rare",
    "Duel Terminal Normal Parallel Rare": "Duel Terminal Normal Parallel Rare",
    "Platinum Rare": "Platinum Rare", "Gold Secret Rare": "Gold Secret Rare",
    "Collector’s Rare": "Collector's Rare", "Collector's Rare": "Collector's Rare",
    "Duel Terminal Rare Parallel Rare": "Duel Terminal Rare Parallel Rare",
    "Grand Master Rare": "Grand Master Rare", "Ultra Pharaoh’s Rare": "Ultra Pharaoh's Rare",
    "Secret Pharaoh’s Rare": "Secret Pharaoh's Rare",
    "Duel Terminal Super Parallel Rare": "Duel Terminal Super Parallel Rare",
    "Duel Terminal Ultra Parallel Rare": "Duel Terminal Ultra Parallel Rare",
    "Ghost/Gold Rare": "Ghost/Gold Rare", "Ghost Rare": "Ghost Rare", "10000 Secret Rare": "10000 Secret Rare",
}


class RarityTests(unittest.TestCase):
    def test_all_ygoprodeck_spellings(self):
        # the research text says 47, its table lists 48 rows: all 48 are covered
        self.assertEqual(len(YGOPRODECK_47), 48)
        for raw, want in YGOPRODECK_47.items():
            with self.subTest(raw=raw):
                self.assertTrue(rarity.known(raw), "not in the table")
                self.assertEqual(rarity.canon(raw, "XXXX", "ygoprodeck"), want)

    def test_tcgplayer_names(self):
        for raw, want in TCGPLAYER.items():
            with self.subTest(raw=raw):
                self.assertEqual(rarity.canon(raw, "RA01", "tcgcsv"), want)

    def test_every_result_is_canonical_and_plain(self):
        for raw, name in rarity.all_spellings().items():
            if name is not None:
                self.assertIn(name, rarity.CANONICAL, raw)
        for name in rarity.CANONICAL:
            self.assertNotIn("’", name)
            self.assertEqual(rarity.canon(name), name)            # every canonical name maps to itself
        self.assertEqual(len(rarity.CANONICAL), 45)
        self.assertEqual(len(set(rarity.CANONICAL)), 45)

    def test_rarity_collections_take_tcgplayers_name(self):
        for prefix in ("RA01", "RA02", "RA03", "RA04", "RA05", "ra01"):
            with self.subTest(prefix=prefix):
                self.assertEqual(rarity.canon("Ultimate Rare", prefix), "Prismatic Ultimate Rare")
                self.assertEqual(rarity.canon("Collector's Rare", prefix), "Prismatic Collector's Rare")
                self.assertEqual(rarity.canon("Secret Rare", prefix), "Secret Rare")
        self.assertEqual(rarity.canon("Ultimate Rare", "GLVI"), "Ultimate Rare")
        self.assertEqual(rarity.canon("Collector's Rare", "GLVI"), "Collector's Rare")
        self.assertEqual(rarity.canon("Collector's Rare", None), "Collector's Rare")
        # TCGplayer's own names are taken as they are, also inside a Rarity Collection
        self.assertEqual(rarity.canon("Ultimate Rare", "RA01", "tcgcsv"), "Ultimate Rare")

    def test_curly_apostrophes_spaces_case_and_web_codes(self):
        self.assertEqual(rarity.canon("Collector’s Rare"), "Collector's Rare")
        self.assertEqual(rarity.canon("  secret   RARE "), "Secret Rare")
        self.assertEqual(rarity.canon("Collector&#39;s Rare"), "Collector's Rare")
        self.assertEqual(rarity.canon("Ultra Rare (Pharaoh’s Rare)"), "Ultra Pharaoh's Rare")

    def test_junk_and_unknown_both_give_none_but_are_told_apart(self):
        self.assertIsNone(rarity.canon("New"))
        self.assertTrue(rarity.known("New"))
        self.assertIsNone(rarity.canon("Holographic Rare"))
        self.assertFalse(rarity.known("Holographic Rare"))
        self.assertIsNone(rarity.canon(""))
        self.assertIsNone(rarity.canon(None))

    def test_overframe_is_not_a_rarity(self):
        self.assertIsNone(rarity.canon("Overframe"))
        self.assertNotIn("Overframe", rarity.CANONICAL)

    def test_short_print_stays_its_own_rarity_but_is_priced_as_common(self):
        self.assertEqual(rarity.canon("Short Print"), "Short Print")
        self.assertEqual(rarity.PRICED_AS["Short Print"], "Common")
        self.assertEqual(rarity.PRICED_AS["Super Short Print"], "Common")

    def test_ambiguous_tcgplayer_name(self):
        self.assertIsNone(rarity.canon("Parallel Rare", None, "tcgcsv"))
        self.assertIn("Ultra Parallel Rare", rarity.tcg_candidates("Parallel Rare"))
        self.assertEqual(rarity.tcg_candidates("Common"), ())

    def test_set_prefix(self):
        self.assertEqual(rarity.set_prefix_of("RA01-EN008"), "RA01")
        self.assertEqual(rarity.set_prefix_of("DB49"), "DB49")
        self.assertEqual(rarity.set_prefix_of(None), "")


if __name__ == "__main__":
    unittest.main()
