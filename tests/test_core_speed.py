"""Core tests: speed with a full-size collection. 5,000 generated items and 45,000 generated printings.

Every page of the collection list must come back in under 300 ms over HTTP, and so must every search.
The measured times are printed (and written to core_speed.json in the temp folder while the test runs).
"""
import random
import sys
import time
import unittest

import test_core_support as support
from test_core_support import PORT, call
from ygocol import collection, db, paths, refdata, server

LIMIT_MS = 300
CARDS = 15000
PRINTINGS_PER_CARD = 3
ITEMS = 5000
RARITIES = ("Common", "Rare", "Super Rare", "Ultra Rare", "Secret Rare")
WORDS = ("Amber", "Brass", "Cobalt", "Dusk", "Ember", "Frost", "Gale", "Hollow", "Iron", "Jade", "Kite", "Lumen",
         "Moss", "Nova", "Onyx", "Pale", "Quill", "Rust", "Slate", "Thorn")
KINDS = (("Monster", "effect"), ("Monster", "fusion"), ("Monster", "synchro"), ("Monster", "xyz"), ("Monster", "link"),
         ("Spell", "spell"), ("Trap", "trap"))


def build(conn):
    """Made-up cards only: 'Amber Brass Golem 00017' in sets 'Speed Set 042' with codes like SP19-EN017."""
    rng = random.Random(20261209)
    now = db.now_iso()
    with db.tx(conn):
        conn.executemany("INSERT INTO sets (set_name, set_prefix, tcg_date) VALUES (?, ?, ?)",
                         [("Speed Set %03d" % s, "SP%02d" % s, "%d-%02d-01" % (2005 + s % 21, 1 + s % 12))
                          for s in range(100)])
        cards, arts, printings = [], [], []
        for n in range(CARDS):
            kind, frame = KINDS[n % len(KINDS)]
            card_id = 7_000_000 + n
            name = "%s %s Golem %05d" % (WORDS[n % 20], WORDS[(n // 20) % 20], n)
            monster = kind == "Monster"
            cards.append((card_id, name, kind, frame, ("DARK", "LIGHT", "FIRE", "WIND")[n % 4] if monster else None,
                          1 + n % 12 if monster else None, "Speed %s" % WORDS[n % 20], now))
            arts.append((card_id, card_id))
            for k in range(PRINTINGS_PER_CARD):
                s = (n * 7 + k * 13) % 100
                printings.append((card_id, "SP%02d-EN%03d" % (s, n % 1000), "Speed Set %03d" % s, RARITIES[(n + k) % 5]))
        conn.executemany("INSERT INTO cards (card_id, name, kind, frame, attribute, level, archetype, updated_at) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", cards)
        conn.executemany("INSERT INTO artworks (image_id, card_id) VALUES (?, ?)", arts)
        conn.executemany("INSERT OR IGNORE INTO printings (card_id, set_code, set_name, rarity, source) "
                         "VALUES (?, ?, ?, ?, 'manual')", printings)
    printing_ids = [r[0] for r in conn.execute("SELECT printing_id FROM printings ORDER BY printing_id")]
    lists = [r[0] for r in conn.execute("SELECT list_id FROM lists ORDER BY list_id")]
    chosen = rng.sample(printing_ids, ITEMS)
    with db.tx(conn):                                   # through the real add path, as one import would do it
        for n, printing_id in enumerate(chosen):
            collection.add_item(conn, {
                "printing_id": printing_id, "quantity": 1 + n % 4, "merge": False,
                "edition": ("1st Edition", "Unlimited", "Unknown")[n % 3], "condition": ("NM", "LP", "MP")[n % 3],
                "list_id": lists[n % len(lists)], "paid_total_cents": (n * 37) % 5000 if n % 5 else None})
        conn.execute("INSERT INTO item_current (item_id, est_cents, low_cents, high_cents, confidence, basis, as_of) "
                     "SELECT item_id, (item_id * 7919) % 20000 + 1, 1, 20000, 'low', 'test', ? FROM items "
                     "WHERE item_id % 5 <> 0", (now,))
    return len(printing_ids)


class Speed(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.guard = support.NoValuation()
        cls.guard.__enter__()
        cls.folder = support.temp_data("ygocol_core_speed_")
        cls.server = support.start(lambda: server.make_server(PORT, cls.folder,
                                                             modules=["ygocol.api_collection", "ygocol.api_ref",
                                                                      "ygocol.api_art"]))
        conn = db.connect()
        started = time.perf_counter()
        cls.printings = build(conn)
        cls.build_seconds = time.perf_counter() - started
        conn.close()
        cls.times = {}

    @classmethod
    def tearDownClass(cls):
        cls.server.close()
        cls.guard.__exit__(None, None, None)
        if cls.times:
            width = max(len(k) for k in cls.times)
            lines = ["%-*s %6.1f ms" % (width, k, v) for k, v in cls.times.items()]
            print("\ncore speed (limit %d ms; %d items, %d printings; built in %.1f s)\n  %s" % (
                LIMIT_MS, ITEMS, cls.printings, cls.build_seconds, "\n  ".join(lines)), file=sys.stderr)
        support.drop_data(cls.folder)

    def timed(self, label, path):
        call("GET", path)                                # once to warm up, then the slowest of three counts
        worst, answer = 0.0, None
        for _ in range(3):
            started = time.perf_counter()
            status, _, answer = call("GET", path)
            worst = max(worst, (time.perf_counter() - started) * 1000)
            self.assertEqual(status, 200, path)
        self.times[label] = worst
        self.assertLess(worst, LIMIT_MS, "%s took %.0f ms" % (label, worst))
        return answer

    def test_the_data_is_full_size(self):
        self.assertGreaterEqual(self.printings, 44000)
        got = call("GET", "/api/items?page_size=1")[2]
        self.assertEqual(got["total"], ITEMS)

    def test_every_kind_of_page_is_fast(self):
        pages = [
            ("first page, default order", "/api/items"),
            ("page 40 of 84", "/api/items?page=40"),
            ("last page", "/api/items?page=84"),
            ("200 per page", "/api/items?page_size=200&page=3"),
            ("sort by name", "/api/items?sort=name&page=7"),
            ("sort by value, high first", "/api/items?sort=value&dir=desc"),
            ("sort by total value", "/api/items?sort=total_value&page=20"),
            ("sort by gain", "/api/items?sort=gain&dir=desc&page=2"),
            ("sort by set code", "/api/items?sort=set_code&page=30"),
            ("sort by rarity", "/api/items?sort=rarity&dir=desc"),
            ("search a name", "/api/items?q=amber+brass"),
            ("search a set code (look-alike)", "/api/items?q=SPI9-EN"),
            ("search a set name", "/api/items?q=speed+set+042"),
            ("filter kind + frame", "/api/items?kind=Monster&frame=xyz&sort=name"),
            ("filter rarity + edition + condition", "/api/items?rarity=Secret+Rare&edition=1st+Edition&condition=NM"),
            ("filter year", "/api/items?year=2012&sort=value"),
            ("filter archetype + level", "/api/items?archetype=Speed+Onyx&level=3"),
            ("filter value range", "/api/items?min_value=5000&max_value=15000&sort=value"),
            ("filter list", "/api/items?list_id=1&sort=added"),
        ]
        seen_totals = set()
        for label, path in pages:
            got = self.timed("list: " + label, path)
            self.assertLessEqual(len(got["items"]), got["page_size"])
            seen_totals.add(got["total"])
        self.assertGreater(len(seen_totals), 5)          # the filters really filter
        first = call("GET", "/api/items")[2]
        self.assertEqual((first["total"], len(first["items"]), first["totals"]["priced"] > 0,
                          first["totals"]["unpriced"] > 0), (ITEMS, 60, True, True))
        every = call("GET", "/api/items?q=SPI9-EN")[2]
        self.assertGreater(every["total"], 0)
        self.assertTrue(all(i["set_code"].startswith("SP19-EN") for i in every["items"]))

    def test_other_collection_screens_are_fast(self):
        self.timed("lists with counts and values", "/api/lists")
        self.timed("filter boxes (owned only)", "/api/ref/filters")
        self.timed("duplicates", "/api/items/duplicates")
        self.timed("history page", "/api/changes?page=50")
        self.timed("status", "/api/status")

    def test_search_on_45000_printings_is_fast(self):
        exact = self.timed("search: whole set code", "/api/ref/search?q=SP19-EN017")
        self.assertTrue(exact["printings"])
        self.assertTrue(all(p["set_code"] == "SP19-EN017" for p in exact["printings"]))
        alike = self.timed("search: look-alike code", "/api/ref/search?q=spi9-eno17")
        self.assertEqual([p["printing_id"] for p in alike["printings"]], [p["printing_id"] for p in exact["printings"]])
        undashed = self.timed("search: no dash", "/api/ref/search?q=SP19EN0I7")
        self.assertEqual([p["printing_id"] for p in undashed["printings"]], [p["printing_id"] for p in exact["printings"]])
        part = self.timed("search: start of a code", "/api/ref/search?q=SP19-EN&limit=50")
        self.assertEqual(len(part["printings"]), 50)
        self.assertTrue(all(p["set_code"].startswith("SP19-EN") for p in part["printings"]))
        middle = self.timed("search: middle of a code", "/api/ref/search?q=EN999")
        self.assertTrue(all("EN999" in p["set_code"] for p in middle["printings"]))
        self.timed("search: code nobody has", "/api/ref/search?q=ZZ99-EN999")
        names = self.timed("search: card name", "/api/ref/search?q=onyx+frost")
        self.assertTrue(names["cards"])
        self.assertTrue(all("onyx frost" in c["name"].lower() for c in names["cards"]))
        self.timed("search: name nobody has", "/api/ref/search?q=zzzzzz")
        self.timed("search: set name", "/api/ref/search?q=Speed+Set+042")
        got = self.timed("by-code: exact", "/api/ref/by-code?code=SP19-EN017")
        self.assertTrue(got["printings"])
        self.timed("by-code: look-alike", "/api/ref/by-code?code=SPI9-ENO17")
        card = self.timed("card page", "/api/ref/card/7000017")
        self.assertEqual(len(card["sets"]), 3)

    def test_the_art_for_the_backgrounds_is_fast(self):
        """Which artworks to put behind the page (brief F8): with no pictures on disk every candidate is
        checked and none found, the slowest case; then with a few made-up pictures."""
        none = self.timed("card art: no pictures on disk", "/api/art/backdrop?count=24")
        self.assertEqual(none["images"], [])
        conn = db.connect()
        try:
            top = [r[0] for r in conn.execute(
                "SELECT p.card_id FROM items i JOIN printings p ON p.printing_id = i.printing_id "
                "JOIN item_current ic ON ic.item_id = i.item_id ORDER BY ic.est_cents DESC LIMIT 40")]
        finally:
            conn.close()
        for card_id in top:
            (paths.img_dir("cropped") / ("%d.jpg" % card_id)).write_bytes(b"\xff\xd8" + b"0" * 400)
        some = self.timed("card art: 24 of the owner's cards", "/api/art/backdrop?count=24")
        self.assertEqual(len(some["images"]), 24)
        self.assertEqual(some["images"][0], top[0])

    def test_direct_calls_are_fast_too(self):
        conn = db.connect()
        try:
            started = time.perf_counter()
            collection.list_items(conn, {"sort": "gain", "page": 10})
            refdata.search(conn, "SPI9-ENO17")
            self.times["python: one list page + one search"] = (time.perf_counter() - started) * 1000
            self.assertLess(self.times["python: one list page + one search"], LIMIT_MS)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
