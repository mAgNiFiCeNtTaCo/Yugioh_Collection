"""Fix station F1: the owner's pick of the exact TCGplayer product, the price history route, the price table
rule, the Promo join. Made-up cards only, temp data folders, port 5683."""
import json
import os
import sys
import unittest
from datetime import date, timedelta
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures"))

import test_core_support as support  # noqa: E402

from ygocol import collection, csvio, db, paths, refdata, tcgcsv, valuation  # noqa: E402

PORT = 5683
MAIN, OLD, LONE = 7001, 7002, 7003          # two products of one printing (5.00 and 80.00), one of another


def seed_products(conn, p) -> None:
    """The 'ultra' printing is sold as two products: the reprint (main, $5.00) and the first run ($80.00)."""
    today = db.today()
    with db.tx(conn):
        conn.execute("UPDATE printings SET tcg_product_id = ? WHERE printing_id = ?", (MAIN, p["ultra"]))
        conn.execute("UPDATE printings SET tcg_product_id = ? WHERE printing_id = ?", (LONE, p["fusion"]))
        for product_id, group, name, code, printing in (
                (MAIN, "Test Legends (25th Anniversary Edition)", "Azure Test Wyrm", "TSTL-EN001", p["ultra"]),
                (OLD, "Test Legends (Worldwide English)", "Azure Test Wyrm", "TSTL-EN001", p["ultra"]),
                (LONE, "Test Legends", "Crimson Test Wyrm", "TSTL-EN002", p["fusion"])):
            conn.execute("INSERT INTO tcg_products (product_id, group_id, group_name, name, number, rarity_raw, "
                         "rarity, printing_id) VALUES (?, 1, ?, ?, ?, 'x', 'x', ?)",
                         (product_id, group, name, code, printing))
        for product_id, edition, market, low in ((MAIN, "1st Edition", 500, 450), (MAIN, "Unlimited", 300, None),
                                                 (OLD, "1st Edition", 8000, 7500), (LONE, "1st Edition", 200, None)):
            conn.execute("INSERT INTO tcg_prices (product_id, edition, first_seen, last_seen, market_cents, "
                         "low_cents) VALUES (?, ?, ?, ?, ?, ?)", (product_id, edition, today, today, market, low))


class Base(unittest.TestCase):
    real_prices = False

    def setUp(self):
        self.folder = support.temp_data("ygocol_fix_")
        self.guard = None
        if not self.real_prices:
            self.guard = support.NoValuation()
            self.guard.__enter__()
        self.conn = db.connect()
        self.p = support.seed(self.conn)
        seed_products(self.conn, self.p)

    def tearDown(self):
        self.conn.close()
        if self.guard is not None:
            self.guard.__exit__(None, None, None)
        support.drop_data(self.folder)

    def add(self, key="ultra", **fields):
        fields.setdefault("printing_id", self.p[key])
        fields.setdefault("edition", "Unlimited" if key == "common" else "1st Edition")
        return collection.add_item(self.conn, fields)

    def row(self, item_id):
        return dict(self.conn.execute("SELECT * FROM items WHERE item_id = ?", (item_id,)).fetchone())


class PickRules(Base):
    def test_add_with_and_without_a_pick(self):
        open_row = self.add()["item"]
        self.assertIsNone(open_row["tcg_product_id"])
        self.assertEqual((open_row["product_count"], open_row["product_pick_open"]), (2, True))
        self.assertEqual((open_row["price_product_id"], open_row["product_set_name"]),
                         (MAIN, "Test Legends (25th Anniversary Edition)"))
        picked = self.add(tcg_product_id=OLD)["item"]
        self.assertEqual((picked["tcg_product_id"], picked["product_pick_open"]), (OLD, False))
        self.assertEqual((picked["product_name"], picked["product_set_name"]),
                         ("Azure Test Wyrm", "Test Legends (Worldwide English)"))
        lone = self.add("fusion")["item"]                      # one product only: nothing to pick
        self.assertEqual((lone["product_count"], lone["product_pick_open"]), (1, False))
        none = self.add("common")["item"]                      # no product at all
        self.assertEqual((none["product_count"], none["product_pick_open"], none["product_name"]), (0, False, None))
        listed = {i["item_id"]: i["product_pick_open"] for i in collection.list_items(self.conn)["items"]}
        self.assertEqual(listed, {open_row["item_id"]: True, picked["item_id"]: False, lone["item_id"]: False,
                                  none["item_id"]: False})

    def test_a_product_of_another_printing_is_refused_in_plain_words(self):
        for bad in (LONE, 424242, "7002", 7002.0, True):
            with self.assertRaises(collection.ValidationError) as cm:
                self.add(tcg_product_id=bad)
            self.assertIn("does not belong to this printing", str(cm.exception))
        with self.assertRaises(collection.ValidationError):
            self.add("common", tcg_product_id=MAIN)            # that printing has no products
        manual = collection.add_manual_card(self.conn, {"name": "Not Listed Yet"})
        with self.assertRaises(collection.ValidationError) as cm:
            collection.add_item(self.conn, {"manual_id": manual["manual_id"], "tcg_product_id": MAIN})
        self.assertIn("temporary card", str(cm.exception))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM items").fetchone()[0], 0)
        self.assertIsNone(self.add(tcg_product_id=None)["item"]["tcg_product_id"])

    def test_rows_with_different_picks_never_merge(self):
        first = self.add(tcg_product_id=OLD)
        same = self.add(tcg_product_id=OLD)
        self.assertTrue(same["merged"])
        self.assertEqual(same["item"]["quantity"], 2)
        other = self.add(tcg_product_id=MAIN)
        self.assertFalse(other["merged"])
        unpicked = self.add()
        self.assertFalse(unpicked["merged"])                   # an open pick is not the same as a pick
        self.assertTrue(self.add()["merged"])                  # two open picks are the same card to the app
        ids = [first["item"]["item_id"], other["item"]["item_id"], unpicked["item"]["item_id"]]
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM items").fetchone()[0], 3)
        with self.assertRaises(collection.ValidationError) as cm:
            collection.merge_items(self.conn, ids[:2])
        self.assertIn("version", str(cm.exception))
        with self.assertRaises(collection.ValidationError):
            collection.merge_items(self.conn, [ids[0], ids[2]])
        self.assertEqual(collection.duplicates(self.conn)["groups"], [])
        # the same pick on separate rows can still be merged by hand
        twin = self.add(tcg_product_id=OLD, merge=False)["item"]["item_id"]
        self.assertEqual([g["item_ids"] for g in collection.duplicates(self.conn)["groups"]], [[ids[0], twin]])
        self.assertEqual(collection.merge_items(self.conn, [ids[0], twin])["item"]["quantity"], 3)

    def test_edit_logs_the_pick_and_undo_puts_it_back(self):
        item_id = self.add()["item"]["item_id"]
        done = collection.update_item(self.conn, item_id, {"tcg_product_id": OLD})
        self.assertEqual(done["item"]["tcg_product_id"], OLD)
        self.assertFalse(done["item"]["product_pick_open"])
        change = collection.changes(self.conn, item_id)["changes"][0]
        self.assertEqual((change["before"]["tcg_product_id"], change["after"]["tcg_product_id"]), (None, OLD))
        self.assertIn("version", change["summary"])
        collection.undo(self.conn, done["change_id"])
        self.assertIsNone(self.row(item_id)["tcg_product_id"])
        self.assertTrue(collection.get_item(self.conn, item_id)["product_pick_open"])
        # the undo of an add that carried a pick, and of a delete
        added = self.add(tcg_product_id=MAIN, merge=False)
        gone = collection.delete_item(self.conn, added["item"]["item_id"])
        collection.undo(self.conn, gone["change_id"])
        self.assertEqual(self.row(added["item"]["item_id"])["tcg_product_id"], MAIN)
        with self.assertRaises(collection.ValidationError):
            collection.update_item(self.conn, item_id, {"tcg_product_id": LONE})
        self.assertIsNone(collection.update_item(self.conn, item_id, {"tcg_product_id": None})["change_id"])

    def test_changing_the_printing_clears_the_pick(self):
        item_id = self.add(tcg_product_id=OLD)["item"]["item_id"]
        moved = collection.update_item(self.conn, item_id, {"printing_id": self.p["secret"]})["item"]
        self.assertIsNone(moved["tcg_product_id"])
        back = collection.update_item(self.conn, item_id, {"printing_id": self.p["ultra"],
                                                           "tcg_product_id": OLD})["item"]
        self.assertEqual(back["tcg_product_id"], OLD)
        with self.assertRaises(collection.ValidationError):   # the old pick does not travel to another printing
            collection.update_item(self.conn, item_id, {"printing_id": self.p["fusion"], "tcg_product_id": OLD})
        kept = collection.update_item(self.conn, item_id, {"condition": "LP"})["item"]
        self.assertEqual(kept["tcg_product_id"], OLD)          # other edits leave it alone

    def test_selling_part_of_a_row_keeps_the_pick_on_both_halves(self):
        item_id = self.add(tcg_product_id=OLD, quantity=3)["item"]["item_id"]
        sold = collection.sell_item(self.conn, item_id, {"quantity": 1, "sold_total_cents": 9000})
        self.assertEqual((sold["sold_item"]["tcg_product_id"], sold["remaining_item"]["tcg_product_id"]), (OLD, OLD))

    def test_printing_answers_carry_the_products(self):
        view = refdata.printing_view(self.conn, self.p["ultra"])
        self.assertEqual([(x["product_id"], x["is_main"], x["set_name"]) for x in view["products"]],
                         [(MAIN, True, "Test Legends (25th Anniversary Edition)"),
                          (OLD, False, "Test Legends (Worldwide English)")])
        self.assertEqual(view["products"][0]["prices"], [
            {"edition": "1st Edition", "market_cents": 500, "low_cents": 450, "as_of": db.today()},
            {"edition": "Unlimited", "market_cents": 300, "low_cents": None, "as_of": db.today()}])
        self.assertEqual(view["products"][1]["prices"][0]["market_cents"], 8000)
        self.assertEqual(refdata.printing_view(self.conn, self.p["fusion"])["products"], [])    # one product
        self.assertEqual(refdata.printing_view(self.conn, self.p["common"])["products"], [])    # none
        by_code = {x["rarity"]: len(x["products"]) for x in refdata.by_code(self.conn, "TSTL-EN001")}
        self.assertEqual(by_code, {"Ultra Rare": 2, "Secret Rare": 0})
        detail = refdata.card_detail(self.conn, 900001)
        self.assertEqual(sorted(len(x["products"]) for s in detail["sets"] for x in s["printings"]), [0, 0, 2])
        json.dumps(view)

    def test_scan_confirm_passes_the_pick_through(self):
        try:
            from ygocol import api_scan
        except Exception as exc:                               # the scanner's own modules are another station's
            self.skipTest("api_scan did not import: %s" % exc)
        now = db.now_iso()
        with db.tx(self.conn):
            scan_id = self.conn.execute(
                "INSERT INTO scans (batch_id, source, photo, status, result_json, created_at, updated_at) "
                "VALUES ('b', 'upload', 'abc.jpg', 'ready', ?, ?, ?)", (json.dumps({"cards": [{}]}), now, now)).lastrowid
        ctx = SimpleNamespace(conn=self.conn, params={"scan_id": str(scan_id)}, query={}, headers={}, via="pc",
                              body=b"", json={"card_index": 0, "item": {"printing_id": self.p["ultra"],
                                                                        "tcg_product_id": OLD}})
        item = api_scan.confirm_scan(ctx)
        self.assertEqual((item["tcg_product_id"], item["photo"]), (OLD, "abc.jpg"))


class PricesFollowThePick(Base):
    real_prices = True

    def estimate(self, item_id):
        return valuation.estimate_item(self.conn, item_id)

    def test_no_pick_uses_the_main_product_and_says_so(self):
        item = self.add()["item"]
        self.assertEqual(item["est_cents"], 500)               # the main product, not the $80.00 one
        result = self.estimate(item["item_id"])
        self.assertEqual(result["value_cents"], 500)
        self.assertEqual(result["product"], {"product_id": MAIN, "picked": False, "several": True,
                                             "name": "Azure Test Wyrm",
                                             "set_name": "Test Legends (25th Anniversary Edition)"})
        line = [a for a in result["assumptions"] if "versions" in a]
        self.assertEqual(len(line), 1, result["assumptions"])
        self.assertIn("2 different versions", line[0])
        self.assertIn("Azure Test Wyrm (Test Legends (25th Anniversary Edition))", line[0])
        self.assertIn("Which version is yours?", line[0])
        self.assertNotIn(8000, [s["usd_cents"] for s in result["sources"]])

    def test_a_pick_uses_the_picked_product(self):
        item = self.add(tcg_product_id=OLD)["item"]
        self.assertEqual(item["est_cents"], 8000)
        result = self.estimate(item["item_id"])
        self.assertEqual((result["value_cents"], result["product"]["picked"]), (8000, True))
        self.assertTrue(any("version you picked: Azure Test Wyrm (Test Legends (Worldwide English))" in a
                            for a in result["assumptions"]), result["assumptions"])
        self.assertFalse(any("different versions" in a for a in result["assumptions"]))
        # picking afterwards moves the price, and undo moves it back
        other = self.add(merge=False)["item"]
        self.assertEqual(other["est_cents"], 500)
        done = collection.update_item(self.conn, other["item_id"], {"tcg_product_id": OLD})
        self.assertEqual(done["item"]["est_cents"], 8000)
        collection.undo(self.conn, done["change_id"])
        self.assertEqual(collection.get_item(self.conn, other["item_id"])["est_cents"], 500)

    def test_a_printing_with_one_product_gets_no_version_line(self):
        item = self.add("fusion")["item"]
        result = self.estimate(item["item_id"])
        self.assertEqual(result["value_cents"], 200)
        self.assertFalse(any("version" in a for a in result["assumptions"]), result["assumptions"])
        self.assertEqual((result["product"]["product_id"], result["product"]["several"]), (LONE, False))

    def test_a_revalue_of_everything_uses_each_rows_own_product(self):
        a = self.add()["item"]["item_id"]
        b = self.add(tcg_product_id=OLD)["item"]["item_id"]
        c = self.add("fusion")["item"]["item_id"]
        d = self.add("common")["item"]["item_id"]
        self.conn.execute("DELETE FROM item_current")
        self.assertEqual(valuation.revalue(self.conn), 4)
        got = dict(self.conn.execute("SELECT item_id, est_cents FROM item_current").fetchall())
        self.assertEqual(got, {a: 500, b: 8000, c: 200, d: None})             # no data stays empty, never 0
        points = valuation.history(self.conn, days=3)["points"]
        self.assertTrue(points)

    def test_other_prices_stay_per_printing_unless_they_name_a_product(self):
        item_id = self.add(tcg_product_id=OLD)["item"]["item_id"]
        today, now = db.today(), db.now_iso()
        with db.tx(self.conn):
            for source, kind, cents, key in (("seller_csv", "market", 510, "%d|NM|1st Edition|market|%s" % (MAIN, today)),
                                             ("seller_csv", "market", 8100, "%d|NM|1st Edition|market|%s" % (OLD, today)),
                                             ("manual", "sold", 7900, None)):
                self.conn.execute(
                    "INSERT INTO price_obs (printing_id, edition, language, condition, source, kind, amount_cents, "
                    "usd_cents, observed_on, fetched_at, ext_key) VALUES (?, '1st Edition', 'EN', 'NM', ?, ?, ?, ?, "
                    "?, ?, ?)", (self.p["ultra"], source, kind, cents, cents, today, now, key))
        sources = {s["usd_cents"]: s for s in self.estimate(item_id)["sources"]}
        self.assertFalse(sources[510]["used"])
        self.assertIn("another version", sources[510]["why_not"])
        self.assertTrue(sources[8100]["used"])
        # typed in without saying which version, and this row has a version picked: listed, not used
        self.assertFalse(sources[7900]["used"])
        self.assertIn("before you picked", sources[7900]["why_not"])


class HistoryRoute(Base):
    real_prices = True

    def setUp(self):
        super().setUp()
        today = date.fromisoformat(db.today())
        self.days = [(today - timedelta(days=n)).isoformat() for n in (3, 2, 1, 0)]
        with db.tx(self.conn):
            self.conn.execute("DELETE FROM tcg_prices WHERE product_id = ?", (OLD,))
            for first, last, market, low in ((self.days[0], self.days[1], 7000, 6500),
                                             (self.days[2], self.days[3], 8000, None)):
                self.conn.execute("INSERT INTO tcg_prices (product_id, edition, first_seen, last_seen, market_cents, "
                                  "low_cents) VALUES (?, '1st Edition', ?, ?, ?, ?)", (OLD, first, last, market, low))

    def test_points_are_for_the_items_product_and_edition(self):
        picked = self.add(tcg_product_id=OLD)["item"]["item_id"]
        got = valuation.price_history(self.conn, picked, 365)
        self.assertEqual(got["points"], [
            {"day": self.days[0], "market_cents": 7000, "low_cents": 6500},
            {"day": self.days[1], "market_cents": 7000, "low_cents": 6500},
            {"day": self.days[2], "market_cents": 8000, "low_cents": None},
            {"day": self.days[3], "market_cents": 8000, "low_cents": None}])
        self.assertEqual((got["edition"], got["note"]), ("1st Edition", None))
        self.assertEqual((got["product"]["product_id"], got["product"]["picked"]), (OLD, True))
        self.assertEqual(len(valuation.price_history(self.conn, picked, 1)["points"]), 2)
        main = self.add(merge=False)["item"]["item_id"]
        got = valuation.price_history(self.conn, main, 365)
        self.assertEqual(([x["market_cents"] for x in got["points"]], got["product"]["product_id"]), ([500], MAIN))

    def test_edition_not_set_says_which_line_is_drawn(self):
        item_id = self.add(edition="Unknown")["item"]["item_id"]
        got = valuation.price_history(self.conn, item_id, 365)
        self.assertEqual(got["edition"], "Unlimited")          # the main product's cheapest edition today
        self.assertEqual([x["market_cents"] for x in got["points"]], [300])
        self.assertIn("The line shows Unlimited", got["note"])
        only = self.add("fusion", edition="Unknown")["item"]["item_id"]
        self.assertIn("the only edition with prices", valuation.price_history(self.conn, only, 365)["note"])

    def test_nothing_to_draw_is_an_empty_list_never_zeros(self):
        none = self.add("common")["item"]["item_id"]
        got = valuation.price_history(self.conn, none, 365)
        self.assertEqual((got["points"], got["product"]), ([], None))
        limited = self.add(merge=False)["item"]["item_id"]
        # a row from before the app refused editions the printing was never made in
        self.conn.execute("UPDATE items SET edition = 'Limited' WHERE item_id = ?", (limited,))
        got = valuation.price_history(self.conn, limited, 365)
        self.assertEqual((got["points"], got["edition"]), ([], "Limited"))
        self.assertIn("no Limited prices", got["note"])
        manual = collection.add_manual_card(self.conn, {"name": "Not Listed Yet"})
        temp = collection.add_item(self.conn, {"manual_id": manual["manual_id"]})["item"]["item_id"]
        self.assertEqual(valuation.price_history(self.conn, temp, 365)["points"], [])
        self.assertIsNone(valuation.price_history(self.conn, 424242, 365))

    def test_over_http(self):
        from ygocol import server
        picked = self.add(tcg_product_id=OLD)["item"]["item_id"]
        self.conn.close()
        running = support.start(lambda: server.make_server(PORT, self.folder))
        try:
            def call(method, path, body=None):
                return support.call(method, path, body, host="127.0.0.1:%d" % PORT, port=PORT)

            status, _, got = call("GET", "/api/prices/history?item_id=%d&days=365" % picked)
            self.assertEqual((status, len(got["points"]), got["edition"]), (200, 4, "1st Edition"))
            self.assertEqual(got["product"]["set_name"], "Test Legends (Worldwide English)")
            self.assertEqual(call("GET", "/api/prices/history?item_id=424242")[0], 404)
            self.assertEqual(call("GET", "/api/prices/history?item_id=abc")[0], 404)
            self.assertEqual(call("GET", "/api/prices/history?item_id=%d&days=soon" % picked)[0], 400)
            status, _, view = call("GET", "/api/ref/printing/%d" % self.p["ultra"])
            self.assertEqual((status, [x["product_id"] for x in view["products"]]), (200, [MAIN, OLD]))
            status, _, made = call("POST", "/api/items", {"printing_id": self.p["ultra"], "edition": "1st Edition",
                                                          "tcg_product_id": MAIN, "merge": False})
            self.assertEqual((status, made["item"]["tcg_product_id"], made["item"]["est_cents"]), (200, MAIN, 500))
            status, _, said = call("POST", "/api/items", {"printing_id": self.p["ultra"], "tcg_product_id": LONE})
            self.assertEqual(status, 400)
            self.assertIn("does not belong to this printing", said["error"])
            status, _, done = call("PATCH", "/api/items/%d" % made["item"]["item_id"], {"tcg_product_id": OLD})
            self.assertEqual((status, done["item"]["est_cents"]), (200, 8000))
            status, _, est = call("GET", "/api/prices/item/%d" % made["item"]["item_id"])
            self.assertEqual((status, est["product"]["product_id"]), (200, OLD))
        finally:
            running.shutdown()
            running.server_close()
            self.conn = db.connect()


class ExportImport(unittest.TestCase):
    def setUp(self):
        import io_helpers as h
        self.h = h
        self.case = h.IoCase("setUp")
        self.case.setUp()
        self.conn = self.case.conn
        self.second_product(self.conn)

    def tearDown(self):
        self.case.conn = self.conn
        self.case.tearDown()

    @staticmethod
    def second_product(conn):
        with db.tx(conn):
            conn.execute("INSERT INTO tcg_products (product_id, group_id, group_name, name, number, rarity_raw, "
                         "rarity, printing_id) VALUES (5902, 2, 'Io Test Set (2020 Date Reprint)', "
                         "'Io Test Dragon (TCG)', 'IOT-EN001', 'Secret Rare', 'Secret Rare', 2)")

    def test_the_pick_survives_export_and_import(self):
        h = self.h
        for fields in ({"printing_id": 2, "edition": "1st Edition", "quantity": 2, "tcg_product_id": 5902},
                       {"printing_id": 2, "edition": "1st Edition", "quantity": 1, "tcg_product_id": 5002},
                       {"printing_id": 2, "edition": "1st Edition", "quantity": 4},
                       {"printing_id": 3, "edition": "Unlimited", "quantity": 1}):
            collection.add_item(self.conn, fields)
        first = csvio.export(self.conn, "full")
        header, rows = h.read_csv(first["bytes"])
        self.assertEqual(header[-4:-2], ["Version", "Version (TCGplayer product id)"])
        picks = sorted((r["Quantity"], r["Version (TCGplayer product id)"], r["Version"]) for r in rows)
        self.assertEqual(picks, [("1", "", ""), ("1", "5002", "Io Test Dragon (TCG) (Io Test Set (TCG))"),
                                 ("2", "5902", "Io Test Dragon (TCG) (Io Test Set (2020 Date Reprint))"),
                                 ("4", "", "")])
        again = csvio.import_csv(self.conn, first["bytes"], dry_run=True)       # the same file: all known
        self.assertEqual(again["counts"]["duplicate"], 4)

        self.conn.close()
        h.paths.set_data_dir(self.case.tmp + "-b")
        try:
            self.conn = h.db.connect()
            h.seed(self.conn)
            self.second_product(self.conn)
            result = csvio.import_csv(self.conn, first["bytes"], dry_run=False)
            self.assertEqual(result["added"], {"rows": 4, "cards": 8}, [r["message"] for r in result["rows"]])
            stored = sorted((r["quantity"], r["tcg_product_id"] or 0)
                            for r in self.conn.execute("SELECT * FROM items"))
            self.assertEqual(stored, [(1, 0), (1, 5002), (2, 5902), (4, 0)])
            second = csvio.export(self.conn, "full")
            # a pick that is not one of the printing's versions is left open, with a note
            bad = first["bytes"].replace(b",5902,,\r\n", b",5003,,\r\n")
            self.assertNotEqual(bad, first["bytes"])
            trial = csvio.import_csv(self.conn, bad, dry_run=True, add_duplicates=True)
            noted = [r for r in trial["rows"] if "left open" in r["message"]]
            self.assertEqual(len(noted), 1)
            self.assertNotIn("tcg_product_id", noted[0]["parsed"])
        finally:
            import shutil
            self.conn.close()
            h.paths.set_data_dir(self.case.tmp)
            shutil.rmtree(self.case.tmp + "-b", ignore_errors=True)
            self.conn = h.db.connect()
        header2, rows2 = h.read_csv(second["bytes"])
        self.assertEqual(header2, header)
        local = {"Item id", "Created at", "Updated at"}
        strip = lambda rs: sorted(tuple(v for k, v in r.items() if k not in local) for r in rs)   # noqa: E731
        self.assertEqual(strip(rows2), strip(rows))

    def test_the_tcgplayer_sheet_uses_the_picked_product(self):
        h = self.h
        h.add_row(self.conn, 2, value=1500, tcg_product_id=5902, quantity=2)
        h.add_row(self.conn, 2, value=300, quantity=1)
        header, rows = h.read_csv(csvio.export(self.conn, "tcgplayer")["bytes"])
        got = sorted((r["TCGplayer Id"], r["Set Name"], r["Quantity"]) for r in rows)
        self.assertEqual(got, [("5002", "Io Test Set (TCG)", "1"), ("5902", "Io Test Set (2020 Date Reprint)", "2")])


class PriceRows(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")

    def tearDown(self):
        self.conn.close()

    def put(self, day, *numbers):
        with db.tx(self.conn):
            return tcgcsv.put_price(self.conn, 1, "Unlimited", day, numbers)

    def rows(self):
        return [tuple(r) for r in self.conn.execute(
            "SELECT first_seen, last_seen, market_cents, low_cents, mid_cents, high_cents, direct_low_cents "
            "FROM tcg_prices ORDER BY first_seen")]

    def test_only_market_or_low_make_a_new_row(self):
        self.assertEqual(self.put("2026-12-01", 1000, 900, 1100, 2000, 950), "new")
        # mid, high and direct low changed: the row takes them in place and last_seen moves
        self.assertEqual(self.put("2026-12-02", 1000, 900, 1150, 2500, None), "moved")
        self.assertEqual(self.rows(), [("2026-12-01", "2026-12-02", 1000, 900, 1150, 2500, None)])
        self.assertEqual(self.put("2026-12-03", 1000, 900, 1150, 2500, None), "moved")
        self.assertEqual(self.put("2026-12-03", 1000, 900, 1150, 2500, None), "same")
        self.assertEqual(self.put("2026-12-03", 1000, 900, 1175, 2500, 940), "changed")     # the same day again
        self.assertEqual(self.rows(), [("2026-12-01", "2026-12-03", 1000, 900, 1175, 2500, 940)])
        self.assertEqual(self.put("2026-12-04", 1000, 880, 1175, 2500, 940), "new")         # low changed
        self.assertEqual(self.put("2026-12-05", 1010, 880, 1175, 2500, 940), "new")         # market changed
        self.assertEqual(self.put("2026-12-06", None, 880, 1175, 2500, 940), "new")         # market went missing
        self.assertEqual(self.put("2026-12-07", None, 880, 1, 2, 3), "moved")
        self.assertEqual([r[:4] for r in self.rows()], [
            ("2026-12-01", "2026-12-03", 1000, 900), ("2026-12-04", "2026-12-04", 1000, 880),
            ("2026-12-05", "2026-12-05", 1010, 880), ("2026-12-06", "2026-12-07", None, 880)])
        self.assertEqual(self.rows()[-1][4:], (1, 2, 3))

    def test_old_days_filled_in_later_and_history_still_work(self):
        self.put("2026-12-05", 1000, 900, 1100, 2000, 950)
        # an older day with the same market and low: the stretch grows back and keeps its newer side numbers
        self.assertEqual(self.put("2026-12-04", 1000, 900, 1, 2, 3), "moved")
        self.assertEqual(self.rows(), [("2026-12-04", "2026-12-05", 1000, 900, 1100, 2000, 950)])
        self.assertEqual(self.put("2026-12-02", 800, 700, None, None, None), "new")
        self.assertEqual(self.put("2026-12-03", 800, 700, 750, None, None), "moved")
        self.assertEqual(self.put("2026-12-04", 999, 900, 1, 2, 3), "kept")     # inside a recorded stretch
        self.assertEqual([r[:4] for r in self.rows()], [("2026-12-02", "2026-12-03", 800, 700),
                                                        ("2026-12-04", "2026-12-05", 1000, 900)])
        today = date.fromisoformat(db.today())
        d = [(today - timedelta(days=n)).isoformat() for n in (2, 1, 0)]
        with db.tx(self.conn):
            tcgcsv.put_price(self.conn, 2, "Unlimited", d[0], (500, 400, 450, 600, None))
            tcgcsv.put_price(self.conn, 2, "Unlimited", d[1], (500, 400, 460, 610, None))
            tcgcsv.put_price(self.conn, 2, "Unlimited", d[2], (520, 400, 460, 610, None))
        self.assertEqual(tcgcsv.history(self.conn, 2, "Unlimited", 30),
                         [(d[0], 500, 400), (d[1], 500, 400), (d[2], 520, 400)])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM tcg_prices WHERE product_id = 2").fetchone()[0], 2)
        self.assertEqual(tcgcsv.latest_price(self.conn, 2, "Unlimited")["mid_cents"], 460)


class PromoAndNewRarities(unittest.TestCase):
    def setUp(self):
        from test_data_helpers import TEST_SETS, DataCase, card, tcg_product, test_cards
        from ygocol import catalog
        self.card, self.tcg_product = card, tcg_product
        self.case = DataCase("setUp")
        self.case.setUp()
        self.conn = self.case.conn
        catalog.import_cards(self.conn, test_cards(), TEST_SETS)
        self.catalog = catalog

    def tearDown(self):
        self.case.tearDown()

    def join(self, products):
        with db.tx(self.conn):
            tcgcsv.save_products(self.conn, {"groupId": 9, "name": "Promo Box"}, products)
        return tcgcsv.join_all(self.conn, [{"groupId": 9, "name": "Promo Box"}])

    def test_promo_joins_only_when_the_code_points_at_one_printing(self):
        self.catalog.import_cards(self.conn, [
            self.card(900040, "Promo Only Card", [("PRM-EN001", "Promo Box", "Ultra Rare")]),
            self.card(900041, "Big Deck Boss", [("BDB-EN001", "Promo Box", "Ultra Rare")]),
            self.card(900042, "Two Foil Card", [("TFC-EN001", "Promo Box", "Secret Rare"),
                                                ("TFC-EN001", "Promo Box", "Ultimate Rare")])], prune=False)
        report = self.join([
            self.tcg_product(101, "Promo Only Card", "PRM-EN001", "Promo", 9),
            self.tcg_product(102, "Big Deck Boss", "BDB-EN001", "Ultra Rare", 9),
            self.tcg_product(103, "Big Deck Boss (Oversized)", "BDB-EN001", "Promo", 9),
            self.tcg_product(104, "Two Foil Card (Oversized)", "TFC-EN001", "Promo", 9),
            self.tcg_product(105, "Field Center Token: Somebody", None, "Promo", 9),
            self.tcg_product(106, "Art Token: Nobody", "ZZZ-EN001", "Promo", 9)])
        row = lambda code: dict(self.conn.execute(                                       # noqa: E731
            "SELECT printing_id, rarity, tcg_product_id FROM printings WHERE set_code = ?", (code,)).fetchone())
        self.assertEqual((row("PRM-EN001")["rarity"], row("PRM-EN001")["tcg_product_id"]), ("Ultra Rare", 101))
        self.assertEqual(row("BDB-EN001")["tcg_product_id"], 102)        # the plain product speaks, not the big one
        both = tcgcsv.products_for_printing(self.conn, row("BDB-EN001")["printing_id"])
        self.assertEqual([(x["product_id"], x["is_main"]) for x in both], [(102, 1), (103, 0)])
        self.assertEqual(report["unknown_rarity_names"], {})             # Promo is not an unknown name any more
        self.assertEqual((report["joined"], report["unjoined"]), (3, 3))
        self.assertEqual(report["unjoined_reasons"], {
            "TCGplayer only says Promo and the set code does not point at one printing": 2,
            "no set code on the TCGplayer product": 1})
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM printings WHERE rarity = 'Promo'").fetchone()[0], 0)

    def test_emblazoned_products_become_their_own_printings(self):
        from ygocol import rarity
        self.catalog.import_cards(self.conn, [
            self.card(900050, "World Finals Card", [("25LP-EN001", "Limited Pack", "Ultra Rare"),
                                                   ("25LP-EN001", "Limited Pack", "Secret Rare")])], prune=False)
        report = self.join([
            self.tcg_product(201, "World Finals Card", "25LP-EN001", "Ultra Rare", 9),
            self.tcg_product(202, "World Finals Card (EUR)", "25LP-EN001", "Emblazoned Ultra Rare", 9),
            self.tcg_product(203, "World Finals Card (ESR)", "25LP-EN001", "Emblazoned Secret Rare", 9)])
        got = dict(self.conn.execute("SELECT rarity, tcg_product_id FROM printings WHERE set_code = '25LP-EN001'"))
        self.assertEqual(got, {"Ultra Rare": 201, "Secret Rare": None, "Emblazoned Ultra Rare": 202,
                               "Emblazoned Secret Rare": 203})
        self.assertEqual((report["unjoined"], report["printings_added"]), (0, 2))
        for name in ("Emblazoned Ultra Rare", "Emblazoned Secret Rare", "20th Secret Rare", "Millennium Rare",
                     "Millennium Ultra Rare", "Holographic Parallel Rare", "Extra Secret Parallel Rare",
                     "Kaiba Corporation Common"):
            self.assertEqual(rarity.canon(name, source="yamlyugi"), name)
            self.assertIn(name, refdata.RARITIES)
        self.assertEqual(rarity.CANONICAL, refdata.RARITIES)
        self.assertIsNone(rarity.canon("Promo"))
        self.assertIsNone(rarity.canon("Holographic Rare"))          # not seen in the source, so not added


class FilterBoxes(Base):
    def test_values_come_from_owned_rows_only(self):
        self.assertEqual(refdata.owned_filters(self.conn), {"archetypes": [], "attributes": [], "levels": [],
                                                            "sets": [], "years": [], "rarities": []})
        self.add("ultra")
        self.add("trap")
        manual = collection.add_manual_card(self.conn, {"name": "Azure Test Wyrm", "card_id": 900001,
                                                        "set_name": "A New Set", "rarity": "Ghost Rare"})
        collection.add_item(self.conn, {"manual_id": manual["manual_id"]})
        gone = self.add("pendulum")["item"]["item_id"]
        collection.delete_item(self.conn, gone)
        self.assertEqual(refdata.owned_filters(self.conn), {
            "archetypes": ["Mockery", "Testwyrm"], "attributes": ["LIGHT"], "levels": [8],
            "sets": ["A New Set", "Old Box", "Test Legends"], "years": [2024, 2019],
            "rarities": ["Rare", "Ultra Rare", "Ghost Rare"]})


if __name__ == "__main__":
    unittest.main()
