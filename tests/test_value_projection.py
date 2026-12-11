"""Projected sale prices from similar sales (projection.py) and how they flow into values and totals.
Made-up cards, in-memory database. Today is 2026-12-08.

The made-up world: three "Grand Master Rare" (GMR) cards whose Starlight Rare (SLR) twin sells too.
  card 10: GMR $2,000 vs SLR $100 -> 20x       card 11: GMR $2,400 vs SLR $100 -> 24x
  card 12: GMR $20 vs SLR $200 -> 0.1x (a mistaken sale, dropped: more than 3x off the median)
  card 1 (ours): GMR no sale, asking $5,000 only; its SLR sells for $125.
Projection for card 1: median of 20 and 24 = 22 -> $125 x 22 = $2,750; range $125 x 20 = $2,500 to $125 x 24 = $3,000,
widened to at least +-10%: $2,475 to $3,025.
"""
from test_value_support import (TODAY, ValueCase, add_card, add_item, add_obs, add_price, add_printing, day,
                                new_db)

from ygocol import money, projection, valuation

GMR, SLR = "Grand Master Rare", "Starlight Rare"


class Projection(ValueCase):
    def setUp(self):
        self.conn = new_db()
        pid = 100
        for card, code, gmr, slr in ((10, "MADE-EN010", 200000, 10000), (11, "MADE-EN011", 240000, 10000),
                                     (12, "MADE-EN012", 2000, 20000)):
            add_card(self.conn, card, "Similar Dragon %d" % card)
            for rarity, cents in ((GMR, gmr), (SLR, slr)):
                pid += 1
                add_printing(self.conn, card, code, rarity, pid)
                add_price(self.conn, pid, "1st Edition", TODAY, TODAY, cents)
        add_card(self.conn, 1, "My Dragon")
        self.mine = add_printing(self.conn, 1, "MADE-EN001", GMR, 1)
        add_printing(self.conn, 1, "MADE-EN001", SLR, 2)
        add_price(self.conn, 1, "1st Edition", TODAY, TODAY, None, low=500000)
        add_price(self.conn, 2, "1st Edition", TODAY, TODAY, 12500)

    def tearDown(self):
        self.conn.close()

    def test_the_projection_and_its_similar_sales(self):
        p = projection.project(self.conn, self.mine, "1st Edition", TODAY)
        self.check("GMR from SLR", "cents, low, high", [275000, 247500, 302500],
                   [p["cents"], p["low_cents"], p["high_cents"]])
        self.check("GMR from SLR", "from", [SLR, 22.0, "22", 2, 1], [p["from_rarity"], p["ratio"], p["ratio_words"],
                                                                    p["pair_count"], p["dropped_count"]])
        self.check("GMR from SLR", "similar sales", ["MADE-EN010", "MADE-EN011"], [s["set_code"] for s in p["pairs"]])
        self.check("GMR from SLR", "base", [12500, "MADE-EN001"], [p["base"]["cents"], p["base"]["set_code"]])

    def test_never_above_the_cheapest_listing(self):
        p = projection.project(self.conn, self.mine, "1st Edition", TODAY, ask_cents=260000)
        self.check("cap", "cents, low, high, capped", [260000, 247500, 260000, True],
                   [p["cents"], p["low_cents"], p["high_cents"], p["capped"]])

    def test_one_similar_sale_or_old_sales_give_nothing(self):
        self.conn.execute("DELETE FROM tcg_prices WHERE product_id IN (103, 104)")       # card 11 gone: 20x and 0.1x left
        # two sales 200 times apart say nothing
        self.check("disagree", "projection", None, projection.project(self.conn, self.mine, "1st Edition", TODAY))
        self.conn.execute("DELETE FROM tcg_prices WHERE product_id IN (105, 106)")       # one similar sale left
        self.check("too few", "projection", None, projection.project(self.conn, self.mine, "1st Edition", TODAY))
        self.check("too few", "a month later", None, projection.project(self.conn, self.mine, "1st Edition", day(45)))

    def test_another_edition_is_not_mixed_in(self):
        self.check("edition", "Unlimited copy", None, projection.project(self.conn, self.mine, "Unlimited", TODAY))

    def test_an_ungraded_card_is_valued_and_counted_apart(self):
        item = add_item(self.conn, printing_id=self.mine, condition="LP")
        e = valuation.estimate_item(self.conn, item, TODAY)
        # LP factor 0.85: 275000 x 0.85 = 233750; asking $5,000 x 0.85 = 425000 is no cap here
        self.check("valuation", "value, confidence", [233750, "low"], [e["value_cents"], e["confidence"]])
        self.check("valuation", "basis", True, e["basis"].startswith("projected from similar sales: 2 Grand Master Rare"))
        self.check("valuation", "assumption", True, any("projected from similar sales" in a for a in e["assumptions"]))
        self.check("valuation", "no 'asking price is not a value' line", False,
                   any(a.startswith("An asking price is what") for a in e["assumptions"]))
        valuation.revalue(self.conn, today=TODAY)
        t = money.owned_totals(self.conn)
        self.check("totals", "value, projected, cards", [233750, 233750, 1, 0],
                   [t["value_cents"], t["projected_cents"], t["projected_cards"], t["asking_only_cards"]])
        s = valuation.summary(self.conn, today=TODAY)
        self.check("summary", "projected", [233750, 1], [s["projected_cents"], s["projected_cards"]])

    def test_a_graded_card_gets_the_ungraded_floor(self):
        item = add_item(self.conn, printing_id=self.mine, is_graded=1, grader="BGS", grade="10")
        e = valuation.estimate_item(self.conn, item, TODAY)
        self.check("graded", "value (no cap, no condition)", 275000, e["value_cents"])
        self.check("graded", "floor named", "BGS 10", e["projected"]["graded_floor"])
        self.check("graded", "says ungraded floor", True, any("UNGRADED copy, used as a floor" in a for a in e["assumptions"]))
        self.check("graded", "old 'never used' line gone", False, any("are never used" in a for a in e["assumptions"]))

    def test_a_typed_price_wins(self):
        item = add_item(self.conn, printing_id=self.mine, is_graded=1, grader="BGS", grade="10")
        add_obs(self.conn, printing_id=self.mine, usd_cents=400000, grader="BGS", grade="10", edition="1st Edition",
                language="EN")
        e = valuation.estimate_item(self.conn, item, TODAY)
        self.check("typed", "value", 400000, e["value_cents"])
        self.check("typed", "not projected", None, e.get("projected"))

    def test_a_card_with_its_own_sale_is_untouched(self):
        add_price(self.conn, 1, "1st Edition", day(1), day(1), 300000, low=500000)
        item = add_item(self.conn, printing_id=self.mine)
        e = valuation.estimate_item(self.conn, item, day(1))
        self.check("own sale", "not projected", None, e.get("projected"))
        self.check("own sale", "has a value", True, e["value_cents"] is not None)


class PhoneLabel(ValueCase):
    def test_the_phone_says_projected(self):
        import json
        from ygocol import phone
        self.check("phone", "price source", "Projected from similar sales",
                   phone._price_source(json.dumps({"projected": {"cents": 1}, "sources": []})))


if __name__ == "__main__":
    import unittest
    unittest.main()
