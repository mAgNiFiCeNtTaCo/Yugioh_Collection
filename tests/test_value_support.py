"""Shared helpers for the B3 value tests (no tests in this file). Made-up cards only, in-memory database.

Every checked number goes through ValueCase.check(case, what, expected, actual): it asserts, and when the
environment variable YGOCOL_VALUE_CASES names a file it also appends one line per check to it, so the
station report can list every case with its expected and actual value.
"""
import json
import os
import unittest

from ygocol import db

TODAY = "2026-12-08"
NOW = "2026-12-08T18:00:00Z"


def day(offset):
    """TODAY plus offset days, e.g. day(-7) = '2026-12-01'."""
    from datetime import date, timedelta
    return (date.fromisoformat(TODAY) + timedelta(days=offset)).isoformat()


class ValueCase(unittest.TestCase):
    maxDiff = None

    def check(self, case, what, expected, actual):
        path = os.environ.get("YGOCOL_VALUE_CASES")
        if path:
            with open(path, "a", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps({"test": self.id().split(".", 1)[-1], "case": case, "what": what,
                                     "expected": expected, "actual": actual,
                                     "ok": expected == actual}, default=str) + "\n")
        self.assertEqual(expected, actual, f"{case}: {what}")


def new_db():
    return db.connect(":memory:")


def add_card(conn, card_id, name):
    conn.execute("INSERT INTO cards (card_id, name, kind, updated_at) VALUES (?,?,?,?)",
                 (card_id, name, "Monster", NOW))
    return card_id


def add_printing(conn, card_id, set_code, rarity="Ultra Rare", product_id=None):
    cur = conn.execute("INSERT INTO printings (card_id, set_code, set_name, rarity, source, tcg_product_id)"
                       " VALUES (?,?,?,?,?,?)", (card_id, set_code, "Test Set", rarity, "manual", product_id))
    return cur.lastrowid


def add_price(conn, product_id, edition, first_seen, last_seen, market, low=None):
    conn.execute("INSERT INTO tcg_prices (product_id, edition, first_seen, last_seen, market_cents, low_cents)"
                 " VALUES (?,?,?,?,?,?)", (product_id, edition, first_seen, last_seen, market, low))


def add_item(conn, **fields):
    row = {"edition": "1st Edition", "language": "EN", "condition": "NM", "quantity": 1,
           "status": "owned", "created_at": NOW, "updated_at": NOW}
    row.update(fields)
    keys = list(row)
    cur = conn.execute(f"INSERT INTO items ({', '.join(keys)}) VALUES ({', '.join('?' * len(keys))})",
                       [row[k] for k in keys])
    return cur.lastrowid


def add_obs(conn, **fields):
    row = {"source": "manual", "kind": "sold", "currency": "USD", "observed_on": TODAY, "fetched_at": NOW}
    row.update(fields)
    row.setdefault("amount_cents", row.get("usd_cents"))
    keys = list(row)
    cur = conn.execute(f"INSERT INTO price_obs ({', '.join(keys)}) VALUES ({', '.join('?' * len(keys))})",
                       [row[k] for k in keys])
    return cur.lastrowid


def simple_card(conn, n, market, edition="1st Edition", low=None, last_seen=TODAY, first_seen=None,
                **item_fields):
    """One made-up card with one printing, one TCGplayer price row and one owned item. -> item_id"""
    add_card(conn, n, f"Test Monster {n}")
    printing_id = add_printing(conn, n, f"TEST-EN{n:03d}", product_id=9000 + n)
    if market is not None or low is not None:
        add_price(conn, 9000 + n, edition, first_seen or last_seen, last_seen, market, low)
    return add_item(conn, printing_id=printing_id, edition=edition, **item_fields)
