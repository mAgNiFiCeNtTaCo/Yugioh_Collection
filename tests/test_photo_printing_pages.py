"""The real PC page and the real phone page in headless Edge: the "Photo of this printing" tile in "Which
picture is yours?", the credit line on the card page, the switch in Settings (brief F6).

The real servers on test ports 5686 (PC) and 5687 (phone), a temp data folder, made-up cards with drawn
pictures, a fake picture server plugged into the fetcher (no network). Screenshots go to the folder in
YGOCOL_WEB_SHOTS (default: a folder under the system temp folder), never the repo.
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core_support import call  # noqa: E402
from test_phone_support import Edge, edge_path  # noqa: E402
from test_scan_artwork_pages import ARTS, CORNERS, FakePipeline, drawn_card, jpeg, photo  # noqa: E402
from web import cdp  # noqa: E402

from ygocol import collection, db, net, paths, phone, server, tcgphoto  # noqa: E402
from ygocol import scan as scanner  # noqa: E402
from ygocol.scan import cutout  # noqa: E402
from ygocol.scan import worker as worker_mod  # noqa: E402

PC_PORT, PHONE_PORT = 5686, 5687
PC = "http://127.0.0.1:%d" % PC_PORT
OWN = {"Origin": PC}
SHOTS = Path(os.environ.get("YGOCOL_WEB_SHOTS") or Path(tempfile.gettempdir()) / "ygocol-web-shots")
HOST = "tcgplayer-cdn.tcgplayer.com"
PRINTING_PHOTOS = {5001: (70, 110, 120), 6001: (120, 70, 110)}        # product -> the colour of its drawn photo
SHOWS_PRINTING = ("The scanner could not tell which picture is on your card, so the card shows the photo of this "
                  "printing until you pick another.")
SHOWS_MINE = ("The scanner could not tell which picture is on your card, so the card shows your own photo until you "
              "pick one.")


def printing_photo(product_id) -> bytes:
    """A drawn stand-in for a stock photo: card-shaped like the real ones (471 x 696), with its own look."""
    from PIL import ImageDraw
    img = drawn_card(PRINTING_PHOTOS[product_id], "P", (471, 696))
    d = ImageDraw.Draw(img)
    d.rectangle([40, 600, 431, 660], fill=(245, 245, 245))
    d.text((60, 620), "made-up printing photo %d" % product_id, fill=(30, 30, 30))
    return jpeg(img)


class PictureServer:
    """The fake picture server. hold(product) keeps its reply back until release(product)."""

    def __init__(self):
        self.calls, self.gates = [], {}

    def hold(self, product_id):
        self.gates[product_id] = threading.Event()

    def release(self, product_id):
        self.gates[product_id].set()

    def release_all(self):
        for gate in self.gates.values():
            gate.set()

    def __call__(self, url, headers, timeout):
        self.calls.append(url)
        hit = re.fullmatch(r"https://tcgplayer-cdn\.tcgplayer\.com/product/(\d+)_in_1000x1000\.jpg", url)
        product_id = int(hit.group(1)) if hit else None
        if product_id in self.gates:
            self.gates[product_id].wait(30)
        if product_id in PRINTING_PHOTOS:
            return 200, {"content-type": "image/jpeg"}, printing_photo(product_id)
        return 404, {}, b""


class Pages(unittest.TestCase):
    """Card 1 (three artworks, product 5001) waits in Review: card and set code confident, artwork not sure.
    Card 2 (one artwork, product 6001) and card 3 (one artwork, no product) are in the collection."""

    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="ygocol-printing-pages-")
        paths.set_data_dir(self.folder)
        self.offline = mock.patch.object(net, "OFFLINE", True)
        self.offline.start()
        worker_mod.quiet = True
        worker_mod.set_worker(worker_mod.ScanWorker(factory=FakePipeline))
        scanner.force_off(None)
        scanner.force_on(True)
        self.pc = None
        for _ in range(40):
            try:
                self.pc = server.make_server(PC_PORT, self.folder)
                break
            except OSError:
                time.sleep(0.25)
        threading.Thread(target=self.pc.serve_forever, daemon=True).start()
        self.conn = db.connect()
        now = db.now_iso()
        with db.tx(self.conn):
            for card_id, name in ((1, "Made Up Mage"), (2, "Solo Sprite"), (3, "Practice Golem")):
                self.conn.execute("INSERT INTO cards (card_id, name, type, kind, frame, updated_at) VALUES (?, ?, "
                                  "'Effect Monster', 'Monster', 'effect', ?)", (card_id, name, now))
            for image_id, card_id in ((1, 1), (11, 1), (12, 1), (2, 2), (3, 3)):
                self.conn.execute("INSERT INTO artworks (image_id, card_id, has_small) VALUES (?, ?, 1)", (image_id, card_id))
                (paths.img_dir("small") / ("%d.jpg" % image_id)).write_bytes(jpeg(drawn_card(ARTS[image_id], image_id)))
            self.conn.execute("INSERT INTO sets (set_name, set_prefix, tcg_date, num_cards) VALUES ('Test Set', 'TEST', "
                              "'2026-01-01', 10)")
            self.p = {}
            for card_id, code in ((1, "TEST-EN001"), (2, "TEST-EN002"), (3, "TEST-EN003")):
                self.p[card_id] = self.conn.execute(
                    "INSERT INTO printings (card_id, set_code, set_name, rarity, region, source) VALUES (?, ?, 'Test Set', "
                    "'Ultra Rare', 'EN', 'manual')", (card_id, code)).lastrowid
                self.conn.execute("INSERT INTO printing_editions (printing_id, edition) VALUES (?, '1st Edition')",
                                  (self.p[card_id],))
            for product_id, card_id in ((5001, 1), (6001, 2)):
                self.conn.execute("INSERT INTO tcg_products (product_id, group_id, group_name, name, number, rarity_raw, "
                                  "rarity, printing_id) VALUES (?, 7, 'Test Set', 'A made-up product', ?, 'Ultra Rare', "
                                  "'Ultra Rare', ?)", (product_id, "TEST-EN00%d" % card_id, self.p[card_id]))
                self.conn.execute("UPDATE printings SET tcg_product_id = ? WHERE printing_id = ?", (product_id, self.p[card_id]))
        self.sprite = collection.add_item(self.conn, {"printing_id": self.p[2], "edition": "1st Edition", "quantity": 2})["item"]["item_id"]
        self.golem = collection.add_item(self.conn, {"printing_id": self.p[3], "edition": "1st Edition"})["item"]["item_id"]
        self.photo = cutout.store(photo(), paths.photos_dir())
        result = {
            "photo": self.photo, "message": None, "took_ms": 900,
            "quality": {"ok": True, "sharpness": 1.0, "brightness": 1.0, "glare": 0.0, "tips": []},
            "cards": [{
                "corners": CORNERS, "passcode": None, "printing_ids": [self.p[1]], "rarity_hints": [],
                "candidates": [{"card_id": 1, "image_id": 1, "name": "Made Up Mage", "score": 0.36}],
                "set_code": {"text": "TEST-EN001", "raw": "TEST-EN001", "confident": True},
                "edition": {"value": "1st Edition", "confident": True},
                "best": {"card_id": 1, "printing_id": self.p[1], "confident": True, "why": "set code and printed name agree",
                         "image_id": 1, "art_sure": False},
                "artworks": [11, 1, 12],
                "quality": {"ok": True, "sharpness": 1.0, "brightness": 1.0, "glare": 0.0, "tips": []},
            }]}
        self.assertEqual(cutout.for_scan(result, paths.photos_dir() / self.photo, paths.photos_dir()), 1)
        self.cut = result["cards"][0]["cutout"]
        with db.tx(self.conn):
            self.scan_id = self.conn.execute(
                "INSERT INTO scans (batch_id, source, photo, status, result_json, created_at, updated_at) VALUES "
                "('b', 'phone', ?, 'ready', ?, ?, ?)", (self.photo, json.dumps(result), now, now)).lastrowid
        # the fetcher, with its real worker thread and the fake picture server (a short gap: the 2 seconds
        # are checked in tests/test_photo_printing.py)
        self.web = PictureServer()
        tcgphoto.start(client=net.Client(transport=self.web, gaps={HOST: 0.05}))

    def tearDown(self):
        self.web.release_all()
        tcgphoto.stop()
        self.conn.close()
        if self.pc:
            self.pc.close()
        worker_mod.set_worker(None)
        scanner.force_off(None)
        scanner.force_on(False)
        phone._states.clear()
        self.offline.stop()
        paths.set_data_dir(None)
        shutil.rmtree(self.folder, ignore_errors=True)

    def item(self, q):
        """One row as the API gives it."""
        rows = call("GET", "/api/items?q=" + q, port=PC_PORT, host="127.0.0.1:%d" % PC_PORT)[2]["items"]
        self.assertEqual(len(rows), 1)
        return rows[0]

    def on_disk(self, product_id):
        for _ in range(300):
            if tcgphoto.have(product_id):
                return
            time.sleep(0.02)
        self.fail("the photo of product %d was not fetched" % product_id)


@unittest.skipUnless(cdp.find_edge(), "Microsoft Edge is not installed")
class PcPage(Pages):
    def setUp(self):
        super().setUp()
        self.browser = cdp.Browser(1400, 900)

    def tearDown(self):
        self.browser.close()
        super().tearDown()

    def shot(self, name):
        self.browser.pump(0.4)
        self.browser.screenshot(SHOTS / (name + ".png"))

    def src(self, selector):
        return self.browser.js("(document.querySelector(%s) || {getAttribute(){ return null; }}).getAttribute('src')"
                               % json.dumps(selector))

    def loaded(self, selector, src, what):
        self.browser.wait("(() => { const i = document.querySelector(%s); return i && i.getAttribute('src') === %s && "
                          "i.complete && i.naturalWidth > 0; })()" % (json.dumps(selector), json.dumps(src)), what=what)

    def test_the_tile_in_review_then_the_card_page_with_its_credit_and_the_edit_form(self):
        b = self.browser
        self.web.hold(5001)
        self.web.hold(6001)
        b.goto(PC + "/#review")
        b.wait("document.documentElement.dataset.ready === '1'", what="the page to start")
        b.wait("document.querySelector('#review-art .art-print')", what="the printing tile in Review")
        tiles = "[...document.querySelectorAll('#review-art .art-opt')].map((e) => e.dataset.art).join()"
        self.assertEqual(b.js(tiles), "printing,11,1,12,photo")          # first in the row
        # while the photo is being fetched: the tile says so and cannot be picked; the card's picture is still
        # the owner's own photo
        self.assertEqual(b.js("document.querySelector('#review-art .art-print').dataset.state"), "getting")
        text = b.js("document.querySelector('#review-art .art-print').innerText")
        for words in ("Getting the photo...", "Photo of this printing", "from TCGplayer"):
            self.assertIn(words, text)
        self.assertTrue(b.js("document.querySelector('#review-art .art-print input').disabled"))
        self.assertEqual(b.js("document.querySelector('#review-art input:checked').value"), "photo")
        self.assertIn(SHOWS_MINE, b.js("document.querySelector('#review-art').innerText"))
        place = "JSON.stringify([...document.querySelectorAll('#review-art .art-opt')].map((e) => [e.dataset.art, " \
                "Math.round(e.getBoundingClientRect().left), Math.round(e.getBoundingClientRect().top)]))"
        before = b.js(place)
        self.assertEqual(self.web.calls, ["https://tcgplayer-cdn.tcgplayer.com/product/5001_in_1000x1000.jpg"])

        self.web.release(5001)                                           # the photo arrives
        b.wait("document.querySelector('#review-art .art-print').dataset.state === 'ready'", what="the tile to show the photo")
        self.loaded("#review-art .art-print img", "/img/tcg/5001.jpg", "the printing photo in the tile")
        self.assertEqual(b.js(place), before)                            # only the tile changed: nothing moved
        self.assertFalse(b.js("document.querySelector('#review-art .art-print input').disabled"))
        self.assertEqual(b.js("document.querySelector('#review-art input:checked').value"), "printing")
        self.assertIn(SHOWS_PRINTING, b.js("document.querySelector('#review-art').innerText"))
        self.assertEqual(b.js("document.querySelector('#review-art .art-print img').alt"), "Photo of this printing of Made Up Mage")
        b.wait("[...document.querySelectorAll('#review-art img')].length === 5 && "
               "[...document.querySelectorAll('#review-art img')].every((i) => i.complete && i.naturalWidth > 0)",
               what="the printing photo, three artworks and the cut-out")
        b.wait("document.querySelector('#review-form button[type=submit]')", what="the confirm form")
        self.shot("f6-chooser-printing-tile")
        b.resize(820, 900)                                               # a narrow window: nothing runs off the side
        b.pump(0.3)
        self.assertLessEqual(b.js("document.documentElement.scrollWidth"), 820)
        self.assertLessEqual(b.js("document.querySelector('#review-art .art-set').getBoundingClientRect().right"), 820)
        b.resize(1400, 900)

        # confirm without touching the chooser: no choice of the owner's is saved, and the order rule shows
        # the printing photo
        b.js("document.querySelector('#review-form button[type=submit]').click(); 1")
        b.wait("[...document.querySelectorAll('.toast-msg')].some((e) => e.textContent.includes('Added Made Up Mage'))",
               what="the card to be added")
        item = self.item("Mage")
        self.assertEqual((item["picture_pick"], item["picture"], item["picture_source"], item["own_image_id"], item["cutout"]),
                         (None, "/img/tcg/5001.jpg", "tcg", None, self.cut))

        # the collection: Solo Sprite's photo is still on its way, so its tile shows the artwork ...
        b.goto(PC + "/#collection")
        b.wait("document.querySelectorAll('#col-results .tile').length === 3", what="three tiles")
        mage, sprite = ".tile[data-item=\"%d\"] .cardpic img" % item["item_id"], ".tile[data-item=\"%d\"] .cardpic img" % self.sprite
        self.loaded(mage, "/img/tcg/5001.jpg", "the printing photo on the grid")
        self.loaded(sprite, "/img/small/2.jpg", "the artwork while the photo is on its way")
        self.web.release(6001)
        self.on_disk(6001)
        b.pump(1.0)
        self.assertEqual(self.src(sprite), "/img/small/2.jpg")           # ... and the page does not jump when it arrives
        b.js("location.reload(); 1")
        b.wait("document.documentElement.dataset.ready === '1' && document.querySelectorAll('#col-results .tile').length === 3",
               what="the page loaded again")
        self.loaded(sprite, "/img/tcg/6001.jpg", "the photo from the next load on")
        self.assertEqual(b.js("document.querySelectorAll('.tile .cardpic-tcg').length"), 2)
        self.assertEqual(b.js("document.querySelectorAll('.tile .cardpic-drawn').length"), 0)

        # the card page: the photo large, with its credit line
        b.js("document.querySelector('.tile[data-item=\"%d\"]').click(); 1" % item["item_id"])
        b.wait("document.querySelector('.edit-box .art-print')", what="the chooser on the edit form")
        self.loaded(".card-top .cardpic img", "/img/tcg/5001.jpg", "the printing photo on the card page")
        self.assertEqual(b.js("document.getElementById('card-pic-credit').textContent"), "Photo: TCGplayer")
        self.assertEqual(b.js("[...document.querySelectorAll('.edit-box .art-opt')].map((e) => e.dataset.art).join()"),
                         "printing,1,11,12,photo")
        self.assertEqual(b.js("document.querySelector('.edit-box .art-set input:checked').value"), "printing")
        b.wait("[...document.querySelectorAll('.edit-box .art-set img')].every((i) => i.complete && i.naturalWidth > 0)",
               what="the chooser's pictures")
        self.shot("f6-card-credit")

        # the owner picks an artwork: it wins over the photo, and the credit goes
        b.js("document.querySelector('.edit-box .art-opt[data-art=\"12\"] input').click(); 1")
        b.js("document.querySelector('.edit-box .item-form button[type=submit]').click(); 1")
        self.loaded(".card-top .cardpic img", "/img/small/12.jpg", "the picked artwork on the card page")
        self.assertIsNone(b.js("document.getElementById('card-pic-credit')"))
        item = self.item("Mage")
        self.assertEqual((item["picture_pick"], item["own_image_id"], item["picture"]), ("art", 12, None))
        # ... and back to "Photo of this printing": the owner's own pick now
        b.wait("document.querySelector('.edit-box .art-set input:checked') && "
               "document.querySelector('.edit-box .art-set input:checked').value === '12'", what="the form drawn again")
        b.js("document.querySelector('.edit-box .art-opt[data-art=\"printing\"] input').click(); 1")
        b.js("document.querySelector('.edit-box .item-form button[type=submit]').click(); 1")
        self.loaded(".card-top .cardpic img", "/img/tcg/5001.jpg", "the printing photo again")
        b.wait("document.getElementById('card-pic-credit')", what="the credit line again")
        item = self.item("Mage")
        self.assertEqual((item["picture_pick"], item["own_image_id"], item["picture"]), ("tcg", 12, "/img/tcg/5001.jpg"))
        # undo (the toast's own button does the same call) puts the artwork back
        status, _, undone = call("POST", "/api/undo", {}, OWN, port=PC_PORT, host="127.0.0.1:%d" % PC_PORT)
        self.assertEqual(status, 200)
        self.assertEqual(self.item("Mage")["picture_pick"], "art")
        self.assertEqual(len(self.web.calls), 2)                         # each photo was asked for once
        self.assertFalse([e for e in b.console_errors() if "favicon" not in e])

    def test_a_card_with_one_artwork_gets_the_chooser_and_the_switch_in_settings(self):
        b = self.browser
        tcgphoto.photo_path(6001).write_bytes(printing_photo(6001))      # fetched on an earlier day
        sprite = ".tile[data-item=\"%d\"] .cardpic img" % self.sprite
        b.goto(PC + "/#collection")
        b.wait("document.documentElement.dataset.ready === '1'", what="the page to start")
        self.loaded(sprite, "/img/tcg/6001.jpg", "the printing photo on the grid")

        # Settings: the switch, where the photo comes from, and how many are kept
        b.goto(PC + "/#settings")
        b.wait("document.querySelector('#settings-form [name=tcg_photos]')", what="the settings form")
        self.assertTrue(b.js("document.querySelector('#settings-form [name=tcg_photos]').checked"))
        self.assertEqual(b.js("document.querySelector('#settings-form [name=tcg_photos]').closest('label').innerText.trim()"),
                         "Show TCGplayer's photo of the exact printing")
        self.assertEqual(b.js("document.getElementById('tcg-photos-about').textContent"),
                         "The photo comes from TCGplayer's picture server, one card at a time, only for cards you own or "
                         "are looking at. It is kept on this PC only.")
        b.wait("document.getElementById('tcg-photos-note').textContent === '1 photo kept on this PC.'", what="the count")
        b.js("document.querySelector('#settings-form [name=tcg_photos]').click(); 1")
        b.js("document.querySelector('#settings-form [type=submit]').click(); 1")
        b.wait("[...document.querySelectorAll('.toast-msg')].some((e) => e.textContent.includes('Settings saved'))",
               what="the settings to be saved")
        b.wait("document.getElementById('tcg-photos-note') && document.getElementById('tcg-photos-note').textContent.startsWith("
               "'Switched off: no photo is fetched and none is shown.')", what="the switched-off line")
        # off: no kept photo is shown, and the file is not handed out either
        b.goto(PC + "/#collection")
        self.loaded(sprite, "/img/small/2.jpg", "the artwork with the switch off")
        self.assertEqual(b.js("document.querySelectorAll('.cardpic-tcg').length"), 0)
        self.assertEqual(b.js("fetch('/img/tcg/6001.jpg', {cache: 'no-store'}).then((r) => r.status)"), 404)
        b.js("document.querySelector('.tile[data-item=\"%d\"]').click(); 1" % self.sprite)
        b.wait("document.querySelector('.edit-box .item-form')", what="the edit form")
        self.assertEqual(b.js("document.querySelectorAll('.edit-box .art-set').length"), 0)       # one artwork, no photo: no chooser
        self.assertIsNone(b.js("document.getElementById('card-pic-credit')"))
        b.js("document.getElementById('card-close').click(); 1")
        status, _, body = call("PUT", "/api/settings", {"tcg_photos": True}, OWN, port=PC_PORT, host="127.0.0.1:%d" % PC_PORT)
        self.assertEqual((status, body["tcg_photos"]), (200, True))

        # on again: the card with ONE artwork now has the chooser: the photo of the printing and its artwork
        b.js("location.reload(); 1")
        b.wait("document.documentElement.dataset.ready === '1' && document.querySelector('.tile[data-item=\"%d\"]')" % self.sprite,
               what="the page loaded again")
        b.js("document.querySelector('.tile[data-item=\"%d\"]').click(); 1" % self.sprite)
        b.wait("document.querySelector('.edit-box .art-set') && !document.querySelector('.edit-box .art-set').hidden",
               what="the chooser for a card with one artwork")
        self.assertEqual(b.js("document.querySelector('.edit-box .art-set legend').textContent"), "Which picture is yours?")
        self.assertEqual(b.js("[...document.querySelectorAll('.edit-box .art-opt')].map((e) => e.dataset.art).join()"), "printing,2")
        self.assertEqual(b.js("document.querySelector('.edit-box .art-set input:checked').value"), "printing")
        self.assertEqual(b.js("document.querySelectorAll('.edit-box .art-hint:not([hidden])').length"), 0)
        self.assertEqual(b.js("document.getElementById('card-pic-credit').textContent"), "Photo: TCGplayer")
        b.js("document.querySelector('.edit-box .art-opt[data-art=\"2\"] input').click(); 1")
        b.js("document.querySelector('.edit-box .item-form button[type=submit]').click(); 1")
        self.loaded(".card-top .cardpic img", "/img/small/2.jpg", "the artwork the owner picked")
        item = self.item("Sprite")
        self.assertEqual((item["picture_pick"], item["own_image_id"], item["picture"]), ("art", 2, None))
        b.js("document.getElementById('card-close').click(); 1")

        # a card whose printing has no product: no tile, no chooser, no credit
        b.js("document.querySelector('.tile[data-item=\"%d\"]').click(); 1" % self.golem)
        b.wait("document.querySelector('.edit-box .item-form') && document.getElementById('card-title').textContent === 'Practice Golem'",
               what="the other card's edit form")
        self.assertEqual(b.js("document.querySelectorAll('.edit-box .art-set').length"), 0)
        self.assertIsNone(b.js("document.getElementById('card-pic-credit')"))
        self.assertEqual(self.web.calls, [])                             # nothing was asked of the picture server
        self.assertFalse([e for e in b.console_errors() if "favicon" not in e])


@unittest.skipUnless(edge_path(), "Microsoft Edge is not installed")
class PhonePage(Pages):
    def setUp(self):
        super().setUp()
        self.ph = phone.make_phone_server(PHONE_PORT, self.folder, tailnet=None, allow_loopback=True,
                                          scanner_fn=lambda: "ready")
        threading.Thread(target=self.ph.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.pin = self.ph.phone.new_pin()
        self.edge = Edge()

    def tearDown(self):
        self.edge.close()
        self.ph.close()
        super().tearDown()

    def review(self):
        e = self.edge
        e.cmd("Page.navigate", url="http://127.0.0.1:%d/" % PHONE_PORT)
        e.wait("document.body && document.body.dataset.ready === '1' && document.body.dataset.view === 'login'",
               what="the sign-in screen")
        e.js("document.getElementById('pin').value = '%s'; document.getElementById('login-form').requestSubmit(); 1" % self.pin)
        e.wait("document.body.dataset.view === 'scan'", what="the Scan tab after the PIN")
        e.js("document.getElementById('tab-review').click(); 1")
        return e

    def test_the_tile_on_the_phone_and_picking_it(self):
        tcgphoto.photo_path(5001).write_bytes(printing_photo(5001))
        e = self.review()
        e.wait("document.querySelectorAll('.arts .pick').length === 5", what="the printing photo, three artworks and the photo")
        self.assertEqual(e.js("[...document.querySelectorAll('.arts .pick')].map((p) => p.dataset.art).join()"),
                         "printing,11,1,12,photo")
        text = e.js("document.getElementById('review').innerText")
        for words in ("Which picture is yours?", "Photo of this printing", "from TCGplayer", "None of these: use my photo",
                      SHOWS_PRINTING):
            self.assertIn(words, text)
        self.assertEqual(e.js("document.querySelector('.arts .pick.on').dataset.art"), "printing")
        e.wait("[...document.querySelectorAll('.arts img')].length === 5 && "
               "[...document.querySelectorAll('.arts img')].every((i) => i.complete && i.naturalWidth > 0)",
               what="the pictures to load")
        self.assertEqual(e.js("document.querySelector('.arts .pick[data-art=printing] img').getAttribute('src')"),
                         "/img/tcg/5001.jpg")
        self.assertLessEqual(e.js("document.documentElement.scrollWidth"), e.js("window.innerWidth"))   # fits a phone
        e.js("document.querySelector('.arts').previousElementSibling.scrollIntoView(); 1")
        shot = e.cmd("Page.captureScreenshot", format="png")
        SHOTS.mkdir(parents=True, exist_ok=True)
        (SHOTS / "f6-phone-printing-tile.png").write_bytes(base64.b64decode(shot["data"]))

        e.js("document.querySelector('.arts .pick[data-art=\"11\"]').click(); 1")
        e.wait("document.querySelector('.arts .pick.on').dataset.art === '11'", what="the tapped artwork")
        e.js("document.querySelector('.arts .pick[data-art=\"printing\"]').click(); 1")
        e.wait("document.querySelector('.arts .pick.on').dataset.art === 'printing'", what="the tapped printing photo")
        e.wait("!document.getElementById('confirm').disabled", what="Confirm to switch on")
        e.js("document.getElementById('confirm').click(); 1")
        e.wait("document.getElementById('review').innerText.includes('Nothing to review')", what="the card to be added")
        item = self.item("Mage")
        self.assertEqual((item["picture_pick"], item["picture"], item["cutout"], item["photo"]),
                         ("tcg", "/img/tcg/5001.jpg", self.cut, self.photo))
        self.assertEqual(self.web.calls, [])                             # it was on disk: nothing was asked again

    def test_getting_the_photo_on_the_phone_then_only_the_tile_changes(self):
        self.web.hold(5001)
        e = self.review()
        e.wait("document.querySelectorAll('.arts [data-art]').length === 5", what="the chooser with the waiting tile")
        self.assertIn("Getting the photo...", e.js("document.querySelector('.arts [data-art=printing]').innerText"))
        self.assertEqual(e.js("document.querySelector('.arts [data-art=printing]').tagName"), "DIV")     # cannot be tapped yet
        self.assertEqual(e.js("document.querySelector('.arts .pick.on').dataset.art"), "photo")
        self.assertIn(SHOWS_MINE, e.js("document.getElementById('review').innerText"))
        place = "JSON.stringify([...document.querySelectorAll('.arts [data-art]')].map((p) => [p.dataset.art, " \
                "Math.round(p.getBoundingClientRect().left)]))"
        before, scroll = e.js(place), e.js("window.scrollY")
        self.web.release(5001)
        e.wait("document.querySelector('.arts [data-art=printing]').tagName === 'BUTTON'", what="the photo to arrive in its tile")
        e.wait("(() => { const i = document.querySelector('.arts [data-art=printing] img'); return i && i.complete && "
               "i.naturalWidth > 0; })()", what="the photo to load")
        self.assertEqual((e.js(place), e.js("window.scrollY")), (before, scroll))
        self.assertEqual(e.js("document.querySelector('.arts .pick.on').dataset.art"), "printing")
        # confirm without tapping: nothing is saved as the owner's own choice; the order rule shows the photo
        e.wait("!document.getElementById('confirm').disabled", what="Confirm to switch on")
        e.js("document.getElementById('confirm').click(); 1")
        e.wait("document.getElementById('review').innerText.includes('Nothing to review')", what="the card to be added")
        item = self.item("Mage")
        self.assertEqual((item["picture_pick"], item["own_image_id"], item["picture"], item["cutout"]),
                         (None, None, "/img/tcg/5001.jpg", self.cut))


if __name__ == "__main__":
    unittest.main()
