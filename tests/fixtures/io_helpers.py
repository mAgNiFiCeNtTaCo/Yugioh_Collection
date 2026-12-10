"""Shared set-up for tests/test_io_*.py: a temp data folder with a handful of made-up cards.

Nothing here is real card data: names, set codes and ids are invented for the tests.
"""
from __future__ import annotations

import csv
import io
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ["YGOCOL_NO_AUTO_BACKUP"] = "1"          # no background backup thread in tests

from ygocol import db, paths  # noqa: E402

try:
    from ygocol import collection  # noqa: E402,F401
    HAVE_COLLECTION = True
except ImportError:
    HAVE_COLLECTION = False

NOW = "2026-12-01T10:00:00Z"

# card_id, name
CARDS = [(1001, "Io Test Dragon"), (1002, "=Formula Wizard"), (1003, "Shared Code Alpha"),
         (1004, "Shared Code Beta"), (1005, "Lonely Print"), (1006, "Raw Rarity Knight"),
         (1007, "Odd Code Fairy")]
ARTWORKS = [(1001, 1001), (900500, 1001), (1002, 1002), (1003, 1003), (1004, 1004), (1005, 1005),
            (1006, 1006), (1007, 1007)]           # 900500: an alternate art far from the main id
# printing_id, card_id, set_code, set_name, rarity, rarity_raw, source, tcg_product_id
PRINTINGS = [
    (1, 1001, "IOT-EN001", "Io Test Set", "Common", "Common", "ygoprodeck", 5001),
    (2, 1001, "IOT-EN001", "Io Test Set", "Secret Rare", "Secret Rare", "ygoprodeck", 5002),
    (3, 1002, "IOT-EN002", "Io Test Set", "Ultra Rare", "Ultra Rare", "ygoprodeck", 5003),
    (4, 1003, "IOT-EN003", "Io Test Set", "Common", "Common", "ygoprodeck", None),
    (5, 1004, "IOT-EN003", "Io Test Set", "Common", "Common", "ygoprodeck", None),
    (6, 1005, "IO2-EN010", "Second Io Set", "Rare", "Rare", "ygoprodeck", 5006),
    (7, 1006, "RAIO-EN001", "Io Rarity Box", "Prismatic Ultimate Rare", "Ultimate Rare", "ygoprodeck", 5007),
    (8, 1007, "IOT-ENS10", "Io Test Set", "Super Rare", "Super Rare", "ygoprodeck", 5008),
    (9, 1001, "IO2-EN001", "Second Io Set", "Ultra Rare", "Ultra Rare", "ygoprodeck", None),
]


def seed(conn) -> None:
    with db.tx(conn):
        for card_id, name in CARDS:
            conn.execute("INSERT INTO cards (card_id, name, type, kind, frame, updated_at) "
                         "VALUES (?, ?, 'Effect Monster', 'Monster', 'effect', ?)", (card_id, name, NOW))
        conn.executemany("INSERT INTO artworks (image_id, card_id) VALUES (?, ?)", ARTWORKS)
        conn.execute("INSERT INTO sets (set_name, set_prefix, tcg_date) VALUES ('Io Test Set', 'IOT', '2026-01-10')")
        conn.execute("INSERT INTO sets (set_name, set_prefix, tcg_date) VALUES ('Second Io Set', 'IO2', '2026-06-10')")
        for p in PRINTINGS:
            conn.execute("INSERT INTO printings (printing_id, card_id, set_code, set_name, rarity, rarity_raw, "
                         "region, source, tcg_product_id) VALUES (?, ?, ?, ?, ?, ?, 'EN', ?, ?)", p)
            if p[7] is not None:
                name = dict(CARDS)[p[1]]
                conn.execute("INSERT INTO tcg_products (product_id, group_id, group_name, name, number, "
                             "rarity_raw, rarity, printing_id) VALUES (?, 1, ?, ?, ?, ?, ?, ?)",
                             (p[7], p[3] + " (TCG)", name + " (TCG)", p[2], p[5], p[4], p[0]))


def list_id(conn, name) -> int:
    return conn.execute("SELECT list_id FROM lists WHERE name = ?", (name,)).fetchone()[0]


def add_row(conn, printing_id=None, value=None, **fields) -> int:
    """Insert an items row directly (exports and backups do not need the collection module)."""
    row = {"printing_id": printing_id, "manual_id": None, "edition": "1st Edition", "language": "EN",
           "condition": "NM", "quantity": 1, "status": "owned", "created_at": NOW, "updated_at": NOW}
    row.update(fields)
    cols = list(row)
    item_id = conn.execute("INSERT INTO items (%s) VALUES (%s)" % (", ".join(cols), ", ".join("?" * len(cols))),
                           [row[c] for c in cols]).lastrowid
    if value is not None:
        conn.execute("INSERT INTO item_current (item_id, est_cents, low_cents, high_cents, confidence, basis, "
                     "as_of) VALUES (?, ?, ?, ?, 'medium', 'TCGplayer market', '2026-11-30')",
                     (item_id, value, int(value * 0.9), int(value * 1.1)))
    return item_id


def read_csv(data: bytes):
    """-> (header, rows as dicts). Checks the BOM and the CRLF row ends on the way."""
    assert data[:3] == b"\xef\xbb\xbf", "no BOM"
    text = data[3:].decode("utf-8")
    assert text.endswith("\r\n"), "rows must end with CRLF"
    rows = list(csv.reader(io.StringIO(text, newline="")))
    header = rows[0]
    return header, [dict(zip(header, r)) for r in rows[1:]]


def count_all(conn) -> dict:
    return {t: conn.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0]
            for t in ("items", "change_log", "manual_cards", "lists", "item_current")}


def ctx(conn, query=None, body=b"", json=None):
    return SimpleNamespace(conn=conn, params={}, query=query or {}, json=json, body=body, headers={}, via="pc")


class IoCase(unittest.TestCase):
    """A fresh temp data folder and a seeded database per test."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ygocol-io-")
        paths.set_data_dir(self.tmp)
        self.conn = db.connect()
        seed(self.conn)

    def tearDown(self):
        self.conn.close()
        paths.set_data_dir(None)
        shutil.rmtree(self.tmp, ignore_errors=True)
