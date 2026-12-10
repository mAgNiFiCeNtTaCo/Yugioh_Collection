"""Brief H2 (2026-12-10), the page: the look-up buttons use the exact Japanese / Asian-English code, and the
Collection tab's "Enter costs" mode. Headless Edge against the fake API (port 5688, made-up cards only).

Run:  .venv\\Scripts\\python.exe -m unittest tests.test_asian_costs_page
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from web import cdp, fake_api  # noqa: E402

PORT = 5688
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


class PageCase(unittest.TestCase):
    def setUp(self):
        http("POST", "/__reset")
        browser.resize(1400, 900)

    def open(self, tab="collection"):
        browser.goto(BASE + "/css/app.css")
        browser.wait("location.pathname === '/css/app.css'")
        browser.js("try { localStorage.clear() } catch (e) {}")
        browser.goto(BASE + "/#" + tab)
        browser.wait("document.documentElement.dataset.ready === '1'", what="the page to start")

    def js(self, code):
        return browser.js(code)

    def wait_log(self, test, what):
        end = time.time() + 10
        seen = []
        while time.time() < end:
            seen = log()
            if any(test(line) for line in seen):
                return seen
            time.sleep(0.1)
        self.fail("no request for " + what + ": " + repr(seen[-5:]))


class AsianCodePage(PageCase):
    def card(self, language="JP"):
        rows = http("GET", "/api/items?page_size=200")["items"]
        row = next(r for r in rows if r["status"] == "owned" and r["set_code"] and r["set_code"].startswith("TST1-EN"))
        http("PATCH", "/api/items/%d" % row["item_id"], {"language": language})
        return row

    def open_card(self, row, state=None):
        self.open()
        browser.wait("document.querySelectorAll('#col-results .tile').length > 0", what="the cards")
        self.js("window.__id = %d" % row["item_id"])
        browser.js("import('/js/card.js').then(m => m.openCard(window.__id))")
        browser.wait("!document.querySelector('#card-panel').hidden && document.querySelector('#card-add-price')", what="the card page")
        if state:
            browser.wait("document.querySelector('#card-panel').dataset.asian === %s" % json.dumps(state), what="the code state " + state)

    def link(self, sel, attr="href"):
        return self.js("(() => { const a = document.querySelector(%s); return a ? a.%s : null; })()" % (json.dumps(sel), attr))

    def asks(self, row):
        return [l for l in log() if l.startswith("GET /api/items/%d/asian-code" % row["item_id"])]

    def test_real_code_replaces_the_guess(self):
        row = self.card()
        jp = row["set_code"].replace("-EN", "-JP")
        http("POST", "/__test", {"asian": {str(row["item_id"]): {
            "asian_code": "REAL-JP777", "asian_code_state": "found", "asian_code_options": ["REAL-JP777"],
            "asian_code_note": "Japanese code REAL-JP777: the same set in YAML Yugi."}}})
        self.open_card(row, "found")
        self.assertEqual(self.link("#yuyutei-link"), "https://yuyu-tei.jp/sell/ygo/s/search?search_word=REAL-JP777")
        self.assertIn("REAL-JP777", urllib.parse.unquote(self.link("#tcgrepublic-link")))
        self.assertIn("REAL-JP777", urllib.parse.unquote(self.link("#ebay-link")))
        self.assertNotIn(jp, urllib.parse.unquote(self.link("#ebay-link")))
        self.assertIn("the same set in YAML Yugi", self.link("#yuyutei-link", "title"))
        self.assertEqual(self.link("#yuyutei-link", "target"), "_blank")
        self.assertEqual(len(self.asks(row)), 1)
        SHOTS.mkdir(parents=True, exist_ok=True)
        browser.screenshot(str(SHOTS / "asian-code-found.png"))
        # opened again: the card's own answer already carries the code, so nothing more is asked
        self.open_card(row, "found")
        self.assertEqual(len(self.asks(row)), 1)
        self.assertIn("REAL-JP777", self.link("#yuyutei-link"))

    def test_unclear_searches_by_name_and_says_why(self):
        row = self.card()
        note = "YAML Yugi lists 3 Japanese codes for this card (AAA1-JP001, BBB2-JP002, CCC3-JP003) and none is clearly the same printing."
        http("POST", "/__test", {"asian": {str(row["item_id"]): {
            "asian_code": None, "asian_code_state": "unclear", "asian_code_note": note,
            "asian_code_options": ["AAA1-JP001", "BBB2-JP002", "CCC3-JP003"]}}})
        self.open_card(row, "unclear")
        yuyu = urllib.parse.unquote(self.link("#yuyutei-link"))
        self.assertTrue(yuyu.endswith("search_word=" + row["name"]), yuyu)
        self.assertIn("site:tcgrepublic.com " + row["name"], urllib.parse.unquote(self.link("#tcgrepublic-link")))
        self.assertNotIn("TST1-", urllib.parse.unquote(self.link("#ebay-link")))
        self.assertIn("Japanese", urllib.parse.unquote(self.link("#ebay-link")))
        for sel in ("#yuyutei-link", "#tcgrepublic-link", "#ebay-link"):
            self.assertIn("none is clearly the same printing", self.link(sel, "title"))

    def test_older_app_keeps_the_guess_and_asks_nothing(self):
        row = self.card()
        http("POST", "/__test", {"old_server": True})
        self.open_card(row, "guess")
        jp = row["set_code"].replace("-EN", "-JP")
        self.assertEqual(self.link("#yuyutei-link"), "https://yuyu-tei.jp/sell/ygo/s/search?search_word=" + jp)
        self.assertIn("guess", self.link("#yuyutei-link", "title"))
        time.sleep(0.4)
        self.assertEqual(self.asks(row), [])

    def test_no_answer_falls_back_to_the_guess(self):
        row = self.card()
        http("POST", "/__test", {"fail": {"GET /api/items/%d/asian-code" % row["item_id"]: [502, "No connection."]}})
        self.open_card(row, "failed")
        jp = row["set_code"].replace("-EN", "-JP")
        self.assertEqual(self.link("#yuyutei-link"), "https://yuyu-tei.jp/sell/ygo/s/search?search_word=" + jp)
        self.assertIn("guess", self.link("#yuyutei-link", "title"))
        self.assertEqual(self.js("document.querySelectorAll('#card-panel #yuyutei-link').length"), 1)   # replaced, not added

    def test_asian_english_card(self):
        row = self.card("AE")
        self.open_card(row, "found")
        ae = row["set_code"].replace("-EN", "-AE")
        self.assertIsNone(self.link("#yuyutei-link"))                    # Yuyu-tei only for Japanese cards
        self.assertIn(ae, urllib.parse.unquote(self.link("#tcgrepublic-link")))
        self.assertIn("Asian English", urllib.parse.unquote(self.link("#ebay-link")))

    def test_own_code_is_used(self):
        row = self.card()
        http("POST", "/__test", {"asian": {str(row["item_id"]): {
            "asian_code": "QCCU-JP001", "asian_code_state": "own", "asian_code_options": ["QCCU-JP001"],
            "asian_code_note": "Japanese code QCCU-JP001, as saved on this card."}}})
        self.open_card(row, "own")
        self.assertTrue(self.link("#yuyutei-link").endswith("QCCU-JP001"))

    def test_english_card_asks_nothing(self):
        rows = http("GET", "/api/items?page_size=200")["items"]
        row = next(r for r in rows if r["status"] == "owned" and r["language"] == "EN")
        self.open_card(row)
        time.sleep(0.4)
        self.assertEqual(self.asks(row), [])
        self.assertIsNone(self.link("#yuyutei-link"))
        self.assertIn(row["set_code"], urllib.parse.unquote(self.link("#ebay-link")))
        self.assertEqual(browser.console_errors(), [])


class CostsPage(PageCase):
    def start(self):
        self.open()
        browser.wait("document.querySelectorAll('#col-results .tile').length > 0", what="the cards")
        http("POST", "/__test", {})                                       # keep the log short
        browser.js("document.querySelector('#col-costs-btn').click()")
        browser.wait("document.querySelectorAll('#col-results .cost-input').length > 0", what="the cost boxes")

    def boxes(self):
        return self.js("Array.from(document.querySelectorAll('#col-results .cost-input')).map(b => b.name)")

    def focus(self, n):
        self.js("document.querySelectorAll('#col-results .cost-input')[%d].focus()" % n)

    def patches(self):
        return [l for l in log() if l.startswith("PATCH /api/items/")]

    def test_costs_mode_starts_with_the_cards_without_a_cost(self):
        self.start()
        self.assertTrue(self.js("document.querySelector('#col-nocost').checked"))
        self.assertFalse(self.js("document.querySelector('#col-cost-bar').hidden"))
        self.assertEqual(self.js("document.querySelector('#col-costs-btn').getAttribute('aria-pressed')"), "true")
        self.assertIn("Paid (total for the row)", self.js("document.querySelector('#col-results thead').textContent"))
        self.assertTrue(self.js("document.querySelector('[data-layout=list]').parentElement.hidden"))   # always the list
        self.wait_log(lambda l: l.startswith("GET /api/items?") and "no_cost=1" in l, "the no-cost list")
        want = http("GET", "/api/items?no_cost=1&page_size=200")["total"]
        browser.wait("document.querySelectorAll('#col-results .cost-input').length === %d" % min(want, 60))
        self.assertTrue(all(v == "" for v in self.js("Array.from(document.querySelectorAll('.cost-input')).map(b => b.value)")))
        self.assertIn("never $0", self.js("document.querySelector('#col-cost-bar').textContent"))
        SHOTS.mkdir(parents=True, exist_ok=True)
        browser.screenshot(str(SHOTS / "costs-mode.png"))
        # all cards: rows with a cost show it in the box
        browser.js("document.querySelector('#col-nocost').click()")
        self.wait_log(lambda l: l.startswith("GET /api/items?") and "no_cost" not in l, "every card")
        browser.wait("Array.from(document.querySelectorAll('.cost-input')).some(b => b.value !== '')", what="a box with a cost")

    def test_type_tab_saves_and_moves_down_without_reloading(self):
        self.start()
        names = self.boxes()
        rows_before = len(names)
        self.focus(0)
        browser.type("12.50")
        browser.key("Tab", vk=9)
        browser.wait("document.activeElement && document.activeElement.name === %s" % json.dumps(names[1]), what="the next box")
        item_id = int(names[0].split("_")[1])
        browser.wait("document.querySelector('[name=%s]').parentElement.querySelector('.cost-mark').textContent.includes('Saved')" % names[0])
        self.assertEqual(http("GET", "/api/items/%d" % item_id)["paid_total_cents"], 1250)
        self.assertEqual(len(self.boxes()), rows_before)                  # the saved row stays where it was
        self.assertEqual(self.js("document.querySelector('[name=%s]').value" % names[0]), "12.50")
        browser.wait("Array.from(document.querySelectorAll('#toasts .toast')).some(t => t.textContent.includes('Saved what you paid') && t.querySelector('.toast-undo'))",
                     what="the message with Undo")
        # Enter saves too; 0 is free
        browser.type("0")
        browser.key("Enter")
        browser.wait("document.activeElement && document.activeElement.name === %s" % json.dumps(names[2]), what="the box after")
        second = int(names[1].split("_")[1])
        browser.wait("document.querySelector('[name=%s]').parentElement.querySelector('.cost-mark').textContent.includes('free')" % names[1])
        self.assertEqual(http("GET", "/api/items/%d" % second)["paid_total_cents"], 0)
        # leaving a box empty sends nothing and stays not entered
        browser.key("Tab", vk=9)
        self.assertEqual(len(self.patches()), 2)
        third = int(names[2].split("_")[1])
        self.assertIsNone(http("GET", "/api/items/%d" % third)["paid_total_cents"])
        # Undo in the message puts the first one back to not entered
        browser.js("Array.from(document.querySelectorAll('#toasts .toast')).find(t => t.textContent.includes('$12.50')).querySelector('.toast-undo').click()")
        self.wait_log(lambda l: l.startswith("POST /api/undo"), "the undo")
        end = time.time() + 5
        while time.time() < end and http("GET", "/api/items/%d" % item_id)["paid_total_cents"] is not None:
            time.sleep(0.1)
        self.assertIsNone(http("GET", "/api/items/%d" % item_id)["paid_total_cents"])

    def test_a_bad_amount_is_not_saved_and_says_why(self):
        self.start()
        names = self.boxes()
        self.focus(0)
        browser.type("12,5")
        browser.key("Tab", vk=9)
        browser.wait("document.querySelector('[name=%s]').parentElement.querySelector('.cost-mark.bad')" % names[0], what="the problem")
        self.assertIn("could mean", self.js("document.querySelector('[name=%s]').parentElement.querySelector('.cost-mark').textContent" % names[0]))
        self.assertEqual(self.patches(), [])

    def test_clearing_a_cost_makes_it_not_entered(self):
        self.start()
        browser.js("document.querySelector('#col-nocost').click()")
        browser.wait("Array.from(document.querySelectorAll('.cost-input')).some(b => b.value !== '')", what="a box with a cost")
        name = self.js("Array.from(document.querySelectorAll('.cost-input')).find(b => b.value !== '').name")
        self.js("document.querySelector('[name=%s]').focus(); document.querySelector('[name=%s]').value = ''" % (name, name))
        browser.key("Enter")
        browser.wait("document.querySelector('[name=%s]').parentElement.querySelector('.cost-mark').textContent.includes('not entered')" % name)
        self.assertIsNone(http("GET", "/api/items/%s" % name.split("_")[1])["paid_total_cents"])

    def test_older_app_without_the_filter(self):
        http("POST", "/__test", {"old_server": True})
        self.open()
        browser.wait("document.querySelectorAll('#col-results .tile').length > 0", what="the cards")
        browser.js("document.querySelector('#col-costs-btn').click()")
        browser.wait("document.querySelectorAll('#col-results .cost-input').length > 0", what="the cost boxes")
        self.assertTrue(all(v == "" for v in self.js("Array.from(document.querySelectorAll('.cost-input')).map(b => b.value)")))
        http("POST", "/__test", {})

    def test_done_and_other_views(self):
        self.start()
        browser.js("document.querySelector('#col-costs-done').click()")
        browser.wait("document.querySelector('#col-cost-bar').hidden && document.querySelectorAll('.cost-input').length === 0", what="costs mode off")
        self.assertFalse(self.js("document.querySelector('[data-layout=list]').parentElement.hidden"))
        browser.wait("document.querySelectorAll('#col-results .tile').length > 0", what="the grid again")
        browser.js("Array.from(document.querySelectorAll('.seg-btn')).find(b => b.textContent === 'Sold').click()")
        browser.wait("document.querySelector('#col-costs-btn').hidden", what="no costs button on Sold")
        browser.js("Array.from(document.querySelectorAll('.seg-btn')).find(b => b.textContent === 'Collection').click()")
        browser.wait("!document.querySelector('#col-costs-btn').hidden")
        self.assertEqual(browser.console_errors(), [])


if __name__ == "__main__":
    unittest.main()
