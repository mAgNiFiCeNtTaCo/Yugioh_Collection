"""Core tests: the collection rules (collection.py, settings.py, refdata.py). No server, no network."""
import types
import unittest

import test_core_support as support
from ygocol import collection, db, refdata, settings


class Base(unittest.TestCase):
    def setUp(self):
        self.folder = support.temp_data()
        self.guard = support.NoValuation()
        self.guard.__enter__()
        self.conn = db.connect()
        self.p = support.seed(self.conn)

    def tearDown(self):
        self.conn.close()
        self.guard.__exit__(None, None, None)
        support.drop_data(self.folder)

    # helpers
    def add(self, key="ultra", **fields):
        fields.setdefault("printing_id", self.p[key])
        return collection.add_item(self.conn, fields)

    def row(self, item_id):
        found = self.conn.execute("SELECT * FROM items WHERE item_id = ?", (item_id,)).fetchone()
        return dict(found) if found is not None else None

    def owned_ids(self, **filters):
        return sorted(i["item_id"] for i in collection.list_items(self.conn, filters)["items"])

    def log_count(self):
        return self.conn.execute("SELECT COUNT(*) FROM change_log").fetchone()[0]

    def refused(self, call, *words):
        with self.assertRaises(collection.ValidationError) as caught:
            call()
        message = str(caught.exception)
        for word in words:
            self.assertIn(word, message)
        return caught.exception


class AddAndView(Base):
    def test_add_gives_the_whole_view_and_logs_it(self):
        got = self.add(quantity=2, paid_total_cents=1000, edition="1st Edition")
        item = got["item"]
        self.assertFalse(got["merged"])
        self.assertEqual(item["name"], "Azure Test Wyrm")
        self.assertEqual((item["set_code"], item["set_name"], item["rarity"]),
                         ("TSTL-EN001", "Test Legends", "Ultra Rare"))
        self.assertEqual((item["kind"], item["frame"], item["attribute"], item["level"], item["archetype"]),
                         ("Monster", "effect", "LIGHT", 8, "Testwyrm"))
        self.assertEqual(item["image_id"], 900001)              # the card's first artwork
        self.assertIsNone(item["own_image_id"])
        self.assertIs(item["is_manual"], False)
        self.assertIsNone(item["est_cents"])                    # no price data, never 0
        self.assertIsNone(item["total_value_cents"])
        self.assertEqual(item["cost_total_cents"], 1000)
        self.assertIs(item["cost_known"], True)
        self.assertIsNone(item["gain_cents"])
        self.assertEqual((item["quantity"], item["edition"], item["status"]), (2, "1st Edition", "owned"))
        log = collection.changes(self.conn)
        self.assertEqual(log["total"], 1)
        change = log["changes"][0]
        self.assertEqual((change["action"], change["before"], change["change_id"]), ("add", None, got["change_id"]))
        self.assertEqual(change["after"], self.row(item["item_id"]))
        self.assertIn("Azure Test Wyrm", change["summary"])

    def test_defaults_come_from_settings(self):
        item = self.add()["item"]
        self.assertEqual((item["edition"], item["language"], item["condition"], item["quantity"], item["list_id"]),
                         ("Unknown", "EN", "NM", 1, collection.lists(self.conn)["lists"][0]["list_id"]))  # every card is in a profile
        list_id = collection.lists(self.conn)["lists"][0]["list_id"]
        settings.update(self.conn, {"default_list_id": list_id, "default_language": "JP", "default_condition": "LP"})
        item = self.add("spell")["item"]
        self.assertEqual((item["language"], item["condition"], item["list_id"]), ("JP", "LP", list_id))
        self.assertEqual(self.add("trap", list_id=None)["item"]["list_id"], list_id)     # none picked: the default profile

    def test_own_picture_must_belong_to_the_card(self):
        item = self.add(image_id=900091)["item"]
        self.assertEqual((item["image_id"], item["own_image_id"]), (900091, 900091))
        self.refused(lambda: self.add(image_id=900002), "picture")

    def test_gain_and_value_follow_the_estimate(self):
        item = self.add(quantity=3, paid_total_cents=900, grading_fee_cents=100)["item"]
        support.price(self.conn, item["item_id"], 500)
        view = collection.get_item(self.conn, item["item_id"])
        self.assertEqual((view["est_cents"], view["total_value_cents"], view["cost_total_cents"], view["gain_cents"]),
                         (500, 1500, 1000, 500))
        unknown = self.add("spell")["item"]                      # nothing paid was entered
        support.price(self.conn, unknown["item_id"], 500)
        view = collection.get_item(self.conn, unknown["item_id"])
        self.assertEqual((view["cost_total_cents"], view["cost_known"], view["gain_cents"]), (0, False, None))


class MergeOnAdd(Base):
    def test_same_details_join_the_row(self):
        first = self.add(quantity=1, paid_total_cents=250)
        second = self.add(quantity=2, paid_total_cents=501, insurance_cents=7)
        self.assertTrue(second["merged"])
        self.assertEqual(second["item"]["item_id"], first["item"]["item_id"])
        self.assertEqual((second["item"]["quantity"], second["item"]["paid_total_cents"],
                          second["item"]["insurance_cents"]), (3, 751, 7))
        self.assertEqual(self.owned_ids(), [first["item"]["item_id"]])
        self.assertEqual(self.log_count(), 2)

    def test_anything_different_makes_its_own_row(self):
        base = self.add()["item"]["item_id"]
        list_id = collection.lists(self.conn)["lists"][1]["list_id"]
        others = [
            self.add(condition="LP"), self.add(edition="1st Edition"), self.add(language="JP"),
            self.add(extended_art=True), self.add(flagged_fake=True), self.add(list_id=list_id),
            self.add(is_graded=True, grader="PSA", grade="10", cert_number="A1"),
            self.add(is_graded=True, grader="PSA", grade="10", cert_number="A2"),
            self.add("secret"),                                    # same set code, other rarity: never merged
            self.add(merge=False),
        ]
        ids = [o["item"]["item_id"] for o in others]
        self.assertFalse(any(o["merged"] for o in others))
        self.assertEqual(len(set(ids + [base])), 11)
        again = self.add(is_graded=True, grader="PSA", grade="10", cert_number="A2")
        self.assertTrue(again["merged"])
        self.assertEqual(again["item"]["item_id"], ids[7])

    def test_undo_of_a_merged_add_takes_only_those_copies_back(self):
        first = self.add(quantity=2, paid_total_cents=400)
        before = self.row(first["item"]["item_id"])
        second = self.add(quantity=5, paid_total_cents=1000)
        collection.undo(self.conn, second["change_id"])
        self.assertEqual(self.row(first["item"]["item_id"]), before)


class Validation(Base):
    def test_bad_input_is_refused_in_plain_words_and_nothing_is_saved(self):
        good = self.add()["item"]["item_id"]                     # proof that a good add is saved and logged
        self.assertEqual(self.owned_ids(), [good])
        self.assertEqual(self.log_count(), 1)
        for quantity in (0, -1, -50, 1.5, "2", True, None):
            self.refused(lambda q=quantity: self.add(quantity=q, merge=False), "1 or more")
        self.refused(lambda: self.add(rarity="Secret Rare"), "rarity", "Ultra Rare")
        self.refused(lambda: self.add(edition="First"), "edition")
        self.refused(lambda: self.add(language="English"), "language")
        self.refused(lambda: self.add(condition="Mint"), "condition")
        self.refused(lambda: self.add(is_graded=True), "grader")
        self.refused(lambda: self.add(is_graded=True, grader="PSA"), "grade")
        self.refused(lambda: self.add(is_graded=True, grader="ACME", grade="9"), "grader")
        self.refused(lambda: self.add(grader="PSA", grade="9"), "Graded")
        self.refused(lambda: self.add(paid_total_cents=-1), "negative")
        self.refused(lambda: self.add(paid_total_cents=12.5), "whole cents")
        self.refused(lambda: self.add(insurance_cents="100"), "whole cents")
        self.refused(lambda: self.add(acquired_on="2026-02-30"), "date")
        self.refused(lambda: self.add(acquired_on="12/08/2026"), "date")
        self.refused(lambda: self.add(colour="blue"), "does not know the detail called colour")
        self.refused(lambda: self.add(list_id=99999), "list")
        self.refused(lambda: self.add(photo="../secrets.json"), "photo")
        self.refused(lambda: collection.add_item(self.conn, {"quantity": 1}), "Pick a card")
        self.refused(lambda: collection.add_item(self.conn, {"printing_id": 424242}), "printing")
        self.refused(lambda: collection.add_item(self.conn, {"printing_id": self.p["ultra"],
                                                             "sold_total_cents": 5}), "sold")
        self.assertEqual(self.owned_ids(), [good])
        self.assertEqual(self.log_count(), 1)
        self.assertEqual(self.row(good)["quantity"], 1)

    def test_matching_rarity_and_good_values_pass(self):
        item = self.add(rarity="Ultra Rare", is_graded=True, grader="BGS", grade=9.5, cert_number=" 0012 ",
                        acquired_on="2026-12-08", notes="  from a trade  ", photo="scan_0001.jpg",
                        paid_total_cents=0)["item"]
        self.assertEqual((item["grade"], item["cert_number"], item["notes"], item["photo"], item["paid_total_cents"]),
                         ("9.5", "0012", "from a trade", "scan_0001.jpg", 0))

    def test_edit_refuses_quantity_zero_and_offers_delete(self):
        item_id = self.add(quantity=2)["item"]["item_id"]
        for quantity in (0, -3):
            error = self.refused(lambda q=quantity: collection.update_item(self.conn, item_id, {"quantity": q}),
                                 "1 or more", "delete")
            self.assertEqual(error.http_status, 400)
        self.assertEqual(self.row(item_id)["quantity"], 2)


class EditDeleteRestoreUndo(Base):
    def test_edit_then_undo_puts_the_row_back_exactly(self):
        added = self.add(quantity=2, paid_total_cents=300)
        item_id = added["item"]["item_id"]
        before = self.row(item_id)
        changed = collection.update_item(self.conn, item_id, {"quantity": 5, "condition": "MP", "notes": "bent"})
        self.assertEqual((changed["item"]["quantity"], changed["item"]["condition"]), (5, "MP"))
        self.assertIsNotNone(changed["change_id"])
        undone = collection.undo(self.conn, changed["change_id"])
        self.assertEqual(self.row(item_id), before)
        self.assertTrue(undone["undone"]["undone"])
        log = collection.changes(self.conn, item_id=item_id)["changes"]
        self.assertEqual([c["action"] for c in log], ["undo", "edit", "add"])
        self.refused(lambda: collection.undo(self.conn, changed["change_id"]), "already undone")
        self.refused(lambda: collection.undo(self.conn, log[0]["change_id"]), "cannot be undone")
        with self.assertRaises(collection.NotFound):
            collection.undo(self.conn, 987654)

    def test_an_edit_that_changes_nothing_writes_nothing(self):
        item_id = self.add()["item"]["item_id"]
        got = collection.update_item(self.conn, item_id, {"condition": "NM"})
        self.assertIsNone(got["change_id"])
        self.assertEqual(self.log_count(), 1)

    def test_delete_restore_and_undo_of_each(self):
        item_id = self.add(quantity=4)["item"]["item_id"]
        self.assertEqual(self.owned_ids(), [item_id])              # it can be seen before it is deleted
        deleted = collection.delete_item(self.conn, item_id)
        self.assertEqual(self.owned_ids(), [])
        self.assertEqual(self.owned_ids(status="deleted"), [item_id])
        self.assertEqual(self.row(item_id)["quantity"], 4)         # soft: the row is kept
        self.refused(lambda: collection.delete_item(self.conn, item_id), "already deleted")
        self.refused(lambda: collection.update_item(self.conn, item_id, {"quantity": 9}), "Restore")
        restored = collection.restore_item(self.conn, item_id)     # the deleted card comes back
        self.assertEqual(restored["item"]["status"], "owned")
        self.assertEqual(self.owned_ids(), [item_id])
        self.refused(lambda: collection.restore_item(self.conn, item_id), "not deleted")
        collection.undo(self.conn, restored["change_id"])          # undo the restore: deleted again
        self.assertEqual(self.owned_ids(), [])
        collection.undo(self.conn, deleted["change_id"])           # undo the delete: back once more
        self.assertEqual(self.owned_ids(), [item_id])
        self.assertEqual(self.row(item_id)["status"], "owned")

    def test_undo_of_an_add_takes_the_row_out(self):
        added = self.add()
        item_id = added["item"]["item_id"]
        self.assertIsNotNone(self.row(item_id))
        collection.undo(self.conn, added["change_id"])
        self.assertIsNone(self.row(item_id))
        with self.assertRaises(collection.NotFound):
            collection.get_item(self.conn, item_id)

    def test_undo_is_refused_when_the_row_changed_since(self):
        added = self.add()
        item_id = added["item"]["item_id"]
        edited = collection.update_item(self.conn, item_id, {"quantity": 3})
        now = self.row(item_id)
        with self.assertRaises(collection.Clash) as caught:
            collection.undo(self.conn, added["change_id"])
        self.assertEqual(caught.exception.http_status, 409)
        self.assertIn("newer changes first", str(caught.exception))
        self.assertEqual(self.row(item_id), now)
        newest = collection.undo(self.conn)                         # no id: the newest change that can be undone
        self.assertEqual(newest["undone"]["change_id"], edited["change_id"])
        self.assertEqual(collection.undo(self.conn)["undone"]["change_id"], added["change_id"])
        self.assertIsNone(self.row(item_id))
        self.refused(lambda: collection.undo(self.conn), "nothing to undo")

    def test_every_write_has_its_log_row(self):
        a = self.add(quantity=3)["item"]["item_id"]
        b = self.add("spell", merge=False)["item"]["item_id"]
        collection.update_item(self.conn, a, {"condition": "LP"})
        collection.move_items(self.conn, [a, b], collection.lists(self.conn)["lists"][1]["list_id"])
        collection.sell_item(self.conn, a, {"quantity": 1, "sold_total_cents": 100})
        collection.delete_item(self.conn, b)
        collection.restore_item(self.conn, b)
        actions = [r[0] for r in self.conn.execute("SELECT action FROM change_log ORDER BY change_id")]
        self.assertEqual(actions, ["add", "add", "edit", "move", "move", "sell", "sell", "delete", "restore"])


class Selling(Base):
    def test_sell_part_splits_the_row_and_no_cent_is_lost(self):
        item_id = self.add(quantity=3, paid_total_cents=1000, grading_fee_cents=100, insurance_cents=1)["item"]["item_id"]
        before = self.row(item_id)
        got = collection.sell_item(self.conn, item_id, {"quantity": 1, "sold_total_cents": 500, "sold_fees_cents": 50,
                                                        "sold_on": "2026-12-01", "sold_platform": "Whatnot"})
        sold, left = got["sold_item"], got["remaining_item"]
        self.assertNotEqual(sold["item_id"], item_id)
        self.assertEqual(left["item_id"], item_id)
        self.assertEqual((sold["status"], sold["quantity"], sold["paid_total_cents"], sold["grading_fee_cents"],
                          sold["insurance_cents"]), ("sold", 1, 333, 33, 0))
        self.assertEqual((left["status"], left["quantity"], left["paid_total_cents"], left["grading_fee_cents"],
                          left["insurance_cents"]), ("owned", 2, 667, 67, 1))
        self.assertEqual((sold["sold_total_cents"], sold["sold_fees_cents"], sold["sold_on"], sold["sold_platform"]),
                         (500, 50, "2026-12-01", "Whatnot"))
        self.assertEqual(sold["gain_cents"], 500 - 50 - (333 + 33 + 0))
        self.assertEqual(self.owned_ids(), [item_id])
        self.assertEqual(self.owned_ids(status="sold"), [sold["item_id"]])
        collection.undo(self.conn, got["change_id"])               # joins back
        self.assertEqual(self.row(item_id), before)
        self.assertIsNone(self.row(sold["item_id"]))
        self.assertEqual(self.owned_ids(status="sold"), [])

    def test_sell_all_and_undo(self):
        item_id = self.add(quantity=2, paid_total_cents=999)["item"]["item_id"]
        before = self.row(item_id)
        got = collection.sell_item(self.conn, item_id, {"sold_total_cents": 0})
        self.assertIsNone(got["remaining_item"])
        self.assertEqual((got["sold_item"]["item_id"], got["sold_item"]["status"], got["sold_item"]["quantity"],
                          got["sold_item"]["paid_total_cents"], got["sold_item"]["sold_on"]),
                         (item_id, "sold", 2, 999, db.today()))
        self.assertEqual(self.owned_ids(), [])
        self.refused(lambda: collection.sell_item(self.conn, item_id, {"sold_total_cents": 5}), "own")
        collection.undo(self.conn, got["change_id"])
        self.assertEqual(self.row(item_id), before)

    def test_sale_refusals(self):
        item_id = self.add(quantity=2)["item"]["item_id"]
        sale = {"sold_total_cents": 100}
        self.refused(lambda: collection.sell_item(self.conn, item_id, dict(sale, quantity=3)), "only have 2")
        self.refused(lambda: collection.sell_item(self.conn, item_id, dict(sale, quantity=0)), "1 or more")
        self.refused(lambda: collection.sell_item(self.conn, item_id, dict(sale, quantity=-1)), "1 or more")
        self.refused(lambda: collection.sell_item(self.conn, item_id, {"quantity": 1}), "sold for")
        self.refused(lambda: collection.sell_item(self.conn, item_id, dict(sale, sold_total_cents=-5)), "negative")
        self.refused(lambda: collection.sell_item(self.conn, item_id, dict(sale, sold_platform="Car boot")), "place it was sold")
        self.refused(lambda: collection.sell_item(self.conn, item_id, dict(sale, sold_on="yesterday")), "date")
        self.assertEqual((self.row(item_id)["quantity"], self.row(item_id)["status"]), (2, "owned"))
        self.assertEqual(self.log_count(), 1)

    def test_costs_sum_to_the_cent_after_many_splits_and_a_merge(self):
        costs = {"paid_total_cents": 1000, "grading_fee_cents": 101, "grading_ship_cents": 5, "insurance_cents": 1}
        item_id = self.add(quantity=7, **costs)["item"]["item_id"]
        for _ in range(6):
            collection.sell_item(self.conn, item_id, {"quantity": 1, "sold_total_cents": 10})
        rows = [dict(r) for r in self.conn.execute("SELECT * FROM items")]
        self.assertEqual(len(rows), 7)
        self.assertEqual(sum(r["quantity"] for r in rows), 7)
        for key, total in costs.items():
            self.assertEqual(sum(r[key] for r in rows), total, key)
            self.assertTrue(all(r[key] >= 0 for r in rows), key)

        ids = [self.add("spell", quantity=q, paid_total_cents=paid, merge=False)["item"]["item_id"]
               for q, paid in ((1, 333), (2, 334), (3, 0))]
        originals = [self.row(i) for i in ids]
        merged = collection.merge_items(self.conn, ids)
        self.assertEqual((merged["item"]["item_id"], merged["item"]["quantity"], merged["item"]["paid_total_cents"]),
                         (ids[0], 6, 667))
        self.assertIsNone(self.row(ids[1]))
        self.assertIsNone(self.row(ids[2]))
        collection.undo(self.conn, merged["change_id"])            # splits back
        self.assertEqual([self.row(i) for i in ids], originals)


class MergeMoveDuplicates(Base):
    def test_merge_refusals(self):
        a = self.add(merge=False)["item"]["item_id"]
        b = self.add(merge=False)["item"]["item_id"]
        other_rarity = self.add("secret")["item"]["item_id"]
        worn = self.add(condition="HP")["item"]["item_id"]
        graded = self.add(is_graded=True, grader="CGC", grade="9")["item"]["item_id"]
        self.refused(lambda: collection.merge_items(self.conn, [a, other_rarity]), "different printings")
        self.refused(lambda: collection.merge_items(self.conn, [a, worn]), "condition")
        self.refused(lambda: collection.merge_items(self.conn, [a, graded]), "graded")
        self.refused(lambda: collection.merge_items(self.conn, [a]), "at least 2")
        self.refused(lambda: collection.merge_items(self.conn, [a, a]), "at least 2")
        with self.assertRaises(collection.NotFound):
            collection.merge_items(self.conn, [a, 555555])
        collection.sell_item(self.conn, b, {"sold_total_cents": 1})
        self.refused(lambda: collection.merge_items(self.conn, [a, b]), "own")
        self.assertEqual(len(self.owned_ids()), 4)

    def test_duplicates_lists_rows_that_could_be_merged(self):
        a = self.add(merge=False)["item"]["item_id"]
        other = self.add("secret")["item"]["item_id"]
        self.assertEqual(self.owned_ids(), [a, other])              # the rows are there, and none is a duplicate yet
        self.assertEqual(collection.duplicates(self.conn)["groups"], [])
        list_id = collection.lists(self.conn)["lists"][2]["list_id"]
        b = self.add(merge=False, list_id=list_id, quantity=2)["item"]["item_id"]
        self.add(condition="LP")
        groups = collection.duplicates(self.conn)["groups"]
        self.assertEqual(len(groups), 1)
        self.assertEqual((groups[0]["item_ids"], groups[0]["quantity"], groups[0]["name"]), ([a, b], 3, "Azure Test Wyrm"))
        collection.merge_items(self.conn, groups[0]["item_ids"])
        self.assertEqual(collection.duplicates(self.conn)["groups"], [])

    def test_move_many_and_undo_together(self):
        a = self.add()["item"]["item_id"]
        b = self.add("spell")["item"]["item_id"]
        target = collection.lists(self.conn)["lists"][1]
        moved = collection.move_items(self.conn, [a, b], target["list_id"])
        self.assertEqual(moved["moved"], 2)
        self.assertEqual(self.owned_ids(list_id=target["list_id"]), [a, b])
        self.assertEqual(collection.get_item(self.conn, a)["list_name"], target["name"])
        self.assertEqual(collection.move_items(self.conn, [a, b], target["list_id"])["moved"], 0)
        self.refused(lambda: collection.move_items(self.conn, [a], 99999), "list")
        undone = collection.undo(self.conn, moved["change_id"])
        self.assertEqual(undone["changes"], 2)
        self.assertEqual(self.owned_ids(list_id=target["list_id"]), [])
        self.assertEqual(self.owned_ids(list_id=collection.lists(self.conn)["lists"][0]["list_id"]), [a, b])
        self.assertEqual(self.owned_ids(list_id=0), [])            # 0 = on no list: never for a new card
        self.refused(lambda: collection.move_items(self.conn, [a], None), "always stays in a profile")

    def test_import_batch_is_undone_as_one(self):
        kept = self.add(quantity=1)["item"]["item_id"]
        kept_before = self.row(kept)
        batch = collection.new_batch_id()
        with db.tx(self.conn):                                      # an import wraps all its rows in one transaction
            got = [collection.add_item(self.conn, {"printing_id": self.p[key], "quantity": q}, batch_id=batch,
                                       action="import") for key, q in (("ultra", 2), ("spell", 1), ("spell", 4))]
        self.assertEqual([g["merged"] for g in got], [True, False, True])
        self.assertEqual(self.row(kept)["quantity"], 3)
        self.assertEqual(len(self.owned_ids()), 2)
        undone = collection.undo(self.conn, got[1]["change_id"])
        self.assertEqual(undone["changes"], 3)
        self.assertEqual(self.owned_ids(), [kept])
        self.assertEqual(self.row(kept), kept_before)

    def test_a_failed_write_leaves_no_half_change(self):
        a = self.add()["item"]["item_id"]
        with self.assertRaises(collection.NotFound):
            collection.move_items(self.conn, [a, 777777], collection.lists(self.conn)["lists"][1]["list_id"])
        self.assertEqual(self.row(a)["list_id"], collection.lists(self.conn)["lists"][0]["list_id"])
        self.assertEqual(self.log_count(), 1)
        self.assertFalse(self.conn.in_transaction)


class ListsManualSettings(Base):
    def test_lists_counts_values_and_delete_rules(self):
        made = collection.add_list(self.conn, "  Trade   pile ")
        self.assertEqual(made["name"], "Trade pile")
        self.refused(lambda: collection.add_list(self.conn, "trade pile"), "already")
        self.refused(lambda: collection.add_list(self.conn, "   "), "name")
        a = self.add(quantity=3, list_id=made["list_id"])["item"]["item_id"]
        b = self.add("spell", quantity=1, list_id=made["list_id"])["item"]["item_id"]
        support.price(self.conn, a, 200)
        found = {entry["name"]: entry for entry in collection.lists(self.conn)["lists"]}
        self.assertEqual((found["Trade pile"]["cards"], found["Trade pile"]["value_cents"],
                          found["Trade pile"]["unpriced"]), (4, 600, 1))
        self.assertEqual((found["Binder"]["cards"], found["Binder"]["value_cents"]), (0, None))
        self.refused(lambda: collection.delete_list(self.conn, made["list_id"]), "4 cards", "Move")
        collection.update_list(self.conn, made["list_id"], {"name": "Trades"})
        collection.sell_item(self.conn, a, {"sold_total_cents": 100})
        self.refused(lambda: collection.move_items(self.conn, [b], None), "always stays in a profile")
        collection.move_items(self.conn, [b], found["Binder"]["list_id"])
        settings.update(self.conn, {"default_list_id": made["list_id"]})
        collection.delete_list(self.conn, made["list_id"])
        self.assertNotIn("Trades", [entry["name"] for entry in collection.lists(self.conn)["lists"]])
        self.assertIsNone(self.row(a)["list_id"])                   # the sold row is kept, without the list
        self.assertEqual(self.row(a)["status"], "sold")
        self.assertIsNone(settings.get(self.conn)["default_list_id"])
        self.assertEqual(collection.lists(self.conn)["unlisted"]["cards"], 0)      # owned cards are never unlisted

    def test_manual_card_then_link_when_the_printing_appears(self):
        self.refused(lambda: collection.add_manual_card(self.conn, {"name": ""}), "name")
        self.refused(lambda: collection.add_manual_card(self.conn, {"name": "X", "rarity": "Shiny"}), "rarity")
        self.refused(lambda: collection.add_manual_card(self.conn, {"name": "X", "card_id": 1}), "card")
        manual = collection.add_manual_card(self.conn, {"name": "Brand New Test Card", "set_code": "mock-en099",
                                                        "set_name": "Mock Origins", "rarity": "Secret Rare"})
        self.assertEqual(manual["set_code"], "MOCK-EN099")
        item = collection.add_item(self.conn, {"manual_id": manual["manual_id"], "quantity": 2})["item"]
        self.assertEqual((item["name"], item["set_code"], item["rarity"], item["is_manual"], item["printing_id"]),
                         ("Brand New Test Card", "MOCK-EN099", "Secret Rare", True, None))
        self.assertEqual(collection.manual_suggestions(self.conn)["suggestions"], [])
        with db.tx(self.conn):                                      # the next catalogue sync brings the real printing
            self.conn.execute("INSERT INTO cards (card_id, name, kind, frame, updated_at) VALUES (900099, "
                              "'Brand New Test Card', 'Spell', 'spell', ?)", (db.now_iso(),))
            printing_id = self.conn.execute(
                "INSERT INTO printings (card_id, set_code, set_name, rarity, source) VALUES (900099, 'MOCK-EN099', "
                "'Mock Origins', 'Secret Rare', 'manual')").lastrowid
        suggestions = collection.manual_suggestions(self.conn)["suggestions"]
        self.assertEqual([(s["manual"]["manual_id"], [p["printing_id"] for p in s["printings"]]) for s in suggestions],
                         [(manual["manual_id"], [printing_id])])
        linked = collection.link_manual_card(self.conn, manual["manual_id"], printing_id)
        self.assertEqual(linked["items_linked"], 1)
        view = collection.get_item(self.conn, item["item_id"])
        self.assertEqual((view["printing_id"], view["manual_id"], view["is_manual"], view["kind"]),
                         (printing_id, manual["manual_id"], False, "Spell"))
        self.assertEqual(collection.manual_suggestions(self.conn)["suggestions"], [])
        again = collection.add_item(self.conn, {"printing_id": printing_id})        # joins the linked row
        self.assertTrue(again["merged"])
        collection.undo(self.conn, again["change_id"])
        collection.undo(self.conn, linked["change_id"])
        self.assertIsNone(self.row(item["item_id"])["printing_id"])
        self.assertIsNone(collection.manual_cards(self.conn)["manual_cards"][0]["linked_printing_id"])

    def test_settings_defaults_checks_and_unknown_keys(self):
        current = settings.get(self.conn)
        self.assertEqual(current, settings.DEFAULTS)
        self.assertEqual(set(current), {
            "condition_factors", "half_life_days", "backup_dir", "backup_keep", "whatnot_sales_enabled",
            "default_list_id", "default_language", "default_condition", "page_size", "currency_display",
            "price_refresh_hours", "keep_scan_photos", "scan_use_ollama", "tcg_photos", "card_art_background", "notify_pc"})
        changed = settings.update(self.conn, {"half_life_days": 21, "condition_factors": {"LP": 0.8},
                                              "whatnot_sales_enabled": True, "backup_dir": "E:\\Backups"})
        self.assertEqual((changed["half_life_days"], changed["condition_factors"]["LP"],
                          changed["condition_factors"]["NM"], changed["whatnot_sales_enabled"]), (21, 0.8, 1.0, True))
        bad = [{"api_key": "x"}, {"pin": "123456"}, {"half_life_days": 0}, {"half_life_days": "14"},
               {"page_size": 100000}, {"currency_display": "EUR"}, {"default_list_id": 99999},
               {"default_condition": "Mint"}, {"condition_factors": {"NM": -1}}, {"condition_factors": {"XX": 1}},
               {"keep_scan_photos": "yes"}, {"backup_dir": "backups"}, {"backup_keep": 2, "nonsense": 1}]
        for change in bad:
            with self.assertRaises(settings.SettingsError, msg=change):
                settings.update(self.conn, change)
        self.assertEqual(settings.get(self.conn), changed)          # a refused save changes nothing
        self.assertEqual(settings.DEFAULTS["half_life_days"], 14)   # the defaults themselves were not touched


class FiltersAndPaging(Base):
    def setUp(self):
        super().setUp()
        lists = collection.lists(self.conn)["lists"]
        self.binder = lists[1]["list_id"]          # not the first profile: that is where unpicked cards go
        add = self.add
        self.ids = {
            "ultra": add("ultra", quantity=2, edition="1st Edition", paid_total_cents=500, list_id=self.binder),
            "secret": add("secret", is_graded=True, grader="PSA", grade="10", paid_total_cents=4000),
            "common": add("common", condition="LP", language="JP"),
            "fusion": add("fusion", flagged_fake=True),
            "spell": add("spell", quantity=5),
            "trap": add("trap"),
            "pendulum": add("pendulum", edition="Unlimited"),
        }
        self.ids = {k: v["item"]["item_id"] for k, v in self.ids.items()}
        for key, cents in (("ultra", 1000), ("secret", 9000), ("common", 50), ("spell", 20)):
            support.price(self.conn, self.ids[key], cents)

    def names(self, **filters):
        return [i["name"] + "|" + i["rarity"] for i in collection.list_items(self.conn, filters)["items"]]

    def found(self, **filters):
        got = {i["item_id"] for i in collection.list_items(self.conn, filters)["items"]}
        return {k for k, v in self.ids.items() if v in got}

    def test_each_filter(self):
        self.assertEqual(len(self.found()), 7)
        self.assertEqual(self.found(q="wyrm"), {"ultra", "secret", "common", "fusion"})
        self.assertEqual(self.found(q="TSTL-EN001"), {"ultra", "secret"})
        self.assertEqual(self.found(q="tstlen001"), {"ultra", "secret"})
        self.assertEqual(self.found(q="0I0-ENOO1"), {"trap"})        # look-alike letters and digits
        self.assertEqual(self.found(q="old box"), {"trap", "pendulum"})
        self.assertEqual(self.found(q="100%"), set())
        self.assertEqual(self.found(kind="Spell"), {"spell"})
        self.assertEqual(self.found(kind="Trap"), {"trap"})
        self.assertEqual(self.found(frame="fusion"), {"fusion"})
        self.assertEqual(self.found(frame="pendulum"), {"pendulum"})
        self.assertEqual(self.found(archetype="Testwyrm"), {"ultra", "secret", "common", "fusion"})
        self.assertEqual(self.found(attribute="DARK"), {"fusion"})
        self.assertEqual(self.found(level="8"), {"ultra", "secret", "common"})
        self.assertEqual(self.found(set="Mock Origins"), {"common", "spell"})
        self.assertEqual(self.found(year="2019"), {"trap", "pendulum"})
        self.assertEqual(self.found(rarity="Common"), {"common", "spell", "pendulum"})
        self.assertEqual(self.found(edition="1st Edition"), {"ultra"})
        self.assertEqual(self.found(condition="LP"), {"common"})
        self.assertEqual(self.found(language="JP"), {"common"})
        self.assertEqual(self.found(graded="1"), {"secret"})
        self.assertEqual(self.found(graded=0) | {"secret"}, set(self.ids))
        self.assertEqual(self.found(min_value="1000"), {"ultra", "secret"})
        self.assertEqual(self.found(max_value=50), {"common", "spell"})
        self.assertEqual(self.found(flagged="1"), {"fusion"})
        self.assertEqual(self.found(list_id=self.binder), {"ultra"})
        self.assertEqual(self.found(rarity="Common", set="Mock Origins", language="EN"), {"spell"})
        for bad in ({"status": "lost"}, {"sort": "colour"}, {"dir": "up"}, {"page": "0"}, {"page": "x"},
                    {"level": "eight"}, {"kind": "Dragon"}, {"frame": "shiny"}):
            self.refused(lambda b=bad: collection.list_items(self.conn, b))

    def test_sorting_paging_and_totals(self):
        by_value = self.names(sort="value", dir="desc")
        self.assertEqual(by_value[:4], ["Azure Test Wyrm|Secret Rare", "Azure Test Wyrm|Ultra Rare",
                                        "Azure Test Wyrm|Common", "Practice Spell of Sorting|Common"])
        self.assertEqual(len(by_value), 7)                          # cards without a price come last, not first
        self.assertEqual(self.names(sort="value", dir="asc")[0], "Practice Spell of Sorting|Common")
        self.assertEqual(self.names(sort="total_value")[0:2], ["Azure Test Wyrm|Secret Rare", "Azure Test Wyrm|Ultra Rare"])
        self.assertEqual(self.names(sort="name")[0], "Azure Test Wyrm|Ultra Rare")
        self.assertEqual(self.names(sort="quantity", dir="desc")[0], "Practice Spell of Sorting|Common")
        self.assertEqual(self.names(sort="set_code")[0], "Azure Test Wyrm|Common")
        self.assertEqual(self.names(sort="gain", dir="desc")[0], "Azure Test Wyrm|Secret Rare")
        self.assertEqual(self.names(sort="added", dir="asc")[0], "Azure Test Wyrm|Ultra Rare")

        seen, total = [], None
        for page in (1, 2, 3, 4):
            got = collection.list_items(self.conn, {"sort": "name", "page": page, "page_size": 3})
            seen += [i["item_id"] for i in got["items"]]
            self.assertEqual((got["total"], got["page"], got["page_size"]), (7, page, 3))
            total = got["totals"]
        self.assertEqual(sorted(seen), sorted(self.ids.values()))   # every row once across the pages
        self.assertEqual(len(seen), 7)
        want = {"cards": 12, "value_cents": 2 * 1000 + 9000 + 50 + 5 * 20, "cost_cents": 4500,
                "priced": 9, "unpriced": 3}                          # totals cover the whole set, not one page
        self.assertEqual({k: total[k] for k in want}, want)
        self.assertEqual(collection.list_items(self.conn, {"page_size": 5000})["page_size"], 200)
        self.assertEqual(collection.list_items(self.conn, {})["page_size"], 60)
        none_priced = collection.list_items(self.conn, {"kind": "Trap"})["totals"]
        self.assertEqual((none_priced["value_cents"], none_priced["unpriced"]), (None, 1))   # null, never 0

    def test_filter_boxes_offer_only_what_is_owned(self):
        boxes = refdata.owned_filters(self.conn)
        self.assertEqual(boxes["archetypes"], ["Mockery", "Testwyrm"])
        self.assertEqual(boxes["attributes"], ["DARK", "LIGHT", "WIND"])
        self.assertEqual(boxes["levels"], [4, 7, 8])
        self.assertEqual(boxes["sets"], ["Mock Origins", "Old Box", "Test Legends"])
        self.assertEqual(boxes["years"], [2026, 2024, 2019])
        self.assertEqual(boxes["rarities"], ["Common", "Rare", "Super Rare", "Ultra Rare", "Secret Rare"])
        collection.delete_item(self.conn, self.ids["trap"])
        collection.sell_item(self.conn, self.ids["pendulum"], {"sold_total_cents": 100})
        collection.sell_item(self.conn, self.ids["fusion"], {"sold_total_cents": 100})
        boxes = refdata.owned_filters(self.conn)
        self.assertEqual(boxes["archetypes"], ["Testwyrm"])
        self.assertEqual(boxes["attributes"], ["LIGHT"])
        self.assertEqual(boxes["years"], [2026, 2024])
        self.assertEqual(boxes["rarities"], ["Common", "Ultra Rare", "Secret Rare"])


class Reference(Base):
    def test_search_by_name_code_and_set(self):
        got = refdata.search(self.conn, "test wyrm")
        self.assertEqual([c["name"] for c in got["cards"]], ["Azure Test Wyrm", "Crimson Test Wyrm"])
        self.assertEqual((got["cards"][0]["image_id"], got["cards"][0]["printings_count"]), (900001, 3))
        self.assertEqual(refdata.search(self.conn, "900004")["cards"][0]["name"], "Mock Trap Door")
        self.assertEqual(refdata.search(self.conn, "zzzz no such card"), {"cards": [], "printings": []})
        self.assertEqual(refdata.search(self.conn, "x"), {"cards": [], "printings": []})

        def codes(q):
            return sorted({p["set_code"] for p in refdata.search(self.conn, q)["printings"]})
        self.assertEqual(codes("OIO-EN001"), ["OIO-EN001"])
        for typed in ("0I0-EN00I", "oio-enoo1", "OIOEN001", "010en001", "O1O EN001"):
            self.assertEqual(codes(typed), ["OIO-EN001"], typed)   # O/0, I/1, no dash, lower case, a space
        self.assertEqual(codes("TSTL-EN"), ["TSTL-EN001", "TSTL-EN002"])
        self.assertEqual(codes("tstlen00"), ["TSTL-EN001", "TSTL-EN002"])
        self.assertEqual(codes("EN020"), ["MOCK-EN020"])
        self.assertEqual(codes("Mock Origins"), ["MOCK-EN010", "MOCK-EN020"])
        self.assertEqual(codes("QQQQ-EN999"), [])
        both = refdata.search(self.conn, "TSTL-EN001")["printings"]
        self.assertEqual(sorted(p["rarity"] for p in both), ["Secret Rare", "Ultra Rare"])

    def test_printing_view_card_detail_and_by_code(self):
        view = refdata.printing_view(self.conn, self.p["ultra"])
        self.assertEqual(view, {
            "printing_id": self.p["ultra"], "card_id": 900001, "name": "Azure Test Wyrm", "set_code": "TSTL-EN001",
            "set_name": "Test Legends", "rarity": "Ultra Rare", "region": "EN", "source": "manual",
            "editions": ["1st Edition", "Unlimited"], "tcg_product_id": None, "tcg_date": "2024-05-01",
            "image_id": 900001, "products": []})
        self.assertEqual(refdata.printing_view(self.conn, self.p["secret"])["editions"], [])   # empty = unknown
        self.assertIsNone(refdata.printing_view(self.conn, 424242))
        detail = refdata.card_detail(self.conn, 900001)
        self.assertEqual(detail["card"]["name"], "Azure Test Wyrm")
        self.assertEqual(detail["artworks"], [900001, 900091])
        self.assertEqual([(s["set_code"], s["tcg_date"], len(s["printings"])) for s in detail["sets"]],
                         [("MOCK-EN010", "2026-02-10", 1), ("TSTL-EN001", "2024-05-01", 2)])   # newest set first
        self.assertIsNone(refdata.card_detail(self.conn, 1))
        self.assertEqual(len(refdata.by_code(self.conn, "tstl-en001")), 2)
        self.assertEqual([p["set_code"] for p in refdata.by_code(self.conn, "0IO-ENOOI")], ["OIO-EN001"])
        self.assertEqual(refdata.by_code(self.conn, "TSTL-EN"), [])   # by-code is one exact code, not a search
        self.assertEqual(refdata.norm_code("ra01-enoo8"), "RA01EN008")

    def test_rarities_and_status(self):
        names = [r["name"] for r in refdata.rarities()]
        self.assertEqual(len(names), 45)
        self.assertEqual(len(set(names)), 45)
        self.assertEqual(names[0], "Common")
        self.assertIn("Quarter Century Secret Rare", names)
        self.assertIn("Prismatic Collector's Rare", names)
        self.assertTrue(all(isinstance(r["how"], str) for r in refdata.rarities()))
        state = refdata.status(self.conn)
        self.assertEqual((state["cards"], state["printings"], state["pictures"], state["data_dir_ok"]),
                         (5, 7, 2, True))
        self.assertIn(state["scanner"], ("ready", "loading", "off"))
        self.assertEqual(state["sources"], [])


class ValuationHook(unittest.TestCase):
    def test_prices_are_worked_out_again_after_add_edit_and_sell(self):
        calls = []
        fake = types.ModuleType("ygocol.valuation")
        fake.revalue = lambda conn, item_ids=None: calls.append(list(item_ids)) or len(item_ids)
        folder = support.temp_data()
        try:
            with support.NoValuation(fake):
                conn = db.connect()
                p = support.seed(conn)
                item_id = collection.add_item(conn, {"printing_id": p["ultra"], "quantity": 3})["item"]["item_id"]
                collection.update_item(conn, item_id, {"condition": "LP"})
                sold = collection.sell_item(conn, item_id, {"quantity": 1, "sold_total_cents": 10})
                self.assertEqual(calls, [[item_id], [item_id], [sold["sold_item"]["item_id"], item_id]])
                fake.revalue = lambda conn, item_ids=None: 1 / 0     # another station's bug must not lose the change
                changed = collection.update_item(conn, item_id, {"condition": "MP"})
                self.assertEqual(changed["item"]["condition"], "MP")
                conn.close()
        finally:
            support.drop_data(folder)


class OwnAskingPrice(Base):
    """The owner's own asking price for one copy (schema version 5): kept, checked, never the value."""

    def test_kept_changed_and_cleared(self):
        item = self.add(ask_cents=10000000)["item"]
        self.assertEqual(item["ask_cents"], 10000000)
        self.assertIsNone(item["est_cents"])                    # an asking price is never the value
        got = collection.update_item(self.conn, item["item_id"], {"ask_cents": 7500000})
        self.assertEqual(self.row(item["item_id"])["ask_cents"], 7500000)
        said = self.conn.execute("SELECT summary FROM change_log WHERE change_id = ?", (got["change_id"],)).fetchone()[0]
        self.assertIn("your asking price", said)
        collection.update_item(self.conn, item["item_id"], {"ask_cents": None})
        self.assertIsNone(self.row(item["item_id"])["ask_cents"])

    def test_checked_like_any_amount(self):
        self.refused(lambda: self.add(ask_cents=-1), "your asking price", "negative")
        self.refused(lambda: self.add(ask_cents="100"), "your asking price", "whole cents")
        self.refused(lambda: self.add(ask_cents=collection.MAX_CENTS + 1), "too large")

    def test_an_older_database_gets_the_column(self):
        self.conn.execute("ALTER TABLE items DROP COLUMN ask_cents")
        self.conn.execute("PRAGMA user_version = 4")
        self.conn.close()
        self.conn = db.connect()
        self.assertEqual(self.conn.execute("PRAGMA user_version").fetchone()[0], 5)
        self.assertIn("ask_cents", [r[1] for r in self.conn.execute("PRAGMA table_info(items)")])


class EveryCardInAProfile(Base):
    """The owner's rule of 2026-12-11: a card is never only under All cards."""

    def test_no_profile_picked_means_the_default_else_the_first(self):
        lists = collection.lists(self.conn)["lists"]
        self.assertEqual(self.add()["item"]["list_id"], lists[0]["list_id"])
        settings.update(self.conn, {"default_list_id": lists[2]["list_id"]})
        self.assertEqual(self.add("spell")["item"]["list_id"], lists[2]["list_id"])
        self.assertEqual(self.add("trap", list_id=lists[1]["list_id"])["item"]["list_id"], lists[1]["list_id"])

    def test_a_first_profile_is_made_when_there_is_none(self):
        self.conn.execute("DELETE FROM lists")
        self.conn.commit()
        item = self.add()["item"]
        self.assertEqual(item["list_name"], collection.FIRST_PROFILE)

    def test_never_out_of_every_profile(self):
        item = self.add()["item"]
        self.refused(lambda: collection.update_item(self.conn, item["item_id"], {"list_id": None}),
                     "always stays in a profile")
        self.refused(lambda: collection.move_items(self.conn, [item["item_id"]], None), "always stays in a profile")
        self.assertIsNotNone(self.row(item["item_id"])["list_id"])


if __name__ == "__main__":
    unittest.main()
