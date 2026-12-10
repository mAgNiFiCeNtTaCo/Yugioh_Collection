"""catalog.py: upsert, stable printing ids, junk rows, shared set codes, pruning, the sync flow. No network."""
from __future__ import annotations

import json
import unittest

from test_data_helpers import TEST_SETS, DataCase, card, test_cards

from ygocol import catalog, net
from ygocol.sources import status

VER = "https://db.ygoprodeck.com/api/v7/checkDBVer.php"


def version(v):
    return [{"database_version": v, "last_update": "2026-12-08 13:57:23"}]


class RegionTests(unittest.TestCase):
    def test_region_letters(self):
        for code, want in (("RA01-EN008", "EN"), ("LOB-001", ""), ("LOB-E001", "E"), ("LOB-EN001", "EN"),
                           ("SGX3-ENA11", "EN"), ("SGX3-ENS01", "EN"), ("RC02-JP009", "JP"),
                           ("RC04-AE001", "AE"), ("MACR-KR036", "KR"), ("OP01-PT001", "PT"), ("DB49", ""),
                           ("BLAR-EN10K", "EN"), ("MF03-EN0??", "EN"), ("LOB-G001", "G"), ("", "")):
            with self.subTest(code=code):
                self.assertEqual(catalog.parse_region(code), want)

    def test_clean_text(self):
        self.assertEqual(catalog.clean_text("Legendary 5D&apos;s Decks"), "Legendary 5D's Decks")
        self.assertEqual(catalog.clean_text("A &amp;amp; B "), "A & B")


class ImportTests(DataCase):
    def load(self, cards=None, **kw):
        return catalog.import_cards(self.conn, cards if cards is not None else test_cards(), TEST_SETS, **kw)

    def printings(self):
        return {(r["card_id"], r["set_code"], r["rarity"]): r["printing_id"]
                for r in self.conn.execute("SELECT * FROM printings")}

    def test_upsert_twice_gives_the_same_printing_ids(self):
        self.load()
        first = self.printings()
        result = self.load()
        self.assertEqual(self.printings(), first)
        self.assertEqual(result["printings_added"], 0)
        self.assertGreater(len(first), 10)
        # and a third time with the list in another order
        self.load(list(reversed(test_cards())))
        self.assertEqual(self.printings(), first)

    def test_cards_kinds_and_fields(self):
        self.load()
        row = self.conn.execute("SELECT * FROM cards WHERE card_id = 14558127").fetchone()
        self.assertEqual((row["name"], row["kind"], row["frame"], row["level"], row["atk"], row["def"]),
                         ("Ash Blossom & Joyous Spring", "Monster", "effect", 3, 0, 1800))
        self.assertEqual((row["tcg_date"], row["ocg_date"], row["archetype"]), ("2020-01-02", "2019-01-02",
                                                                              "Yo-kai Girl"))
        kinds = dict(self.conn.execute("SELECT card_id, kind FROM cards"))
        self.assertEqual(kinds[55144522], "Spell")
        self.assertEqual(kinds[300000001], "Skill")            # Skill Cards are kept, as their own kind
        self.assertEqual(kinds[900005], "Token")               # tokens too
        self.assertEqual(self.one("SELECT is_pendulum FROM cards WHERE card_id = 900008"), 1)
        self.assertEqual(self.one("SELECT ban_tcg FROM cards WHERE card_id = 89631139"), "Limited")

    def test_rush_duel_is_skipped(self):
        result = self.load()
        self.assertEqual(result["rush_skipped"], 1)
        self.assertIsNone(self.one("SELECT 1 FROM cards WHERE card_id = 900004"))
        self.assertIsNone(self.one("SELECT 1 FROM printings WHERE card_id = 900004"))

    def test_every_picture_id_points_at_its_card(self):
        self.load()
        art = dict(self.conn.execute("SELECT image_id, card_id FROM artworks"))
        self.assertEqual(art[14558128], 14558127)
        self.assertEqual(art[36996508], 46986420)              # far from the main id: never guessed by +1
        self.assertEqual(art[46986420], 46986420)

    def test_junk_rarity_rows_are_dropped(self):
        result = self.load()
        self.assertEqual(result["junk_rarity_rows_dropped"], {"2": 1, "force-SMW": 1})
        self.assertEqual(result["unknown_rarity_rows_dropped"], {})
        self.assertIsNone(self.one("SELECT 1 FROM printings WHERE set_code = 'L5DD-ENC09'"))
        rarities = {r[0] for r in self.conn.execute("SELECT rarity FROM printings")}
        self.assertTrue(rarities <= set(__import__("ygocol.rarity", fromlist=["x"]).CANONICAL), rarities)
        # the set code that lost every row is remembered, so the price join can still find the card
        self.assertEqual(catalog.junk_codes(self.conn), {"L5DD-ENC09": [14558127]})

    def test_unknown_rarity_is_dropped_and_reported(self):
        result = self.load([card(1, "X", [("AAA-EN001", "A", "Some Future Rare")])], prune=False)
        self.assertEqual(result["unknown_rarity_rows_dropped"], {"Some Future Rare": 1})
        self.assertEqual(self.one("SELECT COUNT(*) FROM printings"), 0)

    def test_rarity_names_are_canonical_per_set(self):
        self.load()
        ra01 = {r[0] for r in self.conn.execute("SELECT rarity FROM printings WHERE set_code = 'RA01-EN008'")}
        self.assertEqual(ra01, {"Prismatic Collector's Rare", "Platinum Secret Rare", "Quarter Century Secret Rare",
                                "Secret Rare", "Super Rare", "Prismatic Ultimate Rare", "Ultra Rare"})
        raw = self.one("SELECT rarity_raw FROM printings WHERE set_code='RA01-EN008' AND rarity='Prismatic Ultimate Rare'")
        self.assertEqual(raw, "Ultimate Rare")
        ra05 = {r[0] for r in self.conn.execute("SELECT rarity FROM printings WHERE set_code = 'RA05-EN010'")}
        self.assertEqual(ra05, {"Platinum Secret Rare", "Prismatic Collector's Rare"})
        self.assertEqual(self.one("SELECT rarity FROM printings WHERE set_code = 'SP18-EN001'"), "Starfoil Rare")

    def test_a_set_code_shared_by_two_cards(self):
        result = self.load()
        rows = self.conn.execute("SELECT card_id FROM printings WHERE set_code = 'BLCR-EN012' ORDER BY card_id").fetchall()
        self.assertEqual([r[0] for r in rows], [900001, 900002])
        self.assertEqual(result["set_codes_shared_by_two_cards"], 1)

    def test_set_names_are_cleaned_and_regions_parsed(self):
        self.load()
        self.assertEqual(self.one("SELECT tcg_date FROM sets WHERE set_name = 'Legendary 5D''s Decks'"), "2024-10-17")
        self.assertIsNone(self.one("SELECT 1 FROM sets WHERE set_name LIKE '%&apos;%'"))
        self.assertIsNone(self.one("SELECT 1 FROM printings WHERE set_name LIKE '%&%;%'"))
        regions = dict(self.conn.execute("SELECT set_code, region FROM printings WHERE card_id = 89631139"))
        self.assertEqual(regions, {"LOB-001": "", "LOB-E001": "E", "LOB-EN001": "EN"})
        self.assertEqual(self.one("SELECT set_prefix FROM sets WHERE set_name = 'Maximum Crisis'"), "MACR")

    def test_a_printing_an_item_points_to_is_never_deleted(self):
        self.load()
        ids = self.printings()
        used = ids[(55144522, "LOB-119", "Rare")]
        unused = ids[(46986420, "LOB-005", "Ultra Rare")]
        self.add_item(used)
        fewer = [c for c in test_cards() if c["id"] not in (55144522, 46986420)]
        result = self.load(fewer, prune=True)
        self.assertEqual(self.one("SELECT COUNT(*) FROM printings WHERE printing_id = ?", (used,)), 1)
        self.assertEqual(self.one("SELECT COUNT(*) FROM printings WHERE printing_id = ?", (unused,)), 0)
        self.assertEqual(result["printings_kept_because_used"], 1)
        self.assertEqual(result["printings_removed"], 1)
        self.assertEqual(self.one("SELECT COUNT(*) FROM cards WHERE card_id = 55144522"), 1)   # still needed
        self.assertEqual(self.one("SELECT COUNT(*) FROM cards WHERE card_id = 46986420"), 0)
        # a short list is never taken for the full one: nothing is pruned by default
        self.load(test_cards())
        self.load(test_cards()[:2])
        self.assertEqual(self.one("SELECT COUNT(*) FROM cards WHERE card_id = 900001"), 1)

    def test_picture_flags_survive_an_update(self):
        self.load()
        self.conn.execute("UPDATE artworks SET has_small = 1 WHERE image_id = 14558127")
        self.load()
        self.assertEqual(self.one("SELECT has_small FROM artworks WHERE image_id = 14558127"), 1)


class SyncTests(DataCase):
    def serve(self, v="148.14", cards=None):
        self.web.routes[VER] = version(v)
        self.web.routes[catalog.URL_CARDS] = {"data": cards if cards is not None else test_cards()}
        self.web.routes[catalog.URL_SETS] = TEST_SETS

    def test_version_is_asked_first_and_the_list_only_when_it_changed(self):
        self.serve()
        first = catalog.sync(self.conn, self.client)
        self.assertTrue(first["changed"])
        self.assertEqual(self.web.calls[0], VER)
        self.assertEqual(self.web.count("cardinfo.php"), 1)
        again = catalog.sync(self.conn, self.client)
        self.assertFalse(again["changed"])
        self.assertEqual(self.web.count("cardinfo.php"), 1)       # same version: 67 bytes asked, nothing else
        self.assertEqual(self.web.count("checkDBVer.php"), 2)
        row = status.get(self.conn, "ygoprodeck")
        self.assertIsNone(row["last_error"])
        self.assertEqual(row["detail"]["version"], "148.14")
        self.assertEqual(row["detail"]["cards"], 12)

    def test_full_list_at_most_once_a_day(self):
        self.serve("148.14")
        catalog.sync(self.conn, self.client)
        self.serve("148.15")                                      # a new version two minutes later
        result = catalog.sync(self.conn, self.client)
        self.assertFalse(result["changed"])
        self.assertEqual(self.web.count("cardinfo.php"), 1)       # not downloaded a second time today
        self.assertEqual(status.meta_get(self.conn, "ygoprodeck_version"), "148.14")

    def test_a_failing_source_keeps_the_last_good_data_and_sets_last_error(self):
        self.serve()
        catalog.sync(self.conn, self.client)
        good = status.get(self.conn, "ygoprodeck")["last_ok"]
        cards_before = self.one("SELECT COUNT(*) FROM cards")
        self.web.routes[VER] = (500, b"")
        with self.assertRaises(net.NetError):
            catalog.sync(self.conn, self.client)
        row = status.get(self.conn, "ygoprodeck")
        self.assertEqual(row["last_ok"], good)
        self.assertIn("server error 500", row["last_error"])
        self.assertEqual(row["detail"]["cards"], 12)              # the good run's detail is still there
        self.assertEqual(self.one("SELECT COUNT(*) FROM cards"), cards_before)

    def test_a_broken_card_list_changes_nothing(self):
        self.serve()
        catalog.sync(self.conn, self.client)
        self.client.forget(catalog.URL_CARDS)
        self.web.routes[VER] = version("149.0")
        self.web.routes[catalog.URL_CARDS] = {"error": "No card matching your query was found"}
        with self.assertRaises(net.NetError):
            catalog.sync(self.conn, self.client)
        self.assertEqual(self.one("SELECT COUNT(*) FROM cards"), 12)
        self.assertIsNotNone(status.get(self.conn, "ygoprodeck")["last_error"])

    def test_banlist_table_wins_over_the_card_lists_own_flag(self):
        self.serve()
        catalog.sync(self.conn, self.client)
        self.conn.execute("INSERT INTO banlist (card_id, status, list_name) VALUES (55144522, 'Forbidden', 'T')")
        catalog.import_cards(self.conn, test_cards(), TEST_SETS)
        self.assertEqual(self.one("SELECT ban_tcg FROM cards WHERE card_id = 55144522"), "Forbidden")
        self.assertIsNone(self.one("SELECT ban_tcg FROM cards WHERE card_id = 89631139"))
        self.assertEqual(json.loads(status.meta_get(self.conn, "catalog_junk_codes")), {"L5DD-ENC09": [14558127]})


if __name__ == "__main__":
    unittest.main()
