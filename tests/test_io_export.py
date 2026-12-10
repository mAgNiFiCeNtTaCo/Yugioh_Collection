"""Exports: headers, money, empty price cells, formula protection, the store and ledger rules."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))
import io_helpers as h  # noqa: E402

from ygocol import csvio  # noqa: E402

# Copied by hand from research/R4-local-projects.md (sections 2.3 and 2.6), not from csvio.
STORE_20 = ("kind,sku,title,set_code,rarity,edition,language,condition,price,stock,product_type,set,contents,"
            "pack_count,release_date,upc,weight_grams,status,featured,staple").split(",")
LEDGER_13 = ("Date,Item,Price paid,Shipping,Sales tax,Quantity,Bought from,Order #,Card game,Type,Status,"
             "Paid with,Notes").split(",")


class ExportCase(h.IoCase):
    def setUp(self):
        super().setUp()
        c = self.conn
        self.sale = h.list_id(c, "For sale")
        self.binder = h.list_id(c, "Binder")
        with h.db.tx(c):
            self.a = h.add_row(c, 2, value=12550, quantity=2, list_id=self.sale, paid_total_cents=10000,
                               acquired_on="2026-03-15", notes="+bought at a show")
            self.b = h.add_row(c, 3, value=None, list_id=self.sale)                    # no price data
            self.c = h.add_row(c, 2, value=12550, quantity=3, list_id=self.sale, paid_total_cents=500)
            self.d = h.add_row(c, 6, value=50000, list_id=self.binder, is_graded=1, grader="PSA", grade="10",
                               cert_number="123", paid_total_cents=20000, grading_fee_cents=2500)
            self.e = h.add_row(c, 7, value=900, list_id=self.sale, edition="Limited", language="SP")
            self.f = h.add_row(c, 8, value=700, list_id=self.sale)                     # code the store refuses
            self.g = h.add_row(c, 1, value=100, list_id=self.sale, edition="Unknown")
            self.s = h.add_row(c, 1, quantity=1, status="sold", paid_total_cents=300, sold_total_cents=1000,
                               sold_fees_cents=150, sold_on="2026-11-02", sold_platform="Whatnot")
            self.s2 = h.add_row(c, 3, quantity=1, status="sold", sold_total_cents=800, sold_on="2026-11-03",
                                sold_platform="eBay")                                  # cost never entered

    def out(self, fmt, **kw):
        result = csvio.export(self.conn, fmt, today="2026-12-09", **kw)
        header, rows = h.read_csv(result["bytes"])
        return result, header, rows


class TestHeaders(ExportCase):
    def test_store_header_is_the_stores_20_columns(self):
        _, header, _ = self.out("store")
        self.assertEqual(header, STORE_20)
        self.assertEqual(len(header), 20)

    def test_ledger_header_is_the_trackers_13_columns(self):
        _, header, _ = self.out("ledger")
        self.assertEqual(header, LEDGER_13)
        self.assertEqual(len(header), 13)

    def test_other_headers(self):
        self.assertEqual(self.out("sold")[1],
                         ["Date", "Platform", "Card", "Quantity", "Sold", "Fees", "Cost", "Profit"])
        self.assertEqual(self.out("insurance")[1],
                         ["Card name", "Set code", "Set", "Rarity", "Edition", "Condition", "Language", "Grader",
                          "Grade", "Cert number", "Quantity", "Value each", "Total value", "Value date",
                          "Value basis", "Old price"])
        self.assertEqual(self.out("whatnot")[1],
                         ["Title", "Quantity", "Suggested Start Price", "Price Basis", "Price Date", "SKU",
                          "Old price"])
        self.assertEqual(self.out("tcgplayer")[1],
                         ["TCGplayer Id", "Product Name", "Set Name", "Number", "Rarity", "Condition", "Language",
                          "Quantity", "Suggested Price", "Price Basis", "Price Date", "Old price"])
        full = self.out("full")[1]
        self.assertEqual(full[:9], ["Item id", "Card name", "Set code", "Set", "Rarity", "Edition", "Language",
                                    "Condition", "Quantity"])
        # the value columns are followed at once by where the number comes from and its date
        i = full.index("Total value")
        self.assertEqual(full[i + 1:i + 3], ["Value basis", "Value date"])
        i = full.index("Sold fees")
        self.assertEqual(full[i + 1:i + 3], ["Sold platform", "Sold on"])

    def test_file_name_is_dated(self):
        self.assertEqual(self.out("full")[0]["filename"], "yugioh-collection-full-2026-12-09.csv")

    def test_unknown_format_is_refused(self):
        with self.assertRaises(csvio.ImportRefused):
            csvio.export(self.conn, "pokemon")


class TestMoneyAndPrices(ExportCase):
    def test_money_is_dollars_with_two_decimals(self):
        self.assertEqual(csvio.money(12550), "125.50")
        self.assertEqual(csvio.money(5), "0.05")
        self.assertEqual(csvio.money(-1250), "-12.50")
        self.assertEqual(csvio.money(0), "0.00")
        self.assertEqual(csvio.money(None), "")

    def test_full_values(self):
        _, _, rows = self.out("full")
        by_id = {int(r["Item id"]): r for r in rows}
        a = by_id[self.a]
        self.assertEqual(a["Value each"], "125.50")           # proves a priced row shows its price ...
        self.assertEqual(a["Total value"], "251.00")
        self.assertEqual(a["Value basis"], "TCGplayer market")
        self.assertEqual(a["Value date"], "2026-11-30")
        self.assertEqual(a["Paid total"], "100.00")
        self.assertEqual(a["Gain"], "151.00")
        d = by_id[self.d]
        self.assertEqual(d["Cost total"], "225.00")
        self.assertEqual(d["Gain"], "275.00")

    def test_no_price_data_is_an_empty_cell_never_zero(self):
        _, _, rows = self.out("full")
        b = {int(r["Item id"]): r for r in rows}[self.b]
        for column in ("Value each", "Value low", "Value high", "Total value", "Gain", "Paid total", "Cost total"):
            self.assertEqual(b[column], "", column)             # ... and an unpriced row shows nothing
        self.assertEqual(b["Value basis"], "no price data")
        for fmt, column in (("insurance", "Value each"), ("whatnot", "Suggested Start Price")):
            _, _, rows = self.out(fmt)
            wizard = [r for r in rows if "Formula Wizard" in (r.get("Card name") or r.get("Title"))]
            self.assertEqual(len(wizard), 1)
            self.assertEqual(wizard[0][column], "")
            self.assertEqual(wizard[0].get("Value basis", wizard[0].get("Price Basis")), "no price data")
        for fmt in ("full", "insurance", "whatnot", "store", "tcgplayer", "ledger", "sold"):
            result, _, _ = self.out(fmt, status="all" if fmt == "full" else None)
            for row in result["rows"]:
                for cell in row:
                    self.assertNotIn(cell, ("0.00", "$0", "0.0"), "%s has a zero price cell" % fmt)

    def test_formula_cells_are_protected(self):
        self.assertEqual(csvio.protect("=1+1"), "'=1+1")
        self.assertEqual(csvio.protect("+x"), "'+x")
        self.assertEqual(csvio.protect("-x"), "'-x")
        self.assertEqual(csvio.protect("@x"), "'@x")
        self.assertEqual(csvio.protect("plain"), "plain")
        for text in ("=1+1", "+x", "-x", "@x", "'=x", "plain", "'quoted"):
            self.assertEqual(csvio.unprotect(csvio.protect(text)), text)
        _, _, rows = self.out("full")
        by_id = {int(r["Item id"]): r for r in rows}
        self.assertEqual(by_id[self.b]["Card name"], "'=Formula Wizard")
        self.assertEqual(by_id[self.a]["Notes"], "'+bought at a show")
        for fmt in ("full", "insurance", "whatnot", "store", "tcgplayer", "ledger", "sold"):
            result, _, _ = self.out(fmt)
            for row in result["rows"]:
                for cell in row:
                    if isinstance(cell, str) and cell[:1] in ("=", "+", "@"):
                        self.fail("%s: unprotected cell %r" % (fmt, cell))
                    if isinstance(cell, str) and cell[:1] == "-":
                        float(cell)                             # only a plain negative number may start with -


class TestStore(ExportCase):
    def test_rows_and_allowed_words(self):
        result, _, rows = self.out("store")
        by_code = {(r["set_code"], r["edition"]): r for r in rows}
        dragon = by_code[("IOT-EN001", "1st Edition")]
        self.assertEqual(dragon["stock"], "5")                  # two cost lots added up
        self.assertEqual(dragon["price"], "125.50")
        self.assertEqual((dragon["kind"], dragon["sku"], dragon["status"], dragon["featured"], dragon["staple"]),
                         ("single", "", "draft", "no", "no"))
        knight = by_code[("RAIO-EN001", "Limited Edition")]      # the store's word for Limited
        self.assertEqual(knight["language"], "ES")              # the store's code for Spanish
        self.assertEqual(knight["rarity"], "Ultimate Rare")     # YGOPRODeck's spelling for that code
        self.assertEqual(len(rows), 2)
        reasons = {s["item_id"]: s["reason"] for s in result["skipped"]}
        self.assertIn("No price data", reasons[self.b])
        self.assertIn("set code", reasons[self.f])
        self.assertIn("edition", reasons[self.g])
        self.assertNotIn(self.d, reasons)                       # the graded card is on another list
        for r in rows:
            self.assertIn(r["edition"], ("1st Edition", "Unlimited", "Limited Edition"))
            self.assertIn(r["condition"], ("NM", "LP", "MP", "HP", "DMG"))
            self.assertIn(r["language"], "EN FR DE IT PT ES JP AE KR".split())
            self.assertGreaterEqual(float(r["price"]), 0.01)

    def test_only_the_chosen_list(self):
        _, _, rows = self.out("store", list_id=self.binder)
        self.assertEqual(rows, [])                              # the binder holds only a graded card
        result, _, _ = self.out("store", list_id=self.binder)
        self.assertIn("Graded", result["skipped"][0]["reason"])
        with self.assertRaises(csvio.ImportRefused):
            self.out("store", list_id=987654)


class TestOthers(ExportCase):
    def test_ledger(self):
        _, _, rows = self.out("ledger")
        self.assertEqual(len(rows), 4)                          # a, c, d and the sold row with a cost
        first = [r for r in rows if (" %d" % self.a) in r["Notes"]][0]
        self.assertEqual(first["Date"], "2026-03-15")
        self.assertEqual(first["Price paid"], "100.00")
        self.assertEqual(first["Quantity"], "2")
        self.assertEqual(first["Item"], "Io Test Dragon - IOT-EN001 - Secret Rare - 1st Edition - Near Mint")
        self.assertEqual((first["Card game"], first["Type"], first["Status"]), ("Yu-Gi-Oh", "Singles", "In stock"))
        sold = [r for r in rows if (" %d." % self.s) in r["Notes"]][0]
        self.assertEqual(sold["Status"], "Sold")
        self.assertEqual(sold["Date"], "")                      # no bought date: empty, and the notes say so
        self.assertIn("No purchase date entered", sold["Notes"])

    def test_sold_history(self):
        _, _, rows = self.out("sold")
        self.assertEqual(len(rows), 2)
        one = [r for r in rows if r["Platform"] == "Whatnot"][0]
        self.assertEqual((one["Date"], one["Quantity"], one["Sold"], one["Fees"], one["Cost"], one["Profit"]),
                         ("2026-11-02", "1", "10.00", "1.50", "3.00", "5.50"))
        two = [r for r in rows if r["Platform"] == "eBay"][0]
        self.assertEqual((two["Sold"], two["Fees"], two["Cost"], two["Profit"]), ("8.00", "", "", ""))

    def test_tcgplayer(self):
        result, _, rows = self.out("tcgplayer", list_id=self.sale)
        by_id = {r["TCGplayer Id"]: r for r in rows}
        dragon = by_id["5002"]
        self.assertEqual(dragon["Quantity"], "5")
        self.assertEqual(dragon["Condition"], "Near Mint 1st Edition")
        self.assertEqual(dragon["Product Name"], "Io Test Dragon (TCG)")
        self.assertEqual(dragon["Number"], "IOT-EN001")
        self.assertEqual(dragon["Suggested Price"], "125.50")
        self.assertEqual(dragon["Price Date"], "2026-11-30")
        self.assertEqual(by_id["5001"]["Condition"], "Near Mint")            # edition not known: not claimed
        self.assertNotIn("5003", by_id)                                       # no price: no suggestion
        self.assertTrue(any("not checked against TCGplayer" in n for n in result["notes"]))

    def test_whatnot(self):
        result, _, rows = self.out("whatnot")
        by_sku = {int(r["SKU"]): r for r in rows}
        self.assertEqual(by_sku[self.a]["Title"], "Io Test Dragon - IOT-EN001 - Secret Rare - 1st Edition - Near Mint")
        self.assertEqual(by_sku[self.a]["Quantity"], "2")
        self.assertEqual(by_sku[self.a]["Suggested Start Price"], "125.50")
        self.assertEqual(by_sku[self.d]["Title"], "Lonely Print - IO2-EN010 - Rare - 1st Edition - PSA 10")
        self.assertEqual(len(rows), 7)                                        # every owned row, none sold
        self.assertTrue(any("not checked against Whatnot" in n for n in result["notes"]))

    def test_insurance(self):
        _, _, rows = self.out("insurance")
        graded = [r for r in rows if r["Grader"] == "PSA"][0]
        self.assertEqual((graded["Grade"], graded["Cert number"], graded["Value each"], graded["Total value"],
                          graded["Value date"], graded["Value basis"]),
                         ("10", "123", "500.00", "500.00", "2026-11-30", "TCGplayer market"))

    def test_flagged_fakes_stay_out_of_sale_files(self):
        with h.db.tx(self.conn):
            fake = h.add_row(self.conn, 6, value=999, list_id=self.sale, flagged_fake=1)
        for fmt in ("store", "tcgplayer", "whatnot", "insurance"):
            result, _, _ = self.out(fmt)
            self.assertIn(fake, [s["item_id"] for s in result["skipped"]], fmt)

    def test_status_filter(self):
        self.assertEqual(len(self.out("full")[2]), 7)
        self.assertEqual(len(self.out("full", status="sold")[2]), 2)
        self.assertEqual(len(self.out("full", status="all")[2]), 9)
        with self.assertRaises(csvio.ImportRefused):
            self.out("full", status="stolen")


if __name__ == "__main__":
    unittest.main()
