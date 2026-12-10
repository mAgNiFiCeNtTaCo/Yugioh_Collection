"""Prices on the phone (brief H3, the owner said yes on 2026-12-10): GET /api/phone/cards and the Cards tab.

The route sends only the market price of one copy (with its source and date), the row total and TCGplayer's
lowest ask. Never what was paid, costs, gains, fees, insurance, grading costs or sale figures. Every other
phone route still sends no money at all. Port 5687, temp data folders, drawn pictures only, no network.
"""
from __future__ import annotations

import json
import os
import unittest
from urllib.parse import quote

os.environ["YGOCOL_NO_DIALOG"] = "1"            # this module never puts a message box on the owner's screen

from ygocol import db, paths, phone  # noqa: E402

from test_phone_support import PORT, Edge, Running, call, edge_path, forget, png, sign_in, temp_data  # noqa: E402

URL = "http://127.0.0.1:%d/" % PORT

# words no key of a priced row may hold (the brief's list, plus the other cost columns)
BANNED = ("cost", "paid", "gain", "profit", "fee", "sold", "insurance", "grading", "ship", "asking_")
# money typed into the cost and sale columns: none of these numbers may appear in any phone answer
SECRET_AMOUNTS = (77701, 77702, 77703, 77704, 77705, 77706)


def _sources(market=None, asking=None, pricecharting=None, on="2026-12-08"):
    rows = []
    if market:
        rows.append({"source": "tcgcsv", "kind": "market", "usd_cents": market, "observed_on": on, "used": True,
                     "label": "TCGplayer market price via TCGCSV"})
    if pricecharting:
        rows.append({"source": "pricecharting", "kind": "sold", "usd_cents": pricecharting, "observed_on": on,
                     "used": True, "label": "PriceCharting ungraded price"})
    if asking:
        rows.append({"source": "tcgcsv", "kind": "asking", "usd_cents": asking, "observed_on": on, "used": False,
                     "label": "Lowest TCGplayer asking price via TCGCSV"})
    return rows


def add_collection():
    """Made-up cards with prices, costs and sales in the temp database. Lists: 1 Binder, 2 Deck (the default
    lists of a new database; the fake /api/lists names list 2 'For sale')."""
    conn = db.connect()
    now = db.now_iso()
    names = {1001: "Test Dragon", 1002: "Test Wizard", 1003: "Test Golem", 1004: "Test Knight", 1005: "Test Slime",
             1006: "Test Archer", 1007: "Test Bard"}
    for card_id, name in names.items():
        conn.execute("INSERT INTO cards (card_id, name, updated_at) VALUES (?, ?, ?)", (card_id, name, now))
        conn.execute("INSERT INTO printings (printing_id, card_id, set_code, rarity, source) VALUES (?, ?, ?, ?, 'manual')",
                     (card_id - 1000, card_id, "TEST-EN%03d" % (card_id - 1000), "Secret Rare"))

    def item(printing_id, quantity, list_id, created, **extra):
        cols = {"printing_id": printing_id, "edition": "1st Edition", "quantity": quantity, "list_id": list_id,
                "created_at": created, "updated_at": now, **extra}
        return conn.execute("INSERT INTO items (%s) VALUES (%s)" % (", ".join(cols), ", ".join("?" * len(cols))),
                            list(cols.values())).lastrowid

    def price(item_id, est, sources, price_on="2026-12-08", stale=False, asking=None):
        detail = {"value_cents": est, "sources": sources, "price_on": price_on, "stale": stale, "asking": asking,
                  "assumptions": ["Your own Whatnot sale: $777.06 on 2026-12-01."]}
        conn.execute("INSERT INTO item_current (item_id, est_cents, confidence, basis, detail_json, as_of) "
                     "VALUES (?, ?, 'medium', '1 market price from 2026-12-08', ?, '2026-12-10')",
                     (item_id, est, json.dumps(detail)))

    ids = {}
    ids["dragon"] = item(1, 2, 1, "2026-12-01T10:00:00", image_id=1001, paid_total_cents=77701, grading_fee_cents=77702)
    price(ids["dragon"], 1250, _sources(market=1250, asking=1100))
    ids["wizard"] = item(2, 1, 2, "2026-12-02T10:00:00", paid_total_cents=77703)
    price(ids["wizard"], 300, _sources(pricecharting=300, asking=250, on="2026-10-01"), price_on="2026-10-01",
          stale=True)
    ids["golem"] = item(3, 1, 1, "2026-12-03T10:00:00")                                   # no price at all
    ids["knight"] = item(4, 1, 2, "2026-12-04T10:00:00", is_graded=1, grader="PSA", grade="10",
                         insurance_cents=77704, grading_ship_cents=77705)
    price(ids["knight"], 9000, _sources(market=9000, asking=4000))                       # graded: no ask line
    ids["slime"] = item(5, 1, 1, "2026-12-05T10:00:00", status="sold", sold_total_cents=77706, sold_fees_cents=77705,
                        sold_on="2026-12-06", paid_total_cents=77701)
    price(ids["slime"], 5000, _sources(market=5000, asking=4500))
    ids["archer"] = item(6, 1, 1, "2026-12-06T10:00:00", status="deleted")
    ids["bard"] = item(7, 1, 1, "2026-12-07T10:00:00")                                    # an asking price only
    price(ids["bard"], None, _sources(asking=700), asking={"cents": 700, "count": 1, "observed_on": "2026-12-08"})
    conn.close()
    return ids


def names(data):
    return [row["name"] for row in data["items"]]


class Base(unittest.TestCase):
    def setUp(self):
        self.data = temp_data()
        self.run_ = Running(self.data)
        self.fake = self.run_.fake
        self.ids = add_collection()
        self.cookie, _, _ = sign_in(self.run_)

    def tearDown(self):
        self.run_.close()
        forget(self.data)

    def cards(self, query=""):
        status, _, data = call("GET", "/api/phone/cards" + query, cookie=self.cookie)
        self.assertEqual(status, 200, data)
        return data


class RouteTests(Base):
    def test_every_key_of_every_row_is_allowed(self):
        for query in ("", "?sort=price&dir=asc", "?sort=name", "?sort=added", "?list=1", "?list=2", "?limit=1&page=3"):
            status, _, body = call("GET", "/api/phone/cards" + query, cookie=self.cookie)
            self.assertEqual(status, 200)
            text = json.dumps(body)
            for amount in SECRET_AMOUNTS:                    # what was paid, fees, insurance, sale: never sent
                self.assertNotIn(str(amount), text, query)
                self.assertNotIn("%d.%02d" % divmod(amount, 100), text, query)
            self.assertEqual(set(body), {"items", "total", "page", "page_size", "more", "sort", "dir"})
            for row in body["items"]:
                self.assertEqual(set(row), set(phone.CARD_FIELDS))
                for key in row:
                    self.assertFalse([word for word in BANNED if word in key.lower()], key)
                    if key.endswith("_cents"):
                        self.assertIn(key, ("est_cents", "total_value_cents", "tcg_low_cents"))
                    self.assertNotIsInstance(row[key], (dict, list), key)    # nothing nested to hide money in

    def test_sold_and_deleted_cards_are_not_listed(self):
        got = names(self.cards("?sort=name"))
        self.assertEqual(got, ["Test Bard", "Test Dragon", "Test Golem", "Test Knight", "Test Wizard"])

    def test_price_high_to_low_is_the_default_and_unpriced_cards_go_last(self):
        data = self.cards()
        self.assertEqual((data["sort"], data["dir"]), ("price", "desc"))
        self.assertEqual(names(data)[:3], ["Test Knight", "Test Dragon", "Test Wizard"])
        self.assertEqual(sorted(names(data)[3:]), ["Test Bard", "Test Golem"])
        low = self.cards("?sort=price&dir=asc")
        self.assertEqual(names(low)[:3], ["Test Wizard", "Test Dragon", "Test Knight"])   # unpriced still last
        self.assertEqual(sorted(names(low)[3:]), ["Test Bard", "Test Golem"])
        self.assertEqual(names(self.cards("?sort=added")),
                         ["Test Bard", "Test Knight", "Test Golem", "Test Wizard", "Test Dragon"])
        self.assertEqual(names(self.cards("?sort=name&dir=desc"))[0], "Test Wizard")

    def test_price_fields_carry_their_source_and_date(self):
        rows = {row["name"]: row for row in self.cards()["items"]}
        dragon = rows["Test Dragon"]
        self.assertEqual((dragon["est_cents"], dragon["total_value_cents"], dragon["quantity"]), (1250, 2500, 2))
        self.assertEqual((dragon["price_source"], dragon["price_on"], dragon["stale"]),
                         ("TCGplayer market price", "2026-12-08", False))
        self.assertEqual((dragon["tcg_low_cents"], dragon["tcg_low_on"]), (1100, "2026-12-08"))
        wizard = rows["Test Wizard"]
        self.assertEqual((wizard["price_source"], wizard["price_on"], wizard["stale"]),
                         ("PriceCharting", "2026-10-01", True))
        # no price: nothing that looks like one (never $0), and no lowest ask under it
        for name in ("Test Golem", "Test Bard"):
            row = rows[name]
            self.assertEqual([row[k] for k in ("est_cents", "total_value_cents", "price_source", "price_on",
                                               "tcg_low_cents", "tcg_low_on")], [None] * 6, name)
        self.assertNotIn("700", json.dumps(rows["Test Bard"]))     # an asking price alone is never a value

    def test_lowest_ask_follows_the_pc_rules(self):
        rows = {row["name"]: row for row in self.cards()["items"]}
        self.assertIsNotNone(rows["Test Dragon"]["tcg_low_cents"])
        self.assertIsNone(rows["Test Knight"]["tcg_low_cents"])          # graded: a raw-card number does not fit
        self.assertIsNone(rows["Test Knight"]["tcg_low_on"])
        self.assertEqual(rows["Test Knight"]["est_cents"], 9000)
        self.assertTrue(rows["Test Knight"]["is_graded"])
        self.assertIsNone(rows["Test Golem"]["tcg_low_cents"])           # unpriced

    def test_profile_filter_and_pages(self):
        self.assertEqual(names(self.cards("?list=2")), ["Test Knight", "Test Wizard"])
        self.assertEqual(sorted(names(self.cards("?list=1"))), ["Test Bard", "Test Dragon", "Test Golem"])
        self.assertEqual(self.cards("?list=5")["items"], [])
        for bad in ("x", "-1", "1;2", "1" * 13):
            status, _, answer = call("GET", "/api/phone/cards?list=" + quote(bad), cookie=self.cookie)
            self.assertEqual((status, answer["error"]), (400, "That list is not valid."), bad)
        for bad in ("?sort=gain", "?sort=cost", "?dir=sideways", "?page=x", "?limit=many"):
            self.assertEqual(call("GET", "/api/phone/cards" + bad, cookie=self.cookie)[0], 400, bad)
        first = self.cards("?limit=2")
        self.assertEqual((first["total"], first["more"], len(first["items"])), (5, True, 2))
        last = self.cards("?limit=2&page=3")
        self.assertEqual((last["more"], len(last["items"])), (False, 1))
        seen = names(first) + names(self.cards("?limit=2&page=2")) + names(last)
        self.assertEqual(seen, names(self.cards()))
        self.assertEqual(self.cards("?limit=100000")["page_size"], phone.CARD_PAGE_MAX)
        self.assertEqual(self.cards()["page_size"], phone.CARD_PAGE)

    def test_needs_sign_in(self):
        status, _, answer = call("GET", "/api/phone/cards")
        self.assertEqual(status, 401)
        self.assertNotIn("items", answer)

    def test_other_phone_routes_still_send_no_money(self):
        def lists_with_money(ctx):
            return {"lists": [{"list_id": 1, "name": "Binder", "value_cents": 77701, "cards": 2,
                               "rows": [{"cost_cents": 77702, "name": "x"}]}]}
        self.fake.ROUTES = [r if r[1] != "/api/lists" else ("GET", "/api/lists", lists_with_money)
                            for r in self.fake.ROUTES]
        self.run_.close()
        self.run_ = Running(self.data, self.fake)
        for path in ("/api/lists", "/api/phone/recent?limit=30"):
            status, _, body = call("GET", path, cookie=self.cookie)
            self.assertEqual(status, 200, path)
            text = json.dumps(body)
            self.assertNotIn("_cents", text, path)
            for amount in SECRET_AMOUNTS:
                self.assertNotIn(str(amount), text, path)
        self.assertEqual(phone.no_money({"a_cents": 1, "b": [{"c_cents": 2, "d": 3}]}), {"b": [{"d": 3}]})


@unittest.skipUnless(edge_path(), "Microsoft Edge is not installed")
class PageTests(unittest.TestCase):
    def setUp(self):
        self.data = temp_data()
        self.run_ = Running(self.data, tailnet=None, allow_loopback=True)
        self.fake = self.run_.fake
        self.pin = self.run_.state.new_pin()
        add_collection()
        paths.img_dir("small").mkdir(parents=True, exist_ok=True)
        (paths.img_dir("small") / "1001.jpg").write_bytes(png(20, 29, (40, 90, 200)))    # drawn, never card art
        self.edge = Edge()

    def tearDown(self):
        self.edge.close()
        self.run_.close()
        forget(self.data)

    def open_cards(self):
        e = self.edge
        e.cmd("Page.navigate", url=URL)
        e.wait("document.body && document.body.dataset.ready === '1' && document.body.dataset.view === 'login'",
               what="the sign-in screen")
        e.js("document.getElementById('pin').value = '%s'; document.getElementById('login-form').requestSubmit(); 1"
             % self.pin)
        e.wait("document.body.dataset.view === 'scan'", what="the Scan tab after the PIN")
        e.js("document.getElementById('tab-cards').click(); 1")
        e.wait("document.body.dataset.view === 'cards' && document.querySelectorAll('#cards li').length === 5",
               what="the Cards tab")

    def pick(self, value):
        """Choose a sort the way the owner does: the picker changes and says so."""
        self.edge.js("(() => { const s = document.getElementById('cards-sort'); s.value = '%s'; "
                     "s.dispatchEvent(new Event('change')); return 1; })()" % value)

    def rows(self):
        return self.edge.js("[...document.querySelectorAll('#cards li')].map((li) => li.querySelector('b').textContent)")

    def test_cards_tab_shows_prices_high_to_low(self):
        e = self.edge
        self.open_cards()
        self.assertEqual(e.js("document.getElementById('cards-sort').value"), "price-desc")
        self.assertEqual(e.js("document.getElementById('cards-sort').selectedOptions[0].textContent"),
                         "Price: high to low")
        got = self.rows()
        self.assertEqual(got[:3], ["1 x Test Knight", "2 x Test Dragon", "1 x Test Wizard"])
        self.assertEqual(sorted(got[3:]), ["1 x Test Bard", "1 x Test Golem"])
        text = e.js("[...document.querySelectorAll('#cards li')].map((li) => li.innerText)")
        knight, dragon, wizard = text[:3]
        self.assertIn("$12.50 each · $25.00 for 2", dragon)
        self.assertIn("TCGplayer market price, 2026-12-08", dragon)
        self.assertIn("TCGplayer lowest ask $11.00", dragon)
        self.assertIn("$90.00 each", knight)
        self.assertIn("PSA 10", knight)
        self.assertNotIn("lowest ask", knight)                       # graded: no ask line
        self.assertIn("PriceCharting, 2026-10-01 (old price)", wizard)
        self.assertIn("TCGplayer lowest ask $2.50", wizard)
        for unpriced in text[3:]:
            self.assertIn("no price data", unpriced)
            self.assertNotIn("$", unpriced)                          # never $0, no asking price as a value
        whole = e.js("document.getElementById('cards').innerText")
        self.assertNotIn("$0.00", whole)
        for amount in SECRET_AMOUNTS:
            self.assertNotIn("%d.%02d" % divmod(amount, 100), whole)
        self.assertIn("What you paid and your profits stay on the PC.", e.js("document.getElementById('view-cards').innerText"))
        # the drawn picture of the first card loads; cards with no picture keep a plain box
        e.wait("[...document.querySelectorAll('#cards img.card-thumb')].some((i) => i.complete && i.naturalWidth > 0)",
               what="the drawn picture")

    def test_sort_choices_and_the_choice_is_kept(self):
        e = self.edge
        self.open_cards()
        self.assertEqual(e.js("[...document.querySelectorAll('#cards-sort option')].map((o) => o.textContent)"),
                         ["Price: high to low", "Price: low to high", "Name A to Z", "Newest first"])
        self.pick('price-asc')
        e.wait("document.querySelector('#cards li b').textContent === '1 x Test Wizard'", what="low to high")
        self.assertIn("no price data", e.js("document.querySelector('#cards li:last-child').innerText"))
        self.pick('name-asc')
        e.wait("document.querySelector('#cards li b').textContent === '1 x Test Bard'", what="A to Z")
        self.assertEqual(self.rows(), ["1 x Test Bard", "2 x Test Dragon", "1 x Test Golem", "1 x Test Knight",
                                       "1 x Test Wizard"])
        self.pick('added-desc')
        e.wait("document.querySelector('#cards li b').textContent === '1 x Test Bard' && "
               "document.querySelector('#cards li:nth-child(2) b').textContent === '1 x Test Knight'", what="newest first")
        self.assertEqual(e.js("JSON.parse(localStorage.getItem('ygocol-phone-cards-sort'))"), "added-desc")
        e.cmd("Page.reload")
        e.wait("document.body && document.body.dataset.ready === '1' && document.body.dataset.view === 'scan'",
               what="the page again")
        e.js("document.getElementById('tab-cards').click(); 1")
        e.wait("document.querySelectorAll('#cards li').length === 5", what="the Cards tab again")
        self.assertEqual(e.js("document.getElementById('cards-sort').value"), "added-desc")
        self.assertEqual(self.rows()[:2], ["1 x Test Bard", "1 x Test Knight"])

    def test_the_cards_follow_the_profile(self):
        e = self.edge
        self.open_cards()
        e.wait("document.querySelectorAll('#cards-profiles .chip').length === 3", what="the profile row on Cards")
        e.js("document.querySelector('#cards-profiles [data-profile=\"2\"]').click(); 1")
        e.wait("document.querySelectorAll('#cards li').length === 2", what="only the For sale cards")
        self.assertEqual(self.rows(), ["1 x Test Knight", "1 x Test Wizard"])
        self.assertEqual(e.js("document.getElementById('cards-title').textContent"), "Cards in For sale")
        self.assertEqual(e.js("localStorage.getItem('ygocol-phone-profile')"), "2")
        # the Scan tab's own profile row shows the same choice
        self.assertEqual(e.js("document.querySelector('#profiles .chip.on').textContent"), "For sale")
        e.js("document.querySelector('#cards-profiles [data-profile=\"\"]').click(); 1")
        e.wait("document.querySelectorAll('#cards li').length === 5", what="all cards again")
        self.assertEqual(e.js("document.getElementById('cards-title').textContent"), "Your cards")

    def test_an_app_started_before_prices_came_says_to_restart(self):
        e = self.edge
        i = next(n for n, r in enumerate(phone.PHONE_ROUTES) if r[1] == "/api/phone/cards")
        real = phone.PHONE_ROUTES.pop(i)
        self.addCleanup(phone.PHONE_ROUTES.insert, i, real)
        self.run_.close()
        self.run_ = Running(self.data, self.fake, tailnet=None, allow_loopback=True)
        e.cmd("Page.navigate", url=URL)
        e.wait("document.body && document.body.dataset.ready === '1' && document.body.dataset.view === 'login'",
               what="the sign-in screen")
        e.js("document.getElementById('pin').value = '%s'; document.getElementById('login-form').requestSubmit(); 1"
             % self.pin)
        e.wait("document.body.dataset.view === 'scan'", what="the Scan tab")
        e.js("document.getElementById('tab-cards').click(); 1")
        e.wait("!document.getElementById('cards-msg').hidden", what="the message")
        self.assertIn("restarted once", e.js("document.getElementById('cards-msg').textContent"))
        self.assertEqual(e.js("document.querySelectorAll('#cards li').length"), 0)


if __name__ == "__main__":
    unittest.main()
