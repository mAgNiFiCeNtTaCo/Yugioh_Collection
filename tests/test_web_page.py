"""The PC web page, driven in headless Edge against the fake API (station B5, port 5686).

Run:  .venv\\Scripts\\python.exe -m unittest discover -s tests -p "test_web_*.py"
Screenshots go to the folder in YGOCOL_WEB_SHOTS (default: a folder under the system temp folder), never the repo.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from web import cdp, fake_api  # noqa: E402

PORT = 5686
BASE = "http://127.0.0.1:%d" % PORT
SHOTS = Path(os.environ.get("YGOCOL_WEB_SHOTS") or Path(tempfile.gettempdir()) / "ygocol-web-shots")

server = None
browser = None


def setUpModule():
    global server, browser
    if not cdp.find_edge():
        raise unittest.SkipTest("Microsoft Edge is not installed")
    server = fake_api.make_server(PORT)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    browser = cdp.Browser(1400, 900, extra_args=("--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"))


def tearDownModule():
    if browser:
        browser.close()
    if server:
        server.shutdown()
        server.server_close()


def http(method, path, body=None):
    req = urllib.request.Request(BASE + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as res:
        return json.loads(res.read() or b"null")


def log():
    return http("GET", "/__log")["log"]


class PageTest(unittest.TestCase):
    def setUp(self):
        http("POST", "/__reset")
        browser.resize(1400, 900)
        browser.events.clear()

    def open(self, tab="collection", prepare=None):
        browser.goto(BASE + "/css/app.css")                           # same origin, so its saved choices can be cleared
        browser.wait("location.pathname === '/css/app.css'")
        browser.js("try { localStorage.clear() } catch (e) {}")
        if prepare:
            prepare()
        browser.goto(BASE + "/#" + tab)
        browser.wait("document.documentElement.dataset.ready === '1'", what="the page to start")

    def text(self, selector):
        return browser.js("(document.querySelector(%s) || {}).textContent || ''" % json.dumps(selector))

    def count(self, selector):
        return browser.js("document.querySelectorAll(%s).length" % json.dumps(selector))

    def click(self, selector):
        ok = browser.js("(() => { const e = document.querySelector(%s); if (!e) return false; e.click(); return true; })()" % json.dumps(selector))
        self.assertTrue(ok, "nothing to click at " + selector)

    def set_value(self, selector, value, event="change"):
        browser.js("(() => { const e = document.querySelector(%s); e.value = %s; e.dispatchEvent(new Event(%s, {bubbles: true})); })()"
                   % (json.dumps(selector), json.dumps(value), json.dumps(event)))

    def toast(self, part):
        return browser.wait("Array.from(document.querySelectorAll('.toast-msg')).map(e => e.textContent).find(t => t.includes(%s))" % json.dumps(part),
                            what="a toast saying " + part)

    def rows_total(self):
        m = re.search(r"([\d,]+) rows?", browser.wait("document.querySelector('#col-pager .pager-text') && document.querySelector('#col-pager .pager-text').textContent"))
        return int(m.group(1).replace(",", ""))

    def shot(self, name):
        browser.pump(0.3)
        browser.screenshot(SHOTS / (name + ".png"))

    # ------------------------------------------------------------------ collection

    def test_collection_loads_and_pages(self):
        self.open()
        browser.wait("document.querySelectorAll('#col-results .tile').length === 60", what="60 tiles on page 1")
        self.assertIn("Page 1 of 3", self.text("#col-pager .pager-text"))
        totals = self.text("#col-totals")
        self.assertIn("$", totals)
        self.assertIn("No price data", totals)
        self.assertGreater(self.count(".cardpic img"), 0)            # pictures that are on disk
        browser.wait("document.querySelectorAll('.cardpic-drawn').length > 0", what="drawn placeholders for missing pictures")
        self.shot("collection-grid")
        self.click("#col-pager [data-page=next]")
        browser.wait("document.querySelector('#col-pager .pager-text').textContent.includes('Page 2 of 3')")
        self.assertTrue(any("/api/items?" in l and "page=2" in l for l in log()))
        self.click("[data-layout=list]")
        browser.wait("document.querySelectorAll('#col-results tr.row').length === 60")
        self.shot("collection-list")

    def test_filter_and_search_change_the_request(self):
        self.open()
        browser.wait("document.querySelectorAll('#col-results .tile').length === 60")
        self.assertFalse(any("rarity=" in l for l in log()))
        self.click("#col-filter-btn")
        self.set_value("[name=f_rarity]", "Secret Rare")
        browser.wait("document.querySelectorAll('#col-results .tile').length > 0 && Array.from(document.querySelectorAll('.tile-rarity')).every(e => e.textContent === 'Secret Rare')")
        self.assertTrue(any("rarity=Secret%20Rare" in l for l in log()))
        self.set_value("[name=f_min_value]", "12.50")
        browser.wait("true")
        self.set_value("#col-search", "dragon", "input")
        browser.wait("!document.querySelector('#col-results').classList.contains('is-loading') && Array.from(document.querySelectorAll('.tile-name')).every(e => /dragon/i.test(e.textContent))")
        browser.pump(0.5)
        last = [l for l in log() if l.startswith("GET /api/items?")][-1]
        self.assertIn("q=dragon", last)
        self.assertIn("min_value=1250", last)                        # dollars typed, whole cents sent
        self.assertIn("rarity=Secret%20Rare", last)
        self.click("[data-view=duplicates]")
        browser.wait("document.querySelectorAll('.dupe').length >= 1", what="the duplicates view")
        self.click(".dupe .btn-primary")
        self.toast("Merged")
        self.assertEqual(self.count(".toast-undo"), 1)
        self.set_value("#col-search", "", "input")
        browser.js("Array.from(document.querySelectorAll('#filters button')).find(b => b.textContent === 'Clear filters').click()")
        self.click("[data-view=deleted]")
        browser.wait("Array.from(document.querySelectorAll('#col-results button')).some(b => b.textContent === 'Restore')", what="a Restore button in Deleted")
        self.assertTrue(any("status=deleted" in l for l in log()))

    def test_undo_toast_after_delete(self):
        self.open()
        before = self.rows_total()
        browser.wait("document.querySelectorAll('#col-results .tile').length === 60")
        self.click("#col-results .tile")
        browser.wait("document.querySelector('#card-delete')", what="the card panel")
        self.shot("card-panel")
        self.click("#card-delete")
        browser.wait("document.querySelector('.modal .btn-danger')", what="the in-page confirm")
        self.click(".modal .btn-danger")
        self.toast("Deleted")
        browser.wait("document.querySelector('#card-panel').hidden")
        browser.wait("document.querySelector('#col-pager .pager-text').textContent.includes('%d row')" % (before - 1), what="one row fewer")
        self.click(".toast-undo")
        self.toast("Undone")
        browser.wait("document.querySelector('#col-pager .pager-text').textContent.includes('%d row')" % before, what="the row back")
        self.assertTrue(any(l == "POST /api/undo" for l in log()))

    def test_select_several_move_and_delete(self):
        self.open()
        browser.wait("document.querySelectorAll('#col-results .tile').length === 60")
        before = self.rows_total()
        browser.js("Array.from(document.querySelectorAll('#col-results .sel')).slice(0, 3).forEach(b => b.click())")
        browser.wait("document.querySelector('.bulk') && !document.querySelector('.bulk').hidden && document.querySelector('.bulk strong').textContent.startsWith('3 rows')")
        self.click("#bulk-move")
        self.toast("Moved 3 rows")
        browser.wait("document.querySelectorAll('#col-results .tile').length === 60")
        browser.js("Array.from(document.querySelectorAll('#col-results .sel')).slice(0, 2).forEach(b => b.click())")
        self.click("#bulk-delete")
        browser.wait("document.querySelector('.modal .btn-danger')")
        browser.key("Escape")                                         # Esc closes the dialog and nothing is deleted
        browser.wait("!document.querySelector('.modal')")
        self.assertEqual(self.rows_total(), before)
        self.click("#bulk-delete")
        browser.wait("document.querySelector('.modal .btn-danger')")
        browser.key("Enter")                                          # Enter confirms
        self.toast("Deleted 2 rows")
        browser.wait("document.querySelector('#col-pager .pager-text').textContent.includes('%d row')" % (before - 2))

    def test_no_price_data_is_words_never_zero(self):
        self.open()
        browser.wait("document.querySelectorAll('#col-results .tile').length === 60")
        values = browser.js("Array.from(document.querySelectorAll('.tile-value .v-each')).map(e => e.textContent)")
        self.assertTrue(any(v.startswith("$") for v in values), "the check must see real prices first")
        self.assertIn("no price data", values)
        whole = browser.js("document.querySelector('#tab-collection').textContent")
        self.assertNotRegex(whole, r"\$0\.00(?!\d)")
        browser.js("Array.from(document.querySelectorAll('.tile')).find(t => t.querySelector('.v-each').textContent === 'no price data').click()")
        sentence = browser.wait("document.querySelector('#est-sentence') && document.querySelector('#est-sentence').textContent")
        self.assertIn("no price data", sentence)
        self.assertNotIn("$0", sentence)
        self.assertNotIn("$0", self.text("#card-panel .est-box"))
        self.assertIn("no price data", self.text("#card-panel .facts"))
        browser.key("Escape")                                         # Esc closes the card panel
        browser.wait("document.querySelector('#card-panel').hidden")

    def test_card_page_estimate_sources_and_actions(self):
        self.open()
        browser.wait("document.querySelectorAll('#col-results .tile').length === 60")
        browser.js("Array.from(document.querySelectorAll('.tile')).find(t => t.querySelector('.v-each').textContent.startsWith('$')).click()")
        sentence = browser.wait("document.querySelector('#est-sentence') && document.querySelector('#est-sentence').textContent")
        self.assertRegex(sentence, r"estimated \$[\d,]+\.\d\d \(range \$[\d,]+\.\d\d to \$[\d,]+\.\d\d, confidence: (high|medium|low)\)")
        self.assertIn("TCGplayer market $", sentence)
        table = self.text(".sources-table")
        self.assertIn("Not used: asking price", table)
        self.assertIn("EUR", table)                                   # original currency and rate date shown
        self.assertIn("rate of 2026-11-20", table)
        self.assertIn("Old price", table)                             # stale mark
        self.assertIn("Condition factor", self.text("#card-panel"))
        browser.wait("document.querySelector('#card-panel .chart-svg polyline')", what="the price chart")
        href = browser.js("Array.from(document.querySelectorAll('#card-panel a')).find(a => a.textContent.includes('eBay')).href")
        self.assertTrue(href.startswith("https://www.ebay.com/sch/i.html?_nkw="))
        self.assertIn("LH_Sold=1", href)
        pc = browser.js("document.querySelector('#pricecharting-link').href")
        self.assertTrue(pc.startswith("https://www.pricecharting.com/search-products?type=prices&q="))
        self.assertEqual(browser.js("document.querySelector('#pricecharting-link').target"), "_blank")
        tcg = browser.js("document.querySelector('#tcgplayer-link') && document.querySelector('#tcgplayer-link').href")
        self.assertRegex(tcg or "", r"^https://www\.tcgplayer\.com/product/\d+$")      # the exact product, opened in the browser
        # add a price you saw
        self.click("#card-add-price")
        browser.wait("document.querySelector('.modal [name=obs_amount]')")
        self.set_value(".modal [name=obs_amount]", "12.34", "input")
        self.click(".modal .btn-primary")
        self.toast("Price saved")
        self.assertTrue(any(l == "POST /api/prices/manual" for l in log()))
        browser.wait("document.querySelector('.sources-table') && document.querySelector('.sources-table').textContent.includes('eBay sold (typed in by you)')")
        # edit: quantity 0 is refused in plain words
        browser.wait("document.querySelector('#card-panel .item-form [name=quantity]')")
        self.set_value("#card-panel .item-form [name=quantity]", "0", "input")
        self.click("#card-panel .item-form [type=submit]")
        browser.wait("(document.querySelector('#card-panel .item-form .form-error') || {}).textContent === 'Quantity must be 1 or more. To remove this card, use Delete.'")
        self.set_value("#card-panel .item-form [name=quantity]", "4", "input")
        self.click("#card-panel .item-form [type=submit]")
        self.toast("Saved")
        # mark as sold
        browser.wait("document.querySelector('#card-sell')")
        self.click("#card-sell")
        browser.wait("document.querySelector('.modal [name=sell_total]')")
        self.set_value(".modal [name=sell_total]", "20", "input")
        self.click(".modal .btn-primary")
        self.toast("as sold")
        self.assertTrue(any(re.fullmatch(r"POST /api/items/\d+/sell", l) for l in log()))

    # ------------------------------------------------------------------ add

    def test_add_by_manual_search_end_to_end(self):
        self.open("add")
        owned = http("GET", "/api/items?page_size=1")["total"]
        browser.wait("document.querySelector('#tab-add .search-input')")
        browser.js("document.querySelector('#tab-add .search-input').focus()")
        browser.type("dragon")
        browser.wait("document.querySelectorAll('#tab-add .card-pick').length === 1", what="the card in the results")
        self.click("#tab-add .card-pick")
        browser.wait("document.querySelectorAll('#tab-add .pick-row').length === 2", what="the card's set codes")
        self.click("#tab-add .pick-row[data-code='TST1-EN001']")
        browser.wait("document.querySelectorAll('#confirm .rar-opt').length === 7", what="only the 7 rarities of that set code")
        self.assertEqual(self.count("#confirm .rar-opt .sw"), 7)      # a drawn swatch each
        self.assertEqual(self.count("#confirm .rar-opt .guide-link"), 7)
        self.assertIn("diagonal", self.text("#confirm .rar-opt:nth-child(3) .rar-how"))
        editions = browser.js("Array.from(document.querySelector('#confirm [name=edition]').options).map(o => o.value)")
        self.assertEqual(editions, ["1st Edition", "Unlimited", "Unknown"])   # only the printing's editions, plus Unknown
        self.shot("add-confirm")
        browser.js("document.querySelector('#confirm [name=quantity]').focus()")
        browser.key("Enter")                                          # no rarity picked yet
        browser.wait("(document.querySelector('#confirm .form-error') || {}).textContent === 'Pick the rarity first.'")
        browser.js("Array.from(document.querySelectorAll('#confirm .rar-opt')).find(o => o.querySelector('.rar-name').textContent === 'Secret Rare').querySelector('input').click()")
        self.set_value("#confirm [name=quantity]", "2", "input")
        self.set_value("#confirm [name=paid]", "3.50", "input")
        browser.js("document.querySelector('#confirm [name=quantity]').focus()")
        browser.key("Enter")                                          # Enter confirms
        self.toast("Added Test Dragon of Dawn")
        self.assertEqual(self.count(".toast-undo"), 1)
        browser.wait("document.querySelector('#confirm').hidden")
        self.assertEqual(http("GET", "/api/items?page_size=1")["total"], owned + 1)
        new = http("GET", "/api/items?sort=added&dir=desc&page_size=1")["items"][0]
        self.assertEqual((new["rarity"], new["quantity"], new["paid_total_cents"]), ("Secret Rare", 2, 700))   # 3.50 per copy x 2

    def test_which_version_choice_and_the_mark_on_the_grid(self):
        self.open("add")
        browser.wait("document.querySelector('#tab-add .search-input')")
        browser.js("document.querySelector('#tab-add .search-input').focus()")
        browser.type("dragon")
        browser.wait("document.querySelectorAll('#tab-add .card-pick').length === 1", what="the card in the results")
        self.click("#tab-add .card-pick")
        browser.wait("document.querySelectorAll('#tab-add .pick-row').length === 2", what="the card's set codes")
        self.click("#tab-add .pick-row[data-code='TST1-EN001']")
        browser.wait("document.querySelectorAll('#confirm .rar-opt').length === 7")
        self.assertTrue(browser.js("document.querySelector('#confirm .ver-set').hidden"))     # no rarity yet
        pick = "Array.from(document.querySelectorAll('#confirm .rar-opt')).find(o => o.querySelector('.rar-name').textContent === %s).querySelector('input').click()"
        browser.js(pick % json.dumps("Ultra Rare"))
        self.assertTrue(browser.js("document.querySelector('#confirm .ver-set').hidden"))     # one product: no question
        browser.js(pick % json.dumps("Secret Rare"))
        browser.wait("document.querySelectorAll('#confirm .ver-opt').length === 3", what="two versions and Not sure yet")
        self.assertEqual(self.text("#confirm .ver-set legend"), "Which version is yours?")
        sides = browser.js("Array.from(document.querySelectorAll('#confirm .ver-side')).map(e => e.textContent)")
        self.assertIn("Test Set One (25th Anniversary Edition)", sides[0])
        self.assertIn("$5.00", sides[0])
        self.assertIn("Test Set One (Worldwide English)", sides[1])
        self.assertIn("$80.00", sides[1])
        self.shot("add-which-version")
        browser.js("document.querySelectorAll('#confirm .ver-opt input')[1].click()")
        browser.js("document.querySelector('#confirm [name=quantity]').focus()")
        browser.key("Enter")
        self.toast("Added Test Dragon of Dawn")
        new = http("GET", "/api/items?sort=added&dir=desc&page_size=1")["items"][0]
        self.assertEqual((new["rarity"], new["tcg_product_id"] - new["printing_id"], new["product_pick_open"]),
                         ("Secret Rare", 60000, False))
        # the same card added without a pick keeps a mark on the collection screen
        made = http("POST", "/api/items", {"printing_id": new["printing_id"], "edition": "1st Edition"})
        self.assertFalse(made["merged"])
        self.assertTrue(made["item"]["product_pick_open"])
        self.open("collection")
        browser.wait("document.querySelectorAll('#col-results .tile').length === 60")
        self.set_value("#col-search", "TST1-EN001", "input")
        browser.wait("document.querySelectorAll('#col-results .badge-version').length >= 1", what="the Which version? mark")
        self.assertEqual(self.text("#col-results .badge-version"), "Which version?")

    def test_add_set_code_search_manual_entry_and_link_banner(self):
        self.open("add")
        browser.wait("document.querySelector('#manual-banner') && !document.querySelector('#manual-banner').hidden", what="the link banner")
        self.assertIn("Brand New Card", self.text("#manual-banner"))
        self.click("#manual-banner .btn-primary")
        self.toast("Linked Brand New Card")
        browser.wait("document.querySelector('#manual-banner').hidden")
        browser.js("document.querySelector('#tab-add .search-input').focus()")
        browser.type("TST1-ENOO2")                                    # look-alike letters O for 0
        browser.wait("document.querySelectorAll('#tab-add .pick-row').length === 1", what="the printing by set code")
        self.click("#tab-add .manual-wrap .linklike")
        browser.wait("document.querySelector('[name=manual_name]')")
        self.set_value("[name=manual_name]", "Card From A New Set", "input")
        self.set_value("[name=manual_code]", "NEW1-EN001", "input")
        self.click(".manual-form [type=submit]")
        browser.wait("document.querySelector('#confirm-title') && document.querySelector('#confirm-title').textContent === 'Card From A New Set'")
        # a Japanese code the list does not have: Nothing found offers the entry, with the code in Set code
        browser.js("document.querySelector('#tab-add .search-input').value = ''; document.querySelector('#tab-add .search-input').focus()")
        browser.type("YAC1-JP001")
        browser.wait("!!document.querySelector('#search-make-manual')", what="the temporary entry offer")
        self.assertIn("only has English printings", self.text("#tab-add .ref-search"))
        self.click("#search-make-manual")
        browser.wait("document.querySelector('[name=manual_code]') && document.querySelector('[name=manual_code]').value === 'YAC1-JP001'", what="the code in Set code")
        self.assertEqual(browser.js("document.querySelector('[name=manual_name]').value"), "")
        self.click("#confirm [type=submit]")
        self.toast("Added Card From A New Set")

    def test_add_photo_upload_and_camera(self):
        self.open("add")
        browser.wait("document.querySelector('#photo-picker')")
        browser.js("""(() => { const dt = new DataTransfer(); dt.items.add(new File([new Uint8Array([1, 2, 3])], 'card.jpg', {type: 'image/jpeg'}));
            const i = document.querySelector('#photo-picker'); i.files = dt.files; i.dispatchEvent(new Event('change', {bubbles: true})); })()""")
        browser.wait("document.querySelector('#go-review') && !document.querySelector('#go-review').hidden", what="the Review button after the photo was read")
        self.assertIn("Ready to review", self.text("#upload-list"))
        self.assertTrue(any(l == "POST /api/scan" for l in log()))
        self.click("#cam-start")
        try:
            browser.wait("document.querySelector('#cam-video').videoWidth > 0", timeout=8, what="the fake camera picture")
        except AssertionError:
            self.skipTest("this Edge build gives no fake camera when headless")
        self.click("#cam-shot")
        browser.wait("document.querySelectorAll('#upload-list .up-line').length === 2", what="the camera photo in the list")
        self.assertEqual(sum(1 for l in log() if l == "POST /api/scan"), 2)

    # ------------------------------------------------------------------ review

    def test_review_batch_with_the_keyboard(self):
        self.open("review")
        browser.wait("(document.querySelector('#review-pos') || {}).textContent === 'Card 1 of 4'", what="the review queue")
        browser.wait("document.querySelector('.photo-outline polygon.outline-on')", what="the found card outlined on the photo")
        self.assertIn("TST1-EN001", self.text("#review-code-read"))
        self.assertIn("confident", self.text("#review-sure"))
        self.assertEqual(self.count(".cand"), 5)                      # the top matches as pictures
        self.shot("review")
        browser.key("ArrowRight")                                     # arrows move
        browser.wait("document.querySelector('#review-pos').textContent === 'Card 2 of 4'")
        self.assertIn("Tilt the card away from the light", self.text("#review-tips"))
        self.assertIn("not sure", self.text("#review-sure"))
        self.assertTrue(browser.js("document.querySelector('.review-manual').open"))   # manual search right there
        self.assertEqual(self.count(".review-manual .search-input"), 1)
        # no code read: a card printed with one set code only gets it filled in, else the owner chooses it
        name = browser.js("document.querySelectorAll('.cand .cand-name')[1].textContent")
        card_id = next(c["card_id"] for c in fake_api.S.cards.values() if c["name"] == name)
        mine = {k: p for k, p in fake_api.S.printings.items() if p["card_id"] == card_id}
        first_code = sorted({p["set_code"] for p in mine.values()})[0]
        hidden = {k: fake_api.S.printings.pop(k) for k, p in mine.items() if p["set_code"] != first_code}
        try:                                                          # for a moment the card has one set code only
            browser.js("document.querySelectorAll('.cand')[1].click()")
            browser.wait("!!document.querySelector('#review-only-code')", what="the only set code filled in")
            self.assertIn("one set code only: " + first_code, self.text("#review-only-code"))
            self.assertGreater(self.count("#review-form .rar-opt"), 0)
            self.assertEqual(self.count("#review-code"), 0)
        finally:
            fake_api.S.printings.update(hidden)
        browser.js("document.querySelectorAll('.cand')[2].click()")  # a card in two sets: the owner chooses
        browser.wait("!!document.querySelector('#review-code')", what="the set code chooser")
        self.assertEqual(self.count("#review-only-code"), 0)
        browser.key("ArrowLeft")
        browser.wait("document.querySelector('#review-pos').textContent === 'Card 1 of 4'")
        browser.wait("document.querySelectorAll('#review-form .rar-opt').length === 7")
        browser.key("Enter")                                          # seven rarities, none picked: asked, not guessed
        browser.wait("(document.querySelector('#review-form .form-error') || {}).textContent === 'Pick the rarity first.'")
        browser.js("document.querySelectorAll('#review-form .rar-opt input')[1].click()")
        browser.key("Enter")                                          # Enter confirms
        self.toast("Added Test Dragon of Dawn")
        browser.wait("document.querySelector('#review-count').textContent === '3 cards to review'")
        self.assertTrue(any(re.fullmatch(r"POST /api/scan/1/confirm", l) for l in log()))
        # the photo with two cards is reviewed one card after another
        browser.key("ArrowRight")
        browser.wait("document.querySelector('.review-nav .badge') && document.querySelector('.review-nav .badge').textContent === 'Card 1 of 2 in this photo'")
        browser.wait("document.querySelectorAll('.photo-outline polygon').length === 2", what="both cards outlined")
        # accept all confident: the two cards whose set code has one rarity
        self.click("#accept-all")
        browser.wait("document.querySelector('.modal .btn-primary')")
        browser.key("Enter")
        self.toast("Added 2 cards")
        browser.wait("document.querySelector('#review-count').textContent === '1 card to review'")
        self.click("#review-discard")
        self.toast("Photo discarded")
        browser.wait("document.querySelector('#review-body').textContent.includes('All done')")

    # ------------------------------------------------------------------ value, import, settings

    def test_value_screen(self):
        self.open("value")
        browser.wait("document.querySelector('#value-stats')", what="the value tiles")
        browser.wait("document.querySelector('#value-chart polyline')", what="the chart")
        self.assertIn("Estimated history", self.text("#value-chart"))
        self.assertIn("not known yet", self.text("#value-stats"))     # the 30-day change the API has no value for
        self.assertIn("of which projected:", self.text("#value-stats"))
        self.assertIn("of the value is projected", self.text("#value-hints"))
        browser.wait("document.querySelectorAll('#value-gainers li').length > 0 && document.querySelectorAll('#value-sold tbody tr').length === 1")
        self.assertIn("Any card up or down 20% or more in 7 days", self.text("#value-alerts"))
        self.assertIn("went up 31%", self.text("#value-events"))
        self.shot("value")
        self.click(".alert-form [type=submit]")
        self.toast("Alert added")
        browser.wait("document.querySelectorAll('#value-alerts li').length === 2")

    def test_money_rules_on_the_page(self):
        # totals: unknown costs are counted, never taken as 0; asking-only and old prices have their own count
        self.open()
        browser.wait("document.querySelectorAll('#col-results .tile').length === 60")
        totals = self.text("#col-totals")
        self.assertIn("No cost entered", totals)
        self.assertIn("Asking price only", totals)
        self.assertIn("Old prices", totals)
        self.assertIn("Projected", totals)
        self.set_value("#col-sort", "added")                          # the first rows added are on the page
        browser.wait("document.querySelector('#tab-collection').textContent.includes('old price')", what="the old price mark")
        whole = browser.js("document.querySelector('#tab-collection').textContent")
        self.assertIn("no sold-based price", whole)
        self.assertIn("old price, 2026-10-01", whole)
        # a price projected from similar sales says so, on the tile and on the card
        browser.wait("document.querySelector('.tile .badge-projected')", what="the projected mark")
        self.assertIn("Your ask $100,000.00", browser.js("document.querySelector('.tile .badge-projected').closest('.tile').textContent"))
        browser.js("document.querySelector('.tile .badge-projected').closest('.tile').click()")
        said = browser.wait("document.querySelector('#est-sentence') && document.querySelector('#est-sentence').textContent.includes('projected') && document.querySelector('#est-sentence').textContent")
        self.assertIn("No sale of this exact card is known. Similar sales: 2 other Grand Master Rare cards sold for about 22x", said)
        self.assertIn("Sample Dragon $2,000.00 vs $98.00", said)
        self.assertIn("(projected from similar sales)", self.text(".facts"))
        self.assertIn("$100,000.00 each (not the value)", self.text(".facts"))
        browser.key("Escape")
        browser.wait("document.querySelector('#card-panel') ? document.querySelector('#card-panel').hidden : true", what="the card to close")
        browser.js("Array.from(document.querySelectorAll('.tile')).find(t => t.querySelector('.v-each').textContent === 'no sold-based price').click()")
        sentence = browser.wait("document.querySelector('#est-sentence') && document.querySelector('#est-sentence').textContent.includes('Asking') && document.querySelector('#est-sentence').textContent")
        self.assertIn("no sold-based price, so the app gives no value", sentence)
        self.assertIn("Asking price only: $42.00 on 2026-12-08", sentence)
        self.assertIn("Asking price (a listing, not a sale)", self.text(".sources-table"))
        # 12,5 is not guessed at; 12,50 is read as 12.50
        self.click("#card-add-price")
        browser.wait("document.querySelector('.modal [name=obs_amount]')")
        self.set_value(".modal [name=obs_amount]", "12,5", "input")
        self.click(".modal .btn-primary")
        browser.wait("(document.querySelector('.modal .form-error') || {}).textContent.includes('could mean 12.50 or 125.00')", what="the refusal of 12,5")
        self.set_value(".modal [name=obs_amount]", "12,50", "input")
        self.click(".modal .btn-primary")
        self.toast("Price saved")
        browser.key("Escape")
        # the Type and Card frame filters carry plain labels
        labels = browser.js("Array.from(document.querySelectorAll('#filters label')).map(e => e.textContent).join('|')")
        self.assertIn("Type", labels)
        self.assertIn("Card frame", labels)

    def test_a_sale_can_be_corrected_and_removed(self):
        self.open()
        browser.wait("document.querySelectorAll('#col-results .tile').length === 60")
        self.click("[data-view=sold]")
        browser.wait("document.querySelectorAll('#col-results .tile').length === 1")
        totals = self.text("#col-totals")
        self.assertIn("Sold for", totals)
        self.assertIn("Profit", totals)
        self.assertNotIn("Value", totals)
        self.click("#col-results .tile")
        browser.wait("document.querySelector('#sale-box [name=sale_total]')", what="the sale form")
        self.assertEqual(self.count("#card-panel .item-form"), 0)
        self.set_value("#sale-box [name=sale_total]", "1.234", "input")
        self.click("#sale-save")
        browser.wait("document.querySelector('#sale-problem').textContent.includes('will not guess')")
        self.set_value("#sale-box [name=sale_total]", "30,00", "input")
        self.click("#sale-save")
        self.toast("corrected")
        self.assertTrue(any(re.fullmatch(r"PATCH /api/items/\d+", l) for l in log()))
        browser.wait("document.querySelector('#est-sentence') && document.querySelector('#est-sentence').textContent.includes('Sold for $30.00')")
        self.click("#sale-remove")
        browser.wait("document.querySelector('.modal .btn-danger')")
        self.click(".modal .btn-danger")
        self.toast("Removed the sale")
        self.assertTrue(any(re.fullmatch(r"DELETE /api/items/\d+", l) for l in log()))

    def test_value_screen_says_what_it_compares_and_what_is_left_out(self):
        self.open("value")
        browser.wait("document.querySelector('#value-stats')", what="the value tiles")
        stats = self.text("#value-stats")
        self.assertIn("with no cost entered", stats)
        self.assertIn("with both a price and a cost", stats)
        self.assertIn("Since 2026-11-29", stats)                      # the real day, not "last week"
        self.assertIn("cards added or removed", stats)
        hints = self.text("#value-hints")
        self.assertIn("only an asking price", hints)
        self.assertIn("priced from old data", hints)
        browser.wait("document.querySelector('#value-gainers').parentNode.querySelector('h3').textContent === 'Top gainers since 2026-12-02'")

    def test_export_says_what_was_left_out(self):
        self.open("io")
        browser.wait("document.querySelector('.export-btn[data-format=whatnot]')")
        self.click(".export-btn[data-format=whatnot]")
        report = browser.wait("document.querySelector('#export-report').textContent.includes('left out') && document.querySelector('#export-report').textContent")
        self.assertIn("1 row in the file", report)
        self.assertIn("No price data", report)
        self.assertTrue(any(l.startswith("GET /api/export.csv") for l in log()))

    def test_import_dry_run_preview_then_import(self):
        self.open("io")
        self.assertEqual(self.count(".export-btn"), 7)
        before = http("GET", "/api/items?page_size=1")["total"]
        browser.wait("document.querySelector('#csv-file')")
        browser.js("""(() => { const dt = new DataTransfer();
            dt.items.add(new File(['name,set code,quantity\\nSample Knight Errant,TST1-EN002,2\\nBad Row,TST1-EN003,0\\nUnknown,ZZZZ-EN001,1\\n'], 'cards.csv', {type: 'text/csv'}));
            const i = document.querySelector('#csv-file'); i.files = dt.files; i.dispatchEvent(new Event('change', {bubbles: true})); })()""")
        browser.wait("document.querySelectorAll('#csv-preview tbody tr').length === 3", what="the dry-run preview table")
        preview = self.text("#csv-preview")
        self.assertIn("Nothing has been saved yet", preview)
        self.assertIn("Quantity must be 1 or more.", preview)
        self.assertIn("Card not in the data", preview)
        self.shot("import-preview")
        self.assertTrue(any("/api/import/csv?dry_run=1" in l for l in log()))
        self.assertFalse(any("/api/import/csv?dry_run=0" in l for l in log()))
        self.assertEqual(http("GET", "/api/items?page_size=1")["total"], before)       # the preview wrote nothing
        self.assertEqual(self.text("#csv-go"), "Import 1 row")
        self.click("#csv-go")
        browser.wait("document.querySelector('#csv-done')", what="the import result")
        self.assertTrue(any("/api/import/csv?dry_run=0" in l for l in log()))
        self.assertEqual(http("GET", "/api/items?page_size=1")["total"], before + 1)
        self.click(".toast-undo")                                     # one undo removes the import
        self.toast("Undone")
        self.assertEqual(http("GET", "/api/items?page_size=1")["total"], before)
        # a deck file: pick the printing per card
        browser.js("""(() => { const dt = new DataTransfer(); dt.items.add(new File(['#main\\n1001\\n1001\\n1002\\n99999999\\n'], 'deck.ydk', {type: 'text/plain'}));
            const i = document.querySelector('#ydk-file'); i.files = dt.files; i.dispatchEvent(new Event('change', {bubbles: true})); })()""")
        browser.wait("document.querySelectorAll('#ydk-preview tbody tr').length === 3", what="the deck preview")
        self.assertIn("This card number is not in the card data.", self.text("#ydk-preview"))
        self.assertTrue(browser.js("document.querySelector('#ydk-go').disabled"))
        browser.js("(() => { const s = document.querySelector('#ydk-preview select'); s.value = s.options[1].value; s.dispatchEvent(new Event('change', {bubbles: true})); })()")
        self.assertEqual(self.text("#ydk-go"), "Add the picked cards (1)")

    def test_settings_backups_refresh_progress_and_key_box(self):
        self.open("settings")
        browser.wait("document.querySelectorAll('#backups-list li').length === 1 && document.querySelector('#settings-form')", what="the settings screen")
        browser.wait("document.querySelector('#sources-box .badge-stale')", what="the stale mark on a price source")
        self.assertIn("The last try failed", self.text("#sources-box"))
        self.assertIn("https://my-pc.example-tailnet.ts.net:5681/", self.text("#phone-address"))
        self.shot("settings")
        self.click("#backup-now")
        self.toast("Backup written")
        browser.wait("document.querySelectorAll('#backups-list li').length === 2")
        self.click("#backups-list [data-restore]")                    # restore asks in the page, not with confirm()
        browser.wait("document.querySelector('.modal .btn-danger')")
        self.assertFalse(any(l == "POST /api/backups/restore" for l in log()))
        self.click(".modal .btn-danger")
        self.toast("Restored")
        self.click("#refresh-prices")                                 # a job with progress; the page stays usable
        browser.wait("document.querySelector('#jobs-box .job progress')", what="the job progress bar")
        self.click("[data-tab=collection]")
        browser.wait("document.querySelectorAll('#col-results .tile').length === 60", what="the collection while the job runs")
        self.click("[data-tab=settings]")
        browser.wait("document.querySelector('#jobs-box .job-done')", timeout=15, what="the job to finish")
        self.assertIn("Prices are up to date.", self.text("#jobs-box"))
        self.set_value("#pc-key", "secret-key-123", "input")
        self.click("#pc-key-save")
        self.toast("Key saved")
        self.assertEqual(browser.js("document.querySelector('#pc-key').value"), "")     # never shown back
        self.assertNotIn("secret-key-123", browser.js("document.body.textContent"))
        # where alerts are sent: the Discord address is never shown back, a test says what happened where
        browser.wait("document.querySelector('#notify-discord')", what="the notification panel")
        self.assertIn("1 phone signed up", self.text("#notify-box"))
        self.set_value("#notify-discord", "https://discord.com/api/webhooks/123456789/abcdefghijklmnopqrstuvwxyz", "input")
        self.click("#notify-discord-save")
        self.toast("Discord address saved")
        browser.wait("document.querySelector('#notify-discord-remove')", what="the stop button")
        self.assertNotIn("abcdefghijklmnopqrstuvwxyz", browser.js("document.body.textContent"))
        self.click("#notify-test")
        self.toast("PC pop-up: sent")
        self.assertIn("Discord: sent", browser.js("document.querySelector('#toasts').textContent"))
        self.assertEqual(browser.js("document.querySelector('#value-badge').textContent"), "1")   # one unseen alert
        self.set_value("#settings-form [name=factor_LP]", "80", "input")
        self.click("#settings-form [type=submit]")
        self.toast("Settings saved")
        self.assertEqual(http("GET", "/api/settings")["condition_factors"]["LP"], 0.8)
        self.click("#whatnot-find")                                   # still switched off: the server's own words
        browser.wait("document.querySelector('#whatnot-find').disabled === true")

    # ------------------------------------------------------------------ errors, network, layout

    def test_api_error_shown_plainly_and_missing_route_is_calm(self):
        message = "The collection database is busy. Try again in a moment."
        self.open(prepare=lambda: http("POST", "/__test", {"fail": {"GET /api/items": [500, message]}, "missing": ["/api/value/", "/api/alerts"]}))
        browser.wait("(document.querySelector('#col-results .note-error') || {}).textContent === %s" % json.dumps(message), what="the server's plain message")
        self.click("[data-tab=value]")
        browser.wait("document.querySelectorAll('#tab-value [data-notready]').length >= 5", what="calm not-ready notes")
        self.assertIn("is not ready yet", self.text("#value-summary"))
        self.assertEqual(self.count("#tab-value .note-error"), 0)
        self.assertEqual(self.count(".toast-error"), 0)
        # an action that fails shows the server's words in a toast
        http("POST", "/__test", {"fail": {"POST /api/alerts": [400, "The percent must be between 1 and 1000."]}})
        self.click("[data-tab=collection]")
        browser.wait("document.querySelectorAll('#col-results .tile').length === 60")
        self.click("[data-tab=value]")
        browser.wait("document.querySelector('.alert-form')")
        self.click(".alert-form [type=submit]")
        self.toast("The percent must be between 1 and 1000.")

    def test_no_external_requests(self):
        self.open()
        browser.wait("document.querySelectorAll('#col-results .tile').length === 60")
        self.click("#col-results .tile")
        browser.wait("document.querySelector('#est-sentence')")
        browser.key("Escape")
        for tab in ("add", "review", "value", "io", "settings"):
            self.click("[data-tab=%s]" % tab)
            browser.pump(0.6)
        browser.goto(BASE + "/guide/index.html")
        browser.wait("document.querySelectorAll('.guide-card').length === 45", what="the full rarity guide")
        self.assertEqual(self.count(".pair"), 4)
        self.assertEqual(self.count(".guide-card .sw-big"), 45)
        self.shot("guide")
        urls = browser.requests()
        local = [u for u in urls if u.startswith(BASE + "/")]
        self.assertTrue(any(u.startswith(BASE + "/api/items") for u in local), "the network log must see local requests")
        self.assertTrue(any(u.endswith("/js/app.js") for u in local))
        self.assertGreater(len(local), 30)
        outside = [u for u in urls if not u.startswith(BASE + "/") and not u.startswith(("about:", "data:", "blob:"))]
        self.assertEqual(outside, [])
        errors = [e for e in browser.console_errors() if "Failed to load resource" not in e]
        self.assertEqual(errors, [])                                  # also: nothing was blocked by the strict CSP

    def test_usable_at_800_wide(self):
        self.open()
        browser.resize(800, 900)
        browser.wait("document.querySelectorAll('#col-results .tile').length === 60")
        self.assertLessEqual(browser.js("document.documentElement.scrollWidth"), 800)
        self.shot("collection-800")
        for tab in ("add", "review", "value", "io", "settings"):
            self.click("[data-tab=%s]" % tab)
            browser.pump(0.5)
            self.assertLessEqual(browser.js("document.documentElement.scrollWidth"), 800, tab + " overflows at 800 px")
            self.shot(tab + "-800")


class StaticTest(unittest.TestCase):
    """Rules that can be read off the files."""

    def files(self):
        web = ROOT / "web"
        mine = [web / "index.html", *(web / "css").glob("*.css"), *(web / "guide").glob("*"),
                *[p for p in (web / "js").glob("*.js") if not p.name.startswith("phone")]]
        return [p for p in mine if p.is_file()]

    def test_house_rules_in_the_page_files(self):
        self.assertGreater(len(self.files()), 15)
        for path in self.files():
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("\r\n", text, path.name + " must use LF line endings")
            if path.suffix == ".js":
                code = "\n".join(l for l in text.splitlines() if not l.strip().startswith("//"))
                for banned in (r"innerHTML", r"outerHTML", r"insertAdjacentHTML", r"document\.write", r"(?<![A-Za-z_])eval\(",
                               r"(?<![A-Za-z_])confirm\(", r"(?<![A-Za-z_])alert\(", r"(?<![A-Za-z_])prompt\("):
                    self.assertIsNone(re.search(banned, code), "%s uses %s" % (path.name, banned))
            if path.suffix == ".html":
                self.assertNotRegex(text, r"\sstyle\s*=", path.name + " has an inline style")
                self.assertNotRegex(text, r"\son[a-z]+\s*=", path.name + " has an inline handler")
                self.assertNotRegex(text, r"<script(?![^>]*\ssrc=)", path.name + " has an inline script")
            outside = re.findall(r"https?://[^\s'\"<>)]+", text)
            outside = [u for u in outside if not u.startswith(("http://www.w3.org/", "https://www.ebay.com/sch/",
                                                                   "https://www.pricecharting.com/search-products?",
                                                                   "https://yuyu-tei.jp/sell/ygo/s/search?", "https://www.google.com/search?q=",
                                                                   "https://www.tcgplayer.com/product/"))]   # links the owner opens; nothing is fetched
            self.assertEqual(outside, [], path.name + " names an outside address")

    def test_guide_text_covers_every_canonical_rarity(self):
        rows = json.loads((ROOT / "web" / "guide" / "rarities.json").read_text(encoding="utf-8"))
        contract = (ROOT / "CONTRACT.md").read_text(encoding="utf-8")
        block = contract.split("them, per set where needed", 1)[1].split("\n\n", 2)[1]
        canonical = [" ".join(n.split()).rstrip(".") for n in block.replace("\n", " ").split(",")]
        # the app's own list is the truth (45 names since 2026-12-09); CONTRACT.md section 5 is the lead's
        # file and may still show the first 37, so it only has to be the start of the list
        import sys
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from ygocol import rarity
        self.assertIn(len(canonical), (37, 45))
        self.assertEqual(list(rarity.CANONICAL)[:len(canonical)], canonical)
        canonical = list(rarity.CANONICAL)
        self.assertEqual(len(canonical), 45)
        self.assertEqual([r["rarity"] for r in rows], canonical)
        names = set(canonical)
        for r in rows:
            for key in ("how_to_tell", "name_foil", "art_foil", "pattern"):
                self.assertTrue(isinstance(r[key], str) and r[key].strip(), "%s has no %s" % (r["rarity"], key))
            self.assertIsInstance(r["confused_with"], list)
            self.assertTrue(set(r["confused_with"]) <= names, r["rarity"])
            self.assertLessEqual(len(r["how_to_tell"]), 200)
        state = (ROOT / "web" / "js" / "state.js").read_text(encoding="utf-8")
        for name in canonical:
            self.assertIn(json.dumps(name) if "'" in name else "'%s'" % name, state)

    def test_every_rarity_has_a_drawn_swatch_style(self):
        css = (ROOT / "web" / "css" / "guide.css").read_text(encoding="utf-8")
        rows = json.loads((ROOT / "web" / "guide" / "rarities.json").read_text(encoding="utf-8"))
        plain = {"common", "short-print", "super-short-print"}        # black name, no foil: the base drawing
        for r in rows:
            slug = re.sub(r"[^a-z0-9]+", "-", r["rarity"].lower().replace("'", "")).strip("-")
            if slug not in plain:
                self.assertIn(".sw-" + slug, css, r["rarity"])


if __name__ == "__main__":
    unittest.main()
