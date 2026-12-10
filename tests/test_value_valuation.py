"""Collection value, snapshots, movers, sold profit and alerts, on a made-up in-memory collection.
Expected numbers are worked out by hand in the comments. Today is 2026-12-08.
"""
from test_value_support import (NOW, TODAY, ValueCase, add_card, add_item, add_obs, add_price,
                                add_printing, day, new_db, simple_card)

from ygocol import alerts, valuation


class GatherTests(ValueCase):
    def setUp(self):
        self.conn = new_db()

    def tearDown(self):
        self.conn.close()

    def test_market_and_low_become_two_observations(self):
        # TCGplayer row: market $10.00, low $9.00, seen today.
        # Market weight 0.6, asking weight 0.2: total 0.8, half 0.4. Sorted 900 (0.2), 1000 (0.6): the
        # running weight passes 0.4 at 1000 -> value 1000.
        item = simple_card(self.conn, 1, 1000, low=900)
        e = valuation.estimate_item(self.conn, item, TODAY)
        self.check("market + low", "value_cents", 1000, e["value_cents"])
        self.check("market + low", "kinds", ["market", "asking"], [s["kind"] for s in e["sources"]])
        self.check("market + low", "asking label starts", True,
                   e["sources"][1]["label"].startswith("Lowest TCGplayer asking price"))
        self.check("market + low", "confidence", "medium", e["confidence"])

    def test_no_market_price_gives_asking_only(self):
        # Like a 1st Edition LOB card: market null, low $2,999.99 -> value 299999, low confidence,
        # basis "asking prices only", and the label says there were no recent sales.
        item = simple_card(self.conn, 1, None, low=299999)
        e = valuation.estimate_item(self.conn, item, TODAY)
        self.check("asking only via TCGCSV", "value_cents", None, e["value_cents"])
        self.check("asking only via TCGCSV", "confidence", None, e["confidence"])
        self.check("asking only via TCGCSV", "asking price on its own line", [299999, TODAY],
                   [e["asking"]["cents"], e["asking"]["observed_on"]])
        self.check("asking only via TCGCSV", "basis",
                   f"no sold-based price; asking price only: $2,999.99 from {TODAY}", e["basis"])
        self.check("asking only via TCGCSV", "label says no recent sales", True,
                   "no recent sales" in e["sources"][0]["label"])

    def test_stale_source_last_seen_ten_days_ago(self):
        # Market $25.00 last seen 10 days ago (2026-11-28): still used -> 2500, flagged stale, and the
        # label says the date. A sale-based price 10 days old -> medium.
        item = simple_card(self.conn, 1, 2500, last_seen=day(-10))
        e = valuation.estimate_item(self.conn, item, TODAY)
        self.check("stale source", "value_cents", 2500, e["value_cents"])
        self.check("stale source", "source used", True, e["sources"][0]["used"])
        self.check("stale source", "source stale", True, e["sources"][0]["stale"])
        self.check("stale source", "label says the date", True, "Last seen 2026-11-28" in e["sources"][0]["label"])
        self.check("stale source", "observed_on", "2026-11-28", e["sources"][0]["observed_on"])
        self.check("stale source", "estimate stale", True, e["stale"])
        self.check("stale source", "confidence", "low", e["confidence"])       # an old price is never more

    def test_three_days_old_is_not_stale(self):
        item = simple_card(self.conn, 1, 2500, last_seen=day(-3))
        e = valuation.estimate_item(self.conn, item, TODAY)
        self.check("3 days old", "source stale", False, e["sources"][0]["stale"])

    def test_unknown_edition_uses_the_only_edition(self):
        # Edition not chosen; TCGplayer has only Unlimited at $5.00 -> 500, with the assumption.
        add_card(self.conn, 1, "Test Monster 1")
        printing = add_printing(self.conn, 1, "TEST-EN001", product_id=9001)
        add_price(self.conn, 9001, "Unlimited", TODAY, TODAY, 500)
        item = add_item(self.conn, printing_id=printing, edition="Unknown")
        e = valuation.estimate_item(self.conn, item, TODAY)
        self.check("unknown edition, one", "value_cents", 500, e["value_cents"])
        self.check("unknown edition, one", "confidence", "medium", e["confidence"])

    def test_unknown_edition_uses_the_cheapest_and_says_so(self):
        # 1st Edition market $20.00, Unlimited market $5.00, edition not chosen -> 500, confidence low.
        add_card(self.conn, 1, "Test Monster 1")
        printing = add_printing(self.conn, 1, "TEST-EN001", product_id=9001)
        add_price(self.conn, 9001, "1st Edition", TODAY, TODAY, 2000)
        add_price(self.conn, 9001, "Unlimited", TODAY, TODAY, 500)
        item = add_item(self.conn, printing_id=printing, edition="Unknown")
        e = valuation.estimate_item(self.conn, item, TODAY)
        self.check("unknown edition, two", "value_cents", 500, e["value_cents"])
        self.check("unknown edition, two", "confidence", "low", e["confidence"])
        self.check("unknown edition, two", "assumption says cheapest", True,
                   "cheapest edition" in " ".join(e["assumptions"]))

    def test_item_edition_picks_its_own_row(self):
        # Same product, item is 1st Edition -> 2000, the Unlimited row is listed but not used.
        add_card(self.conn, 1, "Test Monster 1")
        printing = add_printing(self.conn, 1, "TEST-EN001", product_id=9001)
        add_price(self.conn, 9001, "1st Edition", TODAY, TODAY, 2000)
        add_price(self.conn, 9001, "Unlimited", TODAY, TODAY, 500)
        item = add_item(self.conn, printing_id=printing, edition="1st Edition")
        e = valuation.estimate_item(self.conn, item, TODAY)
        self.check("edition match", "value_cents", 2000, e["value_cents"])
        self.check("edition match", "used flags", [True, False], [s["used"] for s in e["sources"]])

    def test_newest_price_row_is_used(self):
        # Two stretches for the same edition: $10.00 until 2026-12-04, $12.00 since 2026-12-05 -> 1200.
        item = simple_card(self.conn, 1, 1000, first_seen=day(-7), last_seen=day(-4))
        add_price(self.conn, 9001, "1st Edition", day(-3), TODAY, 1200)
        e = valuation.estimate_item(self.conn, item, TODAY)
        self.check("newest row", "value_cents", 1200, e["value_cents"])
        self.check("newest row", "one source", 1, len(e["sources"]))

    def test_manual_card_uses_only_its_own_prices(self):
        # A manual card (no printing yet) with one typed-in sold price $12.34 from 2 days ago -> 1234,
        # range +/-25% = 925.5 -> 926 and 1542.5 -> 1543. Another card's prices are not touched.
        simple_card(self.conn, 1, 99900)
        cur = self.conn.execute("INSERT INTO manual_cards (name, set_code, created_at) VALUES (?,?,?)",
                                ("Test Manual Card", "NEWS-EN001", NOW))
        manual_id = cur.lastrowid
        add_obs(self.conn, manual_id=manual_id, usd_cents=1234, observed_on=day(-2))
        item = add_item(self.conn, manual_id=manual_id, edition="Unknown")
        e = valuation.estimate_item(self.conn, item, TODAY)
        self.check("manual card", "value_cents", 1234, e["value_cents"])
        self.check("manual card", "range", [926, 1543], [e["low_cents"], e["high_cents"]])
        self.check("manual card", "sources", ["manual"], [s["source"] for s in e["sources"]])

    def test_manual_card_without_prices_has_no_price(self):
        cur = self.conn.execute("INSERT INTO manual_cards (name, created_at) VALUES (?,?)",
                                ("Test Manual Card", NOW))
        item = add_item(self.conn, manual_id=cur.lastrowid, edition="Unknown")
        e = valuation.estimate_item(self.conn, item, TODAY)
        self.check("manual card, no prices", "value_cents", None, e["value_cents"])
        self.check("manual card, no prices", "basis", "no price data", e["basis"])

    def test_graded_item_with_only_tcgplayer_prices(self):
        # PSA 10 slab, TCGplayer raw market $30.00 -> no price data. With a PSA 10 sold price of $450.00
        # typed in -> 45000, and the raw price stays unused.
        item = simple_card(self.conn, 1, 3000, is_graded=1, grader="PSA", grade="10")
        e = valuation.estimate_item(self.conn, item, TODAY)
        self.check("graded via database", "value_cents without a slab price", None, e["value_cents"])
        self.check("graded via database", "basis", "no price data", e["basis"])
        printing = self.conn.execute("SELECT printing_id FROM items WHERE item_id = ?", (item,)).fetchone()[0]
        add_obs(self.conn, printing_id=printing, usd_cents=45000, grader="PSA", grade="10",
                observed_on=day(-3))
        e = valuation.estimate_item(self.conn, item, TODAY)
        self.check("graded via database", "value_cents with a PSA 10 price", 45000, e["value_cents"])
        self.check("graded via database", "used flags", [False, True], [s["used"] for s in e["sources"]])

    def test_flagged_fake_is_not_valued(self):
        item = simple_card(self.conn, 1, 3000, flagged_fake=1)
        e = valuation.estimate_item(self.conn, item, TODAY)
        self.check("flagged fake", "value_cents", None, e["value_cents"])
        self.check("flagged fake", "basis", "no price data", e["basis"])
        self.check("flagged fake", "price still listed", 3000, e["sources"][0]["usd_cents"])
        self.check("flagged fake", "price not used", False, e["sources"][0]["used"])

    def test_euro_price_shows_original_rate_and_date(self):
        # Stored: 10.00 EUR, rate 1.08 of 2026-12-05, 1080 US cents. The estimate shows all three.
        item = simple_card(self.conn, 1, None)
        printing = self.conn.execute("SELECT printing_id FROM items WHERE item_id = ?", (item,)).fetchone()[0]
        add_obs(self.conn, printing_id=printing, amount_cents=1000, currency="EUR", usd_cents=1080,
                fx_rate=1.08, fx_date="2026-12-05", observed_on=day(-1))
        e = valuation.estimate_item(self.conn, item, TODAY)
        self.check("currency via database", "value_cents", 1080, e["value_cents"])
        self.check("currency via database", "original",
                   {"amount_cents": 1000, "currency": "EUR", "fx_rate": 1.08, "fx_date": "2026-12-05"},
                   e["sources"][0]["original"])


class SnapshotTests(ValueCase):
    def setUp(self):
        self.conn = new_db()
        # A: 2 copies at $10.00, paid $15.00 for the row. B: 3 copies, no price anywhere, paid $6.00.
        self.a = simple_card(self.conn, 1, 1000, quantity=2, paid_total_cents=1500, list_id=1)
        self.b = simple_card(self.conn, 2, None, quantity=3, paid_total_cents=600, list_id=2)

    def tearDown(self):
        self.conn.close()

    def test_revalue_writes_item_current(self):
        count = valuation.revalue(self.conn, today=TODAY)
        self.check("revalue", "items worked out", 2, count)
        rows = {r["item_id"]: r for r in self.conn.execute("SELECT * FROM item_current")}
        self.check("revalue", "A est_cents", 1000, rows[self.a]["est_cents"])
        self.check("revalue", "B est_cents (no price)", None, rows[self.b]["est_cents"])
        self.check("revalue", "B basis", "no price data", rows[self.b]["basis"])
        self.check("revalue", "as_of", TODAY, rows[self.a]["as_of"])

    def test_snapshot_twice_in_a_day_gives_one_row(self):
        valuation.revalue(self.conn, today=TODAY)
        valuation.snapshot(self.conn, TODAY)
        valuation.snapshot(self.conn, TODAY)
        n = self.conn.execute("SELECT COUNT(*) FROM value_snapshots WHERE day = ? AND list_id = 0",
                              (TODAY,)).fetchone()[0]
        self.check("snapshot twice", "collection rows for the day", 1, n)
        n = self.conn.execute("SELECT COUNT(*) FROM item_values WHERE day = ?", (TODAY,)).fetchone()[0]
        self.check("snapshot twice", "item_values rows for the day (2 items)", 2, n)
        lists = self.conn.execute("SELECT COUNT(*) FROM lists").fetchone()[0]
        n = self.conn.execute("SELECT COUNT(*) FROM value_snapshots WHERE day = ?", (TODAY,)).fetchone()[0]
        self.check("snapshot twice", "rows = whole collection + one per list", lists + 1, n)

    def test_snapshot_totals_with_unpriced_cards(self):
        # Total = 2 x 1000 = 2000 (B adds nothing, and is not counted as 0-value priced cards).
        # Cards 5, priced 2, unpriced 3. Cost 1500 + 600 = 2100.
        row = valuation.snapshot(self.conn, TODAY)       # also works out the estimates that are missing
        self.check("snapshot totals", "total_cents", 2000, row["total_cents"])
        self.check("snapshot totals", "cards", 5, row["cards"])
        self.check("snapshot totals", "priced", 2, row["priced"])
        self.check("snapshot totals", "unpriced", 3, row["unpriced"])
        self.check("snapshot totals", "cost_cents", 2100, row["cost_cents"])
        one = self.conn.execute("SELECT * FROM value_snapshots WHERE day = ? AND list_id = 1",
                                (TODAY,)).fetchone()
        self.check("snapshot totals", "list 1 total / cards", [2000, 2], [one["total_cents"], one["cards"]])
        two = self.conn.execute("SELECT * FROM value_snapshots WHERE day = ? AND list_id = 2",
                                (TODAY,)).fetchone()
        self.check("snapshot totals", "list 2 priced / unpriced", [0, 3], [two["priced"], two["unpriced"]])

    def test_summary_totals_with_unpriced_cards(self):
        # Total 2000, cost 2100, cards 5 (2 priced, 3 not). Gain looks at priced cards only:
        # 2000 - 1500 = 500 (the $6.00 paid for the unpriced cards is not turned into a loss).
        valuation.revalue(self.conn, today=TODAY)
        s = valuation.summary(self.conn, today=TODAY)
        self.check("summary", "total_cents", 2000, s["total_cents"])
        self.check("summary", "cost_cents", 2100, s["cost_cents"])
        self.check("summary", "gain_cents", 500, s["gain_cents"])
        self.check("summary", "cards / priced / unpriced", [5, 2, 3], [s["cards"], s["priced"], s["unpriced"]])
        self.check("summary", "as_of", TODAY, s["as_of"])
        by_id = {x["list_id"]: x for x in s["lists"]}
        self.check("summary", "list 1 total", 2000, by_id[1]["total_cents"])
        self.check("summary", "list 2 total is null, not 0", None, by_id[2]["total_cents"])
        self.check("summary", "list 2 cards", 3, by_id[2]["cards"])
        one = valuation.summary(self.conn, list_id=2, today=TODAY)
        self.check("summary", "list 2 alone: total null", None, one["total_cents"])
        self.check("summary", "list 2 alone: unpriced", 3, one["unpriced"])

    def test_summary_of_an_empty_collection(self):
        conn = new_db()
        s = valuation.summary(conn, today=TODAY)
        self.check("summary, empty", "total_cents", None, s["total_cents"])
        self.check("summary, empty", "cards", 0, s["cards"])
        conn.close()

    def test_summary_change_against_past_snapshots(self):
        # Snapshot 7 days ago said 1600; today 2000 -> +400 = +25.0%. Nothing stored for yesterday or
        # 30 days ago -> those are null, not 0.
        self.conn.execute("INSERT INTO value_snapshots (day, list_id, total_cents, cost_cents, cards, priced,"
                          " unpriced) VALUES (?,0,1600,2100,5,2,3)", (day(-7),))
        valuation.revalue(self.conn, today=TODAY)
        s = valuation.summary(self.conn, today=TODAY)
        self.check("summary change", "7d", {"cents": 400, "pct": 25.0, "since": day(-7), "exact": True,
                                            "price_cents": 0, "price_pct": None, "price_cards": 0,
                                            "holdings_cents": 400}, s["change"]["7d"])
        self.check("summary change", "1d", None, s["change"]["1d"])
        self.check("summary change", "30d", None, s["change"]["30d"])

    def test_sold_and_deleted_items_are_not_counted(self):
        simple_card(self.conn, 3, 5000, status="sold", sold_total_cents=5000, sold_on=TODAY)
        simple_card(self.conn, 4, 7000, status="deleted")
        row = valuation.snapshot(self.conn, TODAY)
        self.check("owned only", "total_cents", 2000, row["total_cents"])
        self.check("owned only", "cards", 5, row["cards"])

    def test_history_points(self):
        self.conn.execute("INSERT INTO value_snapshots (day, list_id, total_cents, cost_cents, cards, priced,"
                          " unpriced) VALUES (?,0,1600,2100,5,2,3)", (day(-2),))
        valuation.revalue(self.conn, today=TODAY)
        h = valuation.history(self.conn, days=30, today=TODAY)
        real = [p for p in h["points"] if not p["estimated"]]
        self.check("history", "real points", [[day(-2), 1600], [TODAY, 2000]],
                   [[p["day"], p["total_cents"]] for p in real])
        self.check("history", "unpriced carried", 3, real[-1]["unpriced"])


class EstimatedHistoryTests(ValueCase):
    def setUp(self):
        self.conn = new_db()
        # 2 copies, Lightly Played. TCGplayer: $10.00 from 2026-12-01, $12.00 from 2026-12-05.
        self.item = simple_card(self.conn, 1, 1000, first_seen=day(-7), last_seen=day(-4), quantity=2,
                                condition="LP", paid_total_cents=900)
        add_price(self.conn, 9001, "1st Edition", day(-3), TODAY, 1200)
        simple_card(self.conn, 2, None, quantity=1)          # no price history at all

    def tearDown(self):
        self.conn.close()

    def test_backfill_from_price_history(self):
        # No snapshots stored. 2026-12-01..04: 1000 x 0.85 = 850 x 2 = 1700. 2026-12-05..08: 1200 x 0.85
        # = 1020 x 2 = 2040. The window starts at the first price (2026-12-01), not 30 days back.
        h = valuation.history(self.conn, days=30, today=TODAY)
        self.check("estimated history", "flag", True, h["estimated_history"])
        self.check("estimated history", "days", [day(-7 + k) for k in range(8)], [p["day"] for p in h["points"]])
        self.check("estimated history", "totals", [1700] * 4 + [2040] * 4,
                   [p["total_cents"] for p in h["points"]])
        self.check("estimated history", "every point flagged", True, all(p["estimated"] for p in h["points"]))
        self.check("estimated history", "cards / unpriced", [3, 1],
                   [h["points"][0]["cards"], h["points"][0]["unpriced"]])
        n = self.conn.execute("SELECT COUNT(*) FROM value_snapshots").fetchone()[0]
        self.check("estimated history", "nothing stored as a snapshot", 0, n)

    def test_real_snapshots_take_over(self):
        # After today's real snapshot: 7 estimated days (2026-12-01..07) then 1 real point for today.
        valuation.revalue(self.conn, today=TODAY)
        h = valuation.history(self.conn, days=30, today=TODAY)
        self.check("estimated + real", "flags", [True] * 7 + [False], [p["estimated"] for p in h["points"]])
        self.check("estimated + real", "today's real total", 2040, h["points"][-1]["total_cents"])
        self.check("estimated + real", "estimated_history", True, h["estimated_history"])

    def test_no_price_history_no_estimate(self):
        conn = new_db()
        simple_card(conn, 1, None)
        h = valuation.history(conn, days=30, today=TODAY)
        self.check("no history at all", "points", [], h["points"])
        self.check("no history at all", "flag", False, h["estimated_history"])
        conn.close()


class MoversTests(ValueCase):
    def setUp(self):
        self.conn = new_db()
        # Now: A $13.00, B $5.00, C $6.00, D no price. Seven days ago: A $10.00, B nothing, C $8.00, D $4.00.
        self.a = simple_card(self.conn, 1, 1300)
        self.b = simple_card(self.conn, 2, 500)
        self.c = simple_card(self.conn, 3, 600)
        self.d = simple_card(self.conn, 4, None)
        valuation.revalue(self.conn, today=TODAY)
        past = day(-7)
        for item, cents in ((self.a, 1000), (self.b, None), (self.c, 800), (self.d, 400)):
            self.conn.execute("INSERT INTO item_values (item_id, day, est_cents, quantity) VALUES (?,?,?,1)",
                              (item, past, cents))

    def tearDown(self):
        self.conn.close()

    def test_gainers(self):
        # A: 1000 -> 1300 = +300 = +30.0%. B has no value 7 days ago: left out, not a 100% move.
        m = valuation.movers(self.conn, "gainers", days=7, today=TODAY)
        self.check("movers, gainers", "items", [self.a], [x["item_id"] for x in m["items"]])
        self.check("movers, gainers", "A then / now / change / pct", [1000, 1300, 300, 30.0],
                   [m["items"][0][k] for k in ("then_cents", "now_cents", "change_cents", "change_pct")])
        self.check("movers, gainers", "name comes along", "Test Monster 1", m["items"][0]["name"])

    def test_losers(self):
        # C: 800 -> 600 = -200 = -25.0%. D has no value now: left out, not a -100% move.
        m = valuation.movers(self.conn, "losers", days=7, today=TODAY)
        self.check("movers, losers", "items", [self.c], [x["item_id"] for x in m["items"]])
        self.check("movers, losers", "C change / pct", [-200, -25.0],
                   [m["items"][0]["change_cents"], m["items"][0]["change_pct"]])

    def test_most_valuable(self):
        # By value now: A 1300, C 600, B 500. D has no price and is not listed.
        m = valuation.movers(self.conn, "top", today=TODAY)
        self.check("most valuable", "order", [self.a, self.c, self.b], [x["item_id"] for x in m["items"]])
        self.check("most valuable", "B then_cents is null", None, m["items"][2]["then_cents"])

    def test_no_past_day_no_movers(self):
        m = valuation.movers(self.conn, "gainers", days=30, today=TODAY)
        self.check("movers, no past day", "items", [], m["items"])


class SoldTests(ValueCase):
    def setUp(self):
        self.conn = new_db()
        add_card(self.conn, 1, "Test Monster 1")
        p = add_printing(self.conn, 1, "TEST-EN001")
        # Whatnot 2026: sold $123.45, fees $12.34, paid $50.00, grading $15.00, grading post $3.99.
        add_item(self.conn, printing_id=p, status="sold", quantity=1, sold_total_cents=12345,
                 sold_fees_cents=1234, paid_total_cents=5000, grading_fee_cents=1500, grading_ship_cents=399,
                 sold_on="2026-11-20", sold_platform="Whatnot")
        # eBay 2025: sold $9.99, fees $1.33, paid $2.50.
        add_item(self.conn, printing_id=p, status="sold", quantity=2, sold_total_cents=999,
                 sold_fees_cents=133, paid_total_cents=250, sold_on="2025-03-02", sold_platform="eBay")
        # Whatnot 2026, cost never entered: sold $20.00, no fees.
        add_item(self.conn, printing_id=p, status="sold", quantity=1, sold_total_cents=2000,
                 sold_on="2026-01-05", sold_platform="Whatnot")
        # Marked sold with no amount typed in: profit unknown.
        add_item(self.conn, printing_id=p, status="sold", quantity=1, sold_on="2026-02-01")
        add_item(self.conn, printing_id=p, status="owned", quantity=4, paid_total_cents=100)

    def tearDown(self):
        self.conn.close()

    def test_profit_to_the_cent(self):
        # Row 1: 12345 - 1234 - (5000 + 1500 + 399) = 4212. Row 2: 999 - 133 - 250 = 616.
        # Row 3: 2000 - 0 - 0 = 2000 (cost unknown, flagged). Row 4: null.
        # All: 4212 + 616 + 2000 = 6828. Sold 12345 + 999 + 2000 = 15344. Fees 1367. Cost 6899 + 250 = 7149.
        s = valuation.sold(self.conn)
        by_day = {x["sold_on"]: x for x in s["items"]}
        self.check("sold profit", "Whatnot row", 4212, by_day["2026-11-20"]["profit_cents"])
        self.check("sold profit", "eBay row", 616, by_day["2025-03-02"]["profit_cents"])
        self.check("sold profit", "row without cost: no profit, not cost 0", [None, False],
                   [by_day["2026-01-05"]["profit_cents"], by_day["2026-01-05"]["cost_known"]])
        self.check("sold profit", "row without amount is null, not 0", None,
                   by_day["2026-02-01"]["profit_cents"])
        t = s["totals"]
        self.check("sold profit", "total profit (rows with a cost)", 4828, t["profit_cents"])
        self.check("sold profit", "total sold / fees / cost", [15344, 1367, 7149],
                   [t["sold_cents"], t["fees_cents"], t["cost_cents"]])
        self.check("sold profit", "rows / cards / no amount / cost unknown cards", [4, 5, 1, 2],
                   [t["rows"], t["cards"], t["no_amount"], t["cost_unknown_cards"]])

    def test_profit_per_year(self):
        # 2026: 4212 + 2000 = 6212. 2025: 616.
        s = valuation.sold(self.conn)
        self.check("sold per year", "years, newest first", ["2026", "2025"], [y["year"] for y in s["by_year"]])
        self.check("sold per year", "profit", [4212, 616], [y["profit_cents"] for y in s["by_year"]])
        only = valuation.sold(self.conn, year="2025")
        self.check("sold per year", "year=2025 filter: rows / profit", [1, 616],
                   [only["total"], only["totals"]["profit_cents"]])

    def test_profit_per_platform(self):
        # Whatnot 6212, eBay 616, the row with no platform has no amount -> 0 profit counted, 1 no_amount.
        s = valuation.sold(self.conn)
        by = {p["platform"]: p for p in s["by_platform"]}
        self.check("sold per platform", "Whatnot", 4212, by["Whatnot"]["profit_cents"])
        self.check("sold per platform", "eBay", 616, by["eBay"]["profit_cents"])
        self.check("sold per platform", "Not set: no_amount", 1, by["Not set"]["no_amount"])


class AlertTests(ValueCase):
    def setUp(self):
        self.conn = new_db()
        # Now: A $13.00, B $5.00, C $6.00. Seven days ago: A $10.00 (+30%), B nothing, C $8.00 (-25%).
        self.a = simple_card(self.conn, 1, 1300)
        self.b = simple_card(self.conn, 2, 500)
        self.c = simple_card(self.conn, 3, 600)
        valuation.revalue(self.conn, today=TODAY)
        for item, cents in ((self.a, 1000), (self.b, None), (self.c, 800)):
            self.conn.execute("INSERT INTO item_values (item_id, day, est_cents, quantity) VALUES (?,?,?,1)",
                              (item, day(-7), cents))

    def tearDown(self):
        self.conn.close()

    def _alert(self, kind="pct_change", item_id=None, pct=20, days=7, enabled=1):
        cur = self.conn.execute("INSERT INTO alerts (kind, item_id, pct, days, enabled, created_at)"
                                " VALUES (?,?,?,?,?,?)", (kind, item_id, pct, days, enabled, NOW))
        return cur.lastrowid

    def _events(self):
        return self.conn.execute("SELECT * FROM alert_events ORDER BY event_id").fetchall()

    def test_all_cards_alert_fires_once(self):
        # 20% over 7 days, every owned card: A is up 30.0%, C is down 25.0%, B has no past value.
        self._alert()
        first = alerts.check(self.conn, today=TODAY, now=NOW)
        second = alerts.check(self.conn, today=TODAY, now="2026-12-08T22:00:00Z")
        self.check("alerts fire once", "first check", 2, first)
        self.check("alerts fire once", "second check the same day", 0, second)
        events = self._events()
        self.check("alerts fire once", "events stored", 2, len(events))
        self.check("alerts fire once", "cards", [self.a, self.c], [e["item_id"] for e in events])
        self.check("alerts fire once", "text for A",
                   "Test Monster 1 (TEST-EN001, Ultra Rare), 1st Edition is up 30.0% in 7 days: $10.00 to $13.00 "
                   "per copy.",
                   events[0]["text"])
        self.check("alerts fire once", "text for C says down", True, "is down 25.0%" in events[1]["text"])
        self.check("alerts fire once", "events start unseen", [0, 0], [e["seen"] for e in events])

    def test_threshold_not_reached(self):
        # 40% alert: A moved 30%, C 25% -> nothing.
        self._alert(pct=40)
        self.check("alerts threshold", "events", 0, alerts.check(self.conn, today=TODAY, now=NOW))

    def test_exact_threshold_fires(self):
        # 25% alert: C moved exactly -25.0% -> fires (and A at +30%).
        self._alert(pct=25)
        self.check("alerts exact threshold", "events", 2, alerts.check(self.conn, today=TODAY, now=NOW))

    def test_one_card_alert(self):
        self._alert(item_id=self.c)
        self.check("alerts, one card", "events", 1, alerts.check(self.conn, today=TODAY, now=NOW))
        self.check("alerts, one card", "card", self.c, self._events()[0]["item_id"])

    def test_disabled_alert_is_quiet(self):
        self._alert(enabled=0)
        self.check("alerts, disabled", "events", 0, alerts.check(self.conn, today=TODAY, now=NOW))

    def test_two_alerts_each_fire_once(self):
        # An all-cards alert and a one-card alert for A: A gets one event from each, C one. 3 in all.
        self._alert()
        self._alert(item_id=self.a)
        self.check("two alerts", "first check", 3, alerts.check(self.conn, today=TODAY, now=NOW))
        self.check("two alerts", "second check", 0, alerts.check(self.conn, today=TODAY, now=NOW))

    def test_banlist_alert_fires_once_per_change(self):
        # Card 3 (owned as item C) became Limited; card 99 is not owned. One event, and not again later
        # the same day or the next day while the same change is still the newest one.
        self._alert(kind="banlist", pct=None, days=None)
        changes = [{"card_id": 3, "old": None, "new": "Limited"}, {"card_id": 99, "old": "Limited", "new": None}]
        first = alerts.check(self.conn, today=TODAY, now=NOW, banlist_changes=changes)
        again = alerts.check(self.conn, today=TODAY, now=NOW, banlist_changes=changes)
        next_day = alerts.check(self.conn, today=day(1), now="2026-12-09T18:00:00Z", banlist_changes=changes)
        self.check("banlist alert", "first / again / next day", [1, 0, 0], [first, again, next_day])
        self.check("banlist alert", "text",
                   "Banlist change for a card you own: Test Monster 3 (TEST-EN003, Ultra Rare) went from "
                   "not on the list to Limited.", self._events()[0]["text"])

    def test_banlist_alert_reads_b2_answer_shape(self):
        # B2's banlist.last_changes gives {"list_name", "changes": [{"card_id", "name", "old", "new"}]}.
        # Card 1 (item A) went from Limited to Forbidden in the made-up list "2026.12 TEST".
        self._alert(kind="banlist", pct=None, days=None)
        answer = {"list_name": "2026.12 TEST", "previous_list": "2026.10 TEST", "at": NOW,
                  "changes": [{"card_id": 1, "name": "Test Monster 1", "old": "Limited", "new": "Forbidden"}]}
        first = alerts.check(self.conn, today=TODAY, now=NOW, banlist_changes=answer)
        again = alerts.check(self.conn, today=day(3), now="2026-12-11T18:00:00Z", banlist_changes=answer)
        self.check("banlist alert, B2 shape", "first / three days later", [1, 0], [first, again])
        self.check("banlist alert, B2 shape", "text",
                   "Banlist change (2026.12 TEST) for a card you own: Test Monster 1 (TEST-EN001, Ultra Rare) "
                   "went from Limited to Forbidden.", self._events()[0]["text"])

    def test_banlist_alert_with_the_real_module(self):
        # With B2's module in place and no banlist change stored, the check runs and writes nothing.
        self._alert(kind="banlist", pct=None, days=None)
        self.check("banlist alert, real module", "events", 0, alerts.check(self.conn, today=TODAY, now=NOW))

    def test_banlist_alert_skips_without_b2(self):
        # No banlist module answer (B2 not there, or nothing changed): no events, no error.
        self._alert(kind="banlist", pct=None, days=None)
        self.check("banlist alert, no data", "events", 0,
                   alerts.check(self.conn, today=TODAY, now=NOW, banlist_changes=[]))

    def test_full_revalue_checks_alerts(self):
        self._alert()
        valuation.revalue(self.conn, today=TODAY)
        valuation.revalue(self.conn, today=TODAY)
        self.check("alerts after revalue", "events after two full revalues", 2, len(self._events()))


if __name__ == "__main__":
    import unittest
    unittest.main()
