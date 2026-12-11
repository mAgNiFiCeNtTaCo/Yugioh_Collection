"""The real phone page in headless Edge against the phone listener with a fake scan pipeline.

Story 1: sign in, the PC goes away, three photos are taken (file-input stub), the page is closed and opened
again (it comes from the service worker, the photos from IndexedDB), the PC comes back: all three arrive,
each exactly once, byte for byte.
Story 2: the Review tab: the scanner never picks the rarity; the owner does, then Confirm and next.
"""
from __future__ import annotations

import time
import unittest

from ygocol import db, paths, phone

from test_phone_support import PORT, Edge, Running, edge_path, forget, png, temp_data

URL = "http://127.0.0.1:%d/" % PORT

ADD_PHOTO = """
(async () => {
  const canvas = document.createElement('canvas');
  canvas.width = %d; canvas.height = %d;
  const g = canvas.getContext('2d');
  g.fillStyle = '%s'; g.fillRect(0, 0, canvas.width, canvas.height);
  g.fillStyle = '#fff'; g.fillRect(10, 10, 40, 60);
  for (let y = 0; y < canvas.height; y += 6) for (let x = y %% 12; x < canvas.width; x += 12) g.fillRect(x, y, 3, 3);
  g.fillStyle = '#111'; for (let y = 3; y < canvas.height; y += 6) for (let x = 6; x < canvas.width; x += 12) g.fillRect(x, y, 3, 3);   // sharp light and dark detail: the photo check lets it through
  const blob = await new Promise((done) => canvas.toBlob(done, 'image/jpeg', 0.9));
  const file = new File([blob], 'IMG_%d.jpg', { type: 'image/jpeg' });
  const bytes = new Uint8Array(await file.arrayBuffer());
  const hash = await crypto.subtle.digest('SHA-256', bytes);
  const dt = new DataTransfer();
  dt.items.add(file);
  const input = document.getElementById('%s');
  input.files = dt.files;                      // what the iPhone camera hands the page
  input.dispatchEvent(new Event('change', { bubbles: true }));
  return Array.from(new Uint8Array(hash), (b) => b.toString(16).padStart(2, '0')).join('');
})()
"""


@unittest.skipUnless(edge_path(), "Microsoft Edge is not installed")
class PageTests(unittest.TestCase):
    def setUp(self):
        self.data = temp_data()
        self.run_ = Running(self.data, tailnet=None, allow_loopback=True)
        self.fake = self.run_.fake
        self.pin = self.run_.state.new_pin()
        self.edge = Edge()

    def tearDown(self):
        self.edge.close()
        self.run_.close()
        forget(self.data)

    def sign_in(self):
        e = self.edge
        e.cmd("Page.navigate", url=URL)
        e.wait("document.body && document.body.dataset.ready === '1' && document.body.dataset.view === 'login'",
               what="the sign-in screen")
        e.js("document.getElementById('pin').value = '%s'; document.getElementById('login-form').requestSubmit(); 1"
             % self.pin)
        e.wait("document.body.dataset.view === 'scan'", what="the Scan tab after the PIN")

    def test_three_photos_survive_a_lost_pc_and_a_closed_page(self):
        e = self.edge
        self.sign_in()
        # the cookie (HttpOnly, Secure, SameSite=Strict) was kept and is sent: an allowed route answers
        self.assertEqual(e.js("fetch('/api/lists').then((r) => r.status)"), 200)
        self.assertEqual(e.js("document.cookie"), "")
        self.assertEqual(e.js("fetch('/api/settings').then((r) => r.status)"), 404)
        version = phone.shell_version()
        e.wait("navigator.serviceWorker.ready.then(() => caches.open('%s')).then((c) => c.keys())"
               ".then((k) => k.length >= %d)" % (version, len(phone.shell_files()) - 1), what="the service worker")
        e.wait("!!navigator.serviceWorker.controller", what="the service worker taking the page")
        kept = e.js("caches.open('%s').then((c) => c.keys()).then((k) => k.map((r) => new URL(r.url).pathname))" % version)
        self.assertFalse([u for u in kept if u.startswith(("/api", "/img", "/photo"))], kept)

        self.run_.close()                                          # the PC goes away
        hashes = []
        for i, (w, h, colour, field) in enumerate([(640, 480, '#a33', 'cam'), (800, 600, '#3a3', 'cam'),
                                                   (480, 640, '#33a', 'lib')]):
            hashes.append(e.js(ADD_PHOTO % (w, h, colour, i, field)))
            e.wait("document.body.dataset.queue === '%d'" % (i + 1), what="photo %d in the queue" % (i + 1))
            self.assertEqual(e.js("document.getElementById('%s').value" % field), "")   # ready for the next one
        self.assertEqual(len(set(hashes)), 3)
        e.wait("!document.getElementById('banner').hidden", 40, what="the PC-not-reachable banner")
        self.assertIn("not reachable", e.js("document.getElementById('banner').textContent"))
        self.assertEqual(self.fake.uploads, [])

        e.cmd("Page.reload")                                       # the page is closed and opened, PC still away
        e.wait("document.body && document.body.dataset.ready === '1'", 40, what="the page from the service worker")
        self.assertEqual(e.js("document.body.dataset.view"), "scan")           # still usable without the PC
        self.assertEqual(e.js("document.body.dataset.queue"), "3")
        self.assertEqual(e.js("document.querySelectorAll('#queue li').length"), 3)
        self.assertEqual(self.fake.uploads, [])

        self.run_ = Running(self.data, self.fake, tailnet=None, allow_loopback=True)      # the PC is back
        e.js("window.dispatchEvent(new Event('online')); 1")
        e.wait("document.body.dataset.queue === '0'", 60, what="the queue to empty")
        time.sleep(2.5)                                            # anything sent twice would show up now
        e.js("window.dispatchEvent(new Event('online')); 1")
        time.sleep(1.5)
        self.assertEqual(len(self.fake.uploads), 3)
        self.assertEqual(sorted(u["sha"] for u in self.fake.uploads), sorted(hashes))    # the original bytes
        ids = [u["client_id"] for u in self.fake.uploads]
        self.assertEqual(len(set(ids)), 3)
        for client_id in ids:
            self.assertRegex(client_id, r"^[0-9a-f]{32}$")
        self.assertEqual({u["source"] for u in self.fake.uploads}, {"phone"})
        self.assertEqual(len({u["batch"] for u in self.fake.uploads}), 1)      # one sitting, one batch
        self.assertEqual(e.js("document.querySelectorAll('#sent li').length"), 3)
        self.assertTrue(e.js("document.getElementById('queue-box').hidden"))
        # nothing is left on the phone
        left = e.js("""(async () => {
          const count = (name, store) => new Promise((done) => {
            const req = indexedDB.open(name, 1);
            req.onsuccess = () => { const c = req.result.transaction(store).objectStore(store).count();
                                    c.onsuccess = () => done(c.result); };
          });
          return [await count('ygocol-phone-queue', 'queue'), await count('ygocol-phone-pics', 'pics')];
        })()""")
        self.assertEqual(left, [0, 0])

    def test_scanner_off_keeps_photos_until_it_is_back(self):
        e = self.edge
        self.fake.scanner = "off"
        self.sign_in()
        e.wait("!document.getElementById('banner').hidden", what="the scanner banner")
        self.assertIn("scanner", e.js("document.getElementById('banner').textContent"))
        e.js(ADD_PHOTO % (320, 240, '#555', 9, 'cam'))
        e.wait("document.body.dataset.queue === '1'")
        time.sleep(1.5)
        self.assertEqual(self.fake.uploads, [])
        self.fake.scanner = "ready"
        e.js("document.getElementById('send-now').click(); 1")
        e.wait("document.body.dataset.queue === '0'", what="the photo to go once the scanner is back")
        self.assertEqual(len(self.fake.uploads), 1)

    def test_review_the_owner_picks_the_rarity(self):
        e = self.edge
        (paths.photos_dir() / "scan_test1.png").write_bytes(png(8, 12))
        scan_id = self.fake.add_ready_scan("scan_test1.png")
        self.sign_in()
        e.wait("!document.getElementById('badge').hidden && document.getElementById('badge').textContent === '1'",
               what="the Review badge")
        e.js("document.getElementById('tab-review').click(); 1")
        e.wait("document.querySelectorAll('.opts.tall .pick').length === 2", what="the two rarities of the set code")
        text = e.js("document.getElementById('review').innerText")
        for words in ("Card 1 of 1", "TEST-EN001", "Test Dragon", "Tilt the card away from the light",
                      "Rainbow name, sparkly picture.", "Choose the rarity."):
            self.assertIn(words, text)
        self.assertTrue(e.js("document.getElementById('confirm').disabled"))   # rarity is never picked for you
        self.assertEqual(e.js("document.querySelectorAll('.opts.tall .pick.on').length"), 0)
        self.assertEqual(e.js("document.querySelector('.opts.tall .pick').firstChild.textContent"), "Secret Rare")
        self.assertTrue(e.js("document.querySelector('.photo-wrap img').naturalWidth > 0"))
        e.js("[...document.querySelectorAll('.opts.tall .pick')].find((b) => b.textContent.startsWith('Secret Rare')).click(); 1")
        e.wait("!document.getElementById('confirm').disabled", what="Confirm to switch on")
        # the read edition was confident, so it is already chosen; one more copy, then confirm
        e.js("document.querySelector('.qty [aria-label=\"One more\"]').click(); 1")
        e.js("document.getElementById('confirm').click(); 1")
        e.wait("document.getElementById('review').innerText.includes('Nothing to review')", what="the next card")
        self.assertEqual(len(self.fake.confirms), 1)
        sent = self.fake.confirms[0]
        self.assertEqual((sent["scan_id"], sent["card_index"]), (scan_id, 0))
        # no picture is named for a card with one artwork: the PC takes the card's own (brief F5)
        self.assertEqual(sent["item"], {"printing_id": 2, "edition": "1st Edition", "language": "EN",
                                        "condition": "NM", "quantity": 2})
        self.assertIn("Added: 2 x Test Dragon", e.js("document.getElementById('toast').textContent"))

    def test_close_up_of_the_set_code_picks_it(self):
        e = self.edge
        (paths.photos_dir() / "scan_test2.png").write_bytes(png(8, 12))
        self.fake.two_sets = True
        scan_id = self.fake.add_ready_scan("scan_test2.png")
        self.fake.scans[scan_id]["result"]["cards"][0]["set_code"] = {"text": None, "raw": None, "confident": False}
        self.sign_in()
        e.wait("!document.getElementById('badge').hidden", what="the Review badge")
        e.js("document.getElementById('tab-review').click(); 1")
        e.wait("!!document.getElementById('closeup')", what="the close-up button of a card in two sets")
        self.assertIn("could not be read", e.js("document.getElementById('review').innerText"))
        e.js(ADD_PHOTO % (300, 200, '#556', 9, 'closeup-file'))
        e.wait("document.querySelector('#review select.field').value === 'DEMO-EN050'", what="the set code from the close-up")
        e.wait("document.getElementById('toast').textContent.includes('Read DEMO-EN050')", what="the toast")
        self.assertEqual(len(self.fake.code_photos), 1)
        sent = self.fake.code_photos[0]
        self.assertEqual((sent["scan_id"], sent["card"], sent["card_id"]), (scan_id, 0, 1001))
        self.assertGreater(sent["size"], 0)
        # one rarity under that code: picked; the code now counts as read, so no close-up button
        self.assertEqual(e.js("document.querySelectorAll('.opts.tall .pick.on').length"), 1)
        self.assertFalse(e.js("!!document.getElementById('closeup')"))

    # ---------------------------------------------------------------- brief H1: catching up with the PC page
    def add_items(self):
        """Two owned cards in the temp database: one in list 1, one in list 2 (the fake lists name them)."""
        conn = db.connect()
        now = db.now_iso()
        conn.execute("INSERT INTO cards (card_id, name, updated_at) VALUES (1001, 'Test Dragon', ?)", (now,))
        conn.execute("INSERT INTO cards (card_id, name, updated_at) VALUES (1002, 'Test Wizard', ?)", (now,))
        conn.execute("INSERT INTO printings (printing_id, card_id, set_code, rarity, source) "
                     "VALUES (1, 1001, 'TEST-EN001', 'Secret Rare', 'manual')")
        conn.execute("INSERT INTO printings (printing_id, card_id, set_code, rarity, source) "
                     "VALUES (2, 1002, 'TEST-EN002', 'Super Rare', 'manual')")
        conn.execute("INSERT INTO items (printing_id, edition, quantity, list_id, created_at, updated_at) "
                     "VALUES (1, '1st Edition', 1, 1, ?, ?)", (now, now))
        conn.execute("INSERT INTO items (printing_id, edition, quantity, list_id, created_at, updated_at) "
                     "VALUES (2, 'Unlimited', 2, 2, ?, ?)", (now, now))
        conn.close()

    def test_logo_is_the_blue_eyes_art_once_signed_in(self):
        e = self.edge
        # a drawn picture under the Blue-Eyes picture's name (never the real art in a test)
        (paths.img_dir("cropped")).mkdir(parents=True, exist_ok=True)
        (paths.img_dir("cropped") / "89631144.jpg").write_bytes(png(40, 40, (40, 90, 200)))
        e.cmd("Page.navigate", url=URL)
        e.wait("document.body && document.body.dataset.ready === '1'", what="the page")
        # before the PIN: card pictures do not answer, the drawn mark stays
        self.assertTrue(e.js("document.getElementById('brand-mark').src.endsWith('/phone/icon-180.png')"))
        self.assertNotEqual(e.js("document.getElementById('brand-mark').dataset.art || ''"), "1")
        self.sign_in()
        e.wait("document.getElementById('brand-mark').dataset.art === '1'", what="the Blue-Eyes art in the mark")
        self.assertTrue(e.js("document.getElementById('brand-mark').src.endsWith('/img/cropped/89631144.jpg')"))
        self.assertTrue(e.js("document.getElementById('brand-mark').naturalWidth > 0"))
        self.assertTrue(e.js("document.getElementById('brand-mark').classList.contains('art')"))
        # the home-screen icon stays the project's own drawing
        self.assertEqual(e.js("document.querySelector('link[rel=apple-touch-icon]').getAttribute('href')"),
                         "/phone/icon-180.png")

    def test_logo_stays_drawn_without_the_picture(self):
        e = self.edge
        self.sign_in()
        time.sleep(1.5)
        self.assertTrue(e.js("document.getElementById('brand-mark').src.endsWith('/phone/icon-180.png')"))
        self.assertNotEqual(e.js("document.getElementById('brand-mark').dataset.art || ''"), "1")
        self.assertTrue(e.js("document.getElementById('brand-mark').naturalWidth > 0"))

    def test_profiles_filter_the_cards_and_new_cards_go_into_the_chosen_one(self):
        e = self.edge
        self.add_items()
        (paths.photos_dir() / "scan_test2.png").write_bytes(png(8, 12))
        self.fake.add_ready_scan("scan_test2.png")
        self.sign_in()
        e.wait("!document.getElementById('profile-box').hidden && document.querySelectorAll('#profiles .chip').length === 3",
               what="the profile row")
        self.assertEqual(e.js("[...document.querySelectorAll('#profiles .chip')].map((b) => b.textContent)"),
                         ["All cards", "Binder", "For sale"])
        self.assertEqual(e.js("document.querySelector('#profiles .chip.on').textContent"), "All cards")
        e.wait("document.querySelectorAll('#recent li').length === 2", what="both cards under All cards")
        self.assertEqual(e.js("document.getElementById('recent-title').textContent"), "Last added to your collection")

        e.js("document.querySelector('#profiles [data-profile=\"2\"]').click(); 1")
        e.wait("document.querySelectorAll('#recent li').length === 1", what="only the For sale card")
        self.assertIn("Test Wizard", e.js("document.getElementById('recent').innerText"))
        self.assertEqual(e.js("document.getElementById('recent-title').textContent"), "Last added to For sale")
        self.assertEqual(e.js("document.querySelector('#profiles .chip.on').textContent"), "For sale")
        self.assertEqual(e.js("document.querySelector('#profiles .chip.on').getAttribute('aria-pressed')"), "true")
        self.assertIn("go into For sale", e.js("document.getElementById('profile-hint').textContent"))
        self.assertEqual(e.js("localStorage.getItem('ygocol-phone-profile')"), "2")

        # a card confirmed in Review goes into the chosen profile
        e.js("document.getElementById('tab-review').click(); 1")
        e.wait("document.querySelectorAll('.opts.tall .pick').length === 2", what="the rarities")
        e.js("[...document.querySelectorAll('.opts.tall .pick')].find((b) => b.textContent.startsWith('Secret Rare')).click(); 1")
        e.wait("!document.getElementById('confirm').disabled", what="Confirm to switch on")
        self.assertEqual(e.js("document.querySelector('select[aria-label=List]').value"), "2")
        e.js("document.getElementById('confirm').click(); 1")
        e.wait("document.getElementById('review').innerText.includes('Nothing to review')", what="the card added")
        self.assertEqual(self.fake.confirms[0]["item"].get("list_id"), 2)

        # the choice is kept on the phone: after closing and opening the page it is still For sale
        e.cmd("Page.reload")
        e.wait("document.body && document.body.dataset.ready === '1' && document.body.dataset.view === 'scan'",
               what="the page again")
        e.wait("document.querySelector('#profiles .chip.on') && document.querySelector('#profiles .chip.on').textContent === 'For sale'",
               what="For sale still chosen")
        # an empty profile says so; All cards shows everything again
        e.js("document.querySelector('#profiles [data-profile=\"1\"]').click(); 1")
        e.wait("document.querySelectorAll('#recent li').length === 1 && document.getElementById('recent-title').textContent === 'Last added to Binder'",
               what="the Binder card")
        e.js("document.querySelector('#profiles [data-profile=\"\"]').click(); 1")
        e.wait("document.querySelectorAll('#recent li').length === 2", what="all cards again")
        self.assertIsNone(e.js("JSON.parse(localStorage.getItem('ygocol-phone-profile'))"))

    def test_profiles_work_with_an_app_started_before_they_came(self):
        """The page files come from disk at once; the Python only after a restart. An older app ignores ?list=
        and sends no list_id: the page then sorts the rows by the list's name itself."""
        e = self.edge
        self.add_items()
        real = phone._phone_recent

        def old_recent(ctx):
            ctx.query.pop("list", None)
            answer = real(ctx)
            for row in answer["items"]:
                row.pop("list_id", None)
            return answer

        i = next(n for n, r in enumerate(phone.PHONE_ROUTES) if r[1] == "/api/phone/recent")
        phone.PHONE_ROUTES[i] = ("GET", "/api/phone/recent", old_recent)
        self.addCleanup(phone.PHONE_ROUTES.__setitem__, i, ("GET", "/api/phone/recent", real))
        self.run_.close()
        self.run_ = Running(self.data, self.fake, tailnet=None, allow_loopback=True)
        self.sign_in()
        e.wait("document.querySelectorAll('#recent li').length === 2", what="both cards under All cards")
        e.js("document.querySelector('#profiles [data-profile=\"1\"]').click(); 1")
        e.wait("document.querySelectorAll('#recent li').length === 1", what="only the Binder card")
        self.assertIn("Test Dragon", e.js("document.getElementById('recent').innerText"))

    def test_a_profile_that_is_gone_counts_as_all_cards(self):
        e = self.edge
        e.cmd("Page.navigate", url=URL)
        e.wait("document.body && document.body.dataset.ready === '1'", what="the page")
        e.js("localStorage.setItem('ygocol-phone-profile', '77'); 1")              # a list deleted on the PC
        self.sign_in()
        e.wait("document.querySelectorAll('#profiles .chip').length === 3", what="the profile row")
        self.assertEqual(e.js("document.querySelector('#profiles .chip.on').textContent"), "All cards")

    def test_look_up_buttons_on_the_card(self):
        e = self.edge
        (paths.photos_dir() / "scan_test3.png").write_bytes(png(8, 12))
        self.fake.add_ready_scan("scan_test3.png")
        self.sign_in()
        e.js("document.getElementById('tab-review').click(); 1")
        e.wait("document.querySelectorAll('.opts.tall .pick').length === 2", what="the rarities")
        e.js("[...document.querySelectorAll('.opts.tall .pick')].find((b) => b.textContent.startsWith('Secret Rare')).click(); 1")
        e.wait("!!document.getElementById('ebay-link')", what="the look-up buttons")
        links = e.js("[...document.querySelectorAll('.looks a')].map((a) => [a.id, a.href, a.target, a.rel, a.textContent])")
        self.assertEqual([l[0] for l in links], ["ebay-link", "pricecharting-link"])        # English: no Asian shops
        self.assertEqual(links[0][1], "https://www.ebay.com/sch/i.html?_nkw=Test%20Dragon%20TEST-EN001%20Secret%20Rare"
                                      "&LH_Sold=1&LH_Complete=1")
        self.assertEqual(links[1][1], "https://www.pricecharting.com/search-products?type=prices&q=Test%20Dragon%20TEST-EN001")
        for link in links:
            self.assertEqual((link[2], link[3]), ("_blank", "noopener noreferrer"))
        self.assertIn("Opens in Safari", e.js("document.getElementById('review').innerText"))

        def choose(language):
            e.js("(() => { const s = document.querySelector('select[aria-label=Language]'); s.value = '%s';"
                 " s.dispatchEvent(new Event('change')); return 1; })()" % language)

        choose("JP")
        e.wait("!!document.getElementById('yuyutei-link')", what="the Japanese shops")
        self.assertEqual(e.js("document.getElementById('yuyutei-link').href"),
                         "https://yuyu-tei.jp/sell/ygo/s/search?search_word=TEST-JP001")
        self.assertEqual(e.js("document.getElementById('tcgrepublic-link').href"),
                         "https://www.google.com/search?q=site%3Atcgrepublic.com%20TEST-JP001")
        self.assertIn("Japanese", e.js("decodeURIComponent(document.getElementById('ebay-link').href)"))
        self.assertEqual(e.js("document.getElementById('yuyutei-link').rel"), "noopener noreferrer")

        choose("AE")
        e.wait("!document.getElementById('yuyutei-link') && !!document.getElementById('tcgrepublic-link')",
               what="Asian-English: TCG Republic only")
        self.assertEqual(e.js("document.getElementById('tcgrepublic-link').href"),
                         "https://www.google.com/search?q=site%3Atcgrepublic.com%20TEST-AE001")
        self.assertIn("Asian English", e.js("decodeURIComponent(document.getElementById('ebay-link').href)"))

        # the Asian code comes from one place: the server's own answer wins over the -EN guess
        got = e.js("import('/js/phone-lookup.js').then((m) => [m.asianCode({ set_code: 'RA05-EN085', language: 'JP' }),"
                   " m.asianCode({ set_code: 'RA05-EN085', language: 'AE' }),"
                   " m.asianCode({ set_code: 'RA05-EN085', language: 'JP', asian_code: 'RC04-JP001' })])")
        self.assertEqual(got, ["RA05-JP085", "RA05-AE085", "RC04-JP001"])

        # the confirmed card is the same as before: the language and nothing about the look-ups
        e.js("document.getElementById('confirm').click(); 1")
        e.wait("document.getElementById('review').innerText.includes('Nothing to review')", what="the card added")
        self.assertEqual(self.fake.confirms[0]["item"]["language"], "AE")


if __name__ == "__main__":
    unittest.main()
