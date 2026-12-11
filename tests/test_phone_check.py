"""The phone's photo check and framing guide, in headless Edge against the fake phone server.

Every picture is drawn here: a made-up card (plain shapes and made-up words, no card art), sharp, blurred,
shaken, dark, washed out, and one that sparkles all over. Set YGOCOL_WEB_SHOTS to a folder to keep two
screenshots (the guide, the "looks blurry" question)."""
from __future__ import annotations

import base64
import os
import time
import unittest
from pathlib import Path

from test_phone_support import PORT, Edge, Running, edge_path, forget, temp_data

URL = "http://127.0.0.1:%d/" % PORT
CLOSE_TIP = ("Taken very close: hold the phone further back so the card fills about half the picture. "
             "The small print comes out sharper.")

# window.makePhoto({w, h, blur, shake, shade, wash, sparkle, share}) -> a JPEG File of a made-up card
HELPERS = r"""
(() => {
  function rnd(seed) { let s = seed; return () => { s = (s * 1664525 + 1013904223) % 4294967296; return s / 4294967296; }; }
  function drawCard(o) {
    const c = document.createElement('canvas');
    c.width = o.w || 1500; c.height = o.h || 2000;
    const g = c.getContext('2d');
    const r = rnd(o.seed || 11);
    g.fillStyle = o.table || '#23262b'; g.fillRect(0, 0, c.width, c.height);      // a plain dark surface
    const cw = c.width * (o.share || 0.5), ch = cw * 1.457;
    const x0 = (c.width - cw) / 2, y0 = (c.height - ch) / 2, u = cw / 100;
    g.fillStyle = '#b98d4f'; g.fillRect(x0, y0, cw, ch);
    g.fillStyle = '#efe3c8'; g.fillRect(x0 + 6 * u, y0 + 6 * u, 88 * u, 11 * u);    // name bar
    g.fillStyle = '#1a1a1a'; g.font = 'bold ' + (7 * u) + 'px sans-serif'; g.textBaseline = 'middle';
    g.fillText('TEST DRAGON', x0 + 9 * u, y0 + 11.5 * u);
    g.fillStyle = '#31506b'; g.fillRect(x0 + 11 * u, y0 + 26 * u, 78 * u, 76 * u);  // picture: plain shapes
    for (let i = 0; i < 40; i += 1) {
      g.strokeStyle = ['#e8d27a', '#9fd0e8', '#f1f1f1', '#22323f'][i % 4]; g.lineWidth = Math.max(1, u * 0.5);
      g.beginPath(); g.moveTo(x0 + (12 + 76 * r()) * u, y0 + (27 + 74 * r()) * u);
      g.lineTo(x0 + (12 + 76 * r()) * u, y0 + (27 + 74 * r()) * u); g.stroke();
      g.beginPath(); g.arc(x0 + (20 + 60 * r()) * u, y0 + (35 + 58 * r()) * u, (1 + 5 * r()) * u, 0, 7); g.stroke();
    }
    g.fillStyle = '#1a1a1a'; g.font = (3.4 * u) + 'px sans-serif';
    g.fillText('TEST-EN001', x0 + 62 * u, y0 + 105 * u);                           // set code
    g.fillStyle = '#efe3c8'; g.fillRect(x0 + 7 * u, y0 + 109 * u, 86 * u, 29 * u);  // text box
    g.fillStyle = '#1a1a1a'; g.font = (3 * u) + 'px sans-serif';
    for (let i = 0; i < 7; i += 1) g.fillText('This made-up card only tests the photo check ' + i, x0 + 9 * u, y0 + (112 + i * 3.7) * u);
    g.fillText('12345678', x0 + 8 * u, y0 + 142 * u);
    if (o.sparkle) {                                                                // glitter all over the card
      for (let i = 0; i < 9000; i += 1) {
        g.fillStyle = ['#ffffff', '#fff3a0', '#b8f0ff', '#ffc8f0'][i % 4];
        g.fillRect(x0 + cw * r(), y0 + ch * r(), 2, 2);
      }
    }
    return c;
  }
  window.makePhoto = async (o) => {
    let c = drawCard(o);
    if (o.blur || o.shake) {
      const b = document.createElement('canvas'); b.width = c.width; b.height = c.height;
      const g = b.getContext('2d');
      if (o.blur) { g.filter = 'blur(' + o.blur + 'px)'; g.drawImage(c, 0, 0); }
      else { g.globalCompositeOperation = 'lighter'; g.globalAlpha = 1 / o.shake;        // the average of shifted copies
             for (let i = 0; i < o.shake; i += 1) g.drawImage(c, i - o.shake / 2, 0);
             g.globalAlpha = 1; g.globalCompositeOperation = 'source-over'; }
      c = b;
    }
    const g = c.getContext('2d');
    if (o.shade) { g.fillStyle = 'rgba(0,0,0,' + o.shade + ')'; g.fillRect(0, 0, c.width, c.height); }
    if (o.wash) { g.fillStyle = 'rgba(255,255,255,' + o.wash + ')'; g.fillRect(0, 0, c.width, c.height); }
    const blob = await new Promise((done) => c.toBlob(done, 'image/jpeg', 0.92));
    return new File([blob], 'IMG_' + (o.seed || 0) + '.jpg', { type: 'image/jpeg' });
  };
  window.give = async (id, list) => {
    const dt = new DataTransfer();
    for (const o of list) dt.items.add(o instanceof File ? o : await window.makePhoto(o));
    const input = document.getElementById(id);
    input.files = dt.files;
    input.dispatchEvent(new Event('change', { bubbles: true }));
    return dt.files.length;
  };
  window.judge = async (o) => {
    const m = await import('/js/phone-check.js');
    const out = await m.checkPhoto(o instanceof File ? o : await window.makePhoto(o));
    return { problem: out.problem, ms: out.ms, sharp: out.numbers ? Math.round(out.numbers.sharp) : null,
             p90: out.numbers ? out.numbers.p90 : null, p05: out.numbers ? out.numbers.p05 : null,
             blown: out.numbers ? Math.round(out.numbers.blown * 1000) / 1000 : null };
  };
  return 1;
})()
"""


def shot(edge, name):
    folder = os.environ.get("YGOCOL_WEB_SHOTS")
    if folder:
        data = edge.cmd("Page.captureScreenshot", format="png")["data"]
        Path(folder).mkdir(parents=True, exist_ok=True)
        (Path(folder) / name).write_bytes(base64.b64decode(data))


@unittest.skipUnless(edge_path(), "Microsoft Edge is not installed")
class PhotoCheckTests(unittest.TestCase):
    def setUp(self):
        self.data = temp_data()
        self.run_ = Running(self.data, tailnet=None, allow_loopback=True)
        self.fake = self.run_.fake
        self.pin = self.run_.state.new_pin()
        self.edge = Edge()
        e = self.edge
        e.cmd("Page.navigate", url=URL)
        e.wait("document.body && document.body.dataset.ready === '1' && document.body.dataset.view === 'login'",
               what="the sign-in screen")
        e.js("document.getElementById('pin').value = '%s'; document.getElementById('login-form').requestSubmit(); 1"
             % self.pin)
        e.wait("document.body.dataset.view === 'scan'", what="the Scan tab after the PIN")
        e.js(HELPERS)

    def tearDown(self):
        self.edge.close()
        self.run_.close()
        forget(self.data)

    def uploads(self, n, seconds=20):
        deadline = time.time() + seconds
        while len(self.fake.uploads) < n and time.time() < deadline:
            time.sleep(0.1)
        time.sleep(0.6)                                   # one too many would show up now
        self.assertEqual(len(self.fake.uploads), n)

    def test_the_numbers_sharp_blurred_shaken_dark_washed_out_and_sparkling(self):
        e = self.edge
        sharp = e.js("window.judge({})")
        self.assertIsNone(sharp["problem"], sharp)
        self.assertGreater(sharp["sharp"], 300, sharp)                      # far above the limit of 150
        self.assertIsNone(e.js("window.judge({share: 0.85})")["problem"])   # close up is not blurry
        self.assertIsNone(e.js("window.judge({share: 0.3})")["problem"])    # a small card on a dark surface
        self.assertIsNone(e.js("window.judge({w: 4032, h: 3024, share: 0.36})")["problem"])
        blurred = e.js("window.judge({blur: 4})")
        self.assertEqual(blurred["problem"], "blur", blurred)
        self.assertLess(blurred["sharp"], 75, blurred)
        self.assertEqual(e.js("window.judge({shake: 14})")["problem"], "blur")       # a moving hand
        self.assertEqual(e.js("window.judge({shade: 0.8})")["problem"], "dark")
        self.assertIsNone(e.js("window.judge({shade: 0.3})")["problem"])             # dim, still readable
        self.assertEqual(e.js("window.judge({wash: 0.6})")["problem"], "bright")
        self.assertIsNone(e.js("window.judge({share: 0.3, table: '#ffffff'})")["problem"])   # a small card on a white table
        # foil sparkle raises the measure on a sharp card and must not hide a blurred one
        glitter = e.js("window.judge({sparkle: true})")
        self.assertIsNone(glitter["problem"], glitter)
        self.assertGreater(glitter["sharp"], sharp["sharp"])
        soft = e.js("window.judge({sparkle: true, blur: 4})")
        self.assertEqual(soft["problem"], "blur", soft)
        # a full 12-megapixel photo: checked in well under a second
        big = e.js("window.judge({w: 3024, h: 4032})")
        self.assertIsNone(big["problem"], big)
        self.assertLess(big["ms"], 1000, big)
        self.assertEqual(e.js("window.judge({w: 3024, h: 4032, blur: 8})")["problem"], "blur")
        print("\n   phone check: sharp %(sharp)s; 12 MP photo %(ms)s ms" % {"sharp": sharp["sharp"], "ms": big["ms"]},
              "blurred", blurred["sharp"], "sparkle", glitter["sharp"], "sparkle blurred", soft["sharp"])

    def test_a_check_that_cannot_run_never_holds_a_photo_back(self):
        e = self.edge
        junk = e.js("window.judge(new File([new Uint8Array([1, 2, 3, 4, 5])], 'x.jpg', {type: 'image/jpeg'}))")
        self.assertIsNone(junk["problem"])                                  # cannot be opened here: just send
        self.assertIsNone(e.js("window.judge({w: 60, h: 40})")["problem"])  # too small to say
        e.js("window.give('cam', [new File([new Uint8Array([9, 9, 9, 9])], 'y.jpg', {type: 'image/jpeg'})])")
        self.uploads(1)
        self.assertEqual(e.js("document.body.dataset.check || ''"), "")
        self.assertEqual(self.fake.uploads[0]["size"], 4)

    def test_a_good_photo_goes_at_once_and_a_blurry_one_asks(self):
        e = self.edge
        e.js("window.give('cam', [{seed: 1}])")
        self.uploads(1)                                                     # no question, no extra tap
        self.assertTrue(e.js("document.getElementById('check-box').hidden"))
        self.assertFalse(e.js("document.getElementById('shoot').hidden"))

        e.js("window.give('cam', [{seed: 2, blur: 4}])")
        e.wait("document.body.dataset.check === 'blur'", what="the blurry question")
        self.assertEqual(e.js("document.getElementById('check-text').textContent"),
                         "This photo looks blurry: hold the phone still and tap the card to focus.")
        e.wait("document.getElementById('check-pic').naturalWidth > 0", what="the small photo")
        visible = e.js("[...document.querySelectorAll('#check-box .btn')].filter((b) => !b.hidden).map((b) => b.textContent)")
        self.assertEqual(visible, ["Retake", "Send anyway"])
        self.assertTrue(e.js("document.getElementById('shoot').hidden"))    # one thing to answer at a time
        self.assertEqual(e.js("document.getElementById('check-again').htmlFor"), "cam")   # Retake opens the camera
        shot(e, "f4-blurry-question.png")
        self.uploads(1)                                                     # held back, not sent
        e.js("document.getElementById('check-send').click(); 1")           # Send anyway
        self.uploads(2)
        self.assertEqual(e.js("document.body.dataset.check"), "")
        self.assertFalse(e.js("document.getElementById('shoot').hidden"))
        self.assertTrue(e.js("document.getElementById('check-pic').hidden || !document.getElementById('check-pic').src"))

    def test_retake_drops_the_photo_and_takes_the_new_one(self):
        e = self.edge
        e.js("window.give('cam', [{seed: 3, shade: 0.8}])")
        e.wait("document.body.dataset.check === 'dark'", what="the too-dark question")
        self.assertIn("too dark", e.js("document.getElementById('check-text').textContent"))
        # Retake: the label opens the camera (not in a test); the new photo comes back through the same input
        e.js("document.getElementById('cam').addEventListener('click', (ev) => ev.preventDefault(), {once: true});"
             "document.getElementById('check-again').click(); 1")
        self.assertEqual(e.js("document.body.dataset.check"), "dark")       # still there if the camera is closed
        good = e.js("window.makePhoto({seed: 4}).then(async (f) => { window.kept = f; const h = await crypto.subtle"
                    ".digest('SHA-256', await f.arrayBuffer()); return Array.from(new Uint8Array(h), (b) => "
                    "b.toString(16).padStart(2, '0')).join(''); })")
        e.js("window.give('cam', [window.kept])")
        self.uploads(1)
        self.assertEqual(self.fake.uploads[0]["sha"], good)                 # the new photo, untouched; the dark one is gone
        self.assertEqual(e.js("document.body.dataset.check"), "")
        left = e.js("""new Promise((done) => { const req = indexedDB.open('ygocol-phone-pics', 1);
          req.onsuccess = () => { const c = req.result.transaction('pics').objectStore('pics').count();
                                  c.onsuccess = () => done(c.result); }; })""")
        self.assertEqual(left, 0)

    def test_several_photos_get_one_summary_line(self):
        e = self.edge
        e.js("window.give('lib', [{seed: 5}, {seed: 6, blur: 4}, {seed: 7}, {seed: 8, blur: 5}])")
        e.wait("document.body.dataset.check === 'several'", what="the summary question")
        self.assertEqual(e.js("document.getElementById('check-text').textContent"), "2 of 4 photos look blurry.")
        visible = e.js("[...document.querySelectorAll('#check-box .btn')].filter((b) => !b.hidden).map((b) => b.textContent)")
        self.assertEqual(visible, ["Leave those out", "Send all"])
        self.assertTrue(e.js("document.getElementById('check-pic').hidden"))
        self.uploads(2)                                                     # the two good ones are on their way
        e.js("document.getElementById('check-drop').click(); 1")           # Leave those out
        self.uploads(2)
        self.assertEqual(e.js("document.body.dataset.check"), "")

        e.js("window.give('lib', [{seed: 9, blur: 4}, {seed: 10, wash: 0.6}, {seed: 12}])")
        e.wait("document.body.dataset.check === 'several'", what="the second summary")
        self.assertEqual(e.js("document.getElementById('check-text').textContent"),
                         "2 of 3 photos look hard to read (blurry, washed out).")
        e.js("document.getElementById('check-send').click(); 1")           # Send all
        self.uploads(5)
        self.assertEqual(len({u["client_id"] for u in self.fake.uploads}), 5)

        e.js("window.give('lib', [{seed: 13, wash: 0.6}])")                # one photo from the library
        e.wait("document.body.dataset.check === 'bright'", what="the washed-out question")
        self.assertIn("washed out", e.js("document.getElementById('check-text').textContent"))
        visible = e.js("[...document.querySelectorAll('#check-box .btn')].filter((b) => !b.hidden).map((b) => b.textContent)")
        self.assertEqual(visible, ["Leave it out", "Send anyway"])
        e.js("document.getElementById('check-drop').click(); 1")
        self.uploads(5)

    def test_the_guide_is_there_and_stays_folded(self):
        e = self.edge
        self.assertFalse(e.js("document.getElementById('guide-body').hidden"))
        lines = e.js("[...document.querySelectorAll('#guide-body li')].map((li) => li.textContent)")
        self.assertEqual(lines, ["Hold the phone 20 to 25 cm away, so the card fills about half the picture.",
                                 "Lay the card flat on a plain dark surface.", "Light from the side, flash off.",
                                 "One or two cards per photo, filling the picture. A valuable card: zoom to 2x."])
        box = e.js("(() => { const r = document.querySelector('.guide-pic').getBoundingClientRect();"
                   " const c = document.querySelector('.g-card').getBoundingClientRect();"
                   " return [r.width, r.bottom, c.width / r.width, window.innerHeight]; })()")
        self.assertGreater(box[0], 60)
        self.assertLess(box[1], box[3])                                     # on the first screen, no scrolling
        self.assertAlmostEqual(box[2], 0.5, delta=0.05)                     # the drawn card is half the frame
        self.assertEqual(e.js("document.querySelectorAll('#guide image, #guide img').length"), 0)   # drawn, no art
        shot(e, "f4-guide.png")
        e.js("document.getElementById('guide-toggle').click(); 1")
        self.assertTrue(e.js("document.getElementById('guide-body').hidden"))
        self.assertEqual(e.js("document.getElementById('guide-toggle').getAttribute('aria-expanded')"), "false")
        self.assertEqual(e.js("document.getElementById('guide-word').textContent"), "Show")
        e.cmd("Page.reload")
        e.wait("document.body && document.body.dataset.ready === '1' && document.body.dataset.view === 'scan'", 40,
               what="the page again")
        self.assertTrue(e.js("document.getElementById('guide-body').hidden"))     # still folded
        e.js("document.getElementById('guide-toggle').click(); 1")
        self.assertFalse(e.js("document.getElementById('guide-body').hidden"))

    def test_the_pcs_tips_show_on_the_scan_tab_when_the_photo_was_read(self):
        e = self.edge
        e.js("window.give('cam', [{seed: 14, share: 0.9}])")
        self.uploads(1)
        e.wait("document.querySelectorAll('#sent li').length === 1", what="the sent row")
        self.assertTrue(e.js("document.querySelector('#sent .tip').hidden"))
        with self.fake.lock:
            scan = next(iter(self.fake.scans.values()))
            scan.update(status="ready", result={"photo": None, "message": None, "took_ms": 5, "cards": [{}],
                                                "quality": {"ok": True, "tips": [CLOSE_TIP]}})
        e.wait("!document.querySelector('#sent .tip').hidden", 40, what="the tip on the sent row")
        self.assertEqual(e.js("document.querySelector('#sent .tip').textContent"), CLOSE_TIP)
        self.assertIn("Ready to review: 1 card found", e.js("document.querySelector('#sent li').innerText"))
        seen = e.js("(() => { const r = document.querySelector('#sent .tip').getBoundingClientRect();"
                    " return r.height > 0 && r.width > 0; })()")
        self.assertTrue(seen)                                               # shown without opening the card


if __name__ == "__main__":
    unittest.main()
