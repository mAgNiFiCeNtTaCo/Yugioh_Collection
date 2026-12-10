"""Card art behind the PC page (brief F8): which artworks, the small copies, the switch, PC only.

A temp data folder with made-up cards and drawn pictures; the real server on test port 5688 (PC) and a phone
listener on 5689. No network, no real card art.
"""
from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_core_support as support  # noqa: E402
from ygocol import api_art, artback, collection, db, paths, server, settings  # noqa: E402

PC_PORT, PHONE_PORT = 5688, 5689
PC_HOST = "127.0.0.1:%d" % PC_PORT


def drawn_art(colour=(240, 240, 240), size=(624, 614)) -> bytes:
    """A made-up artwork: a flat colour with a dark square, as a JPEG."""
    from PIL import Image, ImageDraw
    img = Image.new("RGB", size, colour)
    ImageDraw.Draw(img).rectangle([size[0] // 4, size[1] // 4, size[0] // 2, size[1] // 2], fill=(20, 20, 20))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=90)
    return out.getvalue()


def put_art(image_id, colour=(240, 240, 240)):
    (paths.img_dir("cropped") / ("%d.jpg" % image_id)).write_bytes(drawn_art(colour))


class Ctx:
    def __init__(self, conn, via="pc", query=None):
        self.conn, self.via, self.query = conn, via, query or {}


class Picking(unittest.TestCase):
    def setUp(self):
        self.folder = support.temp_data("ygocol_art_")
        self.conn = db.connect()
        self.p = support.seed(self.conn)

    def tearDown(self):
        self.conn.close()
        support.drop_data(self.folder)

    def add(self, key, est=None, **more):
        item = collection.add_item(self.conn, dict({"printing_id": self.p[key], "merge": False}, **more))["item"]
        if est is not None:
            support.price(self.conn, item["item_id"], est)
        return item["item_id"]

    def test_the_owners_cards_first_most_valuable_then_newest_one_entry_per_picture(self):
        for image_id in (900001, 900091, 900002, 900003):
            put_art(image_id)
        self.add("spell")                                     # no price, oldest
        self.add("ultra", est=500)                            # artwork 900001 (the card's first)
        self.add("fusion", est=9000)                          # the most valuable
        self.add("secret", est=400, image_id=900091)          # the owner's own pick of artwork
        self.add("common", est=300)                           # 900001 again: shown once
        self.add("trap", est=99999)                           # a card with no artwork at all: skipped
        got = artback.pick(self.conn, 8)
        self.assertEqual(got, {"on": True, "from": "collection", "images": [900002, 900001, 900091, 900003]})
        self.assertEqual(artback.pick(self.conn, 2)["images"], [900002, 900001])

    def test_only_pictures_on_disk_and_never_the_catalogue_while_the_owner_has_cards(self):
        self.add("ultra", est=500)
        self.add("fusion", est=9000)
        with db.tx(self.conn):
            self.conn.execute("UPDATE artworks SET has_cropped = 1")
        put_art(900003)                                        # on disk, but not one of the owner's cards
        self.assertEqual(artback.pick(self.conn), {"on": True, "from": "none", "images": []})
        put_art(900001)
        (paths.img_dir("cropped") / "900002.jpg").write_bytes(b"cut")    # a cut-off file is no picture
        self.assertEqual(artback.pick(self.conn)["images"], [900001])

    def test_the_catalogue_only_when_the_collection_is_empty(self):
        self.assertEqual(artback.pick(self.conn), {"on": True, "from": "none", "images": []})   # no pictures at all
        with db.tx(self.conn):
            self.conn.execute("UPDATE artworks SET has_cropped = 1 WHERE image_id IN (900001, 900002, 900091)")
        put_art(900001)
        put_art(900002)                                        # 900091 is marked but its file is gone
        got = artback.pick(self.conn, 8)
        self.assertEqual((got["from"], sorted(got["images"])), ("catalogue", [900001, 900002]))
        self.assertEqual(artback.pick(self.conn, 8), got)      # the same ones all day
        item = self.add("fusion")
        self.assertEqual(artback.pick(self.conn)["from"], "collection")
        with db.tx(self.conn):
            self.conn.execute("UPDATE items SET status = 'sold' WHERE item_id = ?", (item,))
        self.assertEqual(artback.pick(self.conn)["from"], "catalogue")    # a sold card is not in the collection

    def test_count_is_kept_in_bounds(self):
        with db.tx(self.conn):
            self.conn.execute("UPDATE artworks SET has_cropped = 1")
        for image_id in (900001, 900091, 900002, 900003):
            put_art(image_id)
        self.assertEqual(len(artback.pick(self.conn, "2")["images"]), 2)
        for odd in (None, "", "abc", "-3", "1e3", "٣", "99999", 0):
            self.assertLessEqual(len(artback.pick(self.conn, odd)["images"]), artback.MAX_COUNT)
        self.assertEqual(artback._count("0"), 1)
        self.assertEqual(artback._count("500"), artback.MAX_COUNT)
        self.assertEqual(artback._count("x"), artback.DEFAULT_COUNT)

    def test_the_switch(self):
        put_art(900001)
        self.add("ultra", est=500)
        self.assertIs(settings.get(self.conn)["card_art_background"], True)          # on by default
        self.assertEqual(settings.LABELS["card_art_background"], "Card art in the background")
        settings.update(self.conn, {"card_art_background": False})
        self.assertEqual(artback.pick(self.conn), {"on": False, "from": "none", "images": []})
        self.assertIsNone(artback.file_for(900001, 160, self.conn))
        with self.assertRaises(Exception):
            settings.update(self.conn, {"card_art_background": "yes"})
        self.assertIs(settings.get(self.conn)["card_art_background"], False)
        settings.update(self.conn, {"card_art_background": True})
        self.assertEqual(artback.pick(self.conn)["images"], [900001])

    def test_small_copies_are_made_once_in_the_data_folders_cache(self):
        from PIL import Image
        put_art(900001)
        for width in artback.WIDTHS:
            got = artback.file_for(900001, width, self.conn)
            self.assertEqual(got, paths.cache_dir() / "art" / ("900001-%d.jpg" % width))
            with Image.open(got) as img:
                self.assertEqual(img.size[0], width)
            stamp = got.stat().st_mtime_ns
            self.assertEqual(artback.file_for(900001, width, self.conn).stat().st_mtime_ns, stamp)    # kept, not made again
        root = Path(paths.data_dir()).resolve()
        self.assertTrue(got.resolve().is_relative_to(root))
        for odd in ((900001, 100), (900001, 1600), (900002, 160), (-1, 160), (True, 160), ("900001", 160), (1.5, 160)):
            self.assertIsNone(artback.file_for(odd[0], odd[1], self.conn), odd)

    def test_the_route_is_for_the_pc_page_only(self):
        put_art(900001)
        self.add("ultra", est=500)
        out = api_art.backdrop(Ctx(self.conn, query={"count": "4"}))
        self.assertEqual(out, {"on": True, "from": "collection", "images": [900001], "widths": [160, 320]})
        with self.assertRaises(server.ApiError) as hit:
            api_art.backdrop(Ctx(self.conn, via="phone"))
        self.assertEqual(hit.exception.status, 404)


class OverHttp(unittest.TestCase):
    """The real server: the route, the picture route and its checks, and a phone listener that has neither."""

    @classmethod
    def setUpClass(cls):
        cls.folder = support.temp_data("ygocol_art_http_")
        cls.pc = support.start(lambda: server.make_server(PC_PORT, cls.folder))
        cls.phone = support.start(lambda: server.make_listener(
            cls.pc.table, PHONE_PORT, allow=["GET /api/lists", "/api/art/backdrop"], via="phone",
            hosts=["127.0.0.1:%d" % PHONE_PORT], static_allow=("phone/",), index="phone/index.html"))
        conn = db.connect()
        cls.p = support.seed(conn)
        collection.add_item(conn, {"printing_id": cls.p["ultra"]})
        conn.close()
        put_art(900001, (250, 250, 250))

    @classmethod
    def tearDownClass(cls):
        cls.phone.close()
        cls.pc.close()
        support.drop_data(cls.folder)

    def get(self, path, port=PC_PORT):
        return support.call("GET", path, host="127.0.0.1:%d" % port, port=port)

    def set_switch(self, on):
        conn = db.connect()
        try:
            settings.update(conn, {"card_art_background": on})
        finally:
            conn.close()

    def test_backdrop_and_the_pictures(self):
        status, _, out = self.get("/api/art/backdrop?count=3")
        self.assertEqual((status, out), (200, {"on": True, "from": "collection", "images": [900001], "widths": [160, 320]}))
        status, head, body = self.get("/img/art/900001-320.jpg")
        self.assertEqual((status, head["content-type"]), (200, "image/jpeg"))
        self.assertTrue(body.startswith(b"\xff\xd8"))
        self.assertIn("private", head.get("cache-control", ""))
        self.assertTrue((paths.cache_dir() / "art" / "900001-320.jpg").is_file())
        self.assertFalse(list(Path(__file__).resolve().parents[1].glob("**/900001-320.jpg")))    # nothing in the project

    def test_names_that_are_not_a_picture_are_refused(self):
        for path in ("/img/art/900001-100.jpg", "/img/art/900002-160.jpg", "/img/art/900001.jpg",
                     "/img/art/900001-160.png", "/img/art/..%2F..%2Fcollection.db", "/img/art/../cropped/900001.jpg",
                     "/img/art/900001-160.jpg/..", "/img/art/%39%30%30%30%30%31-160.jpg/../../x",
                     "/img/art/-1-160.jpg", "/img/art/9000010000000-160.jpg", "/img/art/900001-160.jpg%00"):
            self.assertEqual(self.get(path)[0], 404, path)

    def test_switch_off_answers_nothing(self):
        self.set_switch(False)
        try:
            self.assertEqual(self.get("/api/art/backdrop")[2]["images"], [])
            self.assertEqual(self.get("/img/art/900001-160.jpg")[0], 404)
        finally:
            self.set_switch(True)
        self.assertEqual(self.get("/img/art/900001-160.jpg")[0], 200)

    def test_the_phone_listener_has_neither(self):
        self.assertEqual(self.get("/api/art/backdrop", PHONE_PORT)[0], 404)       # even when its allowlist names it
        self.assertEqual(self.get("/img/art/900001-160.jpg", PHONE_PORT)[0], 404)
        self.assertEqual(self.get("/api/lists", PHONE_PORT)[0], 200)              # the listener itself works


if __name__ == "__main__":
    unittest.main()
