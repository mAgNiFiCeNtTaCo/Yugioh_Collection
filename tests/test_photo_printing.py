"""TCGplayer's photo of the exact printing (brief F6): the narrow download exception, the paced fetcher, what
it remembers, the owner's switch, which product, the picture order rule, the routes, who is served.

No network: every reply comes from a fake transport plugged into net.Client. Made-up cards, temp data
folders. Test ports 5686 (PC) and 5687 (phone).
"""
import http.client
import io
import itertools
import json
import shutil
import tempfile
import threading
import time
import unittest
from datetime import date, timedelta
from unittest import mock

from ygocol import api_collection, api_scan, collection, db, net, paths, phone, server, settings, tcgphoto
from ygocol.sources import status as source_status

PC_PORT, PHONE_PORT = 5686, 5687
HOST = "tcgplayer-cdn.tcgplayer.com"
LARGE = "https://tcgplayer-cdn.tcgplayer.com/product/%d_in_1000x1000.jpg"
SMALL = "https://tcgplayer-cdn.tcgplayer.com/product/%d_200w.jpg"
JPEG = b"\xff\xd8\xff\xe0" + b"made-up photo " * 200
PAGE = b"<!doctype html><title>Are you a robot?</title>" + b" " * 600


class Clock:
    """A clock that only moves when something sleeps."""

    def __init__(self):
        self.t = 1000.0

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.t += max(0.0, seconds)


class Web:
    """The fake picture server. replies: url -> (status, headers, body), an Exception to raise, or a list of
    those used one after the other. Anything else answers 404."""

    def __init__(self, clock=None):
        self.replies, self.calls, self.times, self.headers = {}, [], [], []
        self.clock = clock

    def photo(self, product_id, small_only=False):
        if small_only:
            self.replies[SMALL % product_id] = (200, {"content-type": "image/jpeg"}, JPEG + b"small")
        else:
            self.replies[LARGE % product_id] = (200, {"content-type": "image/jpeg"}, JPEG)

    def __call__(self, url, headers, timeout):
        self.calls.append(url)
        self.headers.append(dict(headers))
        if self.clock:
            self.times.append(self.clock.now())
        reply = self.replies.get(url, (404, {}, b""))
        if isinstance(reply, list):
            reply = reply.pop(0) if len(reply) > 1 else reply[0]
        if isinstance(reply, Exception):
            raise reply
        return reply


class Ctx:
    def __init__(self, conn, params=None, data=None, via="pc", query=None):
        self.conn, self.params, self.json, self.via = conn, params or {}, data, via
        self.body, self.headers, self.query = b"", {}, query or {}


def seed(conn) -> dict:
    """Card 1 has three artworks and a printing sold as two products (5001 the main one, 5002 a reprint run).
    Card 2 has one artwork and one product (6001). Card 3 has one artwork and no product at all."""
    now = db.now_iso()
    ids = {}
    with db.tx(conn):
        for card_id, name in ((1, "Made Up Mage"), (2, "Solo Sprite"), (3, "Practice Golem")):
            conn.execute("INSERT INTO cards (card_id, name, type, kind, frame, updated_at) VALUES (?, ?, "
                         "'Effect Monster', 'Monster', 'effect', ?)", (card_id, name, now))
        for image_id, card_id in ((1, 1), (11, 1), (12, 1), (2, 2), (3, 3)):
            conn.execute("INSERT INTO artworks (image_id, card_id, has_small) VALUES (?, ?, 1)", (image_id, card_id))
        conn.execute("INSERT INTO sets (set_name, set_prefix, tcg_date, num_cards) VALUES ('Test Set', 'TEST', "
                     "'2026-01-01', 10)")
        for card_id, code in ((1, "TEST-EN001"), (2, "TEST-EN002"), (3, "TEST-EN003")):
            ids[card_id] = conn.execute(
                "INSERT INTO printings (card_id, set_code, set_name, rarity, region, source) VALUES (?, ?, 'Test Set', "
                "'Ultra Rare', 'EN', 'manual')", (card_id, code)).lastrowid
            conn.execute("INSERT INTO printing_editions (printing_id, edition) VALUES (?, '1st Edition')", (ids[card_id],))
        for product_id, card_id, name in ((5001, 1, "Made Up Mage"), (5002, 1, "Made Up Mage (25th Anniversary Edition)"),
                                          (6001, 2, "Solo Sprite")):
            conn.execute("INSERT INTO tcg_products (product_id, group_id, group_name, name, number, rarity_raw, rarity, "
                         "printing_id) VALUES (?, 7, 'Test Set', ?, ?, 'Ultra Rare', 'Ultra Rare', ?)",
                         (product_id, name, "TEST-EN00%d" % card_id, ids[card_id]))
        conn.execute("UPDATE printings SET tcg_product_id = 5001 WHERE printing_id = ?", (ids[1],))
        conn.execute("UPDATE printings SET tcg_product_id = 6001 WHERE printing_id = ?", (ids[2],))
    return ids


class Data(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="ygocol-printing-photo-")
        paths.set_data_dir(self.folder)
        self.conn = db.connect()
        self.p = seed(self.conn)
        self.clock = Clock()
        self.web = Web(self.clock)
        self.offline = mock.patch.object(net, "OFFLINE", True)       # the real web is never reachable from here
        self.offline.start()
        self.addCleanup(self.offline.stop)

    def tearDown(self):
        tcgphoto.stop()
        self.conn.close()
        paths.set_data_dir(None)
        shutil.rmtree(self.folder, ignore_errors=True)

    def client(self, **kw):
        return net.Client(transport=self.web, clock=self.clock.now, sleep=self.clock.sleep, wall=time.time, **kw)

    def begin(self, **kw):
        """Fetching allowed, with the fake picture server, and no worker thread: a test empties the line."""
        tcgphoto.start(client=self.client(**kw), thread=False)

    def add(self, card=1, **fields):
        fields = dict({"printing_id": self.p[card], "edition": "1st Edition"}, **fields)
        return collection.add_item(self.conn, fields)["item"]

    def view(self, item_id):
        return collection.get_item(self.conn, item_id)

    def keep(self, product_id):
        tcgphoto.photo_path(product_id).write_bytes(JPEG)

    def patch(self, item_id, data):
        return api_collection.item_change(Ctx(self.conn, {"item_id": str(item_id)}, data))


# ------------------------------------------------------------------------------------------ the exception

class NarrowException(unittest.TestCase):
    def test_only_the_two_photo_file_names_on_the_one_host_are_allowed(self):
        self.assertEqual(net.check_url(LARGE % 285208), HOST)
        self.assertEqual(net.check_url(SMALL % 285208), HOST)
        self.assertEqual(net.HOSTS[HOST], 2.0)                           # one request every 2 seconds at most

    def test_everything_else_at_tcgplayer_is_still_refused(self):
        refused = [
            "https://www.tcgplayer.com/product/285208/yugioh-blue-eyes-white-dragon",       # a page
            "https://tcgplayer.com/",
            "https://www.tcgplayer.com/search/yugioh/product?q=blue-eyes",                  # search
            "https://api.tcgplayer.com/pricing/product/285208",                             # the API, prices
            "https://mpapi.tcgplayer.com/v2/product/285208/pricepoints",
            "https://infinite-api.tcgplayer.com/price/history/285208",
            "https://help.tcgplayer.com/hc/en-us",
            # another path, another file name or a query on the picture host
            "https://tcgplayer-cdn.tcgplayer.com/",
            "https://tcgplayer-cdn.tcgplayer.com/product/285208_400w.jpg",
            "https://tcgplayer-cdn.tcgplayer.com/product/285208.jpg",
            "https://tcgplayer-cdn.tcgplayer.com/product/abc_200w.jpg",
            "https://tcgplayer-cdn.tcgplayer.com/product/285208_200w.png",
            "https://tcgplayer-cdn.tcgplayer.com/product/285208_in_1000x1000.jpg?v=2",
            "https://tcgplayer-cdn.tcgplayer.com/product/285208_in_1000x1000.jpg?",
            "https://tcgplayer-cdn.tcgplayer.com/product/285208_in_1000x1000.jpg#x",
            "https://tcgplayer-cdn.tcgplayer.com/product/285208_in_1000x1000.jpg/extra",
            "https://tcgplayer-cdn.tcgplayer.com/product/../product/285208_200w.jpg",
            "https://tcgplayer-cdn.tcgplayer.com/set_icon/TEST.png",
            "https://tcgplayer-cdn.tcgplayer.com/seller/1/logo.jpg",
            # the wrong door to the right host
            "http://tcgplayer-cdn.tcgplayer.com/product/285208_200w.jpg",
            "https://tcgplayer-cdn.tcgplayer.com:8443/product/285208_200w.jpg",
            "https://user:pw@tcgplayer-cdn.tcgplayer.com/product/285208_200w.jpg",
            # look-alike hosts
            "https://tcgplayer-cdn.tcgplayer.com.evil.example/product/285208_200w.jpg",
            "https://tcgplayer-cdn.tcgplayer.co/product/285208_200w.jpg",
            "https://evil-tcgplayer-cdn.tcgplayer.com/product/285208_200w.jpg",
            "https://cdn.tcgplayer-cdn.tcgplayer.com/product/285208_200w.jpg",
            "https://product-images.tcgplayer.com/285208.jpg",
            "https://tcgplayer-cdn.tcgplayer.com@evil.example/product/285208_200w.jpg",
            "https://evil.example/tcgplayer-cdn.tcgplayer.com/product/285208_200w.jpg",
        ]
        for url in refused:
            with self.subTest(url=url):
                with self.assertRaises(net.Refused):
                    net.check_url(url)

    def test_a_refused_address_is_never_sent_and_a_redirect_to_a_page_is_refused(self):
        web = Web()
        client = net.Client(transport=web)
        with self.assertRaises(net.Refused):
            client.get("https://www.tcgplayer.com/product/285208")
        self.assertEqual(web.calls, [])
        with self.assertRaises(net.Refused):                             # the photo address sends us on to a page
            net._CheckedRedirects().redirect_request(None, None, 302, "Found", {},
                                                     "https://www.tcgplayer.com/login?returnUrl=x")

    def test_the_request_carries_the_apps_own_name_and_nothing_sneaky(self):
        clock = Clock()
        web = Web(clock)
        web.photo(285208)
        net.Client(transport=web, clock=clock.now, sleep=clock.sleep).get(LARGE % 285208)
        sent = {k.lower(): v for k, v in web.headers[0].items()}
        self.assertEqual(sent["user-agent"], net.USER_AGENT)
        self.assertTrue(sent["user-agent"].startswith("YugiohCollection/"))
        self.assertNotIn("mozilla", sent["user-agent"].lower())
        for name in ("cookie", "referer", "origin", "authorization", "x-requested-with"):
            self.assertNotIn(name, sent)


# ------------------------------------------------------------------------------------------ the fetcher

class Fetching(Data):
    def test_a_photo_is_fetched_once_kept_in_the_data_folder_and_never_asked_again(self):
        self.begin()
        self.web.photo(5001)
        self.assertEqual(tcgphoto.state(self.conn, 5001), "none")
        self.assertEqual(tcgphoto.want(self.conn, [5001]), 1)
        self.assertEqual(self.web.calls, [])                             # nothing is fetched in the caller's thread
        self.assertEqual(tcgphoto.state(self.conn, 5001), "getting")
        self.assertEqual(tcgphoto.run_all(self.conn), ["saved"])
        kept = paths.data_dir() / "img" / "tcg" / "5001.jpg"
        self.assertEqual(kept.read_bytes(), JPEG)
        self.assertEqual(tcgphoto.info(self.conn, 5001), {"product_id": 5001, "state": "ready", "url": "/img/tcg/5001.jpg"})
        self.assertEqual(tcgphoto.want(self.conn, [5001, 5001]), 0)
        self.assertEqual(tcgphoto.run_all(self.conn), [])
        self.assertEqual(self.web.calls, [LARGE % 5001])

    def test_at_most_one_request_every_two_seconds_also_for_the_small_file(self):
        self.begin()
        self.web.photo(5001)
        self.web.photo(5002, small_only=True)                            # large missing: the small one is asked
        self.web.photo(6001)
        self.assertEqual(tcgphoto.want(self.conn, [5001, 5002, 6001]), 3)
        self.assertEqual(tcgphoto.run_all(self.conn), ["saved", "saved", "saved"])
        self.assertEqual(self.web.calls, [LARGE % 5001, LARGE % 5002, SMALL % 5002, LARGE % 6001])
        gaps = [b - a for a, b in zip(self.web.times, self.web.times[1:])]
        self.assertEqual(gaps, [2.0, 2.0, 2.0])
        self.assertEqual(tcgphoto.photo_path(5002).read_bytes(), JPEG + b"small")

    def test_one_at_a_time_in_the_background_whoever_asks(self):
        active, most, lock = [0], [0], threading.Lock()

        def slow(url, headers, timeout):
            with lock:
                active[0] += 1
                most[0] = max(most[0], active[0])
            time.sleep(0.03)
            with lock:
                active[0] -= 1
            return 200, {"content-type": "image/jpeg"}, JPEG
        tcgphoto.start(client=net.Client(transport=slow, gaps={HOST: 0.01}))       # the real worker thread
        self.assertEqual(threading.active_count() >= 2, True)

        def ask(ids):
            conn = db.connect()
            try:
                tcgphoto.want(conn, ids)
            finally:
                conn.close()
        started = time.monotonic()
        askers = [threading.Thread(target=ask, args=(ids,)) for ids in ([5001, 5002], [6001, 5002], [7001, 7002, 5001])]
        for t in askers:
            t.start()
        for t in askers:
            t.join()
        self.assertLess(time.monotonic() - started, 0.5)                 # asking returns at once: no page waits
        for _ in range(400):
            if tcgphoto.waiting() == 0 and all(tcgphoto.have(i) for i in (5001, 5002, 6001, 7001, 7002)):
                break
            time.sleep(0.02)
        self.assertEqual(tcgphoto.kept(), 5)
        self.assertEqual(most[0], 1)
        self.assertEqual(len([t for t in threading.enumerate() if t.name == "printing-photos"]), 1)

    def test_a_missing_photo_is_remembered_for_thirty_days(self):
        self.begin()
        tcgphoto.want(self.conn, [5001])
        self.assertEqual(tcgphoto.run_all(self.conn), ["missing"])
        self.assertEqual(self.web.calls, [LARGE % 5001, SMALL % 5001])
        self.assertEqual(tcgphoto.missing(self.conn), {5001})
        self.assertEqual(tcgphoto.want(self.conn, [5001]), 0)
        self.assertEqual(tcgphoto.info(self.conn, 5001)["state"], "none")           # no tile for it
        self.assertEqual(len(self.web.calls), 2)
        self.assertIsNone(tcgphoto.stopped(self.conn))                   # a missing photo is not a refusal
        # 29 days later it is still left alone; after 30 days it is asked again
        for days, queued in ((29, 0), (30, 1)):
            day = (date.today() - timedelta(days=days)).isoformat()
            source_status.meta_set(self.conn, tcgphoto.META_MISSING, json.dumps({"5001": day}))
            self.assertEqual(tcgphoto.want(self.conn, [5001]), queued)

    def refusal(self, reply, words):
        self.begin(retries=0)
        self.web.replies[LARGE % 5001] = reply
        self.web.photo(5002)
        self.web.photo(6001)
        tcgphoto.want(self.conn, [5001, 5002, 6001])
        self.assertEqual(tcgphoto.run_all(self.conn), ["stopped"])
        self.assertEqual(self.web.calls, [LARGE % 5001])                 # no small file, no next card, no retry
        reason = tcgphoto.stopped(self.conn)
        self.assertIn(words, reason)
        self.assertIn("stopped asking for photos for today", reason)
        self.assertEqual(tcgphoto.waiting(), 0)
        self.assertEqual(tcgphoto.want(self.conn, [5002, 6001]), 0)      # nothing more today
        self.assertEqual(tcgphoto.run_all(self.conn), [])
        self.assertEqual(tcgphoto.want_owned(self.conn), 0)
        self.assertEqual(len(self.web.calls), 1)
        self.assertEqual(tcgphoto.missing(self.conn), set())             # a refusal is not "no photo"
        status = tcgphoto.status(self.conn)
        self.assertEqual((status["stopped"], status["sentence"]), (reason, reason))
        # a new start on the same day does not ask either (the reason is kept in the database)
        tcgphoto.start(client=self.client(), thread=False)
        self.assertEqual(tcgphoto.want(self.conn, [5002]), 0)
        # the next day it asks again
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        source_status.meta_set(self.conn, tcgphoto.META_STOPPED, json.dumps({"day": yesterday, "reason": reason}))
        self.assertIsNone(tcgphoto.stopped(self.conn))
        self.assertEqual(tcgphoto.want(self.conn, [5002]), 1)
        self.assertEqual(tcgphoto.run_all(self.conn), ["saved"])

    def test_a_403_stops_the_day(self):
        self.refusal((403, {}, b""), "refused the request (its code 403)")

    def test_a_429_stops_the_day(self):
        self.refusal((429, {}, b""), "asked the app to slow down (its code 429)")

    def test_a_captcha_page_stops_the_day(self):
        self.refusal((200, {"content-type": "text/html; charset=utf-8"}, PAGE), "sent something that is not a photo")

    def test_a_page_labelled_as_a_picture_stops_the_day(self):
        self.refusal((200, {"content-type": "image/jpeg"}, PAGE), "sent something that is not a photo")

    def test_an_unexpected_answer_stops_the_day(self):
        self.refusal((401, {}, b""), "gave an answer the app did not expect (its code 401)")

    def test_being_sent_on_to_another_address_stops_the_day(self):
        self.refusal(net.Refused("This app never reads tcgplayer.com by program."), "sent the app on to an address it never asks")

    def test_no_connection_is_not_a_refusal_and_is_not_hammered(self):
        ticks = Clock()
        with mock.patch.object(tcgphoto, "clock", ticks.now):
            self.begin(retries=0)
            for product_id in (5001, 5002, 6001, 7001):
                self.web.replies[LARGE % product_id] = OSError("timed out")
            tcgphoto.want(self.conn, [5001, 5002, 6001, 7001])
            self.assertEqual(tcgphoto.run_all(self.conn), ["failed", "failed", "failed"])     # three in a row: a pause
            self.assertEqual(len(self.web.calls), 3)
            self.assertIsNone(tcgphoto.stopped(self.conn))
            self.assertEqual(tcgphoto.missing(self.conn), set())
            self.assertEqual(tcgphoto.want(self.conn, [5001]), 0)        # left alone for an hour
            ticks.sleep(tcgphoto.SOFT_PAUSE_SECONDS + 1)
            self.web.photo(7001)
            self.assertEqual(tcgphoto.run_all(self.conn), ["saved"])

    def test_offline_fetches_nothing(self):
        tcgphoto.start(thread=False)                                     # the real client, and net.OFFLINE is on
        self.assertTrue(tcgphoto.offline())
        self.assertEqual(tcgphoto.want(self.conn, [5001]), 0)
        self.add()
        self.assertEqual(tcgphoto.want_owned(self.conn), 0)
        self.assertEqual(tcgphoto.run_all(self.conn), [])
        self.assertEqual(tcgphoto.info(self.conn, 5001)["state"], "none")
        self.assertIn("not fetching photos", tcgphoto.status(self.conn)["sentence"])
        with mock.patch.object(net, "OFFLINE", False), mock.patch.dict("os.environ", {"YGOCOL_OFFLINE": "1"}):
            self.assertTrue(tcgphoto.offline())
            self.assertEqual(tcgphoto.want(self.conn, [5001]), 0)

    def test_nothing_is_fetched_before_the_real_app_starts_it(self):
        """A copy of the server on a test port never calls start(), so it can never reach the web."""
        with mock.patch.object(net, "OFFLINE", False):
            self.assertEqual(tcgphoto.want(self.conn, [5001]), 0)
            self.add()
            self.assertEqual(tcgphoto.want_owned(self.conn), 0)
            self.assertEqual(tcgphoto.waiting(), 0)
            self.assertEqual(tcgphoto.info(self.conn, 5001)["state"], "none")

    def test_the_switch_off_fetches_nothing_and_shows_no_kept_photo(self):
        self.begin()
        self.web.photo(5001)
        item = self.add()
        tcgphoto.want(self.conn, [5001])
        tcgphoto.run_all(self.conn)
        self.assertEqual(self.view(item["item_id"])["picture"], "/img/tcg/5001.jpg")
        self.assertIs(settings.get(self.conn)["tcg_photos"], True)       # on by default: the owner approved it
        settings.update(self.conn, {"tcg_photos": False})
        view = self.view(item["item_id"])
        self.assertEqual((view["picture"], view["tcg_photo"], view["picture_source"], view["image_id"]), (None, None, "art", 1))
        self.assertEqual(tcgphoto.want(self.conn, [6001]), 0)
        self.assertEqual(tcgphoto.want_owned(self.conn), 0)
        self.assertEqual(tcgphoto.info(self.conn, 5001), {"product_id": 5001, "state": "off", "url": None})
        self.assertEqual(len(self.web.calls), 1)
        status = tcgphoto.status(self.conn)
        self.assertEqual((status["on"], status["kept"], status["waiting"]), (False, 1, 0))
        self.assertTrue(tcgphoto.have(5001))                             # kept, simply not shown
        with self.assertRaises(settings.SettingsError):
            settings.update(self.conn, {"tcg_photos": "yes"})
        # a card queued before the switch went off is not fetched after it
        settings.update(self.conn, {"tcg_photos": True})
        tcgphoto.want(self.conn, [6001])
        settings.update(self.conn, {"tcg_photos": False})
        self.assertEqual(tcgphoto.run_all(self.conn), [])
        self.assertEqual(len(self.web.calls), 1)

    def test_only_the_owners_cards_are_queued_never_the_catalogue(self):
        self.begin()
        owned = self.add(1)
        self.add(3)                                                      # a printing without a product
        sold = self.add(2)
        collection.sell_item(self.conn, sold["item_id"], {"sold_total_cents": 100})
        self.assertEqual(tcgphoto.want_owned(self.conn), 1)
        self.assertEqual(list(tcgphoto._queue), [5001])                  # not 5002, not the sold card's 6001
        self.assertEqual(tcgphoto.want_owned(self.conn), 0)              # once per start (and day)
        self.assertEqual(owned["price_product_id"], 5001)

    def test_opening_the_collection_queues_the_owners_cards_and_looking_at_a_card_puts_it_first(self):
        self.begin()
        first, second = self.add(1), self.add(2)
        tcgphoto.stop()
        self.begin()
        api_collection.items_list(Ctx(self.conn))
        self.assertEqual(sorted(tcgphoto._queue), [5001, 6001])
        api_collection.item_get(Ctx(self.conn, {"item_id": str(first["item_id"])}))
        self.assertEqual(list(tcgphoto._queue)[0], 5001)
        api_collection.item_get(Ctx(self.conn, {"item_id": str(second["item_id"])}))
        self.assertEqual(list(tcgphoto._queue), [6001, 5001])

    def test_which_product(self):
        self.assertEqual(tcgphoto.product_for(self.conn, self.p[1]), 5001)             # the printing's main product
        self.assertEqual(tcgphoto.product_for(self.conn, self.p[1], 5002), 5002)       # the version the owner picked
        self.assertIsNone(tcgphoto.product_for(self.conn, self.p[1], 6001))            # another printing's product
        self.assertIsNone(tcgphoto.product_for(self.conn, self.p[3]))                  # no product: no photo
        self.assertIsNone(tcgphoto.product_for(self.conn, 999))
        plain, picked, none = self.add(1), self.add(1, tcg_product_id=5002), self.add(3)
        self.assertEqual(tcgphoto.product_of_item(self.conn, plain["item_id"]), 5001)
        self.assertEqual(tcgphoto.product_of_item(self.conn, picked["item_id"]), 5002)
        self.assertIsNone(tcgphoto.product_of_item(self.conn, none["item_id"]))
        self.keep(5001)
        self.keep(5002)
        self.assertEqual(self.view(plain["item_id"])["picture"], "/img/tcg/5001.jpg")
        self.assertEqual(self.view(picked["item_id"])["picture"], "/img/tcg/5002.jpg")   # same rule as the price
        self.assertEqual(self.view(picked["item_id"])["price_product_id"], 5002)
        view = self.view(none["item_id"])
        self.assertEqual((view["picture"], view["tcg_photo"], view["image_id"]), (None, None, 3))


# ------------------------------------------------------------------------------------------ the order rule

def expected(pick, tcg, art, cut):
    """The brief's order, written out on its own: the owner's pick, else the printing photo, else the artwork
    the scanner was sure of, else the owner's cut-out, else the card's first artwork."""
    if pick == "tcg" and tcg:
        return "tcg"
    if pick == "art" and art:
        return "art"
    if pick == "photo" and cut:
        return "photo"
    if tcg:
        return "tcg"
    if art:
        return "art"
    if cut:
        return "photo"
    return "first"


class OrderRule(Data):
    def test_every_combination(self):
        item_id = self.add()["item_id"]
        cutout = "c" * 32 + ".jpg"
        seen = set()
        for pick, tcg, art, cut, on in itertools.product((None, "art", "photo", "tcg"), (False, True), (False, True),
                                                         (False, True), (True, False)):
            with self.subTest(pick=pick, tcg=tcg, art=art, cut=cut, on=on):
                with db.tx(self.conn):
                    self.conn.execute("UPDATE items SET picture_pick = ?, image_id = ?, cutout = ? WHERE item_id = ?",
                                      (pick, 12 if art else None, cutout if cut else None, item_id))
                if tcg:
                    self.keep(5001)
                else:
                    tcgphoto.photo_path(5001).unlink(missing_ok=True)
                settings.update(self.conn, {"tcg_photos": on})
                view = self.view(item_id)
                want = expected(pick, tcg and on, art, cut)
                seen.add(want)
                self.assertEqual(view["tcg_photo"], "/img/tcg/5001.jpg" if tcg and on else None)
                self.assertEqual(view["own_image_id"], 12 if art else None)
                self.assertEqual(view["image_id"], 12 if art else 1)     # the fallback a page uses: never empty
                self.assertEqual(view["picture_pick"], pick)
                if want == "tcg":
                    self.assertEqual((view["picture"], view["picture_source"]), ("/img/tcg/5001.jpg", "tcg"))
                elif want == "photo":
                    self.assertEqual((view["picture"], view["picture_source"]), ("/photo/" + cutout, "photo"))
                else:
                    self.assertEqual((view["picture"], view["picture_source"]), (None, "art"))
                listed = collection.list_items(self.conn, {})["items"][0]
                self.assertEqual((listed["picture"], listed["picture_source"]), (view["picture"], view["picture_source"]))
        self.assertEqual(seen, {"tcg", "art", "photo", "first"})

    def test_a_photo_that_arrives_later_is_used_from_the_next_load_on(self):
        self.begin()
        self.web.photo(5001)
        item_id = self.add(image_id=11)["item_id"]                       # like the old scanner: a guessed artwork
        before = self.view(item_id)
        self.assertEqual((before["picture"], before["image_id"], before["picture_pick"]), (None, 11, None))
        tcgphoto.want(self.conn, [5001])
        tcgphoto.run_all(self.conn)
        self.assertEqual(before["picture"], None)                        # the answer already given does not change
        after = self.view(item_id)
        self.assertEqual((after["picture"], after["picture_source"], after["own_image_id"]), ("/img/tcg/5001.jpg", "tcg", 11))

    def test_the_upgrade_from_version_3_keeps_every_saved_choice(self):
        guessed = self.add(image_id=11)["item_id"]                       # item 6's case: saved by the old scanner
        chosen = self.add(2)["item_id"]
        collection.update_item(self.conn, chosen, {"image_id": 2})                     # the owner picked on the edit form
        mine = self.add(1, condition="LP")["item_id"]
        collection.update_item(self.conn, mine, {"cutout": "a" * 32 + ".jpg"})         # ... or chose their own photo
        undone = self.add(1, condition="MP")["item_id"]
        change = collection.update_item(self.conn, undone, {"image_id": 12})["change_id"]
        collection.undo(self.conn, change)
        plain = self.add(3)["item_id"]
        with db.tx(self.conn):
            self.conn.execute("ALTER TABLE items DROP COLUMN picture_pick")
        self.conn.execute("PRAGMA user_version = 3")
        self.conn.close()
        self.conn = db.connect()
        self.assertEqual(self.conn.execute("PRAGMA user_version").fetchone()[0], db.SCHEMA_VERSION)
        self.assertEqual(db.SCHEMA_VERSION, 5)
        rows = {r["item_id"]: r for r in self.conn.execute("SELECT * FROM items")}
        self.assertEqual((rows[guessed]["picture_pick"], rows[guessed]["image_id"]), (None, 11))
        self.assertEqual((rows[chosen]["picture_pick"], rows[chosen]["image_id"]), ("art", 2))
        self.assertEqual((rows[mine]["picture_pick"], rows[mine]["cutout"]), ("photo", "a" * 32 + ".jpg"))
        self.assertEqual((rows[undone]["picture_pick"], rows[undone]["image_id"]), (None, None))
        self.assertEqual(rows[plain]["picture_pick"], None)
        # a row that keeps its own choice shows it even when the printing photo is on disk
        self.keep(6001)
        self.keep(5001)
        self.assertEqual(self.view(chosen)["picture_source"], "art")
        self.assertEqual(self.view(guessed)["picture_source"], "tcg")
        self.conn.close()                                                # opening it again changes nothing
        self.conn = db.connect()
        self.assertEqual(self.conn.execute("SELECT picture_pick FROM items WHERE item_id = ?", (chosen,)).fetchone()[0], "art")


# ------------------------------------------------------------------------------------------ the routes

class Routes(Data):
    def test_picking_the_printing_photo_on_a_row_saved_with_a_guessed_artwork_and_undo(self):
        """Item 6 in the owner's collection: the old scanner saved a guessed artwork id on it."""
        self.begin()
        self.keep(5001)
        item_id = self.add(image_id=11)["item_id"]
        row = dict(self.conn.execute("SELECT * FROM items WHERE item_id = ?", (item_id,)).fetchone())
        self.assertEqual((row["image_id"], row["picture_pick"]), (11, None))          # its saved choice is untouched
        done = self.patch(item_id, {"use_printing_photo": True})
        item = done["item"]
        self.assertEqual((item["picture"], item["picture_source"], item["picture_pick"]), ("/img/tcg/5001.jpg", "tcg", "tcg"))
        self.assertEqual((item["own_image_id"], item["image_id"]), (11, 11))           # nothing else on the row moved
        log = collection.changes(self.conn, item_id)["changes"][0]
        self.assertEqual(log["summary"], "Changed Made Up Mage (TEST-EN001, Ultra Rare): picture")
        # the owner's pick holds when the switch goes off and on again, and when the file is gone
        settings.update(self.conn, {"tcg_photos": False})
        self.assertEqual(self.view(item_id)["picture_source"], "art")
        settings.update(self.conn, {"tcg_photos": True})
        self.assertEqual(self.view(item_id)["picture_source"], "tcg")
        # then an artwork: it wins over the photo on disk
        item = self.patch(item_id, {"image_id": 12})["item"]
        self.assertEqual((item["picture"], item["picture_source"], item["picture_pick"], item["image_id"]), (None, "art", "art", 12))
        # undo twice: back to the printing photo, then back to the row as it was saved
        collection.undo(self.conn)
        self.assertEqual(self.view(item_id)["picture_pick"], "tcg")
        collection.undo(self.conn, done["change_id"])
        back = dict(self.conn.execute("SELECT * FROM items WHERE item_id = ?", (item_id,)).fetchone())
        self.assertEqual({k: v for k, v in back.items() if k != "updated_at"},
                         {k: v for k, v in row.items() if k != "updated_at"})

    def test_what_is_refused(self):
        self.begin()
        self.keep(5001)
        item_id, bare = self.add()["item_id"], self.add(3)["item_id"]
        cases = [
            (bare, {"use_printing_photo": True}, api_collection.NO_PRINTING_PHOTO),                 # no product
            (item_id, {"use_printing_photo": True, "image_id": 11}, api_collection.ONE_PICTURE),
            (item_id, {"use_printing_photo": True, "use_photo": True}, api_collection.ONE_PICTURE),
            (item_id, {"use_printing_photo": "yes"}, "use_printing_photo must be yes or no."),
            (item_id, {"picture_pick": "tcg"}, "The app does not know the detail called picture_pick."),
            (item_id, {"use_printing_photo": True, "tcg_product_id": 6001}, api_collection.NO_PRINTING_PHOTO),
        ]
        for target, data, words in cases:
            with self.subTest(data=data):
                with self.assertRaises(server.ApiError) as caught:
                    self.patch(target, data)
                self.assertEqual((caught.exception.status, caught.exception.message), (400, words))
        # a printing whose photo is known to be missing
        source_status.meta_set(self.conn, tcgphoto.META_MISSING, json.dumps({"6001": db.today()}))
        other = self.add(2)["item_id"]
        with self.assertRaises(server.ApiError) as caught:
            self.patch(other, {"use_printing_photo": True})
        self.assertEqual(caught.exception.message, api_collection.NO_PRINTING_PHOTO)
        settings.update(self.conn, {"tcg_photos": False})
        with self.assertRaises(server.ApiError) as caught:
            self.patch(item_id, {"use_printing_photo": True})
        self.assertEqual(caught.exception.message, api_collection.PHOTOS_OFF)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM items WHERE picture_pick IS NOT NULL").fetchone()[0], 0)
        with self.assertRaises(server.ApiError):
            self.patch(999, {"use_printing_photo": True})

    def test_a_pick_follows_the_version_and_does_not_follow_to_another_printing(self):
        self.keep(5001)
        self.keep(5002)
        item_id = self.add()["item_id"]
        item = self.patch(item_id, {"use_printing_photo": True, "tcg_product_id": 5002})["item"]
        self.assertEqual((item["picture"], item["picture_pick"]), ("/img/tcg/5002.jpg", "tcg"))
        item = collection.update_item(self.conn, item_id, {"tcg_product_id": None})["item"]
        self.assertEqual(item["picture"], "/img/tcg/5001.jpg")
        with db.tx(self.conn):
            other = self.conn.execute(
                "INSERT INTO printings (card_id, set_code, set_name, rarity, region, source) VALUES (1, 'TEST-EN001', "
                "'Test Set', 'Secret Rare', 'EN', 'manual')").lastrowid
        item = collection.update_item(self.conn, item_id, {"printing_id": other})["item"]
        self.assertEqual((item["picture_pick"], item["picture"]), (None, None))

    def test_the_tile_route(self):
        self.begin()
        self.web.photo(5001)
        item_id = self.add()["item_id"]
        tcgphoto.stop()
        self.begin()

        def ask(via="pc", **query):
            return api_collection.printing_photo(Ctx(self.conn, via=via, query={k: str(v) for k, v in query.items()}))
        self.assertEqual(ask(item_id=item_id), {"product_id": 5001, "state": "getting", "url": None})
        self.assertEqual(ask(printing_id=self.p[2])["state"], "getting")
        self.assertEqual(list(tcgphoto._queue), [6001, 5001])            # the card being looked at goes first
        tcgphoto.run_all(self.conn)
        self.assertEqual(ask(printing_id=self.p[1]), {"product_id": 5001, "state": "ready", "url": "/img/tcg/5001.jpg"})
        self.assertEqual(ask(printing_id=self.p[2]), {"product_id": 6001, "state": "none", "url": None})     # 404: no tile
        self.assertEqual(ask(printing_id=self.p[1], product_id=5002)["product_id"], 5002)
        self.assertEqual(ask(printing_id=self.p[1], product_id=6001), {"product_id": None, "state": "none", "url": None})
        self.assertEqual(ask(printing_id=self.p[3]), {"product_id": None, "state": "none", "url": None})
        self.assertEqual(ask(via="phone", printing_id=self.p[1])["state"], "ready")
        for via, query in (("pc", {}), ("phone", {"item_id": item_id}), ("pc", {"printing_id": "x"})):
            with self.assertRaises(server.ApiError):
                ask(via=via, **query)
        settings.update(self.conn, {"tcg_photos": False})
        self.assertEqual(ask(item_id=item_id), {"product_id": 5001, "state": "off", "url": None})

    def test_settings_status_in_plain_words(self):
        def sentence():
            return api_collection.printing_photos_status(Ctx(self.conn))["sentence"]
        self.assertIn("not fetching photos", sentence())                 # not started: a test copy
        self.begin()
        self.assertEqual(sentence(), "0 photos kept on this PC.")
        self.keep(5001)
        tcgphoto.want(self.conn, [5002, 6001])
        self.assertEqual(sentence(), "1 photo kept on this PC. 2 more are being fetched, one every 2 seconds.")
        settings.update(self.conn, {"tcg_photos": False})
        self.assertEqual(sentence(), "Switched off: no photo is fetched and none is shown. 1 photo fetched earlier is "
                                     "still on this PC.")
        self.assertEqual(settings.LABELS["tcg_photos"], "Show TCGplayer's photo of the exact printing")

    def test_adding_a_card_queues_its_photo(self):
        self.begin()
        added = api_collection.item_add(Ctx(self.conn, data={"printing_id": self.p[2], "edition": "1st Edition"}))
        self.assertEqual(added["item"]["picture_pick"], None)
        self.assertEqual(list(tcgphoto._queue), [6001])
        picked = api_collection.item_add(Ctx(self.conn, data={"printing_id": self.p[1], "edition": "1st Edition",
                                                              "use_printing_photo": True}))
        self.assertEqual(picked["item"]["picture_pick"], "tcg")
        art = api_collection.item_add(Ctx(self.conn, data={"printing_id": self.p[1], "edition": "1st Edition",
                                                           "condition": "LP", "image_id": 12}))
        self.assertEqual(art["item"]["picture_pick"], "art")


class Review(Data):
    """Confirming a scan: the owner's own choice is saved as theirs; the app's defaults are not."""

    def setUp(self):
        super().setUp()
        from ygocol.scan import cutout
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (600, 800), (40, 40, 50)).save(buf, "JPEG")
        self.photo = cutout.store(buf.getvalue(), paths.photos_dir())
        self.corners = [[150, 100], [450, 100], [450, 537], [150, 537]]

    def scan(self, card_id, sure=False, artworks=()):
        from ygocol.scan import cutout
        result = {"photo": self.photo, "message": None, "took_ms": 1, "quality": {"ok": True, "tips": []},
                  "cards": [{"corners": self.corners, "candidates": [], "printing_ids": [self.p[card_id]], "rarity_hints": [],
                             "set_code": {"text": None, "raw": None, "confident": False},
                             "edition": {"value": None, "confident": False}, "artworks": list(artworks),
                             "best": {"card_id": card_id, "printing_id": self.p[card_id], "confident": True, "why": "test",
                                      "image_id": artworks[0] if artworks else None, "art_sure": sure}}]}
        cutout.for_scan(result, paths.photos_dir() / self.photo, paths.photos_dir())
        now = db.now_iso()
        with db.tx(self.conn):
            return self.conn.execute(
                "INSERT INTO scans (batch_id, source, photo, status, result_json, created_at, updated_at) VALUES "
                "('b', 'upload', ?, 'ready', ?, ?, ?)", (self.photo, json.dumps(result), now, now)).lastrowid

    def confirm(self, scan_id, card_id, **item):
        item = dict({"printing_id": self.p[card_id], "edition": "1st Edition"}, **item)
        return api_scan.confirm_scan(Ctx(self.conn, {"scan_id": str(scan_id)}, {"card_index": 0, "item": item}))

    def test_the_printing_photo_tile_in_review(self):
        self.begin()
        self.keep(5001)
        item = self.confirm(self.scan(1, artworks=(11, 1, 12)), 1, use_printing_photo=True)
        self.assertEqual((item["picture_pick"], item["picture"], item["own_image_id"]), ("tcg", "/img/tcg/5001.jpg", None))
        self.assertTrue(item["cutout"])                                  # the owner's photo is still kept with the card

    def test_nothing_chosen_the_order_rule_decides(self):
        self.begin()
        self.web.photo(5001)
        item = self.confirm(self.scan(1, artworks=(11, 1, 12)), 1, condition="LP")
        self.assertEqual((item["picture_pick"], item["own_image_id"], item["picture"]), (None, None, "/photo/" + item["cutout"]))
        self.assertEqual(list(tcgphoto._queue), [5001])                  # the card is the owner's now: its photo is wanted
        tcgphoto.run_all(self.conn)
        self.assertEqual(self.view(item["item_id"])["picture"], "/img/tcg/5001.jpg")   # from the next load on
        sure = self.confirm(self.scan(1, sure=True, artworks=(12, 1, 11)), 1, condition="MP")
        self.assertEqual((sure["picture_pick"], sure["own_image_id"], sure["picture_source"]), (None, 12, "tcg"))

    def test_the_owners_artwork_or_photo_wins_over_the_printing_photo(self):
        self.keep(5001)
        self.keep(6001)
        art = self.confirm(self.scan(1, artworks=(11, 1, 12)), 1, image_id=12)
        self.assertEqual((art["picture_pick"], art["picture"], art["image_id"]), ("art", None, 12))
        mine = self.confirm(self.scan(1, artworks=(11, 1, 12)), 1, image_id=None, condition="LP")
        self.assertEqual((mine["picture_pick"], mine["picture"]), ("photo", "/photo/" + mine["cutout"]))
        # a card with one artwork: its chooser now offers the owner's photo too
        solo = self.confirm(self.scan(2, sure=True, artworks=(2,)), 2, image_id=None)
        self.assertEqual((solo["picture_pick"], solo["picture"]), ("photo", "/photo/" + solo["cutout"]))
        plain = self.confirm(self.scan(2, sure=True, artworks=(2,)), 2, condition="LP")
        self.assertEqual((plain["picture_pick"], plain["cutout"], plain["picture"]), (None, None, "/img/tcg/6001.jpg"))

    def test_a_printing_without_a_product_ignores_the_tile(self):
        item = self.confirm(self.scan(3, sure=True, artworks=(3,)), 3, use_printing_photo=True)
        self.assertEqual((item["picture_pick"], item["picture"], item["image_id"]), (None, None, 3))


# ------------------------------------------------------------------------------------------ who is served

class Served(Data):
    def test_to_the_pc_page_and_a_signed_in_phone_only_and_not_when_switched_off(self):
        self.keep(5001)
        pc = None
        for _ in range(40):
            try:
                pc = server.make_server(PC_PORT, self.folder, modules=["ygocol.api_collection"])
                break
            except OSError:
                time.sleep(0.25)
        threading.Thread(target=pc.serve_forever, daemon=True).start()
        ph = phone.make_phone_server(PHONE_PORT, self.folder, tailnet=None, allow_loopback=True)
        threading.Thread(target=ph.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        try:
            def get(port, path, cookie=None, host=None):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
                headers = {"Host": host or "127.0.0.1:%d" % port}
                if cookie:
                    headers["Cookie"] = cookie
                conn.request("GET", path, headers=headers)
                reply = conn.getresponse()
                body = reply.read()
                conn.close()
                return reply.status, reply.getheader("Content-Type"), body
            self.assertEqual(get(PC_PORT, "/img/tcg/5001.jpg"), (200, "image/jpeg", JPEG))
            self.assertEqual(get(PC_PORT, "/img/tcg/5001.jpg", host="evil.example")[0], 403)      # the PC page only
            self.assertEqual(get(PC_PORT, "/img/tcg/5002.jpg")[0], 404)                           # never fetched
            for path in ("/img/tcg/5001.jpg.tmp", "/img/tcg/..%2f..%2fcollection.db", "/img/tcg/abc.jpg", "/img/tcg/"):
                self.assertEqual(get(PC_PORT, path)[0], 404)
            self.assertEqual(get(PHONE_PORT, "/img/tcg/5001.jpg")[0], 401)                        # no PIN, no photo
            self.assertEqual(get(PHONE_PORT, "/img/tcg/5001.jpg", cookie=phone.COOKIE + "=" + "0" * 43)[0], 401)
            self.assertEqual(get(PHONE_PORT, "/api/printing-photo?printing_id=%d" % self.p[1])[0], 401)
            pin = ph.phone.new_pin()
            conn = http.client.HTTPConnection("127.0.0.1", PHONE_PORT, timeout=20)
            conn.request("POST", "/api/phone/login", body=json.dumps({"pin": pin}),
                         headers={"Host": "127.0.0.1:%d" % PHONE_PORT, "Content-Type": "application/json",
                                  "Origin": "http://127.0.0.1:%d" % PHONE_PORT})
            reply = conn.getresponse()
            reply.read()
            cookie = reply.getheader("Set-Cookie").split(";")[0]
            conn.close()
            self.assertEqual(reply.status, 200)
            self.assertEqual(get(PHONE_PORT, "/img/tcg/5001.jpg", cookie=cookie), (200, "image/jpeg", JPEG))
            self.assertEqual(get(PHONE_PORT, "/img/tcg/5002.jpg", cookie=cookie)[0], 404)
            status, _, body = get(PHONE_PORT, "/api/printing-photo?printing_id=%d" % self.p[1], cookie=cookie)
            self.assertEqual((status, json.loads(body)), (200, {"product_id": 5001, "state": "ready", "url": "/img/tcg/5001.jpg"}))
            self.assertEqual(get(PHONE_PORT, "/api/printing-photos/status", cookie=cookie)[0], 404)   # PC only
            self.assertEqual(get(PHONE_PORT, "/api/items", cookie=cookie)[0], 404)
            # the switch off: no kept photo is shown, to anyone
            settings.update(self.conn, {"tcg_photos": False})
            self.assertEqual(get(PC_PORT, "/img/tcg/5001.jpg")[0], 404)
            self.assertEqual(get(PHONE_PORT, "/img/tcg/5001.jpg", cookie=cookie)[0], 404)
            self.assertEqual(get(PC_PORT, "/img/small/1.jpg")[0], 404)   # (no such file here; the route still answers)
            # a test copy of the server did not start any fetching
            self.assertFalse(tcgphoto._started)
        finally:
            ph.close()
            pc.close()
            phone._states.clear()

    def test_the_photos_are_downloads_not_part_of_a_backup(self):
        import zipfile
        from ygocol import backup
        self.keep(5001)
        self.add()
        backup.create("manual")
        made = sorted(paths.backups_dir().glob("*.zip"))
        self.assertEqual(len(made), 1)
        with zipfile.ZipFile(made[0]) as z:
            names = z.namelist()
            self.assertIn("img", json.loads(z.read("manifest.json"))["not_included"])
        self.assertIn("manifest.json", names)
        self.assertFalse([n for n in names if "tcg" in n or n.startswith("img") or n.endswith("5001.jpg")])


if __name__ == "__main__":
    unittest.main()
