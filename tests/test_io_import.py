"""CSV import: preview, bad files, duplicates, one undo for a whole import, round trip of the full export."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))
import io_helpers as h  # noqa: E402

from ygocol import backup, csvio  # noqa: E402

GOOD = (b"Name,Set code,Rarity,Edition,Condition,Qty,Paid,List,Notes,Date\r\n"
        b"Io Test Dragon,IOT-EN001,Secret Rare,1st,NM,2,$25.00,Binder,first lot,3/15/2026\r\n"
        b"=Formula Wizard,iot-en002,,unlimited,Lightly Played,1,,,\"line one\r\nline two\",2026-04-01\r\n"
        b"Lonely Print,,,,,3,4.50,New Shelf,,\r\n")


def statuses(result):
    return [r["status"] for r in result["rows"]]


class TestReading(h.IoCase):
    def test_good_file_preview(self):
        result = csvio.preview(self.conn, GOOD)
        self.assertEqual(statuses(result), ["ok", "ok", "ok"])
        one, two, three = (r["parsed"] for r in result["rows"])
        self.assertEqual((one["printing_id"], one["edition"], one["condition"], one["quantity"],
                          one["paid_total_cents"], one["list"], one["acquired_on"]),
                         (2, "1st Edition", "NM", 2, 2500, "Binder", "2026-03-15"))
        self.assertEqual((two["printing_id"], two["rarity"], two["edition"], two["condition"], two["notes"]),
                         (3, "Ultra Rare", "Unlimited", "LP", "line one\nline two"))   # the one rarity, filled in
        self.assertIn("Rarity filled in", result["rows"][1]["message"])
        self.assertEqual((three["printing_id"], three["set_code"], three["quantity"], three["list_new"]),
                         (6, "IO2-EN010", 3, True))                                # the card's only printing
        self.assertEqual([r["line"] for r in result["rows"]], [2, 3, 5])           # row two spans two lines
        self.assertEqual(result["counts"]["will_add"], 3)
        self.assertEqual(result["counts"]["cards"], 6)

    def test_row_errors_have_plain_messages(self):
        rows = [
            ("IOT-EN001,Secret Rare,NM,0", "error", "must be 1 or more"),
            ("IOT-EN001,Secret Rare,NM,-2", "error", "must be 1 or more"),
            ("IOT-EN001,Secret Rare,NM,=1+1", "error", "whole number"),
            ("IOT-EN001,Secret Rare,Crispy,1", "error", "Unknown condition"),
            ("IOT-EN001,,NM,1", "error", "more than one rarity"),
            ("IOT-EN001,Ghost Rare,NM,1", "error", "does not come as Ghost Rare"),
            ("IOT-EN003,Common,NM,1", "error", "more than one card"),
            (",,NM,1", "error", "no set code and no card name"),
            ("ZZZ-EN999,Common,NM,1", "unknown_card", "not in the card data"),
            ("IOT-EN001,scr,NM,1", "ok", ""),
            ("IOT-EN001,Common,near mint,2x", "ok", ""),
        ]
        data = ("Set code,Rarity,Condition,Quantity\n" + "\n".join(r[0] for r in rows) + "\n").encode()
        result = csvio.preview(self.conn, data)
        for row, (text, status, words) in zip(result["rows"], rows):
            self.assertEqual(row["status"], status, text)
            self.assertIn(words, row["message"], text)

    def test_name_decides_between_cards_that_share_a_code(self):
        data = b"Name,Code\nShared Code Beta,IOT-EN003\nNobody,IOT-EN003\nIo Test Dragon,\n"
        result = csvio.preview(self.conn, data)
        self.assertEqual(statuses(result), ["ok", "error", "error"])
        self.assertEqual(result["rows"][0]["parsed"]["printing_id"], 5)
        self.assertIn("3 printings", result["rows"][2]["message"])      # a name alone is not a printing

    def test_delimiters_and_doubled_quotes(self):
        semi = 'Name;Set code;Rarity;Notes\n"Io Test Dragon";IOT-EN001;Common;"said ""hi"", twice"\n'.encode()
        row = csvio.preview(self.conn, semi)["rows"][0]
        self.assertEqual((row["status"], row["parsed"]["notes"]), ("ok", 'said "hi", twice'))
        tab = "Name\tSet code\tRarity\nIo Test Dragon\tIOT-EN001\tCommon\n".encode("utf-16")
        self.assertEqual(statuses(csvio.preview(self.conn, tab)), ["ok"])    # Excel's Unicode Text

    def test_formula_cells_are_only_ever_text(self):
        data = b"Name,Set code,Rarity,Notes\n=Formula Wizard,IOT-EN002,,\"=HYPERLINK(\"\"http://x\"\")\"\n"
        row = csvio.preview(self.conn, data)["rows"][0]
        self.assertEqual(row["status"], "ok")
        self.assertEqual(row["parsed"]["notes"], '=HYPERLINK("http://x")')
        self.assertEqual(row["parsed"]["name"], "=Formula Wizard")

    def test_bad_files_are_refused_with_plain_words(self):
        cases = [
            (b"", "empty"),
            (b"   \r\n", "empty"),
            ("Name,Set code\nDragón,IOT-EN001\n".encode("cp1252"), "not saved as UTF-8"),
            (b"PK\x03\x04" + b"\x00" * 40, "Excel workbook"),
            (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR", "not a text file"),
            (b"Name,Set code\x00\x00\x01\x02\n", "not a text file"),
            (b"Io Test Dragon,IOT-EN001,Common\nLonely Print,IO2-EN010,Rare\n", "first row must hold column names"),
            (b"Name,Set code,Rarity\n", "no rows"),
            (b"Name,Set code,Rarity\n\n\n", "no rows"),
            (b"Colour,Shape\nred,round\n", "first row must hold column names"),
        ]
        for data, words in cases:
            with self.assertRaises(csvio.ImportRefused, msg=words) as caught:
                csvio.preview(self.conn, data)
            self.assertIn(words, str(caught.exception))

    def test_fifty_thousand_rows_are_refused_over_the_stated_limit(self):
        self.assertEqual(csvio.MAX_ROWS, 20000)
        data = b"Set code,Rarity\n" + b"IOT-EN001,Common\n" * 50000
        with self.assertRaises(csvio.ImportRefused) as caught:
            csvio.preview(self.conn, data)
        self.assertIn("20,000", str(caught.exception))
        data = b"Set code,Rarity,Notes\n" + b"".join(b"IOT-EN001,Common,n%d\n" % i for i in range(20000))
        self.assertEqual(csvio.preview(self.conn, data)["counts"]["ok"], 20000)     # the limit itself is fine


@unittest.skipUnless(h.HAVE_COLLECTION, "B1's collection module is not there yet")
class TestWriting(h.IoCase):
    def test_dry_run_writes_nothing(self):
        before = h.count_all(self.conn)
        self.assertEqual(before["lists"], 5)                    # the count can see what is there
        result = csvio.import_csv(self.conn, GOOD, dry_run=True)
        self.assertEqual(statuses(result), ["ok", "ok", "ok"])
        self.assertIsNone(result["batch_id"])
        self.assertEqual(h.count_all(self.conn), before)
        self.assertEqual(backup.list_backups(), [])             # not even a backup
        self.assertFalse(self.conn.in_transaction)

    def test_dry_run_reports_what_the_collection_would_refuse(self):
        data = b"Set code,Rarity,Grader,Grade\nIOT-EN001,Common,PSA,this grade is far too long\n"
        result = csvio.import_csv(self.conn, data, dry_run=True)
        self.assertEqual(statuses(result), ["error"])
        self.assertEqual(result["counts"]["will_add"], 0)

    def test_real_import_then_one_undo(self):
        from ygocol import collection
        result = csvio.import_csv(self.conn, GOOD, dry_run=False)
        self.assertEqual(result["added"], {"rows": 3, "cards": 6})
        self.assertTrue(result["batch_id"].startswith("import-"))
        items = [dict(r) for r in self.conn.execute("SELECT * FROM items ORDER BY item_id")]
        self.assertEqual([(i["printing_id"], i["quantity"], i["paid_total_cents"]) for i in items],
                         [(2, 2, 2500), (3, 1, None), (6, 3, 450)])
        self.assertEqual(items[1]["notes"], "line one\nline two")
        self.assertEqual(items[2]["list_id"], h.list_id(self.conn, "New Shelf"))
        log = self.conn.execute("SELECT DISTINCT action, batch_id FROM change_log").fetchall()
        self.assertEqual([tuple(r) for r in log], [("import", result["batch_id"])])
        made = backup.list_backups()
        self.assertEqual([b["reason"] for b in made], ["before-import"])       # a backup came first ...
        self.assertEqual(made[0]["counts"]["rows"], 0)                         # ... of how it was before
        self.assertEqual(made[0]["name"], result["backup"])

        undone = collection.undo(self.conn, result["change_id"])               # ONE undo
        self.assertEqual(undone["changes"], 3)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM items WHERE status = 'owned'").fetchone()[0], 0)

    def test_same_file_twice_does_not_double_the_collection(self):
        csvio.import_csv(self.conn, GOOD, dry_run=False)
        again = csvio.import_csv(self.conn, GOOD, dry_run=False)
        self.assertEqual(statuses(again), ["duplicate"] * 3)
        self.assertEqual(again["added"], {"rows": 0, "cards": 0})
        self.assertEqual(self.conn.execute("SELECT COALESCE(SUM(quantity), 0) FROM items").fetchone()[0], 6)
        # by content, not by file: the same rows in another order, with other column names
        other = (b"qty;card name;code;rarity;printing;cond;cost;list;note;acquired\n"
                 b"3;Lonely Print;IO2-EN010;Rare;;;4.50;New Shelf;;\n"
                 b"2;Io Test Dragon;IOT-EN001;Secret Rare;1st Edition;NM;25;Binder;first lot;2026-03-15\n")
        self.assertEqual(statuses(csvio.import_csv(self.conn, other, dry_run=True)), ["duplicate"] * 2)
        # still recognised after the owner edited the imported row
        from ygocol import collection
        item_id = self.conn.execute("SELECT item_id FROM items WHERE printing_id = 6").fetchone()[0]
        collection.update_item(self.conn, item_id, {"quantity": 1})
        self.assertEqual(statuses(csvio.import_csv(self.conn, GOOD, dry_run=True)), ["duplicate"] * 3)
        # the owner ticks "add anyway"
        forced = csvio.import_csv(self.conn, GOOD, dry_run=False, add_duplicates=True)
        self.assertEqual(forced["added"]["rows"], 3)
        self.assertEqual(statuses(forced), ["duplicate"] * 3)

    def test_a_row_repeated_inside_one_file(self):
        data = b"Set code,Rarity\nIOT-EN001,Common\nIOT-EN001,Common\nIOT-EN001,Common\n"
        result = csvio.import_csv(self.conn, data, dry_run=False)
        self.assertEqual(statuses(result), ["ok", "duplicate", "duplicate"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM items").fetchone()[0], 1)

    def test_undone_import_can_be_imported_again(self):
        from ygocol import collection
        first = csvio.import_csv(self.conn, GOOD, dry_run=False)
        collection.undo(self.conn, first["change_id"])
        self.assertEqual(statuses(csvio.import_csv(self.conn, GOOD, dry_run=True)), ["ok", "ok", "ok"])

    def test_unknown_card_only_when_the_owner_ticks_it(self):
        data = b"Name,Set code,Rarity,Qty\nBrand New Card,NEW-EN001,Secret Rare,2\nIo Test Dragon,IOT-EN001,Common,1\n"
        result = csvio.import_csv(self.conn, data, dry_run=False)
        self.assertEqual(statuses(result), ["unknown_card", "ok"])
        self.assertEqual(result["added"]["rows"], 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM manual_cards").fetchone()[0], 0)
        result = csvio.import_csv(self.conn, data, dry_run=False, manual_unknown=True)
        self.assertEqual(statuses(result), ["unknown_card", "duplicate"])
        self.assertEqual(result["added"], {"rows": 1, "cards": 2})
        manual = dict(self.conn.execute("SELECT * FROM manual_cards").fetchone())
        self.assertEqual((manual["name"], manual["set_code"], manual["rarity"]),
                         ("Brand New Card", "NEW-EN001", "Secret Rare"))
        item = dict(self.conn.execute("SELECT * FROM items WHERE manual_id = ?", (manual["manual_id"],)).fetchone())
        self.assertEqual((item["printing_id"], item["quantity"]), (None, 2))
        # and a third time it is a duplicate, by content
        self.assertEqual(statuses(csvio.import_csv(self.conn, data, dry_run=True, manual_unknown=True)),
                         ["duplicate", "duplicate"])

    def test_sold_rows_of_a_full_export_are_not_imported(self):
        data = b"Set code,Rarity,Status\nIOT-EN001,Common,sold\n"
        result = csvio.import_csv(self.conn, data, dry_run=True)
        self.assertEqual(statuses(result), ["error"])
        self.assertIn("backup restore", result["rows"][0]["message"])

    def test_full_export_round_trip(self):
        from ygocol import collection
        binder = h.list_id(self.conn, "Binder")
        manual = collection.add_manual_card(self.conn, {"name": "Not Listed Yet", "set_code": "NEW-EN005",
                                                         "set_name": "A New Set", "rarity": "Ultra Rare"})
        manual_id = (manual.get("manual_card") or manual)["manual_id"]
        adds = [
            {"printing_id": 2, "edition": "1st Edition", "condition": "LP", "quantity": 3, "list_id": binder,
             "paid_total_cents": 1234, "acquired_on": "2026-02-03", "notes": "=starts like a formula"},
            {"printing_id": 2, "edition": "1st Edition", "condition": "LP", "quantity": 1, "list_id": binder,
             "paid_total_cents": 999, "acquired_on": "2026-05-06", "merge": False},     # a second cost lot
            {"printing_id": 6, "edition": "Limited", "language": "JP", "condition": "NM", "quantity": 1,
             "is_graded": True, "grader": "BGS", "grade": "9.5", "cert_number": "0012345",
             "grading_fee_cents": 2500, "grading_ship_cents": 800, "insurance_cents": 150,
             "paid_total_cents": 10000, "notes": "two\nlines, with a comma and \"quotes\""},
            {"printing_id": 1, "edition": "Unknown", "condition": "DMG", "quantity": 12, "extended_art": True,
             "flagged_fake": True, "image_id": 900500, "notes": "-5 from the top"},
            {"printing_id": 5, "edition": "Unlimited", "condition": "HP", "quantity": 2},   # shared set code
            {"printing_id": 7, "edition": "Unlimited", "condition": "MP", "quantity": 1, "language": "SP"},
            {"manual_id": manual_id, "edition": "1st Edition", "condition": "NM", "quantity": 4,
             "paid_total_cents": 0},
        ]
        for fields in adds:
            collection.add_item(self.conn, fields)
        first = csvio.export(self.conn, "full")
        header, rows = h.read_csv(first["bytes"])
        self.assertEqual(len(rows), 7)

        # a second, empty collection with the same card data
        self.conn.close()
        h.paths.set_data_dir(self.tmp + "-b")
        try:
            self.conn = h.db.connect()
            h.seed(self.conn)
            result = csvio.import_csv(self.conn, first["bytes"], dry_run=False, manual_unknown=True)
            self.assertEqual(result["added"], {"rows": 7, "cards": 24}, [r["message"] for r in result["rows"]])
            second = csvio.export(self.conn, "full")
        finally:
            import shutil
            self.conn.close()
            h.paths.set_data_dir(self.tmp)
            shutil.rmtree(self.tmp + "-b", ignore_errors=True)
            self.conn = h.db.connect()
        header2, rows2 = h.read_csv(second["bytes"])
        self.assertEqual(header2, header)
        local = {"Item id", "Manual id", "Created at", "Updated at"}        # belong to one database only
        strip = lambda rs: sorted(tuple(v for k, v in r.items() if k not in local) for r in rs)   # noqa: E731
        self.assertEqual(strip(rows2), strip(rows))
        self.assertIn("'=starts like a formula", [r["Notes"] for r in rows2])


if __name__ == "__main__":
    unittest.main()
