"""The real PC page and the real phone page in headless Edge: "Which picture is yours?" in Review and on the
edit form, and the owner's own photo as a card's picture (brief F5).

The real servers on test ports 5688 (PC) and 5689 (phone), a temp data folder, made-up cards with drawn
pictures, a fake pipeline (no model). Screenshots go to the folder in YGOCOL_WEB_SHOTS (default: a folder
under the system temp folder), never the repo.
"""
from __future__ import annotations

import base64
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core_support import call  # noqa: E402
from test_phone_support import Edge, edge_path  # noqa: E402
from web import cdp  # noqa: E402

from ygocol import collection, db, paths, phone, server  # noqa: E402
from ygocol import scan as scanner  # noqa: E402
from ygocol.scan import cutout  # noqa: E402
from ygocol.scan import worker as worker_mod  # noqa: E402

PC_PORT, PHONE_PORT = 5688, 5689
PC = "http://127.0.0.1:%d" % PC_PORT
OWN = {"Origin": PC}
SHOTS = Path(os.environ.get("YGOCOL_WEB_SHOTS") or Path(tempfile.gettempdir()) / "ygocol-web-shots")
ARTS = {1: (60, 90, 200), 11: (200, 70, 60), 12: (60, 160, 90), 2: (150, 90, 170), 3: (200, 160, 60)}
CORNERS = [[330, 250], [870, 250], [870, 1037], [330, 1037]]


def drawn_card(colour, label, size=(268, 391)):
    """A made-up card picture: a frame, a name bar, a coloured picture with a big number, a text box."""
    from PIL import Image, ImageDraw
    w, h = size
    img = Image.new("RGB", size, (196, 150, 86))
    d = ImageDraw.Draw(img)
    d.rectangle([int(w * .06), int(h * .04), int(w * .94), int(h * .12)], fill=(232, 214, 170))
    d.rectangle([int(w * .12), int(h * .18), int(w * .88), int(h * .70)], fill=colour)
    d.ellipse([int(w * .32), int(h * .28), int(w * .68), int(h * .60)], fill=tuple(min(255, c + 60) for c in colour))
    d.text((int(w * .44), int(h * .38)), str(label), fill=(20, 20, 20))
    d.rectangle([int(w * .08), int(h * .75), int(w * .92), int(h * .95)], fill=(236, 224, 190))
    for i in range(4):
        d.line([int(w * .12), int(h * (.79 + .04 * i)), int(w * .86), int(h * (.79 + .04 * i))], fill=(120, 110, 90))
    return img


def jpeg(img) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def photo() -> bytes:
    """A drawn photo of a made-up card whose picture is none of the card's artworks (grey, a star shape)."""
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (1200, 1300), (28, 30, 36))
    d = ImageDraw.Draw(img)
    for y in range(0, 1300, 26):
        d.line([0, y, 1200, y + 40], fill=(36, 38, 46))
    card = drawn_card((120, 124, 132), "?", (540, 787))
    cd = ImageDraw.Draw(card)
    cd.polygon([(270, 190), (330, 330), (470, 340), (360, 430), (400, 540), (270, 470), (140, 540), (180, 430),
                (70, 340), (210, 330)], fill=(235, 235, 240))
    img.paste(card, (330, 250))
    return jpeg(img)


class FakePipeline:
    def scan_file(self, path, conn, photo=None):
        raise RuntimeError("no scans are read in this test")


class Pages(unittest.TestCase):
    """The data: card 1 has three artworks, cards 2 and 3 one each. One photo waits in Review: the scanner
    is confident of the card and the set code, and not sure of the artwork."""

    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="ygocol-art-pages-")
        paths.set_data_dir(self.folder)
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
        collection.add_item(self.conn, {"printing_id": self.p[2], "edition": "1st Edition", "quantity": 2})
        collection.add_item(self.conn, {"printing_id": self.p[3], "edition": "1st Edition"})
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

    def tearDown(self):
        self.conn.close()
        if self.pc:
            self.pc.close()
        worker_mod.set_worker(None)
        scanner.force_off(None)
        scanner.force_on(False)
        phone._states.clear()
        paths.set_data_dir(None)
        shutil.rmtree(self.folder, ignore_errors=True)

    def added(self):
        """The row made from the scan, as the API gives it."""
        rows = call("GET", "/api/items?q=Mage", port=PC_PORT, host="127.0.0.1:%d" % PC_PORT)[2]["items"]
        self.assertEqual(len(rows), 1)
        return rows[0]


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

    def test_review_asks_which_picture_then_the_grid_shows_the_cut_out_and_the_edit_form_changes_it(self):
        b = self.browser
        b.goto(PC + "/#review")
        b.wait("document.documentElement.dataset.ready === '1'", what="the page to start")
        b.wait("document.querySelector('#review-art .art-set') && !document.querySelector('#review-art .art-set').hidden",
               what="the picture chooser in Review")
        self.assertEqual(b.js("document.querySelector('#review-art legend').textContent"), "Which picture is yours?")
        self.assertEqual(b.js("[...document.querySelectorAll('#review-art .art-opt')].map((e) => e.dataset.art).join()"),
                         "11,1,12,photo")                               # the card's own artworks, best first, then the photo
        self.assertEqual(b.js("document.querySelector('#review-art input:checked').value"), "photo")
        text = b.js("document.querySelector('#review-art').innerText")
        self.assertIn("None of these: use my photo", text)
        self.assertIn("The scanner could not tell which picture is on your card, so the card shows your own photo "
                      "until you pick one.", text)
        self.assertIn("The scanner is confident", b.js("document.getElementById('review-sure').textContent"))
        b.wait("[...document.querySelectorAll('#review-art img')].length === 4 && "
               "[...document.querySelectorAll('#review-art img')].every((i) => i.complete && i.naturalWidth > 0)",
               what="the three artworks and the cut-out to load")
        self.assertEqual(b.js("document.querySelector('#review-art .art-own img').getAttribute('src')"), "/photo/" + self.cut)
        b.wait("document.querySelector('#review-form button[type=submit]')", what="the confirm form")
        self.shot("f5-review-which-picture")
        b.resize(820, 900)                                               # a narrow window: nothing runs off the side
        b.pump(0.3)
        self.assertLessEqual(b.js("document.documentElement.scrollWidth"), 820)
        self.assertLessEqual(b.js("document.querySelector('#review-art .art-set').getBoundingClientRect().right"), 820)
        b.resize(1400, 900)

        b.js("document.querySelector('#review-form button[type=submit]').click(); 1")
        b.wait("[...document.querySelectorAll('.toast-msg')].some((e) => e.textContent.includes('Added Made Up Mage'))",
               what="the card to be added")
        item = self.added()
        self.assertEqual((item["own_image_id"], item["picture"], item["cutout"]), (None, "/photo/" + self.cut, self.cut))

        b.goto(PC + "/#collection")
        b.wait("document.querySelectorAll('#col-results .tile').length === 3", what="three tiles")
        b.wait("(() => { const i = document.querySelector('.tile[data-item=\"%d\"] .cardpic-own img'); "
               "return i && i.complete && i.naturalWidth > 0; })()" % item["item_id"], what="the cut-out on the grid")
        self.assertEqual(b.js("document.querySelector('.tile[data-item=\"%d\"] .cardpic img').getAttribute('src')"
                              % item["item_id"]), "/photo/" + self.cut)
        self.assertEqual(b.js("document.querySelectorAll('.cardpic-own').length"), 1)      # the others show their artwork
        self.assertEqual(b.js("document.querySelectorAll('.tile .cardpic-drawn').length"), 0)
        self.shot("f5-collection-cut-out")

        # the card page shows it large, and its edit form lets the owner pick an artwork
        b.js("document.querySelector('.tile[data-item=\"%d\"]').click(); 1" % item["item_id"])
        b.wait("document.querySelector('.edit-box .art-set')", what="the picture chooser on the edit form")
        self.assertEqual(b.js("document.querySelector('.card-top .cardpic img').getAttribute('src')"), "/photo/" + self.cut)
        self.assertEqual(b.js("[...document.querySelectorAll('.edit-box .art-opt')].map((e) => e.dataset.art).join()"),
                         "1,11,12,photo")
        self.assertEqual(b.js("document.querySelector('.edit-box .art-set input:checked').value"), "photo")
        b.js("document.querySelector('.edit-box .art-opt[data-art=\"12\"] input').click(); 1")
        b.js("document.querySelector('.edit-box .item-form button[type=submit]').click(); 1")
        b.wait("[...document.querySelectorAll('.toast-msg')].some((e) => e.textContent.includes('Saved Made Up Mage'))",
               what="the pick to be saved")
        item = self.added()
        self.assertEqual((item["own_image_id"], item["image_id"], item["picture"]), (12, 12, None))
        b.wait("(document.querySelector('.card-top .cardpic img') || {getAttribute(){}}).getAttribute('src') === '/img/small/12.jpg'",
               what="the picked artwork on the card page")
        # ... and back to "None of these: use my photo"
        b.wait("document.querySelector('.edit-box .art-set input:checked') && "
               "document.querySelector('.edit-box .art-set input:checked').value === '12'", what="the form drawn again")
        b.js("document.querySelector('.edit-box .art-opt[data-art=\"photo\"] input').click(); 1")
        b.js("document.querySelector('.edit-box .item-form button[type=submit]').click(); 1")
        b.wait("(document.querySelector('.card-top .cardpic img') || {getAttribute(){}}).getAttribute('src') === '/photo/%s'"
               % self.cut, what="the owner's photo on the card page again")
        # undo (the toast's own button does the same call) puts the artwork back
        status, _, undone = call("POST", "/api/undo", {}, OWN, port=PC_PORT, host="127.0.0.1:%d" % PC_PORT)
        self.assertEqual(status, 200)
        self.assertEqual(self.added()["own_image_id"], 12)
        self.assertFalse([e for e in b.console_errors() if "favicon" not in e])

    def test_no_chooser_for_a_card_with_one_artwork_and_a_gone_cut_out_falls_back(self):
        b = self.browser
        with db.tx(self.conn):
            item_id = self.conn.execute("SELECT item_id FROM items WHERE printing_id = ?", (self.p[2],)).fetchone()[0]
            self.conn.execute("UPDATE items SET cutout = ? WHERE item_id = ?", ("e" * 32 + ".jpg", item_id))   # not on disk
        b.goto(PC + "/#collection")
        b.wait("document.documentElement.dataset.ready === '1'", what="the page to start")
        b.wait("(() => { const i = document.querySelector('.tile[data-item=\"%d\"] .cardpic img'); return i && "
               "i.getAttribute('src') === '/img/small/2.jpg' && i.naturalWidth > 0; })()" % item_id,
               what="the artwork instead of the missing cut-out")
        b.js("document.querySelector('.tile[data-item=\"%d\"]').click(); 1" % item_id)
        b.wait("document.querySelector('.edit-box .item-form')", what="the edit form")
        self.assertEqual(b.js("document.querySelectorAll('.edit-box .art-set').length"), 0)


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

    def test_review_on_the_phone_asks_which_picture(self):
        e = self.edge
        e.cmd("Page.navigate", url="http://127.0.0.1:%d/" % PHONE_PORT)
        e.wait("document.body && document.body.dataset.ready === '1' && document.body.dataset.view === 'login'",
               what="the sign-in screen")
        e.js("document.getElementById('pin').value = '%s'; document.getElementById('login-form').requestSubmit(); 1" % self.pin)
        e.wait("document.body.dataset.view === 'scan'", what="the Scan tab after the PIN")
        e.js("document.getElementById('tab-review').click(); 1")
        e.wait("document.querySelectorAll('.arts .pick').length === 4", what="three artworks and the photo")
        text = e.js("document.getElementById('review').innerText")
        for words in ("Which picture is yours?", "None of these: use my photo",
                      "The scanner could not tell which picture is on your card, so the card shows your own photo until you pick one."):
            self.assertIn(words, text)
        self.assertEqual(e.js("[...document.querySelectorAll('.arts .pick')].map((p) => p.dataset.art).join()"), "11,1,12,photo")
        self.assertEqual(e.js("document.querySelector('.arts .pick.on').dataset.art"), "photo")
        e.wait("[...document.querySelectorAll('.arts img')].length === 4 && "
               "[...document.querySelectorAll('.arts img')].every((i) => i.complete && i.naturalWidth > 0)",
               what="the pictures to load")
        self.assertEqual(e.js("document.querySelector('.arts .pick[data-art=photo] img').getAttribute('src')"),
                         "/photo/" + self.cut)
        self.assertLessEqual(e.js("document.documentElement.scrollWidth"), e.js("window.innerWidth"))   # fits a phone
        e.js("document.querySelector('.arts').previousElementSibling.scrollIntoView(); 1")
        shot = e.cmd("Page.captureScreenshot", format="png")
        SHOTS.mkdir(parents=True, exist_ok=True)
        (SHOTS / "f5-phone-which-picture.png").write_bytes(base64.b64decode(shot["data"]))

        e.js("document.querySelector('.arts .pick[data-art=\"11\"]').click(); 1")
        e.wait("document.querySelector('.arts .pick.on').dataset.art === '11'", what="the tapped artwork")
        e.wait("!document.getElementById('confirm').disabled", what="Confirm to switch on")
        e.js("document.getElementById('confirm').click(); 1")
        e.wait("document.getElementById('review').innerText.includes('Nothing to review')", what="the card to be added")
        item = self.added()
        self.assertEqual((item["own_image_id"], item["picture"], item["cutout"], item["photo"]),
                         (11, None, self.cut, self.photo))

    def test_the_phone_default_is_the_owners_photo(self):
        e = self.edge
        e.cmd("Page.navigate", url="http://127.0.0.1:%d/" % PHONE_PORT)
        e.wait("document.body && document.body.dataset.ready === '1' && document.body.dataset.view === 'login'",
               what="the sign-in screen")
        e.js("document.getElementById('pin').value = '%s'; document.getElementById('login-form').requestSubmit(); 1" % self.pin)
        e.wait("document.body.dataset.view === 'scan'", what="the Scan tab after the PIN")
        e.js("document.getElementById('tab-review').click(); 1")
        e.wait("document.querySelectorAll('.arts .pick').length === 4", what="the picture chooser")
        e.wait("!document.getElementById('confirm').disabled", what="Confirm to switch on")
        e.js("document.getElementById('confirm').click(); 1")
        e.wait("document.getElementById('review').innerText.includes('Nothing to review')", what="the card to be added")
        item = self.added()
        self.assertEqual((item["own_image_id"], item["picture"]), (None, "/photo/" + self.cut))


if __name__ == "__main__":
    unittest.main()
