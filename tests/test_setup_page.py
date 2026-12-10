"""The Getting Started screen (station H4), driven in headless Edge against the fake API on port 5689.

Screenshots go to the folder in YGOCOL_WEB_SHOTS (default: a folder under the system temp folder), never the repo.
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

PORT = 5689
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


class SetupPageTest(unittest.TestCase):
    def setUp(self):
        http("POST", "/__reset")
        browser.resize(1400, 900)
        browser.events.clear()

    def open(self, tab="collection", setup=None):
        browser.goto(BASE + "/css/app.css")
        browser.wait("location.pathname === '/css/app.css'")
        browser.js("try { localStorage.clear() } catch (e) {}")
        if setup is not None:
            http("POST", "/__test", {"setup": setup})
        browser.goto(BASE + "/#" + tab)
        browser.wait("document.documentElement.dataset.ready === '1'", what="the page to start")

    def text(self, selector):
        return browser.js("(document.querySelector(%s) || {}).textContent || ''" % json.dumps(selector))

    def click(self, selector):
        ok = browser.js("(() => { const e = document.querySelector(%s); if (!e) return false; e.click(); return true; })()" % json.dumps(selector))
        self.assertTrue(ok, "nothing to click at " + selector)

    def state(self, step):
        return browser.js("(document.querySelector('[data-step=%s] .gs-badge') || {}).textContent || ''" % step)

    def shot(self, name):
        browser.pump(0.4)
        SHOTS.mkdir(parents=True, exist_ok=True)
        browser.screenshot(SHOTS / (name + ".png"))

    def test_it_does_not_open_for_a_folder_that_is_set_up(self):
        self.open()
        browser.pump(0.5)
        self.assertFalse(browser.js("!!document.getElementById('getting-started')"))
        self.assertTrue(any(l.startswith("GET /api/setup/status") for l in log()))

    def test_first_start_opens_it_with_four_steps(self):
        self.open(setup={"show": True})
        browser.wait("!!document.getElementById('getting-started')", what="Getting Started to open")
        self.assertEqual(browser.js("document.querySelectorAll('.gs-step').length"), 4)
        self.assertEqual(self.state("cards"), "Not started")
        self.assertEqual(self.state("pictures"), "Waiting")
        self.assertIn("about 3 GB", self.text("[data-step=pictures] .gs-text"))
        self.assertIn("45 to 90 minutes", self.text("[data-step=pictures] .gs-text"))
        self.assertIn("About 275 MB", self.text("[data-step=scanner] .gs-text"))
        self.assertIn("10 to 40 minutes", self.text("[data-step=index] .gs-text"))
        self.assertIn("Yugioh_Collection", self.text(".gs-where"))
        self.assertEqual(self.text(".modal-title"), "Getting Started")
        self.shot("getting-started-first")

    def test_download_everything_runs_and_moves_on(self):
        self.open(setup={"show": True})
        browser.wait("!!document.getElementById('gs-all')")
        self.click("#gs-all")
        browser.wait("document.querySelector('[data-step=cards] .gs-badge').textContent === 'Working'", what="step 1 working")
        self.assertTrue(browser.js("document.getElementById('gs-all').disabled"))
        self.shot("getting-started-working")
        browser.wait("document.querySelector('[data-step=cards] .gs-badge').textContent === 'Done'", what="step 1 done", timeout=20)
        browser.wait("document.querySelector('[data-step=pictures] .gs-badge').textContent === 'Not started'")
        self.assertIn("POST /api/setup/all", log())

    def test_a_step_can_be_started_and_skipped_on_its_own(self):
        self.open(setup={"show": True})
        browser.wait("!!document.querySelector('[data-step=scanner] [data-skip]')")
        self.click("[data-step=scanner] [data-skip]")
        browser.wait("document.querySelector('[data-step=scanner] .gs-badge').textContent === 'Skipped'")
        self.assertEqual(self.text("[data-step=scanner] [data-start]"), "Do it after all")
        self.click("[data-step=cards] [data-start]")
        browser.wait("document.querySelector('[data-step=cards] .gs-badge').textContent === 'Working'")
        self.assertIn("Stop and skip", self.text("[data-step=cards] .gs-actions"))
        self.assertIn("POST /api/setup/skip", log())
        self.assertIn("POST /api/setup/start", log())

    def test_the_installers_choice_starts_the_scanner_by_itself(self):
        self.open(setup={"show": True, "auto_start": ["scanner"]})
        browser.wait("document.querySelector('[data-step=scanner] .gs-badge') && "
                     "document.querySelector('[data-step=scanner] .gs-badge').textContent === 'Working'",
                     what="the scanner download to start by itself")

    def test_close_and_never_again(self):
        self.open(setup={"show": True})
        browser.wait("!!document.getElementById('gs-close')")
        self.click("#gs-close")
        browser.wait("!document.getElementById('getting-started')")
        self.assertNotIn("POST /api/setup/close", log())                  # Close only hides it for now
        self.open(setup={"show": True})
        browser.wait("!!document.getElementById('gs-never')")
        self.click("#gs-never")
        browser.wait("!document.getElementById('getting-started')")
        self.assertIn("POST /api/setup/close", log())

    def test_settings_reopens_it_and_shows_the_version(self):
        self.open("settings")
        browser.wait("document.getElementById('app-version').textContent.includes('0.1.0-test')", what="the version")
        self.assertIn("Getting Started", self.text(".app-foot"))
        self.click("#open-setup")
        browser.wait("!!document.getElementById('getting-started')", what="Getting Started from Settings")
        browser.js("document.querySelector('.modal-back').scrollTop = 0")
        self.click("#gs-close")
        browser.wait("!document.getElementById('getting-started')")
        self.click("#foot-setup")
        browser.wait("!!document.getElementById('getting-started')", what="Getting Started from the footer")

    def test_all_done_offers_the_first_card(self):
        self.open(setup={"show": True, "states": {"cards": "done", "pictures": "done", "scanner": "done", "index": "done"}})
        browser.wait("!!document.getElementById('getting-started')")
        browser.wait("!document.querySelector('.gs-finished').hidden", what="the finished note")
        self.shot("getting-started-done")
        self.click("#gs-add")
        browser.wait("location.hash === '#add' && !document.getElementById('getting-started')")

    def test_the_zip_says_where_its_data_is(self):
        self.open(setup={"show": True, "portable": True})
        browser.wait("!!document.querySelector('.gs-where') && document.querySelector('.gs-where').textContent.length > 0")
        self.assertIn('"data" folder next to the app', self.text(".gs-where"))

    def test_usable_at_800_wide(self):
        browser.resize(800, 900)
        self.open(setup={"show": True})
        browser.wait("!!document.getElementById('getting-started')")
        self.assertLessEqual(browser.js("document.documentElement.scrollWidth"), 800)
        self.shot("getting-started-800")


if __name__ == "__main__":
    unittest.main()
