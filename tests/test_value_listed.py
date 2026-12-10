"""The two plain sums beside the collection value: TCGplayer's market price total and asking price total.

In-memory database, no network, no real data folder.
Run:  .venv\\Scripts\\python.exe -m unittest tests.test_value_listed
"""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from test_review_money import Case, TODAY  # noqa: E402
from test_value_support import add_card, add_price, add_printing  # noqa: E402

from ygocol import collection, valuation  # noqa: E402


class ListedTotals(Case):
    def second_printing(self, market, low):
        add_card(self.conn, 2, "Second Dragon")
        p2 = add_printing(self.conn, 2, "REV-EN002", product_id=7002)
        self.conn.execute("INSERT INTO printing_editions (printing_id, edition) VALUES (?, '1st Edition')", (p2,))
        self.conn.execute("INSERT INTO tcg_products (product_id, group_id, group_name, name, number, rarity_raw, "
                          "rarity, printing_id) VALUES (7002, 1, 'Review Set', 'Second Dragon', 'REV-EN002', 'x', 'x', ?)",
                          (p2,))
        add_price(self.conn, 7002, "1st Edition", TODAY, TODAY, market, low)
        return p2

    def listed(self, **more):
        collection.list_items(self.conn, {})          # works out every row's newest estimate
        return valuation.summary(self.conn, **more)["listed"]

    def test_both_sums_are_price_times_copies(self):
        self.market(1000, low=800)
        self.add(quantity=3)
        p2 = self.second_printing(250, 200)
        self.add(printing_id=p2, quantity=2)
        self.assertEqual(self.listed(), {"market_total_cents": 3 * 1000 + 2 * 250, "market_cards": 5,
                                         "asking_total_cents": 3 * 800 + 2 * 200, "asking_cards": 5,
                                         "listed_cards": 5})

    def test_the_sums_are_not_adjusted_for_condition(self):
        self.market(1000, low=800)
        self.add(quantity=1, condition="HP")
        listed = self.listed()
        self.assertEqual((listed["market_total_cents"], listed["asking_total_cents"]), (1000, 800))

    def test_a_card_with_only_an_asking_price_counts_in_the_asking_sum_only(self):
        self.market(None, low=5000)
        self.add(quantity=2)
        p2 = self.second_printing(250, None)
        self.add(printing_id=p2, quantity=1)
        listed = self.listed()
        self.assertEqual((listed["market_total_cents"], listed["market_cards"]), (250, 1))
        self.assertEqual((listed["asking_total_cents"], listed["asking_cards"]), (2 * 5000, 2))
        self.assertEqual(listed["listed_cards"], 3)
        # the asking-only card still adds nothing to the collection value
        self.assertEqual(valuation.summary(self.conn)["total_cents"], 250)

    def test_no_data_is_none_never_zero(self):
        self.add(quantity=4)
        self.assertEqual(self.listed(), {"market_total_cents": None, "market_cards": 0, "asking_total_cents": None,
                                         "asking_cards": 0, "listed_cards": 4})

    def test_graded_and_sold_cards_are_left_out(self):
        self.market(1000, low=800)
        row = self.add(quantity=2)
        self.add(quantity=1, is_graded=True, grader="PSA", grade="10")
        collection.sell_item(self.conn, row["item_id"], {"quantity": 1, "sold_total_cents": 900, "sold_on": TODAY})
        listed = self.listed()
        self.assertEqual((listed["market_total_cents"], listed["market_cards"], listed["listed_cards"]), (1000, 1, 1))

    def test_one_list_only(self):
        self.market(1000, low=800)
        self.conn.execute("INSERT INTO lists (list_id, name, sort) VALUES (50, 'Shelf', 50)")
        self.add(quantity=1, list_id=50)
        self.add(quantity=4, notes="elsewhere")
        self.assertEqual(self.listed(list_id=50)["market_total_cents"], 1000)
        self.assertEqual(self.listed()["market_total_cents"], 5000)


class LowestAskingOnEachRow(Case):
    """Each card row carries TCGplayer's lowest asking price and its day, shown under the card's price."""

    def row(self):
        return collection.list_items(self.conn, {})["items"][0]

    def test_row_has_the_lowest_asking_price_and_its_day(self):
        self.market(1000, low=800)
        self.add(quantity=2)
        r = self.row()
        self.assertEqual(r["tcg_low_cents"], 800)                    # per copy, not times the quantity
        self.assertEqual(r["tcg_low_on"], TODAY)
        self.assertEqual(r["est_cents"], 1000)                       # the value is still the market price

    def test_no_asking_price_means_none_never_zero(self):
        self.market(1000, low=None)
        self.add()
        r = self.row()
        self.assertIsNone(r["tcg_low_cents"])
        self.assertIsNone(r["tcg_low_on"])


if __name__ == "__main__":
    unittest.main()
