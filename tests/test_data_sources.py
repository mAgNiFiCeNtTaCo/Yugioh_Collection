"""The smaller sources: exchange rates, banlist, pictures, seller CSV, Whatnot sales, PriceCharting,
YAML Yugi. No network, no real files of other projects."""
from __future__ import annotations

import json
import sqlite3
import unittest

from test_data_helpers import FIXTURES, TEST_SETS, DataCase, sample, tcg_price, tcg_product, test_cards

from ygocol import banlist, catalog, db, fx, images, net, paths, tcgcsv
from ygocol.sources import pricecharting, seller_csv, status, whatnot_sales, yamlyugi

JPEG = b"\xff\xd8\xff\xe0" + b"x" * 400


class FxTests(DataCase):
    def test_the_rates_own_date_is_kept(self):
        # asked on a weekend: the reply carries Friday's date, and that is what gets stored
        self.web.routes[fx.URL] = {"amount": 1.0, "base": "USD", "date": "2026-12-04",
                                   "rates": {"EUR": 0.922, "JPY": 160.66, "GBP": 0.77}}
        result = fx.sync(self.conn, self.client)
        self.assertEqual(result["rate_date"], "2026-12-04")
        rows = self.conn.execute("SELECT day, base, quote, rate, source FROM fx_rates ORDER BY quote").fetchall()
        self.assertEqual([tuple(r)[:4] for r in rows], [("2026-12-04", "USD", "EUR", 0.922),
                                                       ("2026-12-04", "USD", "GBP", 0.77),
                                                       ("2026-12-04", "USD", "JPY", 160.66)])
        self.assertIn("ECB", rows[0]["source"])
        usd, rate, day = fx.to_usd(self.conn, 1000, "EUR")
        self.assertEqual((usd, day), (1085, "2026-12-04"))        # 10.00 EUR / 0.922 = 10.846 -> 1085 cents
        self.assertAlmostEqual(rate, 1 / 0.922, places=6)
        self.assertEqual(fx.to_usd(self.conn, 500, "USD"), (500, None, None))
        self.assertIsNone(fx.to_usd(self.conn, 500, "BRL"))       # no rate: never guessed

    def test_once_a_day_and_failure_keeps_old_rates(self):
        self.web.routes[fx.URL] = sample("R2-frankfurter-latest.json")["reply"]
        fx.sync(self.conn, self.client)
        self.assertFalse(fx.sync(self.conn, self.client)["changed"])
        self.assertEqual(len(self.web.calls), 1)
        self.web.routes[fx.URL] = {"oops": 1}
        with self.assertRaises(net.NetError):
            fx.sync(self.conn, self.client, force=True)
        self.assertEqual(self.one("SELECT COUNT(*) FROM fx_rates"), 3)
        self.assertIsNotNone(status.get(self.conn, "fx")["last_error"])
        self.assertIsNotNone(status.get(self.conn, "fx")["last_ok"])


LIST_1 = "#[2026.07 TCG]\n!2026.07 TCG\n#forbidden\n55144522 0 --Pot of Greed\n89631140 1 --Blue-Eyes (alt art)\n" \
         + "".join("%d 0 --Filler %d\n" % (70000000 + i, i) for i in range(25))
LIST_2 = "!2026.10 TCG\n55144522 1 --Pot of Greed\n46986420 2 --Dark Magician\n" \
         + "".join("%d 0 --Filler %d\n" % (70000000 + i, i) for i in range(25))


class BanlistTests(DataCase):
    def setUp(self):
        super().setUp()
        catalog.import_cards(self.conn, test_cards(), TEST_SETS)

    def test_parse(self):
        name, entries = banlist.parse("!2026.10 TCG\n# note\n21044178 0 --Abyss Dweller\n123 1\n456 2 --X\n789 3 --Y\n$whitelist\n")
        self.assertEqual(name, "2026.10 TCG")
        self.assertEqual(entries, {21044178: "Forbidden", 123: "Limited", 456: "Semi-Limited"})

    def test_first_list_then_changes(self):
        self.web.routes[banlist.URL] = LIST_1
        first = banlist.sync(self.conn, self.client)
        self.assertEqual(first["changes"], [])                    # the first list ever is not news
        self.assertEqual(banlist.last_changes(self.conn)["changes"], [])
        self.assertEqual(self.one("SELECT ban_tcg FROM cards WHERE card_id = 55144522"), "Forbidden")
        # the alternate-art passcode is folded onto the card
        self.assertEqual(self.one("SELECT status FROM banlist WHERE card_id = 89631139"), "Limited")
        self.assertEqual(self.one("SELECT ban_tcg FROM cards WHERE card_id = 89631139"), "Limited")

        self.web.routes[banlist.URL] = LIST_2
        second = banlist.sync(self.conn, self.client, force=True)
        changes = {c["card_id"]: (c["old"], c["new"]) for c in second["changes"]}
        self.assertEqual(changes, {55144522: ("Forbidden", "Limited"), 89631139: ("Limited", None),
                                   46986420: (None, "Semi-Limited")})
        last = banlist.last_changes(self.conn)
        self.assertEqual((last["list_name"], last["previous_list"]), ("2026.10 TCG", "2026.07 TCG"))
        self.assertEqual(len(last["changes"]), 3)
        self.assertEqual({c["name"] for c in last["changes"]}, {"Pot of Greed", "Blue-Eyes White Dragon", "Dark Magician"})
        self.assertIsNone(self.one("SELECT ban_tcg FROM cards WHERE card_id = 89631139"))
        self.assertEqual(self.one("SELECT ban_tcg FROM cards WHERE card_id = 46986420"), "Semi-Limited")
        # the same list again: the last changes stay readable
        banlist.sync(self.conn, self.client, force=True)
        self.assertEqual(len(banlist.last_changes(self.conn)["changes"]), 3)

    def test_broken_file_keeps_the_old_list(self):
        self.web.routes[banlist.URL] = LIST_1
        banlist.sync(self.conn, self.client)
        self.web.routes[banlist.URL] = "<html>not a list</html>"
        with self.assertRaises(net.NetError):
            banlist.sync(self.conn, self.client, force=True)
        self.assertEqual(self.one("SELECT COUNT(*) FROM banlist"), 27)
        self.assertIsNotNone(status.get(self.conn, "banlist")["last_error"])


class ImageTests(DataCase):
    def setUp(self):
        super().setUp()
        catalog.import_cards(self.conn, test_cards(), TEST_SETS)
        self.total = self.one("SELECT COUNT(*) FROM artworks")

    def test_download_skip_existing_resume_and_flags(self):
        self.web.routes["https://images.ygoprodeck.com/images/cards_small/*"] = JPEG
        self.web.routes[images.URLS["small"] % 900001] = (404, b"")
        self.web.routes[images.URLS["small"] % 900002] = b"<html>not a picture</html>"
        (paths.img_dir("small") / "14558127.jpg").write_bytes(JPEG)          # already on disk
        first = images.download_missing(self.conn, "small", self.client, limit=5)
        # the first five by id: three good ones, one the server does not have, one that is not a picture
        self.assertEqual((first["downloaded"], first["not_found"], first["failed"], first["already_on_disk"]),
                         (3, 1, 1, 1))
        rest = images.download_missing(self.conn, "small", self.client)      # resume
        self.assertEqual(self.web.count("14558127.jpg"), 0)                  # on disk: never asked for
        self.assertEqual(self.web.count("900001.jpg"), 1)                    # not found: not asked again
        self.assertEqual(rest["not_found"], 0)
        self.assertEqual(rest["failed"], 1)
        self.assertEqual(rest["on_disk"], self.total - 2)
        self.assertEqual(self.one("SELECT COUNT(*) FROM artworks WHERE has_small = 1"), self.total - 2)
        self.assertEqual(self.one("SELECT has_cropped FROM artworks WHERE image_id = 14558127"), 0)
        self.assertTrue((paths.img_dir("small") / "36996508.jpg").is_file())
        self.assertFalse((paths.img_dir("small") / "900002.jpg").exists())
        calls = len(self.web.calls)
        again = images.download_missing(self.conn, "small", self.client)
        self.assertEqual(again["downloaded"], 0)
        self.assertEqual(len(self.web.calls) - calls, 1)                     # only the broken one is tried again
        gaps = [b - a for a, b in zip(self.web.times, self.web.times[1:])]
        self.assertTrue(all(g >= 0.125 for g in gaps))                       # at most 8 a second

    def test_side_by_side_downloads_get_everything_once(self):
        self.web.routes["https://images.ygoprodeck.com/images/cards_cropped/*"] = JPEG
        out = images.download_missing(self.conn, "cropped", self.client, workers=4)
        self.assertEqual((out["downloaded"], out["on_disk"], out["stopped"]), (self.total, self.total, None))
        self.assertEqual(len(self.web.calls), self.total)
        self.assertEqual(len(set(self.web.calls)), self.total)
        self.assertEqual(len(list(paths.img_dir("cropped").glob("*.jpg"))), self.total)
        self.assertEqual(list(paths.img_dir("cropped").glob("*.tmp")), [])

    def test_a_block_stops_side_by_side_downloads_too(self):
        self.web.routes["https://images.ygoprodeck.com/*"] = (429, b"")
        with self.assertRaises(net.Blocked):
            images.download_missing(self.conn, "small", self.client, workers=4)
        self.assertEqual(len(self.web.calls), 1)                             # one refusal, then nothing more

    def test_a_block_stops_the_download(self):
        self.web.routes["https://images.ygoprodeck.com/*"] = (429, b"")
        with self.assertRaises(net.Blocked):
            images.download_missing(self.conn, "cropped", self.client)
        self.assertEqual(len(self.web.calls), 1)


def seller_file(rows, header="TCGplayer Id,Product Line,Set Name,Product Name,Title,Number,Rarity,Condition,"
                             "TCG Market Price,TCG Direct Low,TCG Low Price With Shipping,TCG Low Price,"
                             "Total Quantity,Add to Quantity,TCG Marketplace Price,Photo URL"):
    return ("﻿" + header + "\r\n" + "\r\n".join(rows) + "\r\n").encode("utf-8")


class SellerCsvTests(DataCase):
    def setUp(self):
        super().setUp()
        catalog.import_cards(self.conn, test_cards(), TEST_SETS)
        lob = sample("R2-tcgcsv-lob-original-trimmed.json")
        with db.tx(self.conn):
            tcgcsv.save_products(self.conn, lob["group"], lob["products"] + [
                tcg_product(4242, "Mystery Product", "ZZZ-001", "Rare", group_id=330)])
        tcgcsv.join_all(self.conn)

    def test_split_condition(self):
        for text, want in (("Near Mint 1st Edition", ("NM", "1st Edition")), ("Lightly Played", ("LP", None)),
                           ("Moderately Played Unlimited", ("MP", "Unlimited")),
                           ("Heavily Played Limited", ("HP", "Limited")), ("Damaged 1st Edition", ("DMG", "1st Edition")),
                           ("near mint  unlimited", ("NM", "Unlimited")), ("Unopened", (None, None)), ("", (None, None))):
            with self.subTest(text=text):
                self.assertEqual(seller_csv.split_condition(text), want)

    def test_parse_dollars(self):
        for text, want in (("118.53", 11853), ("$1,234.50", 123450), ("", None), ("0", None), ("0.00", None),
                           ("n/a", None), ("-5", None), ("2.999", None), ("12,5", None)):
            self.assertEqual(seller_csv.parse_dollars(text), want, text)

    def test_good_file_dry_run_then_real(self):
        data = seller_file([
            '21792,YuGiOh,The Legend of Blue Eyes White Dragon,Blue-Eyes White Dragon,,LOB-001,Ultra Rare,Near Mint Unlimited,118.53,,,"1,100.00",2,0,150.00,',
            '21792,YuGiOh,The Legend of Blue Eyes White Dragon,Blue-Eyes White Dragon,,LOB-001,Ultra Rare,Lightly Played 1st Edition,,,,2999.99,0,0,,',
            '7777777,YuGiOh,The Legend of Blue Eyes White Dragon,Dark Magician,,LOB-005,Ultra Rare,Moderately Played Unlimited,30.00,,,25.00,1,0,,',
            '555,Pokemon,Base Set,Charizard,,4/102,Holo Rare,Near Mint,300.00,,,250.00,1,0,,',
            '4242,YuGiOh,The Legend of Blue Eyes White Dragon,Mystery Product,,ZZZ-001,Rare,Near Mint,1.00,,,0.50,1,0,,',
            '21792,YuGiOh,The Legend of Blue Eyes White Dragon,Blue-Eyes White Dragon,,LOB-001,Ultra Rare,Sealed,1.00,,,1.00,1,0,,',
            '21876,YuGiOh,The Legend of Blue Eyes White Dragon,Dark Magician,,LOB-005,Ultra Rare,Near Mint Unlimited,,,,,1,0,,',
        ])
        preview = seller_csv.run(self.conn, data, dry_run=True, day="2026-12-09")
        self.assertTrue(preview["ok"])
        self.assertEqual(preview["counts"], {"ok": 3, "error": 1, "unknown_card": 1, "skipped": 2})
        self.assertEqual(preview["unknown_headers"], [])
        self.assertEqual(preview["written"], 0)
        self.assertEqual(self.one("SELECT COUNT(*) FROM price_obs"), 0)       # a dry run writes nothing
        statuses = [r["status"] for r in preview["rows"]]
        self.assertEqual(statuses, ["ok", "ok", "ok", "skipped", "unknown_card", "error", "skipped"])
        first = preview["rows"][0]["parsed"]
        self.assertEqual((first["condition"], first["edition"], first["market_cents"], first["low_cents"]),
                         ("NM", "Unlimited", 11853, 110000))
        # the third row's id is not a product id: the row is still found by number, name and rarity
        self.assertEqual(preview["rows"][2]["parsed"]["product_id"], 21876)
        self.assertEqual(preview["rows"][0]["line"], 2)

        real = seller_csv.run(self.conn, data, dry_run=False, day="2026-12-09")
        self.assertEqual(real["written"], 5)
        rows = self.conn.execute("SELECT * FROM price_obs ORDER BY obs_id").fetchall()
        self.assertEqual([(r["condition"], r["edition"], r["kind"], r["usd_cents"]) for r in rows], [
            ("NM", "Unlimited", "market", 11853), ("NM", "Unlimited", "asking", 110000),
            ("LP", "1st Edition", "asking", 299999), ("MP", "Unlimited", "market", 3000),
            ("MP", "Unlimited", "asking", 2500)])
        self.assertTrue(all(r["source"] == "seller_csv" and r["observed_on"] == "2026-12-09" and r["currency"] == "USD"
                            for r in rows))
        self.assertIn("2026-12-09", rows[0]["label"])
        self.assertEqual(self.one("SELECT COUNT(*) FROM price_obs WHERE usd_cents = 15000"), 0)   # own ask not stored
        seller_csv.run(self.conn, data, dry_run=False, day="2026-12-09")     # the same file twice: no doubles
        self.assertEqual(self.one("SELECT COUNT(*) FROM price_obs"), 5)

    def test_other_header_spellings_and_unknown_headers_are_reported(self):
        data = seller_file(["21792,Blue-Eyes White Dragon,Near Mint 1st Edition,5000.00,x"],
                           header="Product ID,Name,Condition,Market Price,Shelf Location")
        preview = seller_csv.run(self.conn, data)
        self.assertTrue(preview["ok"])
        self.assertEqual(preview["unknown_headers"], ["Shelf Location"])
        self.assertEqual(preview["counts"]["ok"], 1)
        self.assertEqual(preview["rows"][0]["parsed"]["edition"], "1st Edition")

    def test_bad_files(self):
        for data in (b"", b"\n\n", b"just some text\nmore text\n", b"Name,Qty\nBlue-Eyes,3\n",
                     b"\x00\x01\x02\xff\xfe binary", b"Condition,TCG Market Price\nNear Mint,1.00\n"):
            with self.subTest(data=data[:20]):
                result = seller_csv.run(self.conn, data, dry_run=False)
                self.assertFalse(result["ok"])
                self.assertTrue(result["message"])
        self.assertEqual(self.one("SELECT COUNT(*) FROM price_obs"), 0)

    def test_damaged_quotes_do_not_crash(self):
        data = seller_file(['21792,YuGiOh,S,"Blue-Eyes White Dragon,,LOB-001,Ultra Rare,Near Mint,1.00,,,1.00,1,0,,'])
        result = seller_csv.run(self.conn, data)
        self.assertEqual(result["counts"]["ok"], 0)


def make_sales_db(path, lines):
    src = sqlite3.connect(path)
    src.executescript(
        "CREATE TABLE orders (order_id TEXT PRIMARY KEY, show_id TEXT, status TEXT, transaction_type TEXT, "
        "subtotal_cents INTEGER, total_cents INTEGER, created_at TEXT, buyer_key TEXT);"
        "CREATE TABLE order_items (order_id TEXT, line_no INTEGER, title TEXT, quantity INTEGER, "
        "unit_price_cents INTEGER, product_id TEXT, sku TEXT);")
    for n, (title, cents, extra) in enumerate(lines):
        order = "o%d" % n
        src.execute("INSERT INTO orders VALUES (?,?,?,?,?,?,?,?)",
                    (order, "s1", extra.get("status", "completed"), extra.get("type", "auction"), cents, cents,
                     "2026-11-%02dT20:15:00Z" % (n + 1), "hash"))
        src.execute("INSERT INTO order_items VALUES (?,?,?,?,?,?,?)",
                    (order, 1, title, extra.get("qty", 1), cents, "p", None))
    src.commit()
    src.close()


class WhatnotTests(DataCase):
    def setUp(self):
        super().setUp()
        catalog.import_cards(self.conn, test_cards(), TEST_SETS)
        self.sales = self.tmp / "analytics.db"

    def test_title_filters(self):
        dropped = ["Lot of 10 holos", "Ash Blossom x3", "3x Ash Blossom", "Blue-Eyes playset", "Play set Dark Magician",
                   "Mystery repack #4", "Random holo bundle", "Booster pack LOB", "RA01 booster box", "Tin break spot 5",
                   "25 cards bulk", "Sealed structure deck", "GIVEAWAY!!", "Pack #12", "Ash Blossom LOT"]
        for title in dropped:
            self.assertIsNotNone(whatnot_sales.not_a_single(title), title)
        kept = ["Ash Blossom & Joyous Spring RA01-EN008 QCSR NM", "Blue-Eyes White Dragon LOB-001 1st",
                "Dark Magician PSA 9", "Number 39: Utopia", "Pot of Greed #7", "Elemental HERO Neos"]
        for title in kept:
            self.assertIsNone(whatnot_sales.not_a_single(title), title)

    def test_details_in_a_title(self):
        d = whatnot_sales.read_details("Blue-Eyes White Dragon LOB-001 1st Edition LP")
        self.assertEqual((d["edition"], d["condition"], d["grader"]), ("1st Edition", "LP", None))
        d = whatnot_sales.read_details("Dark Magician LOB-005 Unlimited PSA 9.5")
        self.assertEqual((d["edition"], d["condition"], d["grader"], d["grade"]), ("Unlimited", None, "PSA", "9.5"))
        d = whatnot_sales.read_details("Pot of Greed")
        self.assertEqual((d["edition"], d["condition"], d["grader"], d["grade"]), (None, None, None, None))

    def test_candidates_and_confirm(self):
        make_sales_db(self.sales, [
            ("Ash Blossom & Joyous Spring RA01-EN008 QCSR NM", 4300, {}),          # set code + rarity word
            ("Pot of Greed LP", 250, {}),                                          # by name, one printing
            ("Ash Blossom lot of 3", 900, {}),                                     # a lot
            ("Blue-Eyes White Dragon playset", 30000, {}),                         # a playset
            ("Dark Magician LOB-005", 4500, {"qty": 2}),                           # two copies in one line
            ("RA01 booster pack", 700, {}),                                        # a pack
            ("Dark Magician LOB-005", 0, {"type": "giveaway"}),                    # a giveaway
            ("Dark Magician LOB-005", 4500, {"status": "cancelled"}),              # cancelled
            ("Thanks for watching!", 100, {}),                                     # no card
            ("Blue-Eyes White Dragon 1st", 250000, {}),                            # by name, three printings
            ("Ash Blossom & Joyous Spring RA01-EN008", 500, {}),                   # code with seven rarities
        ])
        result = whatnot_sales.candidates(self.conn, self.sales)
        self.assertEqual(result["lines_read"], 11)
        got = {c["title"]: c for c in result["candidates"]}
        self.assertEqual(len(got), 4)
        self.assertEqual(sum(result["skipped"].values()), 7)
        ash = got["Ash Blossom & Joyous Spring RA01-EN008 QCSR NM"]
        self.assertEqual((ash["suggestion"]["rarity"], ash["found_by"], ash["condition"], ash["unit_price_cents"],
                          ash["sold_on"]), ("Quarter Century Secret Rare", "set code in the title", "NM", 4300,
                                            "2026-11-01"))
        self.assertEqual(len(ash["choices"]), 7)
        pot = got["Pot of Greed LP"]
        self.assertEqual((pot["suggestion"]["set_code"], pot["found_by"]), ("LOB-119", "card name in the title"))
        blue = got["Blue-Eyes White Dragon 1st"]
        self.assertIsNone(blue["suggestion"])                       # three printings: the owner picks, no guess
        self.assertEqual((len(blue["choices"]), blue["edition"]), (3, "1st Edition"))
        self.assertIsNone(got["Ash Blossom & Joyous Spring RA01-EN008"]["suggestion"])
        self.assertEqual(self.one("SELECT COUNT(*) FROM price_obs"), 0)            # nothing stored yet

        out = whatnot_sales.confirm(self.conn, [
            {"ext_key": ash["ext_key"], "printing_id": ash["suggestion"]["printing_id"], "condition": "NM",
             "edition": "1st Edition", "unit_price_cents": 1},                     # a price from the page is ignored
            {"ext_key": "o2:1", "printing_id": ash["suggestion"]["printing_id"]},  # the lot: refused
            {"ext_key": "nope:1", "printing_id": ash["suggestion"]["printing_id"]},
            {"ext_key": pot["ext_key"], "printing_id": 999999},
        ], self.sales)
        self.assertEqual(out["added"], 1)
        self.assertEqual(len(out["refused"]), 3)
        row = self.conn.execute("SELECT * FROM price_obs").fetchone()
        self.assertEqual((row["source"], row["kind"], row["usd_cents"], row["observed_on"], row["condition"],
                          row["edition"], row["label"], row["ext_key"]),
                         ("whatnot_own", "sold", 4300, "2026-11-01", "NM", "1st Edition", "Your Whatnot sale", "o0:1"))
        again = whatnot_sales.candidates(self.conn, self.sales)
        self.assertEqual((len(again["candidates"]), again["already_confirmed"]), (3, 1))
        self.assertEqual(whatnot_sales.confirm(self.conn, [{"ext_key": "o0:1", "printing_id": row["printing_id"]}],
                                               self.sales)["added"], 0)            # never stored twice

    def test_the_sales_database_is_only_read(self):
        make_sales_db(self.sales, [("Pot of Greed", 250, {})])
        before = self.sales.read_bytes()
        whatnot_sales.candidates(self.conn, self.sales)
        self.assertEqual(self.sales.read_bytes(), before)
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir() if p.name.startswith("analytics")), ["analytics.db"])

    def test_missing_or_strange_database_fails_softly(self):
        with self.assertRaises(whatnot_sales.SourceError):
            whatnot_sales.candidates(self.conn, self.tmp / "nothing.db")
        odd = self.tmp / "odd.db"
        src = sqlite3.connect(odd)
        src.execute("CREATE TABLE something_else (x)")
        src.commit()
        src.close()
        with self.assertRaises(whatnot_sales.SourceError):
            whatnot_sales.candidates(self.conn, odd)


KEY = "abcDEF1234567890abcdef"
PC_SEARCH = {"status": "success", "products": [
    {"id": "6910", "product-name": "Blue-Eyes White Dragon [1st Edition] LOB-001", "console-name": "YuGiOh Legend of Blue Eyes White Dragon"},
    {"id": "6911", "product-name": "Blue-Eyes White Dragon LOB-001", "console-name": "YuGiOh Legend of Blue Eyes White Dragon"},
    {"id": "7000", "product-name": "Blue-Eyes White Dragon LOB-E001", "console-name": "YuGiOh Legend of Blue Eyes White Dragon"},
]}
PC_FIRST = {"status": "success", "id": "6910", "product-name": "Blue-Eyes White Dragon [1st Edition] LOB-001",
            "console-name": "YuGiOh Legend of Blue Eyes White Dragon", "tcg-id": "21792", "sales-volume": "52",
            "loose-price": 250000, "cib-price": 400000, "new-price": 600000, "graded-price": 1200000,
            "box-only-price": 2500000, "manual-only-price": 9000000, "bgs-10-price": 0, "condition-17-price": 7000000}
PC_UNL = {"status": "success", "id": "6911", "product-name": "Blue-Eyes White Dragon LOB-001",
          "console-name": "YuGiOh Legend of Blue Eyes White Dragon", "tcg-id": "21792", "loose-price": 11000}


class PriceChartingTests(DataCase):
    def setUp(self):
        super().setUp()
        catalog.import_cards(self.conn, test_cards(), TEST_SETS)
        lob = sample("R2-tcgcsv-lob-original-trimmed.json")
        with db.tx(self.conn):
            tcgcsv.save_products(self.conn, lob["group"], lob["products"])
        tcgcsv.join_all(self.conn)
        self.printing_id = self.one("SELECT printing_id FROM printings WHERE set_code = 'LOB-001'")
        self.web.routes["https://www.pricecharting.com/api/products?*"] = PC_SEARCH
        self.web.routes["https://www.pricecharting.com/api/product?*"] = \
            lambda url: PC_FIRST if "id=6910" in url else PC_UNL

    def test_off_without_a_key(self):
        self.assertFalse(pricecharting.has_key())
        with self.assertRaises(pricecharting.NotEnabled):
            pricecharting.lookup(self.conn, self.printing_id, self.client)
        with self.assertRaises(pricecharting.NotEnabled):
            pricecharting.refresh_owned(self.conn, self.client)
        self.assertEqual(self.web.calls, [])

    def test_tags(self):
        self.assertEqual(pricecharting.read_tags("Blue-Eyes White Dragon [1st Edition] LOB-001"),
                         {"edition": "1st Edition", "rarity": None})
        self.assertEqual(pricecharting.read_tags("Ash Blossom & Joyous Spring [Quarter Century Secret Rare] RA01-EN008"),
                         {"edition": None, "rarity": "Quarter Century Secret Rare"})
        self.assertEqual(pricecharting.read_tags("Blue-Eyes White Dragon LOB-001"), {"edition": None, "rarity": None})

    def test_lookup_fields_per_grade_and_purge_on_key_removal(self):
        paths.secrets_path().write_text(json.dumps({"phone_pin": "keep me"}), encoding="utf-8")
        pricecharting.set_key(KEY)
        self.assertTrue(pricecharting.has_key())
        self.add_item(self.printing_id)
        result = pricecharting.refresh_owned(self.conn, self.client)
        self.assertEqual((result["printings_asked"], result["prices_stored"]), (1, 8))
        self.assertEqual(len(self.web.calls), 3)                   # one search, two products; LOB-E001 is another card
        rows = {(r["edition"], r["grader"], r["grade"]): r for r in
                self.conn.execute("SELECT * FROM price_obs WHERE source = 'pricecharting'")}
        self.assertEqual(rows[("1st Edition", None, None)]["usd_cents"], 250000)
        self.assertEqual(rows[("1st Edition", None, None)]["sample_n"], 52)
        self.assertEqual(rows[("1st Edition", "PSA", "10")]["usd_cents"], 9000000)
        self.assertEqual(rows[("1st Edition", "CGC", "10")]["usd_cents"], 7000000)
        self.assertEqual(rows[("1st Edition", "Any", "9")]["usd_cents"], 1200000)
        self.assertEqual(rows[("1st Edition", "Any", "9.5")]["usd_cents"], 2500000)
        self.assertEqual(rows[("1st Edition", "Any", "7")]["usd_cents"], 400000)
        self.assertNotIn(("1st Edition", "BGS", "10"), rows)       # a 0 is "no price", never stored
        self.assertEqual(rows[(None, None, None)]["usd_cents"], 11000)   # untagged: edition not known
        self.assertTrue(all(r["kind"] == "guide" and r["printing_id"] == self.printing_id for r in rows.values()))
        self.assertIn("eBay sold", rows[("1st Edition", "PSA", "10")]["label"])
        # the key is in the address only; one call a second
        self.assertTrue(all("t=" + KEY in url for url in self.web.calls))
        gaps = [b - a for a, b in zip(self.web.times, self.web.times[1:])]
        self.assertTrue(all(g >= 1.0 for g in gaps))
        self.assertFalse((self.tmp / "netcache").exists())          # never cached: the address holds the key
        # asking again replaces, it does not pile up
        pricecharting.lookup(self.conn, self.printing_id, self.client)
        self.assertEqual(self.one("SELECT COUNT(*) FROM price_obs"), 8)

        self.conn.execute("INSERT INTO price_obs (printing_id, source, kind, amount_cents, usd_cents, observed_on, "
                          "fetched_at) VALUES (?, 'manual', 'sold', 5, 5, '2026-12-01', 'x')", (self.printing_id,))
        purged = pricecharting.remove_key(self.conn)
        self.assertEqual(purged, 8)
        self.assertFalse(pricecharting.has_key())
        self.assertEqual(self.one("SELECT COUNT(*) FROM price_obs WHERE source = 'pricecharting'"), 0)
        self.assertEqual(self.one("SELECT COUNT(*) FROM price_obs"), 1)             # other sources untouched
        self.assertIsNone(status.get(self.conn, "pricecharting"))
        self.assertEqual(json.loads(paths.secrets_path().read_text(encoding="utf-8")), {"phone_pin": "keep me"})

    def test_bad_key_and_api_errors_are_plain_and_keyless(self):
        with self.assertRaises(ValueError):
            pricecharting.set_key("short")
        pricecharting.set_key(KEY)
        self.web.routes["https://www.pricecharting.com/api/products?*"] = {"status": "error", "error-message": "Invalid token"}
        with self.assertRaises(net.NetError) as cm:
            pricecharting.lookup(self.conn, self.printing_id, self.client)
        self.assertIn("Invalid token", str(cm.exception))
        self.assertNotIn(KEY, str(cm.exception))

    def test_a_product_of_another_printing_is_not_taken(self):
        pricecharting.set_key(KEY)
        wrong = dict(PC_FIRST, **{"tcg-id": "99999"})
        self.web.routes["https://www.pricecharting.com/api/product?*"] = wrong
        result = pricecharting.lookup(self.conn, self.printing_id, self.client)
        self.assertEqual(result["prices"], 0)


class YamlYugiTests(DataCase):
    def setUp(self):
        super().setUp()
        catalog.import_cards(self.conn, test_cards(), TEST_SETS)
        self.file = json.loads((FIXTURES / "data_yamlyugi_sample.json").read_text(encoding="utf-8"))
        self.web.routes[yamlyugi.URL % 14558127] = self.file

    def test_lookup_adds_japanese_and_korean_printings(self):
        result = yamlyugi.lookup(self.conn, 14558127, self.client)
        got = {(p["set_code"], p["rarity"], p["region"]) for p in result["printings"]}
        self.assertEqual(got, {
            ("MACR-JP036", "Super Rare", "JP"), ("MACR-JP036", "Secret Rare", "JP"),
            ("RC02-JP009", "Ultimate Rare", "JP"), ("RC02-JP009", "Secret Rare", "JP"),
            ("RC02-JP009", "Collector's Rare", "JP"), ("SD35-JP019", "Common", "JP"),
            ("20TH-JPC85", "Super Rare", "JP"), ("20TH-JPC85", "20th Secret Rare", "JP"),
            ("MACR-KR036", "Super Rare", "KR"), ("MACR-KR036", "Secret Rare", "KR")})
        self.assertEqual(result["added"], 10)
        self.assertTrue(all(p["source"] == "yamlyugi" for p in result["printings"]))
        self.assertEqual(result["skipped"], [])               # 20th Secret Rare is in the list since 2026-12-09
        rows, skipped = yamlyugi.read_sets({"sets": {"ja": [
            {"set_number": "TRC1-JP000", "set_name": "x", "rarities": ["Holographic Rare", "Millennium Rare"]}]}})
        self.assertEqual([r[2] for r in rows], ["Millennium Rare"])
        self.assertEqual([(s["set_code"], s["rarity"]) for s in skipped], [("TRC1-JP000", "Holographic Rare")])
        self.assertIsNone(self.one("SELECT 1 FROM printings WHERE set_code IN ('MACR-DE036', 'SD35-SC019')"))
        # again: served from the 30-day cache, nothing added twice
        again = yamlyugi.lookup(self.conn, 14558127, self.client)
        self.assertEqual((again["added"], again["from_cache"]), (0, True))
        self.assertEqual(len(self.web.calls), 1)

    def test_unknown_card_and_missing_file(self):
        with self.assertRaises(net.NetError):
            yamlyugi.lookup(self.conn, 123, self.client)
        with self.assertRaises(net.NetError) as cm:
            yamlyugi.lookup(self.conn, 55144522, self.client)                    # no file for it in the fake web
        self.assertEqual(cm.exception.status, 404)
        with self.assertRaises(net.NetError):
            yamlyugi.lookup(self.conn, 300000001, self.client)                   # no passcode
        self.assertEqual(len(self.web.calls), 1)


if __name__ == "__main__":
    unittest.main()
