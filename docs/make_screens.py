"""The pictures on the GitHub page (docs/readme/*.png), taken fresh in headless Edge.

    .venv\\Scripts\\python.exe docs\\make_screens.py                    every picture
    .venv\\Scripts\\python.exe docs\\make_screens.py collection phone   only those (names below)
    .venv\\Scripts\\python.exe docs\\make_screens.py --installer <png>  also copy the installer's Welcome page

PC page: the made-up cards of tests/web/fake_api.py on 127.0.0.1:5688, given nicer made-up names here and drawn
pictures of their own (Pillow, nothing downloaded). Phone page: the app's real phone listener on 5688 with a
temporary data folder holding a small made-up collection. No card art, no real data folder, no network, no
message boxes. Pictures: collection, card, value, costs, setup (Getting Started), phone-scan, phone-cards.
"""
from __future__ import annotations

import argparse
import datetime
import io
import json
import math
import os
import random
import re
import shutil
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

os.environ["YGOCOL_NO_DIALOG"] = "1"                         # never a message box on the owner's screen
TEMP = tempfile.mkdtemp(prefix="ygocol-readme-shots-")
os.environ["YGOCOL_DATA"] = os.path.join(TEMP, "data")       # anything that asks for a data folder gets a temp one

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = HERE / "readme"
sys.path[:0] = [str(ROOT), str(ROOT / "tests"), str(ROOT / "tools")]

from PIL import Image, ImageDraw, ImageFilter  # noqa: E402

import make_icon  # noqa: E402
from web import cdp, fake_api  # noqa: E402

PORT = 5688
BASE = "http://127.0.0.1:%d" % PORT
PC = (1280, 800)
PHONE = (390, 660)

# Made-up names for the fake server's made-up cards (none is a real card), and honest made-up sets.
RENAME = [
    ("Cardmarket trend", "Card show sale, typed in"),
    ("Test Dragon of Dawn", "Starlit Wyvern of Dawn"), ("Sample Knight Errant", "Gilded Lantern Knight"),
    ("Made-Up Magician", "Moonglass Magician"), ("Placeholder Golem", "Ironroot Colossus"),
    ("Mock Turtle Sage", "Tidecaller Tortoise Sage"), ("Example Phoenix", "Emberwing Herald"),
    ("Dummy Spellbook", "Codex of Quiet Stars"), ("Fixture Trap Hole", "Mirrorpond Snare"),
    ("Stub Synchron", "Clockwork Lark Tuner"), ("Pretend Paladin", "Brass Paladin of the Vale"),
    ("Imaginary Link Fox", "Lattice Fox"), ("Proxy Ritual Beast", "Lanternfall Ritual Beast"),
    ("Brand New Card", "Comet Courier"), ("Second Test Set", "Gilded Echoes (demo set)"),
    ("Test Set One", "Starfall Legends (demo set)"), ("TST1-EN", "DEMO-EN"), ("TST2-EN", "DMO2-EN"),
    ("1.0.0-test", "1.0.0"),
]
EXACT = {"Test": "Starfall", "Sample": "Gilded"}             # the made-up archetypes


def dress(value):
    """The fake server's answer with the nicer made-up names."""
    if isinstance(value, dict):
        if value.get("source") == "cardmarket":         # the app has no Cardmarket feed: show a typed-in sale instead
            value = dict(value, source="manual", label="Card show sale, typed in", kind="sold", stale=False,
                         original=None)
        return {k: dress(v) for k, v in value.items()}
    if isinstance(value, list):
        return [dress(v) for v in value]
    if isinstance(value, str):
        if value in EXACT:
            return EXACT[value]
        for old, new in RENAME:
            value = value.replace(old, new)
    return value


# ----------------------------------------------------------------------------------------------- drawn pictures
FRAMES = {"effect": (196, 112, 58), "normal": (204, 170, 92), "fusion": (128, 80, 170), "xyz": (46, 46, 56),
          "spell": (32, 140, 122), "trap": (168, 62, 120), "synchro": (214, 214, 222), "link": (42, 92, 172),
          "ritual": (70, 110, 200)}
SKIES = [((24, 34, 92), (236, 168, 84)), ((18, 60, 70), (120, 210, 190)), ((52, 26, 88), (210, 120, 200)),
         ((30, 48, 30), (170, 200, 110)), ((10, 40, 80), (90, 170, 230)), ((70, 20, 20), (250, 160, 70)),
         ((20, 20, 50), (130, 130, 220)), ((40, 16, 50), (230, 110, 150)), ((60, 50, 30), (240, 220, 150)),
         ((28, 36, 60), (200, 190, 170)), ((16, 30, 70), (100, 220, 250)), ((40, 22, 70), (250, 200, 110))]


def lerp(a, b, t):
    return tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))


def gradient(w, h, top, bottom):
    col = Image.new("RGB", (1, h))
    for y in range(h):
        col.putpixel((0, y), lerp(top, bottom, y / max(1, h - 1)))
    return col.resize((w, h))


def scene(w, h, n):
    """Made-up art for card n: a sky and one of four shapes with the project's gold star. Drawn, never Konami's."""
    top, bottom = SKIES[n % len(SKIES)]
    img = gradient(w, h, top, bottom).convert("RGBA")
    d = ImageDraw.Draw(img)
    rnd = random.Random(n)
    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    cx, cy, r = w * 0.5, h * 0.48, min(w, h) * 0.34
    gd.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(255, 230, 160, 90))
    img.alpha_composite(glow.filter(ImageFilter.GaussianBlur(min(w, h) * 0.12)))
    kind = n % 4
    if kind == 0:                                            # a big star
        d.polygon(make_icon.star_points(cx, cy, r * 1.05, r * 0.3), fill=(255, 226, 140))
    elif kind == 1:                                          # a crescent moon
        d.ellipse((cx - r * .8, cy - r * .8, cx + r * .8, cy + r * .8), fill=(250, 236, 190))
        d.ellipse((cx - r * .45, cy - r * .95, cx + r * 1.05, cy + r * .55), fill=lerp(top, bottom, 0.35) + (255,))
    elif kind == 2:                                          # mountains under a sun
        d.ellipse((cx - r * .5, cy - r * .9, cx + r * .5, cy + r * .1), fill=(255, 214, 120))
        d.polygon([(0, h), (w * .32, h * .45), (w * .62, h)], fill=lerp(top, (0, 0, 0), .25) + (255,))
        d.polygon([(w * .35, h), (w * .72, h * .38), (w * 1.05, h)], fill=lerp(top, (0, 0, 0), .45) + (255,))
    else:                                                    # rings and a diamond
        for k in range(3):
            rr = r * (0.55 + 0.25 * k)
            d.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), outline=(255, 226, 150), width=max(2, w // 90))
        d.polygon([(cx, cy - r * .5), (cx + r * .32, cy), (cx, cy + r * .5), (cx - r * .32, cy)], fill=(255, 240, 190))
    for _ in range(9):                                       # sparkles
        x, y, s = rnd.uniform(.08, .92) * w, rnd.uniform(.08, .92) * h, rnd.uniform(.015, .04) * w
        d.polygon(make_icon.star_points(x, y, s, s * .25), fill=(255, 244, 205, rnd.randint(140, 230)))
    return img.convert("RGB")


def card_picture(n, frame):
    """A whole made-up card: a frame colour, a name bar, the drawn art and a pale text box with lines."""
    W, H = 344, 500
    base = FRAMES.get(frame, FRAMES["effect"])
    img = gradient(W, H, lerp(base, (255, 255, 255), .18), lerp(base, (0, 0, 0), .25)).convert("RGBA")
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, W - 1, H - 1), outline=(28, 24, 20), width=4)
    d.rounded_rectangle((18, 16, W - 18, 58), radius=6, fill=lerp(base, (255, 255, 255), .55), outline=(60, 50, 40), width=2)
    d.rounded_rectangle((32, 27, 32 + (W - 120) * (0.55 + 0.4 * ((n * 37) % 10) / 10), 47), radius=4,
                        fill=lerp(base, (0, 0, 0), .55))      # the name as a bar, never words
    d.ellipse((W - 52, 24, W - 28, 50), fill=(220, 184, 94), outline=(90, 70, 20), width=2)
    art = scene(W - 64, W - 64, n)
    d.rectangle((28, 72, W - 28, 72 + W - 56), fill=(40, 34, 28))
    img.paste(art, (32, 76))
    box = (24, 72 + W - 44, W - 24, H - 20)
    d.rectangle(box, fill=lerp((236, 226, 200), base, .12), outline=(70, 60, 45), width=2)
    for k in range(4):
        y = box[1] + 16 + k * 18
        d.line((box[0] + 12, y, box[2] - 12 - (60 if k == 3 else 0), y), fill=(160, 148, 122), width=4)
    return img.convert("RGB")


def png_bytes(img):
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


FRAME_OF = {1001 + i: f for i, f in enumerate(fake_api.FRAMES)}
LOGO_ID = 89631144                                           # the id the page asks for its logo


def picture_for(kind, image_id):
    if image_id == LOGO_ID:
        icon = make_icon.draw(256)
        bg = Image.new("RGBA", icon.size, (23, 28, 51, 255))
        bg.alpha_composite(icon)
        return png_bytes(bg.convert("RGB"))
    n = (image_id - 1001) % 12
    if kind == "cropped":
        return png_bytes(scene(400, 400, n))
    return png_bytes(card_picture(n, FRAME_OF.get(image_id, "effect")))


_pictures = {}


def picture(kind, image_id):
    key = (kind, image_id)
    if key not in _pictures:
        _pictures[key] = picture_for(kind, image_id)
    return _pictures[key]


# ----------------------------------------------------------------------------------------------- the PC page
class ShowHandler(fake_api.Handler):
    """The fake server, with every card picture drawn here (none missing, none Konami's)."""

    def handle_any(self):
        path = urlsplit(self.path).path
        m = re.fullmatch(r"/img/(small|cropped)/(\d{1,12})\.jpg", path)
        if m and self.command == "GET":
            return self.send(200, picture(m.group(1), int(m.group(2))), "image/png")
        return super().handle_any()

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = handle_any


def value_history(q, body, p):
    """90 days that end at the collection's value today, with small ups and downs (made up)."""
    S = fake_api.S
    with S.lock:
        rows = [S.view(i) for i in S.items.values() if i["status"] == "owned"]
    now = sum(r["total_value_cents"] or 0 for r in rows)
    paid = sum(r["cost_total_cents"] or 0 for r in rows if r["cost_known"])
    points = []
    for k in range(90):
        t = k / 89
        wave = math.sin(k / 6.0) * 0.025 + math.sin(k / 2.3) * 0.008
        points.append({"day": (datetime.date(2026, 9, 11) + datetime.timedelta(days=k)).isoformat(),
                       "total_cents": int(now * (0.78 + 0.22 * t + wave * (1 - t * 0.6))),
                       "cost_cents": int(paid * (0.86 + 0.14 * min(1, t * 1.4))), "cards": 250, "unpriced": 22})
    points[-1]["total_cents"] = now
    return {"points": points, "estimated_history": True}


def value_movers(q, body, p):
    """Gainers, losers and the most valuable: different cards in each, with sensible numbers (made up)."""
    S = fake_api.S
    with S.lock:
        rows = [S.view(i) for i in S.items.values() if i["status"] == "owned" and i["_est"] is not None]
    rows.sort(key=lambda r: -r["est_cents"])
    kind = q.get("kind")
    picked = {"top": rows[:6], "gainers": rows[6:40:6], "losers": rows[9:60:7]}.get(kind, rows[:6])[:6]
    out = []
    for n, r in enumerate(picked):
        r = dict(r)
        then = r["est_cents"] if kind == "top" else int(r["est_cents"] * ((0.62 + n * 0.05) if kind == "gainers" else (1.25 + n * 0.04)))
        r.update(then_cents=then, now_cents=r["est_cents"], change_cents=r["est_cents"] - then,
                 change_pct=round((r["est_cents"] - then) * 100 / then, 1))
        out.append(r)
    return {"items": out, "kind": kind, "days": 7, "compared_with": "2026-12-02"}


def dressed_routes():
    def wrap(fn):
        return lambda q, body, p: dress(fn(q, body, p))
    mine = {"/api/value/history": value_history, "/api/value/movers": value_movers}
    fake_api.ROUTES[:] = [(m, pattern, regex, wrap(mine.get(pattern, fn))) for m, pattern, regex, fn in fake_api.ROUTES]


def http(method, path, body=None):
    req = urllib.request.Request(BASE + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as res:
        return json.loads(res.read() or b"null")


LIMIT = 290 * 1024                                          # each picture stays under about 300 KB


def save(raw_png, name, crop=None):
    """Write docs/readme/<name>.png, cropped. Full colour when it is small enough (no banding in the drawn
    skies), else a 256-colour palette with dithering."""
    img = Image.open(io.BytesIO(raw_png)).convert("RGB")
    if crop:
        img = img.crop(crop)
    path = OUT / (name + ".png")
    best = png_bytes(img)
    if len(best) > LIMIT:
        best = png_bytes(img.quantize(colors=256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.FLOYDSTEINBERG))
    path.write_bytes(best)
    print("ok   %-14s %4d x %-4d %4d KB" % (name + ".png", img.width, img.height, len(best) // 1024))


def capture(browser):
    browser.pump(0.4)
    import base64
    return base64.b64decode(browser.call("Page.captureScreenshot", {"format": "png"})["data"])


def settle(browser):
    """Wait until every picture on the page has loaded and nothing is still drawing."""
    browser.wait("Array.from(document.images).filter(i => i.getBoundingClientRect().top < innerHeight)"
                 ".every(i => i.complete)", timeout=20, what="the pictures")   # lazy ones further down never load
    browser.wait("!document.querySelector('.is-loading')", timeout=20, what="the page to finish loading")
    browser.pump(0.6)


def vary():
    """Spread the fake server's 130 made-up rows over all its made-up printings (its own spread repeats one card
    in long runs, which makes a dull picture). The server runs in this process, so this is a plain change."""
    S = fake_api.S
    with S.lock:
        pids = sorted(S.printings)
        for item in S.items.values():
            if item["item_id"] <= 130 and item["printing_id"] is not None:
                item["printing_id"] = pids[(item["item_id"] * 11) % len(pids)]


def open_page(browser, tab="collection", setup=None):
    http("POST", "/__reset")
    vary()
    http("POST", "/__test", {"setup": setup} if setup else {})
    browser.goto(BASE + "/css/app.css")
    browser.wait("location.pathname === '/css/app.css'")
    browser.js("try { localStorage.clear() } catch (e) {}")
    browser.goto(BASE + "/#" + tab)
    browser.wait("document.documentElement.dataset.ready === '1'", what="the page to start")


def click(browser, selector):
    ok = browser.js("(() => { const e = document.querySelector(%s); if (!e) return false; e.click(); return true; })()"
                    % json.dumps(selector))
    if not ok:
        raise AssertionError("nothing to click at " + selector)


def by_price(browser):
    browser.wait("document.querySelectorAll('#col-results .tile, #col-results tr.row').length > 0", what="the cards")
    click(browser, "#col-price-sort")
    browser.wait("document.querySelector('#col-dir').textContent === 'High to low'")
    browser.pump(0.5)
    settle(browser)


def shot_collection(browser):
    open_page(browser)
    browser.wait("!document.querySelector('#profile-bar').hidden", what="the profile bar")
    by_price(browser)
    save(capture(browser), "collection")


def shot_card(browser):
    open_page(browser)
    by_price(browser)
    browser.js("Array.from(document.querySelectorAll('.tile')).filter(t => t.querySelector('.v-each').textContent.startsWith('$'))[1].click()")
    browser.wait("document.querySelector('#est-sentence') && document.querySelector('.sources-table')", what="the estimate")
    browser.wait("document.querySelector('#card-panel .chart-svg polyline')", what="the price chart")
    settle(browser)
    save(capture(browser), "card")


def shot_value(browser):
    open_page(browser, "value")
    browser.wait("document.querySelector('#tab-value svg polyline, #tab-value svg path')", what="the value chart")
    settle(browser)
    # the chart under the sticky top bar (about 110 px), with what follows it
    browser.js("(() => { const h = Array.from(document.querySelectorAll('#tab-value h3')).find(e => e.textContent.includes('Value over time'));"
               " window.scrollTo(0, h.parentElement.getBoundingClientRect().top + scrollY - 76);"
               " document.querySelector('.top').style.background = '#0c0f1d'; })()")   # no text showing through it
    settle(browser)
    save(capture(browser), "value")


def shot_costs(browser):
    open_page(browser)
    browser.wait("document.querySelectorAll('#col-results .tile').length > 0", what="the cards")
    click(browser, "#col-costs-btn")
    browser.wait("document.querySelectorAll('#col-results .cost-input').length > 0", what="the cost boxes")
    click(browser, "#col-price-sort")                       # the dearest cards first: more kinds of card in view
    browser.wait("document.querySelector('#col-dir').textContent === 'High to low'")
    browser.pump(0.6)
    settle(browser)
    browser.js("(() => { const b = document.querySelectorAll('#col-results .cost-input'); b[0].value = '45.00'; b[0].focus(); })()")
    browser.pump(0.3)
    save(capture(browser), "costs")


def shot_setup(browser):
    open_page(browser)
    # Step 1 done, step 2 part way: set straight in the fake server (it runs in this process) and held still
    fake_api.S.setup = setup = fake_api.fake_setup(show=True, states={"cards": "done", "pictures": "running",
                                                                     "index": "blocked"})
    rows = {r["id"]: r for r in setup["steps"]}
    rows["cards"]["message"] = "13,950 cards and 40,210 printings, with prices."
    rows["pictures"].update(progress=0.42, message="11,718 of 27,900 pictures on this PC.")
    rows["index"]["message"] = "Needs step 3 (the card scanner) first."
    fake_api.setup_view = lambda: fake_api.S.setup
    browser.goto(BASE + "/css/app.css")                     # a real page load, not only a new #
    browser.wait("location.pathname === '/css/app.css'")
    browser.goto(BASE + "/#collection")
    browser.wait("document.documentElement.dataset.ready === '1'", what="the page to start")
    browser.wait("!!document.getElementById('getting-started')", what="Getting Started")
    browser.resize(PC[0], 900)                               # tall enough for its buttons at the bottom
    settle(browser)
    save(capture(browser), "setup")
    browser.resize(*PC)


# ----------------------------------------------------------------------------------------------- the phone page
PHONE_CARDS = [  # name, frame image id, set code, rarity, quantity, list, market cents, lowest ask cents
    ("Starlit Wyvern of Dawn", 1001, "DEMO-EN001", "Quarter Century Secret Rare", 1, 1, 8650, 7990),
    ("Moonglass Magician", 1003, "DEMO-EN003", "Secret Rare", 2, 2, 2475, 2199),
    ("Emberwing Herald", 1006, "DMO2-EN006", "Ultra Rare", 1, 1, 1240, 1100),
    ("Lattice Fox", 1011, "DEMO-EN011", "Super Rare", 3, 2, 385, 340),
    ("Codex of Quiet Stars", 1007, "DEMO-EN007", "Common", 3, 1, 45, 25),
    ("Ironroot Colossus", 1004, "DMO2-EN004", "Secret Rare", 1, 2, None, None),
]


def phone_collection():
    from ygocol import db
    conn = db.connect()
    now = db.now_iso()
    for n, (name, image_id, code, rarity, qty, list_id, market, ask) in enumerate(PHONE_CARDS, 1):
        conn.execute("INSERT INTO cards (card_id, name, updated_at) VALUES (?, ?, ?)", (image_id, name, now))
        conn.execute("INSERT INTO printings (printing_id, card_id, set_code, rarity, source) VALUES (?, ?, ?, ?, 'manual')",
                     (n, image_id, code, rarity))
        item = conn.execute("INSERT INTO items (printing_id, edition, quantity, list_id, image_id, created_at, updated_at) "
                            "VALUES (?, '1st Edition', ?, ?, ?, ?, ?)",
                            (n, qty, list_id, image_id, "2026-12-%02dT10:00:00" % n, now)).lastrowid
        if market is None:
            continue
        sources = [{"source": "tcgcsv", "kind": "market", "usd_cents": market, "observed_on": "2026-12-09", "used": True,
                    "label": "TCGplayer market price via TCGCSV"},
                   {"source": "tcgcsv", "kind": "asking", "usd_cents": ask, "observed_on": "2026-12-09", "used": False,
                    "label": "Lowest TCGplayer asking price via TCGCSV"}]
        detail = {"value_cents": market, "sources": sources, "price_on": "2026-12-09", "stale": False, "asking": None,
                  "assumptions": []}
        conn.execute("INSERT INTO item_current (item_id, est_cents, confidence, basis, detail_json, as_of) "
                     "VALUES (?, ?, 'high', '1 market price from 2026-12-09', ?, '2026-12-10')",
                     (item, market, json.dumps(detail)))
    conn.close()


def phone_shots(names):
    from ygocol import paths, phone
    from test_phone_support import FakeApp
    data = os.path.join(TEMP, "phone-data")
    fake = FakeApp()
    server = phone.make_phone_server(PORT, data, tailnet=None, allow_loopback=True,
                                     route_modules=[fake, SimpleNamespace(ROUTES=phone.ROUTES)],
                                     scanner_fn=lambda: "ready")
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    browser = None
    try:
        phone_collection()
        for kind in ("small", "cropped"):
            paths.img_dir(kind).mkdir(parents=True, exist_ok=True)
        for _, image_id, *_ in PHONE_CARDS:
            (paths.img_dir("small") / ("%d.jpg" % image_id)).write_bytes(picture("small", image_id))
        (paths.img_dir("cropped") / ("%d.jpg" % LOGO_ID)).write_bytes(picture("cropped", LOGO_ID))
        pin = server.phone.new_pin()
        browser = cdp.Browser(*PHONE)
        browser.call("Emulation.setDeviceMetricsOverride", {"width": PHONE[0], "height": PHONE[1], "deviceScaleFactor": 2,
                                                            "mobile": True})
        browser.goto(BASE + "/")
        browser.wait("document.body && document.body.dataset.ready === '1' && document.body.dataset.view === 'login'",
                     timeout=30, what="the sign-in screen")
        browser.js("document.getElementById('pin').value = '%s'; document.getElementById('login-form').requestSubmit(); 1" % pin)
        browser.wait("document.body.dataset.view === 'scan'", timeout=20, what="the Scan tab")
        settle(browser)
        if "phone-scan" in names:
            save(capture(browser), "phone-scan")
        if "phone-cards" in names:
            browser.js("document.getElementById('tab-cards').click(); 1")
            browser.wait("document.body.dataset.view === 'cards' && document.querySelectorAll('#cards li').length === %d"
                         % len(PHONE_CARDS), what="the Cards tab")
            browser.wait("[...document.querySelectorAll('#cards img')].every(i => i.complete && i.naturalWidth > 0)",
                         what="the card pictures")
            settle(browser)
            save(capture(browser), "phone-cards")
    finally:
        if browser:
            browser.close()
        server.close()
        phone._states.clear()
        paths.set_data_dir(None)


# ----------------------------------------------------------------------------------------------- main
PC_SHOTS = {"collection": shot_collection, "card": shot_card, "value": shot_value, "costs": shot_costs,
            "setup": shot_setup}
ALL = list(PC_SHOTS) + ["phone-scan", "phone-cards"]


def main():
    ap = argparse.ArgumentParser(description="Take the GitHub page's pictures.")
    ap.add_argument("names", nargs="*", help="only these: " + ", ".join(ALL) + " (phone means both phone ones)")
    ap.add_argument("--installer", help="the installer's Welcome page screenshot to copy to docs/readme/installer.png")
    args = ap.parse_args()
    names = set(args.names or ALL)
    if "phone" in names:
        names |= {"phone-scan", "phone-cards"}
    OUT.mkdir(exist_ok=True)
    if not cdp.find_edge():
        sys.exit("Microsoft Edge is not installed.")
    try:
        todo = [n for n in PC_SHOTS if n in names]
        if todo:
            dressed_routes()
            server = fake_api.Server(("127.0.0.1", PORT), ShowHandler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            browser = cdp.Browser(*PC)
            try:
                for n in todo:
                    PC_SHOTS[n](browser)
            finally:
                browser.close()
                server.shutdown()
                server.server_close()
        if names & {"phone-scan", "phone-cards"}:
            phone_shots(names)
        if args.installer:
            save(Path(args.installer).read_bytes(), "installer")
    finally:
        for _ in range(20):
            shutil.rmtree(TEMP, ignore_errors=True)
            if not os.path.exists(TEMP):
                break
            time.sleep(0.25)


if __name__ == "__main__":
    main()
