"""Deck files (.ydk): sections, leading zeros, alternate-art ids, the pick-a-printing flow."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))
import io_helpers as h  # noqa: E402

from ygocol import csvio, ydk  # noqa: E402

DECK = (b"#created by a test\n#main\n1001\n0001001\n900500\n1005\n\n#extra\n1006\n!side\n1001\n1007\n7777\n")


class TestParse(h.IoCase):
    def test_sections_and_leading_zeros(self):
        deck = ydk.parse(DECK)
        self.assertEqual(deck["main"], [1001, 1001, 900500, 1005])       # 0001001 -> 1001
        self.assertEqual(deck["extra"], [1006])
        self.assertEqual(deck["side"], [1001, 1007, 7777])

    def test_not_a_deck_file(self):
        for data in (b"", b"hello there\nthis is a letter\n", b"\x00\x01\x02", b"#main\n#extra\n!side\n",
                     b"#main\n" + b"1001\n" * 501):
            with self.assertRaises(csvio.ImportRefused):
                ydk.parse(data)

    def test_preview_maps_alternate_art_to_the_card(self):
        before = h.count_all(self.conn)
        result = ydk.preview(self.conn, DECK, "My Deck")
        cards = {c["card_id"]: c for c in result["cards"]}
        dragon = cards[1001]                                             # 1001 x2 + alternate art + side copy
        self.assertEqual((dragon["name"], dragon["main"], dragon["extra"], dragon["side"], dragon["count"]),
                         ("Io Test Dragon", 3, 0, 1, 4))
        self.assertNotIn(900500, cards)
        self.assertEqual({p["printing_id"] for p in dragon["printings"]}, {1, 2, 9})
        self.assertEqual(dragon["printings"][0]["printing_id"], 9)        # the newest set first
        self.assertEqual((dragon["status"], dragon["picked"]), ("not_added", None))
        self.assertEqual(cards[7777]["status"], "unknown_card")
        self.assertEqual(cards[1006]["extra"], 1)
        self.assertEqual(result["counts"], {"cards": 5, "copies": 8, "ready": 0, "already_there": 0, "not_added": 4,
                                            "unknown_card": 1, "main": 4, "extra": 1, "side": 3})
        self.assertEqual((result["list_name"], result["list_exists"]), ("My Deck", False))
        self.assertEqual(h.count_all(self.conn), before)

    def test_a_pick_must_be_a_printing_of_that_card(self):
        with self.assertRaises(csvio.ImportRefused):
            ydk.preview(self.conn, DECK, picks={1001: 6})
        with self.assertRaises(csvio.ImportRefused):
            ydk.preview(self.conn, DECK, picks={4242: 1})
        self.assertEqual(ydk.parse_picks_text("1001:2, 1005:6"), {"1001": "2", "1005": "6"})


@unittest.skipUnless(h.HAVE_COLLECTION, "B1's collection module is not there yet")
class TestImport(h.IoCase):
    def test_dry_run_with_picks_writes_nothing(self):
        before = h.count_all(self.conn)
        result = ydk.import_ydk(self.conn, DECK, dry_run=True, picks={"1001": 2})
        self.assertEqual(result["counts"]["ready"], 1)
        self.assertEqual(h.count_all(self.conn), before)

    def test_no_picks_adds_nothing(self):
        result = ydk.import_ydk(self.conn, DECK, dry_run=False, list_name="My Deck")
        self.assertEqual(result["added"], {"rows": 0, "cards": 0})
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM items").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM lists WHERE name = 'My Deck'").fetchone()[0], 0)

    def test_picked_cards_become_one_batch_in_a_named_list(self):
        from ygocol import collection
        picks = {"1001": 2, "1005": {"printing_id": 6, "edition": "1st Edition", "condition": "LP"}}
        result = ydk.import_ydk(self.conn, DECK, dry_run=False, list_name="My Deck", picks=picks)
        self.assertEqual(result["added"], {"rows": 2, "cards": 5})
        deck_list = h.list_id(self.conn, "My Deck")
        items = {r["printing_id"]: dict(r) for r in self.conn.execute("SELECT * FROM items")}
        self.assertEqual((items[2]["quantity"], items[2]["edition"], items[2]["condition"], items[2]["list_id"]),
                         (4, "Unknown", "NM", deck_list))
        self.assertIn("main 3, side 1", items[2]["notes"])
        self.assertEqual((items[6]["quantity"], items[6]["edition"], items[6]["condition"]),
                         (1, "1st Edition", "LP"))
        states = {c["card_id"]: c["status"] for c in result["cards"]}
        self.assertEqual(states, {1001: "added", 1005: "added", 1006: "not_added", 1007: "not_added",
                                  7777: "unknown_card"})
        collection.undo(self.conn, result["change_id"])                  # one undo for the whole deck
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM items WHERE status = 'owned'").fetchone()[0], 0)

    def test_default_list_is_deck(self):
        result = ydk.import_ydk(self.conn, DECK, dry_run=False, picks={"1007": 8})
        self.assertEqual(result["list_name"], "Deck")
        self.assertEqual(self.conn.execute("SELECT list_id FROM items").fetchone()[0], h.list_id(self.conn, "Deck"))


if __name__ == "__main__":
    unittest.main()
