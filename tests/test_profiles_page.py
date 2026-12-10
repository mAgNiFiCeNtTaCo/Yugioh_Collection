"""Profiles (the owner's lists as one-click buttons under the tabs) and sorting by price, in headless Edge
against the fake API (port 5687, made-up cards only).

Run:  .venv\\Scripts\\python.exe -m unittest tests.test_profiles_page
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from web import cdp, fake_api  # noqa: E402

PORT = 5687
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
    browser = cdp.Browser(1400, 900)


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


class ProfilesPage(unittest.TestCase):
    def setUp(self):
        http("POST", "/__reset")
        browser.resize(1400, 900)

    def open(self, tab="collection", clear=True):
        if clear:
            browser.goto(BASE + "/css/app.css")
            browser.wait("location.pathname === '/css/app.css'")
            browser.js("try { localStorage.clear() } catch (e) {}")
        browser.goto(BASE + "/#" + tab)
        browser.wait("document.documentElement.dataset.ready === '1'", what="the page to start")

    def js(self, code):
        return browser.js(code)

    def click(self, selector):
        ok = browser.js("(() => { const e = document.querySelector(%s); if (!e) return false; e.click(); return true; })()" % json.dumps(selector))
        self.assertTrue(ok, "nothing to click at " + selector)

    def item_calls(self):
        return [line for line in log() if line.startswith("GET /api/items?")]

    def wait_call(self, test, what):
        """Wait until the newest matching request in the fake server's log passes the test."""
        import time
        end = time.time() + 10
        seen = []
        while time.time() < end:
            seen = log()
            if any(test(line) for line in seen):
                return
            time.sleep(0.1)
        self.fail("no request for " + what + ": " + repr(seen[-5:]))

    def wait_tiles(self):
        browser.wait("document.querySelectorAll('#col-results .tile').length > 0", what="the cards")

    def test_bar_lists_every_profile_and_all_cards_is_first(self):
        self.open()
        browser.wait("!document.querySelector('#profile-bar').hidden", what="the profile bar")
        names = self.js("Array.from(document.querySelectorAll('#profile-bar .seg-btn')).map(b => b.textContent)")
        self.assertEqual(names, ["All cards", "Binder", "For sale"])
        self.assertEqual(self.js("document.querySelector('#profile-bar .seg-btn.on').textContent"), "All cards")
        self.wait_tiles()
        self.assertFalse(any("list_id=" in c for c in self.item_calls()))

    def test_one_click_switches_the_collection_and_it_is_remembered(self):
        self.open()
        self.wait_tiles()
        http("POST", "/__reset")                                     # clean log
        self.click("#profile-bar [data-profile='1']")
        browser.wait("document.querySelector('#profile-bar .seg-btn.on').textContent === 'Binder'")
        self.wait_call(lambda c: c.startswith("GET /api/items?") and "list_id=1" in c, "the Binder cards")
        shown = http("GET", "/api/items?list_id=1&page_size=200")["total"]
        browser.wait("document.querySelector('#col-totals').textContent.includes('%d')" % shown, what="the Binder totals")
        SHOTS.mkdir(parents=True, exist_ok=True)
        browser.screenshot(str(SHOTS / "profiles-bar.png"))
        # after a reload the same profile is still chosen
        self.open(clear=False)
        browser.wait("document.querySelector('#profile-bar .seg-btn.on') && document.querySelector('#profile-bar .seg-btn.on').textContent === 'Binder'")
        # back to everything
        self.click("#profile-bar [data-profile='']")
        browser.wait("document.querySelector('#profile-bar .seg-btn.on').textContent === 'All cards'")
        self.wait_call(lambda c: c.startswith("GET /api/items?") and "list_id=" not in c, "every card")

    def test_the_filter_panel_list_wins_over_the_profile(self):
        self.open()
        self.wait_tiles()
        self.click("#profile-bar [data-profile='1']")
        browser.wait("document.querySelector('#profile-bar .seg-btn.on').textContent === 'Binder'")
        browser.js("(() => { const e = document.querySelector('[name=f_list_id]'); e.value = '2'; e.dispatchEvent(new Event('change', {bubbles: true})); })()")
        self.wait_call(lambda c: c.startswith("GET /api/items?") and "list_id=2" in c, "the filter's list")

    def test_value_tab_follows_the_profile_both_ways(self):
        self.open()
        self.click("#profile-bar [data-profile='2']")
        browser.wait("document.querySelector('#profile-bar .seg-btn.on').textContent === 'For sale'")
        browser.js("location.hash = '#value'")
        browser.wait("document.querySelector('#value-list') && document.querySelector('#value-list').value === '2'", what="the Value tab on For sale")
        self.wait_call(lambda c: c.startswith("GET /api/value/summary?") and "list_id=2" in c, "the For sale value")
        # choosing in the Value tab's own picker moves the profile too
        browser.js("(() => { const e = document.querySelector('#value-list'); e.value = ''; e.dispatchEvent(new Event('change', {bubbles: true})); })()")
        browser.wait("document.querySelector('#profile-bar .seg-btn.on').textContent === 'All cards'")

    def test_new_profile_is_made_and_chosen(self):
        self.open()
        self.click("#profile-new")
        browser.wait("document.querySelector('.modal input')", what="the new profile box")
        browser.js("document.querySelector('.modal input').value = 'Deck'")
        browser.js("Array.from(document.querySelectorAll('.modal .btn')).find(b => b.textContent === 'Make profile').click()")
        browser.wait("document.querySelector('#profile-bar .seg-btn.on') && document.querySelector('#profile-bar .seg-btn.on').textContent === 'Deck'", what="the new profile chosen")
        self.assertTrue(any(line.startswith("POST /api/lists") for line in log()))
        self.assertIsNone(browser.js("document.querySelector('.modal')"))

    def test_a_refused_name_stays_in_the_box(self):
        self.open()
        self.click("#profile-new")
        browser.wait("document.querySelector('.modal input')")
        browser.js("document.querySelector('.modal input').value = 'Binder'")
        browser.js("Array.from(document.querySelectorAll('.modal .btn')).find(b => b.textContent === 'Make profile').click()")
        browser.wait("(document.querySelector('.modal .form-error') || {}).textContent === 'There is already a list called Binder.'")
        self.assertEqual(self.js("document.querySelector('#profile-bar .seg-btn.on').textContent"), "All cards")

    def test_new_cards_go_into_the_chosen_profile(self):
        self.open()
        self.click("#profile-bar [data-profile='2']")
        browser.wait("document.querySelector('#profile-bar .seg-btn.on').textContent === 'For sale'")
        browser.js("location.hash = '#add'")
        browser.wait("document.querySelector('#tab-add .search-input')")
        browser.js("document.querySelector('#tab-add .search-input').focus()")
        browser.type("dragon")
        browser.wait("document.querySelectorAll('#tab-add .card-pick').length === 1", what="the card in the results")
        self.click("#tab-add .card-pick")
        browser.wait("document.querySelectorAll('#tab-add .pick-row').length === 2")
        self.click("#tab-add .pick-row[data-code='TST1-EN001']")
        browser.wait("document.querySelector('#confirm [name=list_id]')", what="the add form")
        self.assertEqual(self.js("document.querySelector('#confirm [name=list_id]').value"), "2")

    def test_logo_uses_the_blue_eyes_picture_when_it_is_there(self):
        # the fake server answers /img/cropped/<even id>.jpg with a drawn picture, so this checks the wiring only
        self.open()
        browser.wait("document.querySelector('#brand-mark').classList.contains('brand-art')", what="the logo art")
        self.assertIn("/img/cropped/89631144.jpg", self.js("document.querySelector('#brand-mark').style.backgroundImage"))
        self.assertTrue(self.js("document.querySelector('link[rel=icon]').href.endsWith('/img/cropped/89631144.jpg')"))
        # the fake server has no guide page, so the How to use link stays hidden (an older server has none either)
        browser.pump(0.5)
        self.assertTrue(self.js("document.querySelector('#how-to-link').hidden"))

    def test_lowest_asking_price_under_the_price(self):
        self.open()
        self.wait_tiles()
        rows = http("GET", "/api/items?page_size=60")["items"]
        priced = next(r for r in rows if r["est_cents"] is not None and r["tcg_low_cents"] is not None and not r["is_graded"])
        tile_text = self.js("Array.from(document.querySelectorAll('#col-results .tile')).find(t => t.textContent.includes(%s) && t.querySelector('.tile-ask')).querySelector('.tile-ask').textContent"
                            % json.dumps("$%.2f" % (priced["tcg_low_cents"] / 100)))
        self.assertTrue(tile_text.startswith("TCGplayer lowest ask $"), tile_text)
        # cards with no price show no asking line, and the Sold view shows none
        unpriced = sum(1 for r in rows if r["est_cents"] is None)
        self.assertGreater(unpriced, 0)
        self.assertEqual(self.js("document.querySelectorAll('#col-results .tile-ask').length"),
                         sum(1 for r in rows if r["est_cents"] is not None and r["tcg_low_cents"] is not None and not r["is_graded"]))
        self.click(".seg-btn[data-view='sold']") if self.js("!!document.querySelector(\".seg-btn[data-view='sold']\")") else \
            browser.js("Array.from(document.querySelectorAll('.seg-btn')).find(b => b.textContent === 'Sold').click()")
        browser.wait("document.querySelectorAll('#col-results .tile-ask').length === 0", what="no asking line on Sold")

    def open_card(self, name_part):
        browser.js("Array.from(document.querySelectorAll('#col-results .tile')).find(t => t.textContent.includes(%s)).click()" % json.dumps(name_part))
        browser.wait("!document.querySelector('#card-panel').hidden && document.querySelector('#card-add-price')", what="the card page")

    def test_japanese_card_gets_the_asian_shop_buttons(self):
        rows = http("GET", "/api/items?page_size=200")["items"]
        row = next(r for r in rows if r["status"] == "owned" and r["set_code"] and "-EN" in r["set_code"])
        http("PATCH", "/api/items/%d" % row["item_id"], {"language": "JP"})
        self.open()
        self.wait_tiles()
        self.js("window.__id = %d" % row["item_id"])
        browser.js("import('/js/card.js').then(m => m.openCard(window.__id))")
        browser.wait("!document.querySelector('#card-panel').hidden && document.querySelector('#yuyutei-link')", what="the Japanese card's page")
        jp_code = row["set_code"].replace("-EN", "-JP")
        yuyu = self.js("document.querySelector('#yuyutei-link').href")
        self.assertEqual(yuyu, "https://yuyu-tei.jp/sell/ygo/s/search?search_word=" + jp_code)
        rep = self.js("document.querySelector('#tcgrepublic-link').href")
        self.assertTrue(rep.startswith("https://www.google.com/search?q=site%3Atcgrepublic.com%20"), rep)
        ebay = self.js("Array.from(document.querySelectorAll('#card-panel a')).find(a => a.textContent.includes('eBay')).href")
        self.assertIn("Japanese", ebay)
        for sel in ("#yuyutei-link", "#tcgrepublic-link"):
            self.assertEqual(self.js("document.querySelector('%s').target" % sel), "_blank")

    def test_english_card_has_no_asian_shop_buttons(self):
        rows = http("GET", "/api/items?page_size=200")["items"]
        row = next(r for r in rows if r["status"] == "owned" and r["language"] == "EN")
        self.open()
        self.wait_tiles()
        self.js("window.__id = %d" % row["item_id"])
        browser.js("import('/js/card.js').then(m => m.openCard(window.__id))")
        browser.wait("!document.querySelector('#card-panel').hidden && document.querySelector('#card-add-price')", what="the card page")
        self.assertFalse(self.js("!!document.querySelector('#yuyutei-link') || !!document.querySelector('#tcgrepublic-link')"))
        self.assertNotIn("Japanese", self.js("Array.from(document.querySelectorAll('#card-panel a')).find(a => a.textContent.includes('eBay')).href"))

    def test_add_a_price_remembers_the_last_place_and_currency(self):
        rows = http("GET", "/api/items?page_size=200")["items"]
        row = next(r for r in rows if r["status"] == "owned")
        self.open()
        self.wait_tiles()
        self.js("window.__id = %d" % row["item_id"])
        browser.js("import('/js/card.js').then(m => m.openCard(window.__id))")
        browser.wait("document.querySelector('#card-add-price')", what="the card page")
        self.click("#card-add-price")
        browser.wait("document.querySelector('.modal [name=obs_label]')")
        self.assertEqual(self.js("document.querySelector('.modal [name=obs_label]').value"), "eBay sold")
        browser.js("(() => { const e = document.querySelector('.modal [name=obs_label]'); e.value = 'Yuyu-tei'; e.dispatchEvent(new Event('change')); })()")
        self.assertEqual(self.js("document.querySelector('.modal [name=obs_currency]').value"), "JPY")
        self.assertEqual(self.js("document.querySelector('.modal [name=obs_kind]').value"), "asking")
        browser.js("document.querySelector('.modal [name=obs_amount]').value = '1980'")
        browser.js("Array.from(document.querySelectorAll('.modal .btn')).find(b => b.textContent === 'Save price').click()")
        browser.wait("!document.querySelector('.modal')", what="the price saved")
        sent = [l for l in log() if l.startswith("POST /api/prices/manual")]
        self.assertEqual(len(sent), 1)
        # the next price starts from the same place, kind and currency
        browser.wait("document.querySelector('#card-add-price')", what="the card page again")
        self.click("#card-add-price")
        browser.wait("document.querySelector('.modal [name=obs_label]')")
        self.assertEqual(self.js("document.querySelector('.modal [name=obs_label]').value"), "Yuyu-tei")
        self.assertEqual(self.js("document.querySelector('.modal [name=obs_currency]').value"), "JPY")
        self.assertEqual(self.js("document.querySelector('.modal [name=obs_kind]').value"), "asking")

    def test_price_button_sorts_most_valuable_first(self):
        self.open()
        self.wait_tiles()
        self.assertEqual(self.js("document.querySelector('#col-price-sort').textContent"), "Price: high to low")
        self.click("#col-price-sort")
        browser.wait("document.querySelector('#col-dir').textContent === 'High to low'")
        self.assertEqual(self.js("document.querySelector('#col-sort').value"), "value")
        self.wait_call(lambda c: c.startswith("GET /api/items?") and "sort=value" in c and "dir=desc" in c, "price high to low")
        first = http("GET", "/api/items?sort=value&dir=desc&page_size=1")["items"][0]["name"]
        browser.wait("document.querySelector('#col-results .tile') && document.querySelector('#col-results .tile').textContent.includes(%s)" % json.dumps(first),
                     what="the most valuable card first")
        SHOTS.mkdir(parents=True, exist_ok=True)
        browser.screenshot(str(SHOTS / "price-sort.png"))

    def test_price_sort_starts_high_to_low_and_flips(self):
        self.open()
        self.wait_tiles()
        self.assertEqual(self.js("document.querySelector('#col-dir').textContent"), "A to Z")
        labels = self.js("Array.from(document.querySelectorAll('#col-sort option')).map(o => o.textContent)")
        self.assertIn("Price per copy", labels)
        self.assertIn("Total price", labels)
        browser.js("(() => { const e = document.querySelector('#col-sort'); e.value = 'value'; e.dispatchEvent(new Event('change', {bubbles: true})); })()")
        browser.wait("document.querySelector('#col-dir').textContent === 'High to low'")
        self.wait_call(lambda c: c.startswith("GET /api/items?") and "sort=value" in c and "dir=desc" in c, "price high to low")
        first = http("GET", "/api/items?sort=value&dir=desc&page_size=1")["items"][0]["name"]
        browser.wait("document.querySelector('#col-results .tile') && document.querySelector('#col-results .tile').textContent.includes(%s)" % json.dumps(first),
                     what="the most valuable card first")
        self.click("#col-dir")
        browser.wait("document.querySelector('#col-dir').textContent === 'Low to high'")
        self.wait_call(lambda c: c.startswith("GET /api/items?") and "sort=value" in c and "dir=asc" in c, "price low to high")
        browser.js("(() => { const e = document.querySelector('#col-sort'); e.value = 'added'; e.dispatchEvent(new Event('change', {bubbles: true})); })()")
        browser.wait("document.querySelector('#col-dir').textContent === 'Oldest first'")


if __name__ == "__main__":
    unittest.main()
