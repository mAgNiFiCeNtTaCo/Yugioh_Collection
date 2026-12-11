"""tcgcsv.py: the join, editions, change-only prices, the sync flow, history. No network."""
from __future__ import annotations

import unittest
from datetime import date, timedelta

from test_data_helpers import TEST_SETS, DataCase, card, sample, tcg_price, tcg_product, test_cards

from ygocol import catalog, db, net, tcgcsv
from ygocol.sources import status

RA01_GROUP = {"groupId": 23233, "name": "25th Anniversary Rarity Collection", "abbreviation": "RA01",
              "publishedOn": "2023-11-03T00:00:00", "modifiedOn": "2026-08-08T00:00:00"}
LOB_GROUP = sample("R2-tcgcsv-lob-original-trimmed.json")["group"]
STAMP = "2026-12-08T20:09:21+0000"


class ToCents(unittest.TestCase):
    def test_values(self):
        for value, want in ((118.53, 11853), (2999.99, 299999), (0.1, 10), (1.005, 101), ("3.14", 314),
                            (None, None), (0, None), (0.0, None), (-1, None), ("abc", None), (True, None)):
            with self.subTest(value=value):
                self.assertEqual(tcgcsv.to_cents(value), want)

    def test_variant_words(self):
        self.assertEqual(tcgcsv.variant_words("Ash Blossom & Joyous Spring (UR)", "Ultra Rare"), [])
        self.assertEqual(tcgcsv.variant_words("Ash Blossom & Joyous Spring (PCR)", "Prismatic Collector's Rare"), [])
        self.assertEqual(tcgcsv.variant_words("X (Quarter Century Secret Rare)", "Quarter Century Secret Rare"), [])
        self.assertEqual(tcgcsv.variant_words("X (Secret Rare) (Extended Art)", "Secret Rare"), ["Extended Art"])
        self.assertEqual(tcgcsv.variant_words("Dark Magician (Alternate Art)", "Ultra Rare"), ["Alternate Art"])
        self.assertEqual(tcgcsv.variant_words("Plain Name", "Common"), [])


class JoinCase(DataCase):
    def setUp(self):
        super().setUp()
        catalog.import_cards(self.conn, test_cards(), TEST_SETS)

    def load_group(self, group, products, prices=(), day="2026-12-08"):
        with db.tx(self.conn):
            tcgcsv.save_products(self.conn, group, products)
        singles = {r[0] for r in self.conn.execute(
            "SELECT product_id FROM tcg_products WHERE number IS NOT NULL OR rarity_raw IS NOT NULL")}
        with db.tx(self.conn):
            counts = tcgcsv.save_prices(self.conn, prices, day, singles)
        report = tcgcsv.join_all(self.conn, [group])
        with db.tx(self.conn):
            tcgcsv.fill_editions(self.conn)
        return report, counts

    def printing(self, code, rarity_name):
        return self.conn.execute("SELECT * FROM printings WHERE set_code = ? AND rarity = ?",
                                 (code, rarity_name)).fetchone()


class JoinTests(JoinCase):
    def test_ra01_sample_seven_products_one_edition_each(self):
        data = sample("R1-tcgcsv-RA01-EN008-sample.json")
        report, _ = self.load_group(RA01_GROUP, data["products"], data["prices"])
        self.assertEqual((report["single_card_products"], report["joined"], report["unjoined"]), (7, 7, 0))
        self.assertEqual(report["printings_added"], 0)           # all seven were in the card list
        rows = self.conn.execute(
            "SELECT p.rarity, p.tcg_product_id FROM printings p WHERE p.set_code = 'RA01-EN008'").fetchall()
        self.assertEqual({r[0]: r[1] for r in rows}, {
            "Super Rare": 524809, "Ultra Rare": 524811, "Secret Rare": 524813, "Platinum Secret Rare": 524815,
            "Quarter Century Secret Rare": 524817, "Prismatic Ultimate Rare": 524821,
            "Prismatic Collector's Rare": 524824})
        editions = self.conn.execute(
            "SELECT p.rarity, e.edition FROM printing_editions e JOIN printings p USING (printing_id) "
            "WHERE p.set_code = 'RA01-EN008'").fetchall()
        self.assertEqual(len(editions), 7)
        self.assertEqual({e[1] for e in editions}, {"1st Edition"})
        self.assertEqual(self.one("SELECT tcg_group_id FROM sets WHERE set_name = ?", (RA01_GROUP["name"],)), 23233)
        self.assertEqual(report["sets_joined_100pct"], 1)

    def test_lob_sample_two_editions_and_null_market_stays_null(self):
        data = sample("R2-tcgcsv-lob-original-trimmed.json")
        report, counts = self.load_group(LOB_GROUP, data["products"], data["prices"])
        self.assertEqual((report["joined"], report["unjoined"]), (2, 0))
        self.assertEqual(counts["new"], 4)
        for code, product_id in (("LOB-001", 21792), ("LOB-005", 21876)):
            p = self.printing(code, "Ultra Rare")
            self.assertEqual(p["tcg_product_id"], product_id)
            eds = {r[0] for r in self.conn.execute("SELECT edition FROM printing_editions WHERE printing_id = ?",
                                                   (p["printing_id"],))}
            self.assertEqual(eds, {"1st Edition", "Unlimited"})
        first = tcgcsv.latest_price(self.conn, 21792, "1st Edition")
        self.assertIsNone(first["market_cents"])                  # NULL, never 0
        self.assertEqual((first["low_cents"], first["mid_cents"], first["direct_low_cents"]), (299999, 379992, None))
        unl = tcgcsv.latest_price(self.conn, 21792, "Unlimited")
        self.assertEqual((unl["market_cents"], unl["low_cents"], unl["high_cents"], unl["direct_low_cents"]),
                         (11853, 6700, 63766, 29999))
        self.assertEqual(self.one("SELECT COUNT(*) FROM tcg_prices WHERE market_cents = 0 OR low_cents = 0"), 0)
        self.assertIsNone(tcgcsv.latest_price(self.conn, 21792, "Limited"))
        # the other LOB codes of the same card are other printings and stay without a product
        self.assertIsNone(self.printing("LOB-E001", "Ultra Rare")["tcg_product_id"])

    def test_tcgplayer_printing_the_card_list_lacks_is_added(self):
        products = [
            tcg_product(1, "Ash Blossom & Joyous Spring (Starlight Rare)", "MACR-EN036", "Starlight Rare"),  # by code
            tcg_product(2, "Test Unlisted Card", "NEW1-EN001", "Ultra Rare"),                # by exact name
            tcg_product(3, "Ash Blossom & Joyous Spring", "L5DD-ENC09", "Common"),           # code known only as junk
            tcg_product(4, "Nobody Knows This Card", "NEW1-EN002", "Rare"),                  # cannot be resolved
            tcg_product(5, "Test Twin Beta (Ghost Rare)", "BLCR-EN012", "Ghost Rare"),       # shared code: name decides
            tcg_product(6, "Someone Else", "BLCR-EN012", "Ultra Rare"),                      # shared code, no name
            tcg_product(7, "Sealed Booster Box"),                                            # not a single card
            tcg_product(8, "Pot of Greed", "MACR-EN036", "Ultra Rare"),                      # code and name disagree
        ]
        group = {"groupId": 77, "name": "New Set One", "abbreviation": "NEW1", "publishedOn": "2026-12-01T00:00:00"}
        report, _ = self.load_group(group, products)
        self.assertEqual(report["single_card_products"], 7)
        self.assertEqual(report["joined"], 4)
        self.assertEqual(report["unjoined"], 3)
        self.assertEqual(report["printings_added"], 4)
        self.assertEqual(report["unjoined_reasons"], {
            "card not found by set code or exact name": 1,
            "set code is shared by several cards and the name did not settle it": 1,
            "set code and card name point at different cards": 1})
        self.assertEqual(report["sets_with_gaps"], {"New Set One": {"joined": 4, "unjoined": 3}})
        added = self.printing("MACR-EN036", "Starlight Rare")
        self.assertEqual((added["card_id"], added["source"], added["tcg_product_id"], added["region"],
                          added["set_name"]), (14558127, "tcgcsv", 1, "EN", "Maximum Crisis"))
        named = self.printing("NEW1-EN001", "Ultra Rare")
        self.assertEqual((named["card_id"], named["set_name"]), (900007, "New Set One"))
        self.assertEqual(self.one("SELECT tcg_group_id FROM sets WHERE set_name = 'New Set One'"), 77)
        self.assertEqual(self.printing("L5DD-ENC09", "Common")["card_id"], 14558127)
        self.assertEqual(self.printing("BLCR-EN012", "Ghost Rare")["card_id"], 900002)
        self.assertIsNone(self.one("SELECT printing_id FROM tcg_products WHERE product_id = 4"))
        self.assertIsNone(self.one("SELECT 1 FROM printings WHERE set_code = 'NEW1-EN002'"))

    def test_join_again_changes_nothing(self):
        data = sample("R1-tcgcsv-RA01-EN008-sample.json")
        self.load_group(RA01_GROUP, data["products"], data["prices"])
        before = self.conn.execute("SELECT * FROM printings ORDER BY printing_id").fetchall()
        report = tcgcsv.join_all(self.conn)
        after = self.conn.execute("SELECT * FROM printings ORDER BY printing_id").fetchall()
        self.assertEqual([tuple(r) for r in before], [tuple(r) for r in after])
        self.assertEqual(report["printings_added"], 0)

    def test_short_print_is_priced_as_tcgplayers_common(self):
        products = [tcg_product(50, "Test Short Printed", "TST-001", "Common")]
        report, _ = self.load_group({"groupId": 5, "name": "Test Set"}, products,
                                    [tcg_price(50, "Unlimited", market=1.25, low=0.5)])
        self.assertEqual((report["joined"], report["printings_added"]), (1, 0))
        sp = self.printing("TST-001", "Short Print")
        self.assertEqual(sp["tcg_product_id"], 50)                # still its own rarity, joined to the Common product
        self.assertIsNone(self.printing("TST-001", "Common"))
        self.assertEqual(self.one("SELECT edition FROM printing_editions WHERE printing_id = ?",
                                  (sp["printing_id"],)), "Unlimited")

    def test_short_print_next_to_a_common_printing(self):
        catalog.import_cards(self.conn, [card(900020, "Test Both", [("TSB-001", "Test Set", "Common"),
                                                                     ("TSB-001", "Test Set", "Short Print")])],
                             prune=False)
        self.load_group({"groupId": 5, "name": "Test Set"}, [tcg_product(60, "Test Both", "TSB-001", "Common")])
        self.assertEqual(self.printing("TSB-001", "Common")["tcg_product_id"], 60)
        self.assertEqual(self.printing("TSB-001", "Short Print")["tcg_product_id"], 60)

    def test_variant_product_does_not_take_the_printing(self):
        products = [tcg_product(71, "Dark Magician (Extended Art)", "LOB-005", "Ultra Rare"),
                    tcg_product(72, "Dark Magician", "LOB-005", "Ultra Rare")]
        report, _ = self.load_group(LOB_GROUP, products)
        self.assertEqual(self.printing("LOB-005", "Ultra Rare")["tcg_product_id"], 72)
        self.assertEqual(report["joined"], 2)
        self.assertEqual(report["joined_as_second_product"], 1)
        pid = self.printing("LOB-005", "Ultra Rare")["printing_id"]
        self.assertEqual(self.one("SELECT printing_id FROM tcg_products WHERE product_id = 71"), pid)

    def test_unknown_and_ambiguous_rarity_names(self):
        catalog.import_cards(self.conn, [card(900030, "Test Parallel", [("TSP-EN001", "Test Set", "Ultra Parallel Rare")])],
                             prune=False)
        products = [tcg_product(81, "Pot of Greed", "LOB-119", "Mystery Foil Rare"),
                    tcg_product(82, "Test Parallel", "TSP-EN001", "Parallel Rare"),
                    tcg_product(83, "Pot of Greed", "LOB-119", "Parallel Rare"),
                    tcg_product(84, "Pot of Greed", "LOB-119", None)]
        report, _ = self.load_group({"groupId": 6, "name": "Test Set"}, products)
        self.assertEqual(report["unknown_rarity_names"], {"Mystery Foil Rare": 1})
        self.assertEqual(self.printing("TSP-EN001", "Ultra Parallel Rare")["tcg_product_id"], 82)
        self.assertEqual((report["joined"], report["unjoined"]), (1, 3))
        self.assertEqual(self.one("SELECT COUNT(*) FROM printings WHERE set_code = 'LOB-119'"), 1)   # nothing guessed

    def test_curly_apostrophe_rarity_from_tcgplayer(self):
        products = [tcg_product(91, "Test Platinum (PCR)", "RA05-EN010", "Prismatic Collector’s Rare")]
        report, _ = self.load_group({"groupId": 7, "name": "Rarity Collection 5"}, products)
        self.assertEqual(report["printings_added"], 0)
        self.assertEqual(self.printing("RA05-EN010", "Prismatic Collector's Rare")["tcg_product_id"], 91)


class PriceTests(JoinCase):
    def setUp(self):
        super().setUp()
        with db.tx(self.conn):
            tcgcsv.save_products(self.conn, LOB_GROUP, sample("R2-tcgcsv-lob-original-trimmed.json")["products"])
        self.singles = {21792, 21876}

    def put(self, day, market, low=67.0):
        with db.tx(self.conn):
            return tcgcsv.save_prices(self.conn, [tcg_price(21792, "Unlimited", market=market, low=low)], day,
                                      self.singles)

    def rows(self):
        return [tuple(r) for r in self.conn.execute(
            "SELECT first_seen, last_seen, market_cents, low_cents FROM tcg_prices WHERE product_id = 21792 "
            "ORDER BY first_seen")]

    def test_change_only_rows_over_three_days(self):
        self.assertEqual(self.put("2026-12-06", 118.53)["new"], 1)
        self.assertEqual(self.put("2026-12-07", 118.53)["moved"], 1)        # nothing changed: last_seen moves
        self.assertEqual(self.rows(), [("2026-12-06", "2026-12-07", 11853, 6700)])
        self.assertEqual(self.put("2026-12-08", 120.00)["new"], 1)          # a number changed: a new row
        self.assertEqual(self.rows(), [("2026-12-06", "2026-12-07", 11853, 6700),
                                       ("2026-12-08", "2026-12-08", 12000, 6700)])
        self.assertEqual(self.put("2026-12-08", 120.00)["same"], 1)         # the same day again: nothing
        self.assertEqual(len(self.rows()), 2)
        self.assertEqual(tcgcsv.latest_price(self.conn, 21792, "Unlimited")["market_cents"], 12000)

    def test_a_change_in_any_number_makes_a_new_row(self):
        self.put("2026-12-06", 118.53, low=67.0)
        self.put("2026-12-07", 118.53, low=66.0)
        self.assertEqual(len(self.rows()), 2)

    def test_market_going_missing_is_a_change_and_is_stored_as_null(self):
        self.put("2026-12-06", 118.53)
        self.put("2026-12-07", None)
        self.assertEqual(self.rows()[-1], ("2026-12-07", "2026-12-07", None, 6700))

    def test_same_day_correction_and_rows_with_no_numbers(self):
        self.put("2026-12-06", 118.53)
        self.assertEqual(self.put("2026-12-06", 119.00)["changed"], 1)
        self.assertEqual(self.rows(), [("2026-12-06", "2026-12-06", 11900, 6700)])
        with db.tx(self.conn):
            counts = tcgcsv.save_prices(self.conn, [tcg_price(21876, "Unlimited"), tcg_price(999, "Unlimited", 1.0),
                                                    tcg_price(21876, "", 1.0)], "2026-12-06", self.singles)
        self.assertEqual(sum(counts.values()), 0)                 # no numbers, unknown product, no edition

    def test_older_days_can_be_filled_in_later(self):
        self.put("2026-12-08", 118.53)
        self.put("2026-12-07", 118.53)                            # backfill, same numbers: the stretch grows back
        self.assertEqual(self.rows(), [("2026-12-07", "2026-12-08", 11853, 6700)])
        self.put("2026-12-05", 100.00)
        self.put("2026-12-06", 100.00)
        self.assertEqual(self.rows(), [("2026-12-05", "2026-12-06", 10000, 6700),
                                       ("2026-12-07", "2026-12-08", 11853, 6700)])
        self.assertEqual(self.put("2026-12-08", 118.53)["same"], 1)

    def test_history(self):
        today = date.fromisoformat(db.today())
        d = [(today - timedelta(days=n)).isoformat() for n in range(5, -1, -1)]
        self.put(d[1], 10.0)
        self.put(d[2], 10.0)
        self.put(d[4], 12.0)                                      # d[3] was never recorded
        self.assertEqual(tcgcsv.history(self.conn, 21792, "Unlimited", 30),
                         [(d[1], 1000, 6700), (d[2], 1000, 6700), (d[4], 1200, 6700)])
        self.assertEqual(tcgcsv.history(self.conn, 21792, "Unlimited", 1), [(d[4], 1200, 6700)])
        self.assertEqual(tcgcsv.history(self.conn, 21792, "1st Edition", 30), [])


class SyncTests(JoinCase):
    def serve(self, stamp=STAMP, market=118.53):
        ra01 = sample("R1-tcgcsv-RA01-EN008-sample.json")
        lob = sample("R2-tcgcsv-lob-original-trimmed.json")
        lob_prices = [dict(p) for p in lob["prices"]]
        lob_prices[0]["marketPrice"] = market
        self.web.routes.update({
            tcgcsv.URL_UPDATED: stamp + "\n",
            tcgcsv.URL_GROUPS: {"totalItems": 2, "results": [RA01_GROUP, LOB_GROUP]},
            tcgcsv.URL_PRODUCTS % 23233: {"results": ra01["products"] + [tcg_product(900, "Booster Pack")]},
            tcgcsv.URL_PRICES % 23233: {"results": ra01["prices"] + [tcg_price(900, "Normal", 4.0, 3.5)]},
            tcgcsv.URL_PRODUCTS % 330: {"results": lob["products"]},
            tcgcsv.URL_PRICES % 330: {"results": lob_prices},
        })

    def test_full_flow(self):
        self.serve()
        report = tcgcsv.sync(self.conn, self.client, recheck_after=0)
        self.assertTrue(report["changed"])
        self.assertEqual(self.web.calls[0], tcgcsv.URL_UPDATED)   # last-updated.txt is asked first
        self.assertEqual(len(self.web.calls), 1 + 1 + 2 * 2)
        self.assertEqual((report["joined"], report["unjoined"], report["price_day"]), (9, 0, "2026-12-08"))
        self.assertEqual(report["price_rows_total"], 11)          # 7 + 4; the sealed pack's price is not kept
        self.assertEqual(report["printings_with_editions"], 9)
        self.assertEqual(self.one("SELECT COUNT(*) FROM tcg_products"), 10)
        row = status.get(self.conn, "tcgcsv")
        self.assertEqual(row["detail"]["joined"], 9)
        self.assertEqual(row["detail"]["sets_joined_100pct"], 2)
        self.assertIn("sets_with_gaps", row["detail"])
        self.assertTrue(all(h["User-Agent"].startswith("YugiohCollection/") for h in self.web.headers_seen))
        gaps = [b - a for a, b in zip(self.web.times, self.web.times[1:])]
        self.assertTrue(all(g >= 0.12 for g in gaps), gaps)

        # the same update again: one small request, nothing else
        again = tcgcsv.sync(self.conn, self.client, recheck_after=0)
        self.assertFalse(again["changed"])
        self.assertEqual(len(self.web.calls), 7)
        # asked again within minutes (a page button): no request at all
        tcgcsv.sync(self.conn, self.client)
        self.assertEqual(len(self.web.calls), 7)

        # the next day's update, one price moved: product lists are not downloaded again
        self.serve("2026-12-09T20:05:00+0000", market=121.00)
        report = tcgcsv.sync(self.conn, self.client, recheck_after=0)
        self.assertEqual(self.web.count("/products"), 2)
        self.assertEqual(report["product_lists_downloaded"], 0)
        self.assertEqual(report["price_rows_new"], 1)
        self.assertEqual(report["price_rows_moved"], 10)
        self.assertEqual(report["price_rows_total"], 12)
        latest = tcgcsv.latest_price(self.conn, 21792, "Unlimited")
        self.assertEqual((latest["first_seen"], latest["last_seen"], latest["market_cents"]),
                         ("2026-12-09", "2026-12-09", 12100))
        other = tcgcsv.latest_price(self.conn, 524809, "1st Edition")
        self.assertEqual((other["first_seen"], other["last_seen"]), ("2026-12-08", "2026-12-09"))

    def test_a_failing_source_keeps_the_last_good_prices_and_sets_last_error(self):
        self.serve()
        tcgcsv.sync(self.conn, self.client, recheck_after=0)
        good = status.get(self.conn, "tcgcsv")
        rows = self.one("SELECT COUNT(*) FROM tcg_prices")
        self.serve("2026-12-09T20:05:00+0000")
        self.web.routes[tcgcsv.URL_PRICES % 330] = (500, b"")
        with self.assertRaises(net.NetError):
            tcgcsv.sync(self.conn, self.client, recheck_after=0)
        row = status.get(self.conn, "tcgcsv")
        self.assertEqual(row["last_ok"], good["last_ok"])
        self.assertIn("server error 500", row["last_error"])
        self.assertEqual(row["detail"]["price_day"], "2026-12-08")
        self.assertGreaterEqual(self.one("SELECT COUNT(*) FROM tcg_prices"), rows)
        self.assertEqual(tcgcsv.latest_price(self.conn, 21792, "Unlimited")["market_cents"], 11853)
        self.assertEqual(status.meta_get(self.conn, "tcgcsv_last_updated"), STAMP)
        # it works again: the sync picks up where it stopped, reusing what it already downloaded
        calls = len(self.web.calls)
        self.serve("2026-12-09T20:05:00+0000")
        report = tcgcsv.sync(self.conn, self.client, recheck_after=0)
        self.assertTrue(report["changed"])
        self.assertEqual(len(self.web.calls) - calls, 2)          # last-updated and the one file that failed
        self.assertIsNone(status.get(self.conn, "tcgcsv")["last_error"])

    def test_a_429_stops_the_sync(self):
        self.serve()
        self.web.routes[tcgcsv.URL_GROUPS] = (429, b"")
        with self.assertRaises(net.Blocked):
            tcgcsv.sync(self.conn, self.client, recheck_after=0)
        self.assertEqual(len(self.web.calls), 2)
        self.assertIn("slow down", status.get(self.conn, "tcgcsv")["last_error"])

    def test_new_product_without_a_modified_stamp_is_noticed(self):
        self.serve()
        tcgcsv.sync(self.conn, self.client, recheck_after=0)
        self.serve("2026-12-09T20:05:00+0000")
        lob = sample("R2-tcgcsv-lob-original-trimmed.json")
        self.web.routes[tcgcsv.URL_PRODUCTS % 330] = {"results": lob["products"] + [
            tcg_product(21999, "Pot of Greed", "LOB-119", "Rare")]}
        self.web.routes[tcgcsv.URL_PRICES % 330] = {"results": lob["prices"] + [tcg_price(21999, "Unlimited", 2.0, 1.0)]}
        report = tcgcsv.sync(self.conn, self.client, recheck_after=0)
        self.assertEqual(report["product_lists_downloaded"], 1)
        self.assertEqual(self.one("SELECT tcg_product_id FROM printings WHERE set_code = 'LOB-119'"), 21999)

    def test_archives_are_read_at_most_once(self):
        self.serve()
        tcgcsv.sync(self.conn, self.client, recheck_after=0)
        day = (date.fromisoformat(db.today()) - timedelta(days=3)).isoformat()
        if day == STAMP[:10]:                  # the first sync's own rows carry that date: use another day
            day = (date.fromisoformat(db.today()) - timedelta(days=4)).isoformat()
        rows = [tcg_price(21792, "Unlimited", market=90.0, low=50.0)]
        real = tcgcsv.read_archive
        tcgcsv.read_archive = lambda body, d: rows
        try:
            self.web.routes[tcgcsv.URL_ARCHIVE % day] = b"7z"
            out = tcgcsv.backfill(self.conn, [day], self.client, pause=0)
            self.assertEqual(out["days_read"], [day])
            self.assertEqual(tcgcsv.archives_done(self.conn), [day])
            out = tcgcsv.backfill(self.conn, [day, db.today(), "2020-01-01"], self.client, pause=0)
            self.assertEqual(out["days_read"], [])
            self.assertEqual(self.web.count("/archive/"), 1)      # never downloaded twice; today and too-old days skipped
        finally:
            tcgcsv.read_archive = real
        self.assertEqual(self.one("SELECT market_cents FROM tcg_prices WHERE first_seen = ?", (day,)), 9000)


if __name__ == "__main__":
    unittest.main()
