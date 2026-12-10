"""The best estimate, case by case. Every expected number is worked out by hand in the comment above it.

Money is whole cents. Today is 2026-12-08 in every case. Weight of a price = source weight x 0.5^(age/14):
sold 1.0, TCGplayer market 0.6, asking 0.2.
"""
import copy
import json

from test_value_support import TODAY, ValueCase, day

from ygocol.estimate import DEFAULTS, NO_DATA, estimate, weighted_percentile

RAW = {"edition": "1st Edition", "language": "EN", "condition": "NM", "is_graded": False,
       "grader": None, "grade": None}
PSA10 = dict(RAW, is_graded=True, grader="PSA", grade="10")


def obs(cents, age=1, kind="sold", source="manual", **more):
    row = {"source": source, "kind": kind, "usd_cents": cents, "observed_on": day(-age),
           "edition": "1st Edition", "language": "EN", "condition": None, "grader": None, "grade": None,
           "sample_n": None, "label": None}
    row.update(more)
    return row


class OutlierTests(ValueCase):
    def test_five_sold_one_at_ten_times(self):
        # Sold: $10.00, $10.50, $9.50, $10.20 and one at $100.00 (10x), all 2 days old.
        # Median of the five = 1020. Distances: 20, 30, 70, 0, 8980 -> median distance 30.
        # 3 x 1.4826 x 30 = 133; the floor is 20% of 1020 = 204, so the band is 204.
        # 10000 is 8980 away -> dropped. 950 is 70 away -> kept.
        # Kept, equal weights: 950, 1000, 1020, 1050. Weighted median lands exactly between 1000 and 1020
        # -> 1010. 25th percentile: between 950 and 1000 = 975; 75th: between 1020 and 1050 = 1035.
        # Range must be at least +/-10%: 1010 x 0.9 = 909, 1010 x 1.1 = 1111.
        # Confidence: 4 kept, sold 2 days ago, range within 25% -> high.
        e = estimate([obs(1000, 2), obs(1050, 2), obs(950, 2), obs(1020, 2), obs(10000, 2)], RAW, TODAY)
        self.check("outlier, five sold", "value_cents", 1010, e["value_cents"])
        self.check("outlier, five sold", "low_cents", 909, e["low_cents"])
        self.check("outlier, five sold", "high_cents", 1111, e["high_cents"])
        self.check("outlier, five sold", "confidence", "high", e["confidence"])
        self.check("outlier, five sold", "used flags", [True, True, True, True, False],
                   [s["used"] for s in e["sources"]])
        self.check("outlier, five sold", "why the 10x price is out", True,
                   "outlier" in e["sources"][4]["why_not"])

    def test_three_asking_one_parked_at_fifty_times(self):
        # Asking: $5.00, $5.20 and one parked at $250.00 (50x), 1 day old.
        # 25000 against the median of the others (510): 49x -> over 3x. (500 against the median of the
        # others, 12760, is 25.5x under; only the furthest one is dropped: 25000.)
        # Kept 500 and 520, equal weights -> midpoint 510. Percentiles 500 and 520, widened to
        # 510 x 0.9 = 459 and 510 x 1.1 = 561. Asking only -> confidence low.
        e = estimate([obs(500, 1, "asking"), obs(520, 1, "asking"), obs(25000, 1, "asking")], RAW, TODAY)
        self.check("outlier, three asking", "asking cents", [None, 510], [e["value_cents"], e["asking"]["cents"]])
        self.check("outlier, three asking", "asking range", [459, 561],
                   [e["asking"]["low_cents"], e["asking"]["high_cents"]])
        self.check("outlier, three asking", "no value range", [None, None], [e["low_cents"], e["high_cents"]])
        self.check("outlier, three asking", "used flags", [True, True, False],
                   [s["used"] for s in e["sources"]])
        self.check("outlier, three asking", "confidence", None, e["confidence"])

    def test_a_far_sold_price_in_a_small_set_is_kept(self):
        # With 2 or 3 prices only an ASKING price can be dropped. Sold $10.00 and sold $40.00 (4x), both
        # 1 day old: both kept, midpoint 2500. Range 1000 to 4000 (wider than +/-10%).
        e = estimate([obs(1000), obs(4000)], RAW, TODAY)
        self.check("small set, sold kept", "value_cents", 2500, e["value_cents"])
        self.check("small set, sold kept", "range", [1000, 4000], [e["low_cents"], e["high_cents"]])

    def test_tight_cluster_keeps_a_normal_price(self):
        # $10.00 x3 and $10.50: median 1000, median distance 0. Without the 20% floor 1050 would be thrown
        # out. Band = 20% of 1000 = 200, 1050 is 50 away -> kept. Weighted median of 1000,1000,1000,1050
        # = 1000 (running weight passes half at the second 1000).
        e = estimate([obs(1000), obs(1000), obs(1000), obs(1050)], RAW, TODAY)
        self.check("tight cluster", "value_cents", 1000, e["value_cents"])
        self.check("tight cluster", "all used", [True] * 4, [s["used"] for s in e["sources"]])


class SinglePointTests(ValueCase):
    def test_one_sold_price_five_days_old(self):
        # One sold price $20.00 -> value 2000, range +/-25% = 1500 to 2500.
        # Sold-based and newer than 60 days -> medium (never high: fewer than 3 prices).
        e = estimate([obs(2000, 5)], RAW, TODAY)
        self.check("single sold, 5 days", "value_cents", 2000, e["value_cents"])
        self.check("single sold, 5 days", "range", [1500, 2500], [e["low_cents"], e["high_cents"]])
        self.check("single sold, 5 days", "confidence", "medium", e["confidence"])

    def test_one_sold_price_ninety_days_old(self):
        # Same price, 90 days old: older than 60 days -> low.
        e = estimate([obs(2000, 90)], RAW, TODAY)
        self.check("single sold, 90 days", "value_cents", 2000, e["value_cents"])
        self.check("single sold, 90 days", "confidence", "low", e["confidence"])

    def test_one_asking_price(self):
        # One asking price $20.00 from yesterday -> 2000, 1500 to 2500, low, basis says asking only.
        e = estimate([obs(2000, 1, "asking", "tcgcsv")], RAW, TODAY)
        self.check("single asking", "asking cents", [None, 2000], [e["value_cents"], e["asking"]["cents"]])
        self.check("single asking", "range", [None, None], [e["low_cents"], e["high_cents"]])
        self.check("single asking", "confidence", None, e["confidence"])
        self.check("single asking", "basis",
                   f"no sold-based price; asking price only: $20.00 from {day(-1)}", e["basis"])

    def test_one_market_price_today(self):
        # One TCGplayer market price $20.00 seen today: built from recent sales -> medium.
        e = estimate([obs(2000, 0, "market", "tcgcsv")], RAW, TODAY)
        self.check("single market", "value_cents", 2000, e["value_cents"])
        self.check("single market", "confidence", "medium", e["confidence"])
        self.check("single market", "basis", f"1 market price from {TODAY}", e["basis"])


class NoDataTests(ValueCase):
    def test_no_observations(self):
        # Nothing to go on: value is null (None), never 0. Basis is the words "no price data".
        e = estimate([], RAW, TODAY)
        self.check("no data", "value_cents", None, e["value_cents"])
        self.check("no data", "low and high", [None, None], [e["low_cents"], e["high_cents"]])
        self.check("no data", "confidence", None, e["confidence"])
        self.check("no data", "basis", "no price data", e["basis"])
        self.check("no data", "basis constant", NO_DATA, e["basis"])

    def test_zero_price_is_not_a_price(self):
        # A source row with 0 cents is not usable: still no price data, and the row is listed as unused.
        e = estimate([obs(0)], RAW, TODAY)
        self.check("zero amount", "value_cents", None, e["value_cents"])
        self.check("zero amount", "why_not", "no usable amount", e["sources"][0]["why_not"])


class GradedTests(ValueCase):
    def test_psa10_item_with_only_raw_prices(self):
        # A PSA 10 card and only ungraded prices ($30.00 market, $28.00 sold): no price data.
        # The raw price is never used for a slab.
        e = estimate([obs(3000, 0, "market", "tcgcsv"), obs(2800, 3)], PSA10, TODAY)
        self.check("graded, raw only", "value_cents", None, e["value_cents"])
        self.check("graded, raw only", "basis", "no price data", e["basis"])
        self.check("graded, raw only", "used flags", [False, False], [s["used"] for s in e["sources"]])
        self.check("graded, raw only", "why_not names ungraded", True,
                   "ungraded" in e["sources"][0]["why_not"])

    def test_psa10_item_with_a_psa10_price(self):
        # PSA 10 sold $500.00 (4 days), raw market $30.00, PSA 9 sold $200.00: only the PSA 10 one counts.
        # Value 50000, range +/-25% = 37500 to 62500, medium.
        e = estimate([obs(50000, 4, grader="PSA", grade="10"), obs(3000, 0, "market", "tcgcsv"),
                      obs(20000, 4, grader="PSA", grade="9")], PSA10, TODAY)
        self.check("graded, PSA 10 price", "value_cents", 50000, e["value_cents"])
        self.check("graded, PSA 10 price", "range", [37500, 62500], [e["low_cents"], e["high_cents"]])
        self.check("graded, PSA 10 price", "used flags", [True, False, False],
                   [s["used"] for s in e["sources"]])
        self.check("graded, PSA 10 price", "confidence", "medium", e["confidence"])

    def test_grade_written_two_ways_is_the_same_grade(self):
        # The item says grade "10", the price says "10.0": the same grade -> used. Value 50000.
        e = estimate([obs(50000, 4, grader="psa", grade="10.0")], PSA10, TODAY)
        self.check("graded, 10 vs 10.0", "value_cents", 50000, e["value_cents"])

    def test_raw_item_ignores_graded_prices(self):
        # An ungraded card: PSA 10 sold $500.00 is ignored, raw sold $30.00 is used -> 3000.
        e = estimate([obs(50000, 4, grader="PSA", grade="10"), obs(3000, 4)], RAW, TODAY)
        self.check("raw ignores graded", "value_cents", 3000, e["value_cents"])
        self.check("raw ignores graded", "used flags", [False, True], [s["used"] for s in e["sources"]])
        self.check("raw ignores graded", "why_not names graded", True,
                   "graded card (PSA 10)" in e["sources"][0]["why_not"])

    def test_graded_card_ignores_condition_factor(self):
        # A slab keeps its price whatever the "condition" field says: PSA 10 sold $500.00, item condition
        # LP -> still 50000 (the grade is the condition).
        e = estimate([obs(50000, 4, grader="PSA", grade="10")], dict(PSA10, condition="LP"), TODAY)
        self.check("graded, no condition factor", "value_cents", 50000, e["value_cents"])


class AskingOnlyTests(ValueCase):
    def test_three_fresh_asking_prices_stay_low(self):
        # Asking $10.00, $10.40, $10.80 from today. Three fresh prices in a tight range would be "high"
        # if they were sales; asking prices alone never give more than low.
        # Equal weights: median 1040. 25th 1000, 75th 1080; widened to 936 and 1144.
        e = estimate([obs(1000, 0, "asking"), obs(1040, 0, "asking"), obs(1080, 0, "asking")], RAW, TODAY)
        self.check("asking only", "asking cents", [None, 1040], [e["value_cents"], e["asking"]["cents"]])
        self.check("asking only", "range", [936, 1144], [e["asking"]["low_cents"], e["asking"]["high_cents"]])
        self.check("asking only", "confidence", None, e["confidence"])
        self.check("asking only", "basis says there is no sold-based price", True,
                   e["basis"].startswith("no sold-based price; 3 asking prices"))


class WeightTests(ValueCase):
    def test_sold_beats_asking(self):
        # Sold $50.00 (weight 1.0) and asking $80.00 (weight 0.2), both 3 days old.
        # Total weight 1.2 (x the same age factor), half is 0.6; the running weight passes it at the sold
        # price -> 5000. (Plain average would be 6500, weighted average 5500.)
        # 25th and 75th percentile are both 5000 -> widened to 4500 and 5500. Medium.
        e = estimate([obs(8000, 3, "asking"), obs(5000, 3)], RAW, TODAY)
        self.check("sold beats asking", "value_cents", 5000, e["value_cents"])
        self.check("sold beats asking", "range", [4500, 5500], [e["low_cents"], e["high_cents"]])
        self.check("sold beats asking", "confidence", "medium", e["confidence"])
        self.check("sold beats asking", "both listed as used", [True, True],
                   [s["used"] for s in e["sources"]])

    def test_newer_beats_older(self):
        # Sold $40.00 5 days ago: weight 0.5^(5/14) = 0.781. Sold $60.00 60 days ago: 0.5^(60/14) = 0.051.
        # Total 0.832, half 0.416: passed at the newer price -> 4000. Range widened to 3600 and 4400.
        e = estimate([obs(6000, 60), obs(4000, 5)], RAW, TODAY)
        self.check("newer beats older", "value_cents", 4000, e["value_cents"])
        self.check("newer beats older", "range", [3600, 4400], [e["low_cents"], e["high_cents"]])
        self.check("newer beats older", "weights to 3 places", [0.051, 0.781],
                   [round(s["weight"], 3) for s in e["sources"]])

    def test_weighted_median_versus_average_on_a_skewed_set(self):
        # Sold $10.00, $11.00 and $30.00, all 1 day old (3000 is under 3x, and it is a sale: kept).
        # Average = (1000 + 1100 + 3000) / 3 = 1700. Weighted median = 1100. The app says 1100.
        # 25th percentile 1000 -> widened to 1100 x 0.9 = 990. 75th percentile 3000.
        # The top of the range is more than 25% above the value -> medium, not high.
        e = estimate([obs(1000), obs(1100), obs(3000)], RAW, TODAY)
        self.check("median versus average", "value_cents (average would be 1700)", 1100, e["value_cents"])
        self.check("median versus average", "range", [990, 3000], [e["low_cents"], e["high_cents"]])
        self.check("median versus average", "confidence", "medium", e["confidence"])

    def test_three_tight_fresh_sales_are_high_confidence(self):
        # Sold $10.00, $10.50, $11.00, 1 day old: median 1050, range 1000 to 1100 widened to 945 and 1155.
        # 3 kept, a sale newer than 30 days, range within 25% -> high.
        e = estimate([obs(1000), obs(1050), obs(1100)], RAW, TODAY)
        self.check("three tight sales", "value_cents", 1050, e["value_cents"])
        self.check("three tight sales", "range", [945, 1155], [e["low_cents"], e["high_cents"]])
        self.check("three tight sales", "confidence", "high", e["confidence"])

    def test_weighted_percentile_rule(self):
        # Two equal weights: the half-way point lands exactly on the first -> midpoint of 10 and 20 = 15.
        self.check("percentile rule", "two equal weights", 15, weighted_percentile([(10, 1.0), (20, 1.0)], 0.5))
        # Weights 1 and 3 (total 4, half 2): passed at the second value -> 20.
        self.check("percentile rule", "heavier second", 20, weighted_percentile([(10, 1.0), (20, 3.0)], 0.5))


class ConditionTests(ValueCase):
    def test_near_mint_price_to_a_lightly_played_item(self):
        # NM sold $10.00 -> LP item: 1000 x 0.85 = 850.
        # Range +/-25% at Near Mint is 750 to 1250; x 0.85 = 637.5 -> 638 and 1062.5 -> 1063 (half up).
        e = estimate([obs(1000, condition="NM")], dict(RAW, condition="LP"), TODAY)
        self.check("condition, NM to LP", "value_cents", 850, e["value_cents"])
        self.check("condition, NM to LP", "range", [638, 1063], [e["low_cents"], e["high_cents"]])
        self.check("condition, NM to LP", "assumption names the app's own factor", True,
                   any("this app's own condition factors" in line for line in e["assumptions"]))

    def test_lightly_played_price_to_near_mint_then_moderately_played(self):
        # LP sold $8.50 -> Near Mint: 850 / 0.85 = 1000 -> MP item: 1000 x 0.70 = 700.
        # Range: 750 x 0.7 = 525, 1250 x 0.7 = 875.
        e = estimate([obs(850, condition="LP")], dict(RAW, condition="MP"), TODAY)
        self.check("condition, LP to NM to MP", "value_cents", 700, e["value_cents"])
        self.check("condition, LP to NM to MP", "range", [525, 875], [e["low_cents"], e["high_cents"]])
        self.check("condition, LP to NM to MP", "near mint price shown", 1000,
                   e["sources"][0]["near_mint_cents"])

    def test_market_price_counts_as_near_mint(self):
        # TCGplayer market $20.00 states no condition: treated as Near Mint. HP item: 2000 x 0.50 = 1000.
        e = estimate([obs(2000, 0, "market", "tcgcsv")], dict(RAW, condition="HP"), TODAY)
        self.check("condition, market to HP", "value_cents", 1000, e["value_cents"])

    def test_factors_can_be_changed(self):
        # With the owner's own LP factor 0.90: 1000 x 0.90 = 900.
        e = estimate([obs(1000, condition="NM")], dict(RAW, condition="LP"), TODAY,
                     {"condition_factors": {"LP": 0.90}})
        self.check("condition, own factor", "value_cents", 900, e["value_cents"])
        self.check("condition, own factor", "defaults untouched", 0.85, DEFAULTS["condition_factors"]["LP"])


class EditionLanguageTests(ValueCase):
    def test_other_edition_is_dropped(self):
        # 1st Edition item. Unlimited market $5.00 is dropped, 1st Edition market $20.00 is used -> 2000.
        e = estimate([obs(500, 0, "market", "tcgcsv", edition="Unlimited"),
                      obs(2000, 0, "market", "tcgcsv")], RAW, TODAY)
        self.check("edition mismatch", "value_cents", 2000, e["value_cents"])
        self.check("edition mismatch", "used flags", [False, True], [s["used"] for s in e["sources"]])
        self.check("edition mismatch", "why_not", "other edition (Unlimited)", e["sources"][0]["why_not"])

    def test_only_other_edition_means_no_price(self):
        # 1st Edition item and only an Unlimited price: no price data (never the other edition's price).
        e = estimate([obs(500, 0, "market", "tcgcsv", edition="Unlimited")], RAW, TODAY)
        self.check("edition mismatch only", "value_cents", None, e["value_cents"])
        self.check("edition mismatch only", "basis", "no price data", e["basis"])

    def test_unknown_edition_with_one_edition_priced(self):
        # Edition not chosen, prices exist for Unlimited only: use it -> 500, and say so. Not capped.
        e = estimate([obs(500, 0, "market", "tcgcsv", edition="Unlimited")],
                     dict(RAW, edition="Unknown"), TODAY)
        self.check("unknown edition, one priced", "value_cents", 500, e["value_cents"])
        self.check("unknown edition, one priced", "confidence", "medium", e["confidence"])
        self.check("unknown edition, one priced", "assumption",
                   "Edition not chosen: priced as Unlimited, the only edition with prices.",
                   e["assumptions"][0])

    def test_unknown_edition_with_two_editions_priced(self):
        # Edition not chosen, 1st Edition market $20.00 and Unlimited market $5.00: the cheapest edition
        # is used -> 500, confidence capped at low, and the assumption is written down.
        e = estimate([obs(2000, 0, "market", "tcgcsv"),
                      obs(500, 0, "market", "tcgcsv", edition="Unlimited")],
                     dict(RAW, edition="Unknown"), TODAY)
        self.check("unknown edition, two priced", "value_cents", 500, e["value_cents"])
        self.check("unknown edition, two priced", "confidence", "low", e["confidence"])
        self.check("unknown edition, two priced", "used flags", [False, True],
                   [s["used"] for s in e["sources"]])
        self.check("unknown edition, two priced", "assumption says cheapest", True,
                   "cheapest edition" in e["assumptions"][0])

    def test_other_language_is_dropped(self):
        # A Japanese item: the English TCGplayer price $20.00 is dropped -> no price data.
        e = estimate([obs(2000, 0, "market", "tcgcsv")], dict(RAW, language="JP"), TODAY)
        self.check("language mismatch", "value_cents", None, e["value_cents"])
        self.check("language mismatch", "why_not", "other language (EN)", e["sources"][0]["why_not"])


class AgeTests(ValueCase):
    def test_too_old_is_ignored_when_something_newer_exists(self):
        # Sold $90.00 200 days ago and sold $40.00 5 days ago: the old one is ignored -> 4000.
        e = estimate([obs(9000, 200), obs(4000, 5)], RAW, TODAY)
        self.check("too old", "value_cents", 4000, e["value_cents"])
        self.check("too old", "used flags", [False, True], [s["used"] for s in e["sources"]])
        self.check("too old", "why_not starts with", True, e["sources"][0]["why_not"].startswith("too old"))
        self.check("too old", "estimate stale", False, e["stale"])

    def test_only_old_prices_are_used_and_marked_stale(self):
        # Only a sold price from 200 days ago: used, because nothing else exists -> 9000, stale, low.
        e = estimate([obs(9000, 200)], RAW, TODAY)
        self.check("only old prices", "value_cents", 9000, e["value_cents"])
        self.check("only old prices", "estimate stale", True, e["stale"])
        self.check("only old prices", "confidence", "low", e["confidence"])

    def test_stale_source_flag_is_carried(self):
        # A source marked stale by the caller (last seen 10 days ago) is still used, and stays flagged.
        e = estimate([obs(2500, 10, "market", "tcgcsv", stale=True)], RAW, TODAY)
        self.check("stale source", "value_cents", 2500, e["value_cents"])
        self.check("stale source", "source stale", True, e["sources"][0]["stale"])
        self.check("stale source", "source used", True, e["sources"][0]["used"])
        self.check("stale source", "estimate stale", True, e["stale"])


class CurrencyTests(ValueCase):
    def test_euro_observation_keeps_its_original(self):
        # 10.00 EUR at 1.08 USD per EUR (rate of 2026-12-05) = $10.80. The estimate uses 1080 and shows
        # the original amount, the rate and the rate's date.
        original = {"amount_cents": 1000, "currency": "EUR", "fx_rate": 1.08, "fx_date": "2026-12-05"}
        e = estimate([obs(1080, 1, original=original)], RAW, TODAY)
        self.check("currency", "value_cents", 1080, e["value_cents"])
        self.check("currency", "original", original, e["sources"][0]["original"])
        self.check("currency", "usd_cents in sources", 1080, e["sources"][0]["usd_cents"])

    def test_usd_observation_has_no_original(self):
        e = estimate([obs(1080)], RAW, TODAY)
        self.check("currency, USD", "original", None, e["sources"][0]["original"])


class DeterminismTests(ValueCase):
    def test_same_input_twice_gives_identical_output(self):
        rows = [obs(1000, 2), obs(1050, 9, "market", "tcgcsv"), obs(950, 30, "asking", "tcgcsv"),
                obs(1020, 2, condition="LP"), obs(10000, 2), obs(700, 3, edition="Unlimited"),
                obs(60000, 3, grader="PSA", grade="10")]
        before = copy.deepcopy(rows)
        first = json.dumps(estimate(rows, dict(RAW, condition="LP"), TODAY), sort_keys=True)
        second = json.dumps(estimate(copy.deepcopy(rows), dict(RAW, condition="LP"), TODAY), sort_keys=True)
        self.check("determinism", "identical output", first, second)
        self.check("determinism", "input not changed", before, rows)

    def test_every_observation_appears_in_sources(self):
        rows = [obs(1000), obs(0), obs(500, edition="Unlimited"), obs(900, 300),
                obs(5000, grader="BGS", grade="9.5"), obs(1000, language="JP")]
        e = estimate(rows, RAW, TODAY)
        self.check("sources", "one source per observation", len(rows), len(e["sources"]))
        self.check("sources", "amounts in order", [r["usd_cents"] for r in rows],
                   [s["usd_cents"] for s in e["sources"]])
        self.check("sources", "unused rows all say why", True,
                   all(s["used"] or s["why_not"] for s in e["sources"]))
        self.check("sources", "every source has a label", True, all(s["label"] for s in e["sources"]))


if __name__ == "__main__":
    import unittest
    unittest.main()
