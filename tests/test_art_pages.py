"""The real PC page in headless Edge: card art behind the card page, the Value tiles, the Collection totals,
the Review match area and the empty screens (brief F8).

The real server on test port 5688, a temp data folder, made-up cards with drawn pictures (very bright ones on
purpose: the worst case for light text). The fake server of tests/web on 5689 stands in for an app started
before the switch existed. Screenshots go to the folder in YGOCOL_WEB_SHOTS (default: a folder under the
system temp folder), never the repo.

Contrast is measured, not guessed: the text of each place is made see-through, the page is photographed, and
every pixel behind every line of text is compared with that text's own colour (WCAG: 4.5 to 1 at least).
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
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_core_support as support  # noqa: E402
from test_scan_artwork_pages import CORNERS, FakePipeline, drawn_card, jpeg, photo  # noqa: E402
from web import cdp, fake_api  # noqa: E402

from ygocol import collection, db, net, paths, server, settings  # noqa: E402
from ygocol import scan as scanner  # noqa: E402
from ygocol.scan import cutout  # noqa: E402
from ygocol.scan import worker as worker_mod  # noqa: E402

PC_PORT, OLD_PORT = 5688, 5689
PC = "http://127.0.0.1:%d" % PC_PORT
SHOTS = Path(os.environ.get("YGOCOL_WEB_SHOTS") or Path(tempfile.gettempdir()) / "ygocol-web-shots")
# made-up artworks, as bright as a picture can get: white, pale yellow, pale cyan, pale pink
BRIGHT = {1: (255, 255, 255), 2: (255, 245, 170), 3: (200, 250, 255), 4: (255, 205, 230)}
NAMES = {1: "Made Up Mage", 2: "Solo Sprite", 3: "Practice Golem", 4: "Paper Dragon"}
MIN_CONTRAST = 4.5
PLACES = {"value": "#value-stats", "collection": "#col-totals-art", "card": "#card-art-top", "review": "#review-art-top"}


def bright_art(image_id) -> bytes:
    """A drawn 'artwork': a bright field with a white sun and a few shapes, the size of a real cropped one."""
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (624, 614), BRIGHT[image_id])
    d = ImageDraw.Draw(img)
    d.ellipse([200, 140, 430, 370], fill=(255, 255, 255))
    d.rectangle([40, 470, 584, 520], fill=tuple(max(0, c - 90) for c in BRIGHT[image_id]))
    d.text((290, 250), str(image_id), fill=(30, 30, 30))
    return jpeg(img)


def luminance(rgb):
    def chan(c):
        c = c / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = rgb[:3]
    return 0.2126 * chan(r) + 0.7152 * chan(g) + 0.0722 * chan(b)


def contrast(a, b):
    la, lb = luminance(a), luminance(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


# Every line of text inside the host (not the art itself): its boxes on screen and its colour.
TEXT_BOXES = """
(() => {
  const host = document.querySelector(%s);
  const out = [];
  const walk = document.createTreeWalker(host, NodeFilter.SHOW_TEXT);
  for (let n = walk.nextNode(); n; n = walk.nextNode()) {
    if (!n.textContent.trim() || n.parentElement.closest('.art-layer')) continue;
    const style = getComputedStyle(n.parentElement);
    if (style.visibility === 'hidden' || style.display === 'none') continue;
    const range = document.createRange();
    range.selectNodeContents(n);
    for (const r of range.getClientRects()) {
      if (r.width < 2 || r.height < 4 || r.top < 0 || r.left < 0 || r.bottom > innerHeight || r.right > innerWidth) continue;
      out.push({ text: n.textContent.trim().slice(0, 40), color: style.color, x: r.left, y: r.top, w: r.width, h: r.height });
    }
  }
  return JSON.stringify(out);
})()
"""
HIDE_TEXT = """
(() => {
  // the page's own rules allow no <style> element: a constructed sheet is fine
  const s = new CSSStyleSheet();
  s.replaceSync('%s, %s * { color: transparent !important; -webkit-text-fill-color: transparent !important; ' +
    'text-shadow: none !important; caret-color: transparent !important; }');
  window.__hideText = s;
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, s];
  return 1;
})()
"""
SHOW_TEXT = "document.adoptedStyleSheets = document.adoptedStyleSheets.filter((x) => x !== window.__hideText); 1"


def pixels(img):
    raw = img.tobytes()
    return [tuple(raw[i:i + 3]) for i in range(0, len(raw), 3)]


def parse_colour(text):
    nums = text[text.index("(") + 1:text.index(")")].replace("/", ",").split(",")
    return tuple(int(round(float(v))) for v in nums[:3])


class ArtPages(unittest.TestCase):
    """Card 1 waits in Review (best match, artwork 1). Cards 2 ($90), 3 ($5) and 4 (no price) are owned."""

    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="ygocol-art-pages-")
        paths.set_data_dir(self.folder)
        self.offline = mock.patch.object(net, "OFFLINE", True)
        self.offline.start()
        worker_mod.quiet = True
        worker_mod.set_worker(worker_mod.ScanWorker(factory=FakePipeline))
        scanner.force_off(None)
        scanner.force_on(True)
        self.pc = support.start(lambda: server.make_server(PC_PORT, self.folder))
        self.conn = db.connect()
        now = db.now_iso()
        with db.tx(self.conn):
            self.conn.execute("INSERT INTO sets (set_name, set_prefix, tcg_date, num_cards) VALUES ('Test Set', 'TEST', "
                              "'2026-01-01', 10)")
            self.p = {}
            for card_id, name in NAMES.items():
                self.conn.execute("INSERT INTO cards (card_id, name, type, kind, frame, updated_at) VALUES (?, ?, "
                                  "'Effect Monster', 'Monster', 'effect', ?)", (card_id, name, now))
                self.conn.execute("INSERT INTO artworks (image_id, card_id, has_small, has_cropped) VALUES (?, ?, 1, 1)",
                                  (card_id, card_id))
                self.p[card_id] = self.conn.execute(
                    "INSERT INTO printings (card_id, set_code, set_name, rarity, region, source) VALUES (?, ?, 'Test Set', "
                    "'Ultra Rare', 'EN', 'manual')", (card_id, "TEST-EN00%d" % card_id)).lastrowid
                self.conn.execute("INSERT INTO printing_editions (printing_id, edition) VALUES (?, '1st Edition')",
                                  (self.p[card_id],))
        for image_id in NAMES:
            (paths.img_dir("small") / ("%d.jpg" % image_id)).write_bytes(jpeg(drawn_card(BRIGHT[image_id], image_id)))
            (paths.img_dir("cropped") / ("%d.jpg" % image_id)).write_bytes(bright_art(image_id))
        self.items = {}
        for card_id, est in ((2, 9000), (3, 500), (4, None)):
            self.items[card_id] = collection.add_item(self.conn, {"printing_id": self.p[card_id], "edition": "1st Edition",
                                                                  "paid_total_cents": 1000})["item"]["item_id"]
            if est is not None:
                support.price(self.conn, self.items[card_id], est)
        self.photo = cutout.store(photo(), paths.photos_dir())
        result = {
            "photo": self.photo, "message": None, "took_ms": 900,
            "quality": {"ok": True, "sharpness": 1.0, "brightness": 1.0, "glare": 0.0, "tips": []},
            "cards": [{
                "corners": CORNERS, "passcode": None, "printing_ids": [self.p[1]], "rarity_hints": [],
                "candidates": [{"card_id": 1, "image_id": 1, "name": NAMES[1], "score": 0.9},
                               {"card_id": 3, "image_id": 3, "name": NAMES[3], "score": 0.3}],
                "set_code": {"text": "TEST-EN001", "raw": "TEST-EN001", "confident": True},
                "edition": {"value": "1st Edition", "confident": True},
                "best": {"card_id": 1, "printing_id": self.p[1], "confident": True, "why": "set code and printed name agree",
                         "image_id": 1, "art_sure": True},
                "artworks": [1],
                "quality": {"ok": True, "sharpness": 1.0, "brightness": 1.0, "glare": 0.0, "tips": []},
            }]}
        cutout.for_scan(result, paths.photos_dir() / self.photo, paths.photos_dir())
        with db.tx(self.conn):
            self.conn.execute("INSERT INTO scans (batch_id, source, photo, status, result_json, created_at, updated_at) "
                              "VALUES ('b', 'phone', ?, 'ready', ?, ?, ?)", (self.photo, json.dumps(result), now, now))
        self.browser = None
        if cdp.find_edge():
            self.browser = cdp.Browser(1400, 900)

    def tearDown(self):
        if self.browser:
            self.browser.close()
        self.conn.close()
        self.pc.close()
        worker_mod.set_worker(None)
        scanner.force_off(None)
        scanner.force_on(False)
        self.offline.stop()
        paths.set_data_dir(None)
        shutil.rmtree(self.folder, ignore_errors=True)

    # -- helpers ------------------------------------------------------------------------------------------
    def need_edge(self):
        if not self.browser:
            self.skipTest("Microsoft Edge is not installed")

    def switch(self, on):
        settings.update(self.conn, {"card_art_background": on})

    def open(self, place):
        """Go to one of the four places; returns the selector of its art host."""
        b = self.browser
        tab = "collection" if place == "card" else place
        b.goto("about:blank")                          # a real load each time: the settings are read again
        b.wait("location.href === 'about:blank'", what="a blank page")
        b.goto(PC + "/#" + tab)
        b.wait("document.documentElement.dataset.ready === '1'", what="the page to start")
        if place == "value":
            b.wait("document.querySelector('#value-stats')", what="the value tiles")
        elif place == "collection":
            b.wait("document.querySelectorAll('#col-results .tile').length === 3 && "
                   "document.querySelector('#col-totals .total')", what="the collection and its totals")
        elif place == "card":
            b.wait("document.querySelectorAll('#col-results .tile').length === 3", what="the collection")
            b.js("document.querySelector('.tile[data-item=\"%d\"]').click(); 1" % self.items[2])
            b.wait("document.querySelector('#card-art-top .facts')", what="the card page")
        elif place == "review":
            b.wait("document.querySelector('#review-art-top .cands')", what="the match area")
        return PLACES[place]

    def art_shown(self, host, what):
        self.browser.wait("(() => { const h = document.querySelector(%s); if (!h || !h.classList.contains('has-art')) "
                          "return false; const imgs = [...h.querySelectorAll(':scope > .art-layer img')]; "
                          "return imgs.length > 0 && imgs.every((i) => i.complete && i.naturalWidth > 0); })()"
                          % json.dumps(host), timeout=15, what=what)

    def srcs(self, host):
        return self.browser.js("[...document.querySelectorAll(%s + ' > .art-layer img')].map((i) => i.getAttribute('src'))"
                               % json.dumps(host))

    def no_art(self, what):
        self.browser.pump(1.2)                         # time for anything that was going to load
        self.assertEqual(self.browser.js("document.querySelectorAll('.art-layer, .has-art').length"), 0, what)

    def art_requests(self):
        return [u for u in self.browser.requests() if "/api/art/" in u or "/img/art/" in u]

    def measure(self, host, name):
        """The lowest contrast of any text in the host over what is really behind it. Screenshot kept as name."""
        b = self.browser
        b.pump(1.0)                                    # fades done (0.6 s)
        b.screenshot(SHOTS / (name + ".png"))
        boxes = json.loads(b.js(TEXT_BOXES % json.dumps(host)))
        self.assertTrue(boxes, "no text found in " + host)
        b.js(HIDE_TEXT % (host, host))
        b.js("new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => done(1))))")
        b.pump(0.2)
        self.assertEqual(b.js("getComputedStyle(document.querySelector(%s)).color" % json.dumps(host)), "rgba(0, 0, 0, 0)")
        from PIL import Image
        data = b.call("Page.captureScreenshot", {"format": "png"})["data"]
        b.js(SHOW_TEXT)
        bare = Image.open(io.BytesIO(base64.b64decode(data))).convert("RGB")
        worst, where = 99.0, None
        for box in boxes:
            colour = parse_colour(box["color"])
            left, top = int(box["x"]) + 1, int(box["y"]) + 1
            right, bottom = int(box["x"] + box["w"]) - 1, int(box["y"] + box["h"]) - 1
            if right <= left or bottom <= top:
                continue
            crop = bare.crop((left, top, right, bottom))
            lows = min(pixels(crop), key=luminance)
            highs = max(pixels(crop), key=luminance)
            here = min(contrast(colour, lows), contrast(colour, highs))
            if here < worst:
                worst, where = here, (box["text"], box["color"], highs)
        rect = b.js("JSON.stringify(document.querySelector(%s).getBoundingClientRect())" % json.dumps(host))
        r = json.loads(rect)
        area = bare.crop((max(0, int(r["left"]) - 8), max(0, int(r["top"]) - 8), int(r["right"]) + 8,
                          min(bare.size[1], int(r["bottom"]) + 8)))
        brightest = max(luminance(p) for p in pixels(area))
        return worst, where, brightest

    # -- tests ----------------------------------------------------------------------------------------------
    def test_art_in_the_four_places_and_the_text_over_it_stays_readable(self):
        self.need_edge()
        found = {}
        for place in ("value", "collection", "card", "review"):
            host = self.open(place)
            self.art_shown(host, "the art behind " + place)
            worst, where, brightest = self.measure(host, "f8-art-" + place)
            found[place] = round(worst, 2)
            self.assertGreaterEqual(worst, MIN_CONTRAST, "%s: %r" % (place, where))
            self.assertGreater(brightest, 0.03, place + ": the art does not really show")      # it is there, not black
            if place in ("value", "collection"):
                # the owner's cards, most valuable first; the card in Review is not owned yet
                self.assertEqual(self.srcs(host), ["/img/art/2-320.jpg", "/img/art/3-320.jpg", "/img/art/4-320.jpg"])
            elif place == "card":
                self.assertEqual(self.srcs(host), ["/img/art/2-320.jpg"])                       # the card's own art
            else:
                self.assertEqual(self.srcs(host), ["/img/art/1-320.jpg"])                       # the best match's
            self.assertEqual(self.browser.js("document.querySelector(%s + ' > .art-layer').getAttribute('aria-hidden')"
                                             % json.dumps(host)), "true")
        print("\n  contrast over art (lowest of any text):", found, file=sys.stderr)
        self.assertFalse([e for e in self.browser.console_errors() if "favicon" not in e])

    def test_nothing_moves_when_the_art_comes_and_nothing_shows_with_the_switch_off(self):
        self.need_edge()
        b = self.browser
        spots = {"value": "#value-stats .stat", "collection": "#col-totals .total, #col-results .tile",
                 "card": "#card-panel .card-head, #card-panel .facts dt, #card-panel .est-box",
                 "review": "#review-art-top .cand, #review-form, .review-side .review-manual"}
        where = "JSON.stringify([...document.querySelectorAll(%s)].map((e) => { const r = e.getBoundingClientRect(); " \
                "return [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)]; }))"
        with_art = {}
        for place, sel in spots.items():
            host = self.open(place)
            self.art_shown(host, "the art behind " + place)
            if place == "review":
                b.wait("document.querySelector('#review-form button[type=submit]')", what="the confirm form")
            b.pump(0.3)
            with_art[place] = b.js(where % json.dumps(sel))
        self.switch(False)
        b.events.clear()
        for place, sel in spots.items():
            self.open(place)
            if place == "review":
                b.wait("document.querySelector('#review-form button[type=submit]')", what="the confirm form")
            self.no_art(place + " with the switch off")
            self.assertEqual(b.js(where % json.dumps(sel)), with_art[place], place + ": something moved")
        self.assertEqual(self.art_requests(), [])          # off: the page does not even ask

    def test_no_pictures_on_disk_looks_as_before(self):
        self.need_edge()
        shutil.rmtree(paths.img_dir("cropped"))
        for place in ("value", "collection", "card", "review"):
            self.open(place)
            self.no_art(place + " without pictures")
        self.assertFalse([e for e in self.browser.console_errors() if "favicon" not in e and "404" not in e])

    def test_the_empty_screens_get_a_row_of_art_from_the_card_list(self):
        self.need_edge()
        b = self.browser
        with db.tx(self.conn):
            self.conn.execute("UPDATE items SET status = 'deleted'")
            self.conn.execute("UPDATE scans SET status = 'discarded'")
        b.goto(PC + "/#collection")
        b.wait("document.documentElement.dataset.ready === '1'", what="the page to start")
        b.wait("document.querySelector('#col-results .art-empty')", what="the empty collection")
        self.art_shown("#col-results .art-empty", "the collage under No cards yet")
        self.assertIn("No cards yet.", b.js("document.querySelector('#col-results').innerText"))
        self.assertEqual(b.js("document.querySelectorAll('#col-results .art-empty .art-layer img').length"), 14)
        self.assertTrue(all(u.endswith("-160.jpg") for u in self.srcs("#col-results .art-empty")))
        worst, where, _ = self.measure("#col-results .art-empty", "f8-art-empty-collection")
        self.assertGreaterEqual(worst, MIN_CONTRAST, repr(where))
        # the totals row (Cards 0) keeps its band: art from the card list, as the collection is empty
        self.art_shown("#col-totals-art", "the band behind the totals")
        b.goto(PC + "/#review")
        b.wait("document.documentElement.dataset.ready === '1'", what="the page to start")
        b.wait("document.querySelector('#tab-review .art-empty')", what="the empty Review")
        self.art_shown("#tab-review .art-empty", "the collage under Nothing to review")
        self.assertIn("Nothing to review.", b.js("document.querySelector('#tab-review .art-empty').innerText"))
        worst, where, _ = self.measure("#tab-review .art-empty", "f8-art-empty-review")
        self.assertGreaterEqual(worst, MIN_CONTRAST, repr(where))

    def test_reduced_motion_means_no_drift_and_no_fades(self):
        self.need_edge()
        b = self.browser
        style = "(() => { const i = document.querySelector(%s + ' > .art-layer img'); const s = getComputedStyle(i); " \
                "return s.animationName + '|' + s.transitionDuration; })()"
        host = self.open("value")
        self.art_shown(host, "the band")
        self.assertEqual(b.js(style % json.dumps(host)), "art-pan|0.6s")
        b.call("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-reduced-motion", "value": "reduce"}]})
        for place in ("value", "card"):
            host = self.open(place)
            self.art_shown(host, "the art with less motion")
            self.assertEqual(b.js(style % json.dumps(host)), "none|0s", place)

    def test_the_switch_in_settings(self):
        self.need_edge()
        b = self.browser
        host = self.open("value")
        self.art_shown(host, "the band")
        b.goto(PC + "/#settings")
        b.wait("document.querySelector('#settings-form [name=card_art_background]')", what="the switch")
        box = "document.querySelector('#settings-form [name=card_art_background]')"
        self.assertTrue(b.js(box + ".checked"))
        self.assertEqual(b.js(box + ".closest('label').innerText.trim()"), "Card art in the background")
        b.js(box + ".click(); 1")
        b.js("document.querySelector('#settings-form [type=submit]').click(); 1")
        b.wait("[...document.querySelectorAll('.toast-msg')].some((e) => e.textContent.includes('Settings saved'))",
               what="the settings to be saved")
        self.assertIs(settings.get(self.conn)["card_art_background"], False)
        b.js("document.querySelector('.tab[data-tab=value]').click(); 1")
        b.wait("location.hash === '#value' && document.querySelector('#value-stats')", what="the Value tab")
        self.no_art("the Value tab after the switch was turned off")


@unittest.skipUnless(cdp.find_edge(), "Microsoft Edge is not installed")
class OlderApp(unittest.TestCase):
    """The page files are served from disk, so the owner's running app can be older than the page: an app that
    does not know the switch gets no requests for art and the page looks as before."""

    def test_an_app_without_the_switch(self):
        fake = fake_api.make_server(OLD_PORT)
        threading.Thread(target=fake.serve_forever, daemon=True).start()
        b = cdp.Browser(1400, 900)
        try:
            base = "http://127.0.0.1:%d" % OLD_PORT
            for tab, ready in (("collection", "#col-results .tile, #col-results .note"), ("value", "#value-stats"),
                               ("review", ".review, .note")):
                b.goto(base + "/#" + tab)
                b.wait("document.documentElement.dataset.ready === '1' && document.querySelector(%s)" % json.dumps(ready),
                       what=tab)
                b.pump(0.8)
                self.assertEqual(b.js("document.querySelectorAll('.art-layer, .has-art').length"), 0, tab)
            b.goto(base + "/#settings")
            b.wait("document.querySelector('#settings-form')", what="the settings form")
            self.assertIsNone(b.js("document.querySelector('[name=card_art_background]')"))
            self.assertEqual([u for u in b.requests() if "/art/" in u], [])
            self.assertFalse([e for e in b.console_errors() if "favicon" not in e])
        finally:
            b.close()
            fake.shutdown()
            fake.server_close()


if __name__ == "__main__":
    unittest.main()
