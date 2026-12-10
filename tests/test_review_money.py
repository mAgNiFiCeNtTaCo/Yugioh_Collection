"""The money findings of the review panel (specs/REVIEW-V1.md, parts of specs/REVIEW-V3.md), one proof each.

Every test here failed before the fix. In-memory database, no network, no real data folder.
Run:  .venv\\Scripts\\python.exe -m unittest tests.test_review_money   (or discover -s tests)
"""
from __future__ import annotations

import os
import sys
import unittest
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from test_value_support import add_card, add_item, add_obs, add_price, add_printing, new_db  # noqa: E402

from ygocol import alerts, collection, csvio, db, fx, money, valuation  # noqa: E402
from ygocol import estimate as est  # noqa: E402
from ygocol.sources import seller_csv, whatnot_sales  # noqa: E402

TODAY = db.today()
NOW = db.now_iso()


def ago(days):
    return (date.fromisoformat(TODAY) - timedelta(days=days)).isoformat()


def obs(cents, source="tcgcsv", kind="market", age=0, **more):
    row = {"source": source, "kind": kind, "usd_cents": cents, "observed_on": ago(age), "edition": "1st Edition",
           "language": "EN", "condition": None, "grader": None, "grade": None, "sample_n": None, "label": None}
    row.update(more)
    return row


RAW = {"edition": "1st Edition", "language": "EN", "condition": "NM", "is_graded": False, "grader": None,
       "grade": None, "printing_language": "EN", "editions": ["1st Edition", "Unlimited"]}


class Case(unittest.TestCase):
    def setUp(self):
        self.conn = new_db()
        add_card(self.conn, 1, "Review Dragon")
        self.p = add_printing(self.conn, 1, "REV-EN001", product_id=7001)
        for edition in ("1st Edition", "Unlimited"):
            self.conn.execute("INSERT INTO printing_editions (printing_id, edition) VALUES (?, ?)", (self.p, edition))
        self.conn.execute("INSERT INTO tcg_products (product_id, group_id, group_name, name, number, rarity_raw, "
                          "rarity, printing_id) VALUES (7001, 1, 'Review Set', 'Review Dragon', 'REV-EN001', 'x', 'x', ?)",
                          (self.p,))

    def tearDown(self):
        self.conn.close()

    def market(self, cents, product=7001, edition="1st Edition", low=None, seen=None):
        add_price(self.conn, product, edition, seen or TODAY, seen or TODAY, cents, low)

    def add(self, **fields):
        fields.setdefault("printing_id", self.p)
        fields.setdefault("edition", "1st Edition")
        return collection.add_item(self.conn, fields)["item"]

    def refused(self, call, *words):
        with self.assertRaises(collection.ValidationError) as caught:
            call()
        for word in words:
            self.assertIn(word, str(caught.exception))
        return str(caught.exception)


# ------------------------------------------------------------------------------------------------ V1 H1, M1, M2

class UnknownCostIsNotZero(Case):
    def test_h1_copies_with_and_without_a_cost_stay_two_rows(self):
        first = self.add(quantity=1, paid_total_cents=5000)
        second = collection.add_item(self.conn, {"printing_id": self.p, "edition": "1st Edition", "quantity": 3})
        self.assertFalse(second["merged"])
        self.assertNotEqual(second["item"]["item_id"], first["item_id"])
        self.assertIsNone(second["item"]["paid_total_cents"])
        # and the duplicates view does not offer the two together; a merge is refused in plain words
        self.assertEqual(collection.duplicates(self.conn)["groups"], [])
        self.refused(lambda: collection.merge_items(self.conn, [first["item_id"], second["item"]["item_id"]]),
                     "one has a paid amount and another has none")

    def test_h1_m1_gain_only_counts_cards_with_a_price_and_a_cost_on_both_screens(self):
        self.market(1000)
        self.add(quantity=1, paid_total_cents=400)                 # value 1000, cost 400
        self.add(quantity=3)                                       # value 3000, cost unknown
        shown = collection.list_items(self.conn, {})["totals"]
        value = valuation.summary(self.conn)
        self.assertEqual((shown["value_cents"], shown["cost_cents"], shown["gain_cents"], shown["gain_cards"],
                          shown["cost_unknown_cards"]), (4000, 400, 600, 1, 3))
        # V1 M1 / V3 M5: the Value screen gives the very same numbers, from the same function
        self.assertEqual((value["total_cents"], value["cost_cents"], value["gain_cents"], value["gain_cards"],
                          value["cost_unknown_cards"]), (4000, 400, 600, 1, 3))

    def test_h1_no_card_with_a_cost_means_no_gain_at_all(self):
        self.market(1000)
        self.add(quantity=2)
        totals = collection.list_items(self.conn, {})["totals"]
        self.assertIsNone(totals["gain_cents"])
        self.assertIsNone(valuation.summary(self.conn)["gain_cents"])

    def test_h1_the_value_chart_and_the_daily_snapshot_only_add_known_costs(self):
        self.market(1000)
        self.add(quantity=1, paid_total_cents=400)
        self.add(quantity=3)
        valuation.revalue(self.conn)
        row = self.conn.execute("SELECT cost_cents FROM value_snapshots WHERE list_id = 0").fetchone()
        self.assertEqual(row["cost_cents"], 400)

    def test_m2_sold_view_totals_are_sale_totals_and_profit_skips_unknown_costs(self):
        self.market(1000)
        a = self.add(quantity=1, paid_total_cents=400)
        b = self.add(quantity=2)
        collection.sell_item(self.conn, a["item_id"], {"quantity": 1, "sold_total_cents": 900, "sold_fees_cents": 100,
                                                       "sold_on": TODAY, "sold_platform": "Whatnot"})
        collection.sell_item(self.conn, b["item_id"], {"quantity": 2, "sold_total_cents": 2000, "sold_on": TODAY,
                                                       "sold_platform": "eBay"})
        got = collection.list_items(self.conn, {"status": "sold"})
        totals = got["totals"]
        self.assertNotIn("value_cents", totals)                    # no "value" of cards that are gone
        self.assertEqual((totals["sold_cents"], totals["fees_cents"], totals["cost_cents"], totals["profit_cents"],
                          totals["profit_cards"], totals["cost_unknown_cards"]), (2900, 100, 400, 400, 1, 2))
        for row in got["items"]:
            self.assertIsNone(row["est_cents"])                    # today's estimate is not shown on a sold row
        self.assertEqual(valuation.sold(self.conn)["totals"]["profit_cents"], 400)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM item_current c JOIN items i ON i.item_id = "
                                           "c.item_id WHERE i.status = 'sold'").fetchone()[0], 0)


# ------------------------------------------------------------------------------------------------ V1 H2

class ExactProductEditionLanguage(Case):
    def second_product(self):
        self.conn.execute("INSERT INTO tcg_products (product_id, group_id, group_name, name, number, rarity_raw, "
                          "rarity, printing_id) VALUES (7002, 1, 'Review Set (first run)', 'Review Dragon', "
                          "'REV-EN001', 'x', 'x', ?)", (self.p,))

    def sources(self, item_id):
        return {s["usd_cents"]: s for s in valuation.estimate_item(self.conn, item_id)["sources"]}

    def test_h2_a_price_guide_row_of_the_main_product_is_not_used_for_another_version(self):
        self.second_product()
        self.market(500)
        self.market(8000, product=7002)
        add_obs(self.conn, printing_id=self.p, source="pricecharting", kind="guide", usd_cents=510, language=None,
                edition=None, ext_key="123:loose")
        mine = self.add(tcg_product_id=7002)
        got = self.sources(mine["item_id"])
        self.assertFalse(got[510]["used"])
        self.assertIn("another version", got[510]["why_not"])
        self.assertEqual(valuation.estimate_item(self.conn, mine["item_id"])["value_cents"], 8000)

    def test_h2_a_price_that_names_no_language_is_not_used_for_a_card_in_another_language(self):
        self.market(500)
        add_obs(self.conn, printing_id=self.p, source="pricecharting", kind="guide", usd_cents=520, language=None,
                edition="1st Edition", ext_key="123:loose")
        french = self.add(language="FR")
        result = valuation.estimate_item(self.conn, french["item_id"])
        self.assertIsNone(result["value_cents"])                   # an English price is not a French card's value
        self.assertTrue(all(not s["used"] for s in result["sources"]))
        self.assertTrue(any("language" in s["why_not"] for s in result["sources"]))

    def test_h2_a_price_that_names_no_edition_is_not_used_when_the_printing_has_two(self):
        e = est.estimate([obs(900, source="pricecharting", kind="guide", edition=None)], RAW, TODAY)
        self.assertIsNone(e["value_cents"])
        self.assertIn("does not say which edition", e["sources"][0]["why_not"])
        one = est.estimate([obs(900, source="pricecharting", kind="guide", edition=None)],
                           dict(RAW, editions=["1st Edition"]), TODAY)
        self.assertEqual(one["value_cents"], 900)                  # one edition only: no doubt which it is

    def test_h2_printing_language_comes_from_the_set_code(self):
        add_card(self.conn, 2, "Drache")
        german = add_printing(self.conn, 2, "LOB-G001")
        facts = valuation.printing_facts(self.conn, [self.p, german])
        self.assertEqual((facts[self.p]["language"], facts[german]["language"]), ("EN", "DE"))
        self.assertEqual(facts[self.p]["editions"], ["1st Edition", "Unlimited"])


# ------------------------------------------------------------------------------------------------ V1 M3, M4, M9

class EstimateRules(Case):
    def test_m3_a_lone_asking_price_is_not_the_value_and_adds_nothing_to_the_total(self):
        self.market(None, low=299999)
        self.add(quantity=2)
        row = collection.list_items(self.conn, {})["items"][0]
        self.assertIsNone(row["est_cents"])
        self.assertEqual((row["asking_cents"], row["asking_on"]), (299999, TODAY))
        self.assertIn("no sold-based price", row["basis"])
        summary = valuation.summary(self.conn)
        self.assertIsNone(summary["total_cents"])
        self.assertEqual((summary["asking_only_cards"], summary["unpriced"]), (2, 2))
        self.assertEqual(collection.list_items(self.conn, {})["totals"]["asking_only_cards"], 2)
        e = valuation.estimate_item(self.conn, row["item_id"])
        self.assertEqual((e["value_cents"], e["confidence"], e["asking"]["cents"], e["asking"]["source"]),
                         (None, None, 299999, "tcgcsv"))

    def test_m3_the_estimated_value_history_never_uses_an_asking_price(self):
        self.market(None, low=299999, seen=ago(5))
        item = add_item(self.conn, printing_id=self.p, created_at=ago(9) + "T00:00:00Z")
        points = valuation.history(self.conn, days=8)["points"]
        self.assertTrue(all(not pt.get("total_cents") for pt in points), points)
        self.assertIsNotNone(item)

    def test_m4_an_old_price_is_marked_in_the_list_the_totals_and_the_export(self):
        self.market(2500, seen=ago(10))
        self.add()
        row = collection.list_items(self.conn, {})["items"][0]
        self.assertEqual((row["est_cents"], row["stale"], row["price_on"], row["confidence"]),
                         (2500, True, ago(10), "low"))
        self.assertEqual(collection.list_items(self.conn, {})["totals"]["stale_cards"], 1)
        summary = valuation.summary(self.conn)
        self.assertEqual((summary["stale_cards"], summary["oldest_price_on"]), (1, ago(10)))
        out = csvio.export(self.conn, "insurance")
        line = dict(zip(out["header"], out["rows"][0]))
        self.assertEqual(line["Value date"], ago(10))              # the date of the price, not of the export
        self.assertEqual(line["Old price"], csvio.OLD_PRICE)
        self.assertTrue(any("old data" in n for n in out["notes"]))

    def test_m9_the_same_tcgplayer_data_four_times_is_not_high_confidence(self):
        same = [obs(1000), obs(950, kind="asking"), obs(1000, source="seller_csv"),
                obs(960, source="seller_csv", kind="asking")]
        self.assertEqual(est.estimate(same, RAW, TODAY)["confidence"], "medium")
        mixed = [obs(1000), obs(1000, source="seller_csv"), obs(1010, source="manual", kind="sold")]
        self.assertEqual(est.estimate(mixed, RAW, TODAY)["confidence"], "high")
        sales = [obs(1000, source="whatnot_own", kind="sold", age=n) for n in range(3)]
        self.assertEqual(est.estimate(sales, RAW, TODAY)["confidence"], "high")    # three separate sales


# ------------------------------------------------------------------------------------------------ V1 M5, M6

class LikeWithLike(Case):
    def test_m5_correcting_a_card_is_not_a_market_move_and_fires_no_alert(self):
        self.market(1000, edition="Unlimited")
        self.market(9000, edition="1st Edition")
        item = self.add(edition="Unlimited")
        self.conn.execute("INSERT OR REPLACE INTO item_values (item_id, day, est_cents, quantity) VALUES (?,?,?,1)",
                          (item["item_id"], ago(7), 1000))
        self.conn.execute("INSERT INTO alerts (kind, item_id, pct, days, enabled, created_at) VALUES "
                          "('pct_change', NULL, 20, 7, 1, ?)", (NOW,))
        collection.update_item(self.conn, item["item_id"], {"edition": "1st Edition"})
        self.assertEqual(valuation.movers(self.conn, "gainers", days=7)["items"], [])
        self.assertEqual(alerts.check(self.conn), 0)
        # a change that does not touch the price (notes) keeps the stored values
        self.conn.execute("INSERT OR REPLACE INTO item_values (item_id, day, est_cents, quantity) VALUES (?,?,?,1)",
                          (item["item_id"], ago(7), 9000))
        collection.update_item(self.conn, item["item_id"], {"notes": "binder page 3"})
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM item_values WHERE item_id = ? AND day = ?",
                                           (item["item_id"], ago(7))).fetchone()[0], 1)

    def test_m6_the_change_names_its_real_day_and_splits_prices_from_cards_added(self):
        self.market(1200)
        old = self.add(quantity=1, paid_total_cents=100)
        # four days ago (nothing stored for yesterday): this one card, then worth 1000
        self.conn.execute("INSERT INTO value_snapshots (day, list_id, total_cents, cost_cents, cards, priced, "
                          "unpriced) VALUES (?, 0, 1000, 100, 1, 1, 0)", (ago(4),))
        self.conn.execute("INSERT OR REPLACE INTO item_values (item_id, day, est_cents, quantity) VALUES (?,?,1000,1)",
                          (old["item_id"], ago(4)))
        self.add(quantity=2, paid_total_cents=0, condition="LP")   # bought since: not a gain
        change = valuation.summary(self.conn)["change"]["1d"]
        bought = self.conn.execute("SELECT est_cents FROM item_current WHERE item_id != ?",
                                   (old["item_id"],)).fetchone()[0] * 2
        self.assertEqual((change["since"], change["exact"]), (ago(4), False))
        self.assertEqual(change["price_cents"], 200)               # 1200 - 1000 on the card held on both days
        self.assertEqual(change["holdings_cents"], bought)         # the rest is the two cards added
        self.assertEqual(change["cents"], 200 + bought)


# ------------------------------------------------------------------------------------------------ V1 M7, M8, L1, L4, L5

class TypedMoneyAndDates(Case):
    def test_m7_dates_in_the_future_are_refused_everywhere(self):
        future = (date.fromisoformat(TODAY) + timedelta(days=30)).isoformat()
        self.refused(lambda: self.add(acquired_on=future), "in the future")
        item = self.add()
        self.refused(lambda: collection.sell_item(self.conn, item["item_id"], {
            "quantity": 1, "sold_total_cents": 100, "sold_on": future}), "in the future")
        text = "name,set code,rarity,edition,quantity,date\r\nReview Dragon,REV-EN001,Ultra Rare,1st Edition,1,%s\r\n" % future
        row = csvio.import_csv(self.conn, text.encode(), dry_run=True)["rows"][0]
        self.assertEqual(row["status"], "error")
        self.assertIn("in the future", row["message"])
        # and a price dated in the future is listed, not used
        e = est.estimate([obs(5000, observed_on=future)], RAW, TODAY)
        self.assertIsNone(e["value_cents"])
        self.assertIn("future", e["sources"][0]["why_not"])

    def test_m8_l4_money_is_read_only_when_it_can_mean_one_thing(self):
        for text, cents in (("12.50", 1250), ("12,50", 1250), ("$1,234.50", 123450), ("1.234,50", 123450),
                            ("0,99", 99), (".5", 50), ("1,234", 123400), ("12", 1200), ("", None), ("$", None)):
            self.assertEqual(money.parse(text), cents, text)
        for text, word in (("12,5", "could mean 12.50 or 125.00"), ("1.234", "will not guess"), ("1e3", "not an amount"),
                           ("12.505", "will not guess"), ("-5", "negative"), ("1,23,4", "not an amount"),
                           ("abc", "not an amount")):
            with self.assertRaises(money.MoneyError, msg=text) as caught:
                money.parse(text)
            self.assertIn(word, str(caught.exception), text)
        # the CSV import says so on the row, in plain words, instead of reading 12,5 as 12,500.00
        text = "name,set code,rarity,edition,quantity,paid\r\nReview Dragon,REV-EN001,Ultra Rare,1st Edition,1,\"12,5\"\r\n"
        row = csvio.import_csv(self.conn, text.encode(), dry_run=True)["rows"][0]
        self.assertEqual(row["status"], "error")
        self.assertIn('"12,5" could mean 12.50 or 125.00', row["message"])
        self.assertIsNone(seller_csv.parse_dollars("12,5"))
        self.assertEqual(seller_csv.parse_dollars("$1,234.50"), 123450)

    def test_m8_the_page_reader_follows_the_same_rules(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", "js", "dom.js")
        with open(path, encoding="utf-8") as fh:
            source = fh.read()
        self.assertIn("export function readDollars", source)
        self.assertNotIn(".replace(/,/g, '');\n  if (t === '') return null;", source)   # the old "drop every comma"

    def test_l1_a_paid_each_cell_with_only_a_dollar_sign_does_not_crash(self):
        text = "name,set code,rarity,edition,quantity,paid each\r\nReview Dragon,REV-EN001,Ultra Rare,1st Edition,2,$\r\n"
        row = csvio.import_csv(self.conn, text.encode(), dry_run=True)["rows"][0]
        self.assertEqual(row["status"], "ok", row["message"])
        self.assertIsNone(row["parsed"]["paid_total_cents"])

    def test_not_proven_currency_conversion_uses_exact_decimal_sums(self):
        self.assertEqual(fx.convert_cents(1005, 1.1), 1106)        # 1105.5 rounds up; float gave 1105
        self.assertEqual(fx.convert_cents(999, "1.1667"), 1166)


# ------------------------------------------------------------------------------------------------ V1 M10, V3 L1

class SoldRowsAndEditions(Case):
    def sold_row(self):
        item = self.add(quantity=3, paid_total_cents=300)
        done = collection.sell_item(self.conn, item["item_id"], {"quantity": 2, "sold_total_cents": 900,
                                                                 "sold_on": TODAY, "sold_platform": "Whatnot"})
        return done["sold"]["item_id"] if "sold" in done else self.conn.execute(
            "SELECT item_id FROM items WHERE status = 'sold'").fetchone()[0]

    def test_m10_the_quantity_and_the_card_of_a_sold_row_cannot_be_changed(self):
        sold_id = self.sold_row()
        self.refused(lambda: collection.update_item(self.conn, sold_id, {"quantity": 5}), "number of copies that were sold")
        self.refused(lambda: collection.update_item(self.conn, sold_id, {"condition": "LP"}), "This card was sold")
        self.assertEqual(self.conn.execute("SELECT quantity FROM items WHERE item_id = ?", (sold_id,)).fetchone()[0], 2)

    def test_v3_l4_a_sale_can_be_corrected_removed_and_put_back(self):
        sold_id = self.sold_row()
        fixed = collection.update_item(self.conn, sold_id, {"sold_total_cents": 950, "sold_fees_cents": 50,
                                                            "sold_platform": "eBay", "paid_total_cents": 250})
        self.assertEqual((fixed["item"]["sold_total_cents"], fixed["item"]["gain_cents"]), (950, 950 - 50 - 250))
        gone = collection.delete_item(self.conn, sold_id)
        self.assertEqual(valuation.sold(self.conn)["total"], 0)
        collection.undo(self.conn, gone["change_id"])
        self.assertEqual(valuation.sold(self.conn)["total"], 1)

    def test_v3_l1_an_edition_the_printing_was_never_made_in_is_refused(self):
        said = self.refused(lambda: self.add(edition="Limited"), "was not printed as Limited", "1st Edition, Unlimited")
        self.assertIn("Unknown", said)
        self.assertEqual(self.add(edition="Unknown")["edition"], "Unknown")
        item = self.add()
        self.refused(lambda: collection.update_item(self.conn, item["item_id"], {"edition": "Limited"}), "was not printed")

    def test_v3_l8_the_refusal_names_the_field_in_plain_words(self):
        item = self.add()
        said = self.refused(lambda: collection.sell_item(self.conn, item["item_id"], {
            "quantity": 1, "sold_total_cents": 100, "sold_platform": "Car boot"}), "The place it was sold must be one of")
        self.assertNotIn("The sold on must", said)


# ------------------------------------------------------------------------------------------------ V1 L2, V3 L5

class Alerts(Case):
    def test_l2_once_a_day_means_the_local_day(self):
        self.assertEqual(alerts._local_day("2026-12-09T12:00:00Z"),
                         __import__("datetime").datetime(2026, 12, 9, 12, tzinfo=__import__("datetime").timezone.utc)
                         .astimezone().strftime("%Y-%m-%d"))
        self.market(1300)
        item = self.add()
        self.conn.execute("INSERT OR REPLACE INTO item_values (item_id, day, est_cents, quantity) VALUES (?,?,1000,1)",
                          (item["item_id"], ago(7)))
        self.conn.execute("INSERT INTO alerts (kind, item_id, pct, days, enabled, created_at) VALUES "
                          "('pct_change', NULL, 20, 7, 1, ?)", (NOW,))
        self.assertEqual(alerts.check(self.conn, now=NOW), 1)
        self.assertEqual(alerts.check(self.conn, now=NOW), 0)

    def test_v3_l5_three_rows_of_one_exact_card_give_one_alert_line(self):
        self.market(1300)
        self.conn.execute("INSERT INTO lists (name, sort) VALUES ('A', 1), ('B', 2)")
        lists = [r[0] for r in self.conn.execute("SELECT list_id FROM lists ORDER BY list_id")][-2:]
        for list_id in (None, lists[0], lists[1]):
            item = self.add(list_id=list_id)
            self.conn.execute("INSERT OR REPLACE INTO item_values (item_id, day, est_cents, quantity) VALUES "
                              "(?,?,1000,1)", (item["item_id"], ago(7)))
        self.conn.execute("INSERT INTO alerts (kind, item_id, pct, days, enabled, created_at) VALUES "
                          "('pct_change', NULL, 20, 7, 1, ?)", (NOW,))
        self.assertEqual(alerts.check(self.conn), 1)
        text = self.conn.execute("SELECT text FROM alert_events").fetchone()[0]
        self.assertIn("1st Edition", text)
        self.assertEqual(alerts.check(self.conn), 0)


# ------------------------------------------------------------------------------------------------ V1 L3, L6

class Sources(Case):
    def test_l3_titles_for_several_cards_are_not_one_card(self):
        for title in ("3 Dark Magician LOB-005", "Dark Magician LOB-005 (3)", "Pair of Blue-Eyes LOB-001",
                      "Blue-Eyes LOB-001 + Dark Magician LOB-005", "Full set Egyptian Gods",
                      "Blue-Eyes LOB-001 Dark Magician LOB-005", "Both Blue-Eyes LOB-001"):
            self.assertIsNotNone(whatnot_sales.not_a_single(title), title)
        for title, name in (("Dark Magician LOB-005 1st NM", None), ("7 Colored Fish MRD-E098", "7 Colored Fish"),
                            ("Ash Blossom & Joyous Spring MACR-EN036", None), ("Number 39: Utopia YS11-EN041", None),
                            ("Blue-Eyes White Dragon LOB-001 PSA 10", None)):
            self.assertIsNone(whatnot_sales.not_a_single(title, name), title)

    def test_l6_a_seller_export_carries_the_day_it_was_exported(self):
        data = (b"TCGplayer Id,Product Line,Set Name,Product Name,Title,Number,Rarity,Condition,TCG Market Price,"
                b"TCG Low Price\r\n7001,YuGiOh,Review Set,Review Dragon,,REV-EN001,Ultra Rare,Near Mint 1st Edition,"
                b"10.00,9.00\r\n")
        future = (date.fromisoformat(TODAY) + timedelta(days=2)).isoformat()
        self.assertIn("future", str(seller_csv.run(self.conn, data, dry_run=True, day=future)))
        self.assertIn("date like", str(seller_csv.run(self.conn, data, dry_run=True, day="last week")))
        done = seller_csv.run(self.conn, data, dry_run=False, day=ago(20))
        self.assertEqual(done.get("export_day"), ago(20))
        days = {r[0] for r in self.conn.execute("SELECT observed_on FROM price_obs WHERE source = 'seller_csv'")}
        self.assertEqual(days, {ago(20)} if done.get("written") else set())


# ------------------------------------------------------------------------------------------------ V3 M4, L2, L10

class ExportsAndSoldPages(Case):
    def test_v3_m4_an_export_says_how_many_cards_it_left_out_and_why(self):
        self.market(1000)
        self.add(quantity=1)
        add_card(self.conn, 2, "Unpriced Mage")
        other = add_printing(self.conn, 2, "REV-EN002")
        collection.add_item(self.conn, {"printing_id": other, "edition": "Unknown", "quantity": 4})
        out = csvio.export(self.conn, "tcgplayer")
        self.assertEqual((len(out["rows"]), len(out["skipped"])), (1, 1))
        self.assertEqual(out["skipped"][0]["quantity"], 4)
        self.assertEqual(sum(out["skipped_reasons"].values()), 1)
        first = out["notes"][0]
        self.assertIn("1 row is in the file", first)
        self.assertIn("1 row of your collection (4 cards) is left out", first)
        self.assertIn(out["skipped"][0]["reason"].rstrip("."), first)

    def test_v3_m4_the_page_asks_what_was_left_out_before_the_download(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", "js", "io.js")
        with open(path, encoding="utf-8") as fh:
            source = fh.read()
        self.assertIn("preview: 1", source)
        self.assertIn("export-report", source)

    def test_v3_l2_the_sold_history_pages(self):
        for n in range(7):
            add_item(self.conn, printing_id=self.p, status="sold", quantity=1, sold_total_cents=100 + n,
                     paid_total_cents=10, sold_on=ago(n), sold_platform="Whatnot")
        one = valuation.sold(self.conn, page=1, page_size=3)
        three = valuation.sold(self.conn, page=3, page_size=3)
        self.assertEqual((one["total"], len(one["items"]), len(three["items"]), three["page"]), (7, 3, 1, 3))
        self.assertEqual(three["totals"]["rows"], 7)               # totals cover every page
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", "js", "value.js")
        with open(path, encoding="utf-8") as fh:
            self.assertIn("sold-pager", fh.read())

    def test_v3_l10_the_tax_ledger_leaves_an_unknown_purchase_date_empty_and_says_so(self):
        add_item(self.conn, printing_id=self.p, quantity=1, paid_total_cents=500, acquired_on=None,
                 created_at="2026-11-01T10:00:00Z")
        out = csvio.export(self.conn, "ledger")
        line = dict(zip(out["header"], out["rows"][0]))
        self.assertEqual(line["Date"], "")
        self.assertIn(csvio.NO_PURCHASE_DATE, line["Notes"])
        self.assertTrue(any("no purchase date entered" in n for n in out["notes"]))


if __name__ == "__main__":
    unittest.main()
