"""Money rules every part of the app shares. Stdlib only, no other module of the app is imported.

1. Reading typed money: parse(text) -> whole cents, None for an empty cell, MoneyError (plain words) for
   anything the app would have to guess at. The page's reader in web/js/dom.js follows the same rules.

       12.50   12   .5   $1,234.50   1,234      US spelling
       12,50   1.234,50                         decimal comma, only with exactly two digits after it
       12,5    1.234   1e3   -5   12.505        refused, with the reason

2. Collection totals: owned_totals() and sold_totals() are the ONE place value, cost, gain and profit are
   added up. The Collection screen, the Value screen and the sold history all call them, so they cannot
   disagree.

       - A cost that was not entered is unknown, never 0. Totals say how many cards have no cost.
       - A gain is only worked out for cards that have both a price and a cost.
       - A card with no price is never counted as worth 0, and a card with only an asking price has no
         value: it is counted under its own heading.

The SQL pieces use the alias i for items and ic for item_current.
"""
from __future__ import annotations

import re
from decimal import Decimal

MAX_CENTS = 100_000_000_00            # $100,000,000: anything above is a typing slip


class MoneyError(ValueError):
    """Typed money the app will not guess at. str() is a sentence part that starts with the text in quotes,
    e.g. '"12,5" could mean 12.50 or 125.00, and the app will not guess. Type it like 12.50.' so a caller
    can put the field's name in front ("The paid amount " + str(error))."""


_PLAIN = re.compile(r"\d+(?:\.\d{1,2})?|\.\d{1,2}")
_US_GROUPED = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?")
_COMMA_DECIMAL = re.compile(r"\d+,\d{2}")
_EU_GROUPED = re.compile(r"\d{1,3}(?:\.\d{3})+,\d{2}")


def _show(cents) -> str:
    return "%s.%02d" % (format(cents // 100, ","), cents % 100)


def parse(text, max_cents=MAX_CENTS):
    """Typed dollars -> whole cents. '' (or only a $ sign) -> None. Raises MoneyError."""
    raw = str(text if text is not None else "").strip()
    shown = '"%s"' % raw[:40]
    t = raw.replace(" ", "").replace(" ", "")
    negative = t.startswith(("-", "(")) or t.startswith("$-") or t.endswith("-")
    t = t.lstrip("-(").rstrip(")-")
    if t.startswith("$"):
        t = t[1:]
    elif t.endswith("$"):
        t = t[:-1]
    if not t:
        return None
    if _PLAIN.fullmatch(t):
        number = t
    elif _US_GROUPED.fullmatch(t):
        number = t.replace(",", "")
    elif _COMMA_DECIMAL.fullmatch(t):
        number = t.replace(",", ".")
    elif _EU_GROUPED.fullmatch(t):
        number = t.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(?:\.\d{3})+", t):
        whole = int(t.replace(".", "")) * 100
        raise MoneyError("%s could mean %s or a number with three digits after the point, and the app will "
                         "not guess. Type it like %s." % (shown, _show(whole), _show(whole).replace(",", "")))
    elif re.fullmatch(r"\d+,\d", t):
        head, tail = t.split(",")
        raise MoneyError("%s could mean %s or %s, and the app will not guess. Type it like %s."
                         % (shown, _show(int(head) * 100 + int(tail) * 10), _show(int(head + tail) * 100),
                            _show(int(head) * 100 + int(tail) * 10).replace(",", "")))
    elif re.fullmatch(r"\d+\.\d{3,}", t):
        raise MoneyError("%s has more than two digits after the point. Type it like 12.50." % shown)
    else:
        raise MoneyError("%s is not an amount of money. Type it like 12.50." % shown)
    if negative:
        raise MoneyError("%s is negative. An amount cannot be negative." % shown)
    cents = int(Decimal(number) * 100)
    if cents > max_cents:
        raise MoneyError("%s is too large. Check the number." % shown)
    return cents


# ------------------------------------------------------------------------------------------------ totals

COST_SQL = ("(COALESCE(i.paid_total_cents, 0) + COALESCE(i.grading_fee_cents, 0) + "
            "COALESCE(i.grading_ship_cents, 0) + COALESCE(i.insurance_cents, 0))")
COST_KNOWN_SQL = "(i.paid_total_cents IS NOT NULL)"
# what the newest estimate says beyond the number (item_current.detail_json is the whole Estimate)
STALE_SQL = "COALESCE(json_extract(ic.detail_json, '$.stale'), 0)"
PRICE_ON_SQL = "json_extract(ic.detail_json, '$.price_on')"
ASKING_SQL = "json_extract(ic.detail_json, '$.asking.cents')"
# the value is a projection from similar sales (projection.py), not a price of the card itself
PROJECTED_SQL = "(json_extract(ic.detail_json, '$.projected.cents') IS NOT NULL)"
# gain or profit of one row; NULL when it cannot be worked out (no cost entered, no price, no sale amount)
GAIN_SQL = ("(CASE WHEN i.paid_total_cents IS NULL THEN NULL "
            "WHEN i.status = 'sold' THEN i.sold_total_cents - COALESCE(i.sold_fees_cents, 0) - " + COST_SQL + " "
            "WHEN i.status = 'owned' THEN ic.est_cents * i.quantity - " + COST_SQL + " END)")
OWNED_FROM = "FROM items i LEFT JOIN item_current ic ON ic.item_id = i.item_id"

_OWNED = (
    "COUNT(i.item_id) AS rows, COALESCE(SUM(i.quantity), 0) AS cards, "
    "COALESCE(SUM(CASE WHEN ic.est_cents IS NOT NULL THEN i.quantity ELSE 0 END), 0) AS priced, "
    "SUM(ic.est_cents * i.quantity) AS value_cents, "
    "COALESCE(SUM(CASE WHEN " + COST_KNOWN_SQL + " THEN " + COST_SQL + " ELSE 0 END), 0) AS cost_cents, "
    "COALESCE(SUM(CASE WHEN " + COST_KNOWN_SQL + " THEN i.quantity ELSE 0 END), 0) AS cost_known_cards, "
    "COALESCE(SUM(CASE WHEN ic.est_cents IS NOT NULL AND " + COST_KNOWN_SQL + " THEN i.quantity ELSE 0 END), 0) "
    "AS gain_cards, "
    "COALESCE(SUM(CASE WHEN ic.est_cents IS NOT NULL AND " + COST_KNOWN_SQL + " THEN ic.est_cents * i.quantity "
    "ELSE 0 END), 0) AS gain_value_cents, "
    "COALESCE(SUM(CASE WHEN ic.est_cents IS NOT NULL AND " + COST_KNOWN_SQL + " THEN " + COST_SQL + " ELSE 0 END), 0) "
    "AS gain_cost_cents, "
    "COALESCE(SUM(CASE WHEN ic.est_cents IS NULL AND " + ASKING_SQL + " IS NOT NULL THEN i.quantity ELSE 0 END), 0) "
    "AS asking_only_cards, "
    "COALESCE(SUM(CASE WHEN ic.est_cents IS NOT NULL AND " + PROJECTED_SQL + " THEN i.quantity ELSE 0 END), 0) "
    "AS projected_cards, "
    "COALESCE(SUM(CASE WHEN ic.est_cents IS NOT NULL AND " + PROJECTED_SQL + " THEN ic.est_cents * i.quantity "
    "ELSE 0 END), 0) AS projected_cents, "
    "COALESCE(SUM(CASE WHEN ic.est_cents IS NOT NULL AND " + STALE_SQL + " THEN i.quantity ELSE 0 END), 0) "
    "AS stale_cards, "
    "MAX(CASE WHEN ic.est_cents IS NOT NULL THEN " + PRICE_ON_SQL + " END) AS price_on, "
    "MIN(CASE WHEN ic.est_cents IS NOT NULL THEN " + PRICE_ON_SQL + " END) AS oldest_price_on, "
    "MAX(ic.as_of) AS as_of")


def _owned_view(row) -> dict:
    t = dict(row)
    t.pop("grp", None)
    t["unpriced"] = t["cards"] - t["priced"]
    t["cost_unknown_cards"] = t["cards"] - t.pop("cost_known_cards")
    if not t["priced"]:
        t["value_cents"] = None
    t["gain_cents"] = (t["gain_value_cents"] - t["gain_cost_cents"]) if t["gain_cards"] else None
    return t


def owned_totals(conn, source=None, params=(), group=None):
    """Value, cost and gain of owned rows.

    source: 'FROM items i LEFT JOIN item_current ic ... WHERE ...' (default: every owned row).
    group: an SQL expression to split by; the answer is then {group value: totals}.

    -> {"rows", "cards", "priced", "unpriced", "value_cents" (None when nothing is priced), "cost_cents" (of
    the cards that have a cost entered), "cost_unknown_cards", "gain_cents" (value minus cost over the cards
    that have BOTH a price and a cost; None when there is no such card), "gain_cards", "gain_value_cents",
    "gain_cost_cents", "asking_only_cards" (no value, only an asking price; part of unpriced), "projected_cards"
    and "projected_cents" (priced by a projection from similar sales; part of priced and value_cents), "stale_cards"
    (priced from old data), "price_on" (newest price date), "oldest_price_on", "as_of"}"""
    source = source or (OWNED_FROM + " WHERE i.status = 'owned'")
    if group is None:
        return _owned_view(conn.execute("SELECT " + _OWNED + " " + source, list(params)).fetchone())
    rows = conn.execute("SELECT " + group + " AS grp, " + _OWNED + " " + source + " GROUP BY " + group,
                        list(params)).fetchall()
    return {r["grp"]: _owned_view(r) for r in rows}


def _listed_sql(kind: str) -> str:
    """TCGplayer's own number of one kind ('market' or 'asking') inside a row's newest estimate."""
    return ("(SELECT json_extract(s.value, '$.usd_cents') FROM json_each(ic.detail_json, '$.sources') s "
            "WHERE json_extract(s.value, '$.source') = 'tcgcsv' AND json_extract(s.value, '$.kind') = '" + kind + "' "
            "AND json_extract(s.value, '$.usd_cents') > 0 LIMIT 1)")


# TCGplayer's lowest asking price for a row's exact product and edition (Near Mint), and the day it was seen.
# Shown under the card's price; it is never the card's value.
LISTED_ASKING_SQL = _listed_sql("asking")
LISTED_ASKING_ON_SQL = ("(SELECT json_extract(s.value, '$.observed_on') FROM json_each(ic.detail_json, '$.sources') s "
                        "WHERE json_extract(s.value, '$.source') = 'tcgcsv' AND json_extract(s.value, '$.kind') = 'asking' "
                        "AND json_extract(s.value, '$.usd_cents') > 0 LIMIT 1)")


def listed_totals(conn, where: str = "", params=()) -> dict:
    """TCGplayer's market price and lowest asking price added up over the owned, ungraded rows, each as
    TCGplayer lists it for the row's exact product and edition (Near Mint, not adjusted for the card's
    condition). These are two plain sums shown beside the collection value; neither is the value.

    where: extra SQL after "i.status = 'owned'" (for example " AND i.list_id = ?").
    -> {"market_total_cents" (None when no card has one), "market_cards", "asking_total_cents" (None when no
    card has one), "asking_cards", "listed_cards" (owned, ungraded cards looked at)}"""
    row = conn.execute(
        "SELECT SUM(m * q) AS market_total, COALESCE(SUM(CASE WHEN m IS NOT NULL THEN q ELSE 0 END), 0) AS market_cards, "
        "SUM(a * q) AS asking_total, COALESCE(SUM(CASE WHEN a IS NOT NULL THEN q ELSE 0 END), 0) AS asking_cards, "
        "COALESCE(SUM(q), 0) AS cards FROM (SELECT i.quantity AS q, " + _listed_sql("market") + " AS m, "
        + _listed_sql("asking") + " AS a " + OWNED_FROM + " WHERE i.status = 'owned' AND i.is_graded = 0" + where + ")",
        list(params)).fetchone()
    return {"market_total_cents": row["market_total"] if row["market_cards"] else None,
            "market_cards": row["market_cards"],
            "asking_total_cents": row["asking_total"] if row["asking_cards"] else None,
            "asking_cards": row["asking_cards"], "listed_cards": row["cards"]}


_HAS_AMOUNT = "(i.sold_total_cents IS NOT NULL)"
_PROFIT_OK = "(" + _HAS_AMOUNT + " AND " + COST_KNOWN_SQL + ")"
_SOLD = (
    "COUNT(i.item_id) AS rows, COALESCE(SUM(i.quantity), 0) AS cards, "
    "COALESCE(SUM(i.sold_total_cents), 0) AS sold_cents, "
    "COALESCE(SUM(CASE WHEN " + _HAS_AMOUNT + " THEN COALESCE(i.sold_fees_cents, 0) ELSE 0 END), 0) AS fees_cents, "
    "COALESCE(SUM(CASE WHEN " + COST_KNOWN_SQL + " THEN " + COST_SQL + " ELSE 0 END), 0) AS cost_cents, "
    "COALESCE(SUM(CASE WHEN " + COST_KNOWN_SQL + " THEN 0 ELSE i.quantity END), 0) AS cost_unknown_cards, "
    "COALESCE(SUM(CASE WHEN " + _HAS_AMOUNT + " THEN 0 ELSE 1 END), 0) AS no_amount, "
    "COALESCE(SUM(CASE WHEN " + _PROFIT_OK + " THEN i.quantity ELSE 0 END), 0) AS profit_cards, "
    "COALESCE(SUM(CASE WHEN " + _PROFIT_OK + " THEN i.sold_total_cents - COALESCE(i.sold_fees_cents, 0) - "
    + COST_SQL + " ELSE 0 END), 0) AS profit_sum")


def _sold_view(row) -> dict:
    t = dict(row)
    t.pop("grp", None)
    t["profit_cents"] = t.pop("profit_sum") if t["profit_cards"] else None
    t.pop("profit_sum", None)
    return t


def sold_totals(conn, source=None, params=(), group=None):
    """Sold rows added up.

    -> {"rows", "cards", "sold_cents", "fees_cents", "cost_cents" (of the cards that have a cost entered),
    "cost_unknown_cards", "no_amount" (rows with no sale amount), "profit_cents" (sold minus fees minus cost
    over the cards that have a cost; None when there is no such card), "profit_cards"}"""
    source = source or "FROM items i WHERE i.status = 'sold'"
    if group is None:
        return _sold_view(conn.execute("SELECT " + _SOLD + " " + source, list(params)).fetchone())
    rows = conn.execute("SELECT " + group + " AS grp, " + _SOLD + " " + source + " GROUP BY " + group,
                        list(params)).fetchall()
    return {r["grp"]: _sold_view(r) for r in rows}
