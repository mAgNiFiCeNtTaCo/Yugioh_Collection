"""What the scanner needs from the database: which card a picture belongs to, a card's printings and set
codes, every set code there is. Standard library only.
"""
from __future__ import annotations

import json
import threading

from . import names, printcode

NEW_LAYOUT_FROM = "2014-08-01"       # Series 9: the edition text moved to the bottom of the card

_book_lock = threading.Lock()
_books: dict[str, tuple[tuple, printcode.CodeBook]] = {}
_name_books: dict[tuple, tuple] = {}


class Ref:
    """Database lookups for one scan. decide() only uses these methods, so tests can pass a fake."""

    def __init__(self, conn):
        self.conn = conn
        self._printings: dict[int, list[dict]] = {}

    # -- pictures and cards
    def cards_for_images(self, image_ids) -> dict[int, dict]:
        ids = [int(i) for i in image_ids]
        if not ids:
            return {}
        marks = ",".join("?" * len(ids))
        rows = self.conn.execute(
            f"SELECT a.image_id, c.card_id, c.name, c.frame, c.is_pendulum, c.kind FROM artworks a "
            f"JOIN cards c ON c.card_id = a.card_id WHERE a.image_id IN ({marks})", ids).fetchall()
        return {r["image_id"]: dict(r) for r in rows}

    def card(self, card_id) -> dict | None:
        r = self.conn.execute("SELECT card_id, name, frame, is_pendulum, kind FROM cards WHERE card_id = ?",
                              (card_id,)).fetchone()
        return dict(r) if r else None

    def card_name(self, card_id) -> str:
        c = self.card(card_id)
        return c["name"] if c else ""

    def artworks_of(self, card_id) -> list[int]:
        """A card's own pictures. The first is the card's first artwork everywhere in the app (the picture
        that carries the card's own number, then the lowest id)."""
        rows = self.conn.execute("SELECT image_id FROM artworks WHERE card_id = ? ORDER BY (image_id <> ?), image_id",
                                 (card_id, card_id)).fetchall()
        return [r["image_id"] for r in rows]

    def image_of(self, card_id) -> int | None:
        arts = self.artworks_of(card_id)
        return arts[0] if arts else None

    def card_of_passcode(self, digits: str) -> int | None:
        try:
            n = int(digits)
        except (TypeError, ValueError):
            return None
        r = self.conn.execute("SELECT card_id FROM artworks WHERE image_id = ?", (n,)).fetchone()
        if r:
            return r["card_id"]
        r = self.conn.execute("SELECT card_id FROM cards WHERE card_id = ?", (n,)).fetchone()
        return r["card_id"] if r else None

    def has_cards(self) -> bool:
        return self.conn.execute("SELECT 1 FROM artworks LIMIT 1").fetchone() is not None

    # -- printings
    def printings(self, card_id) -> list[dict]:
        """A card's printings, newest set first: [{printing_id, set_code, rarity, tcg_date}]."""
        if card_id not in self._printings:
            rows = self.conn.execute(
                "SELECT p.printing_id, p.set_code, p.rarity, s.tcg_date FROM printings p "
                "LEFT JOIN sets s ON s.set_name = p.set_name WHERE p.card_id = ? "
                "ORDER BY COALESCE(s.tcg_date, '') DESC, p.set_code, p.printing_id", (card_id,)).fetchall()
            self._printings[card_id] = [dict(r) for r in rows]
        return self._printings[card_id]

    def codes_of(self, card_id) -> list[str]:
        seen, out = set(), []
        for p in self.printings(card_id):
            if p["set_code"] not in seen:
                seen.add(p["set_code"])
                out.append(p["set_code"])
        return out

    def codebook(self) -> printcode.CodeBook:
        """Every set code, cached until the printings table changes."""
        row = self.conn.execute("SELECT COUNT(*) AS n, COALESCE(MAX(printing_id), 0) AS m FROM printings").fetchone()
        db_file = self.conn.execute("PRAGMA database_list").fetchone()[2] or f"memory-{id(self.conn)}"
        stamp = (row["n"], row["m"])
        with _book_lock:
            cached = _books.get(db_file)
            if cached and cached[0] == stamp:
                return cached[1]
        book = printcode.CodeBook((r["set_code"], r["card_id"]) for r in
                                  self.conn.execute("SELECT set_code, card_id FROM printings"))
        with _book_lock:
            _books[db_file] = (stamp, book)
        return book

    def _stamped(self, kind: str, build):
        """One book per database file, built again when the cards table changes."""
        row = self.conn.execute("SELECT COUNT(*) AS n, COALESCE(MAX(card_id), 0) AS m FROM cards").fetchone()
        db_file = self.conn.execute("PRAGMA database_list").fetchone()[2] or f"memory-{id(self.conn)}"
        key, stamp = (kind, db_file), (row["n"], row["m"])
        with _book_lock:
            cached = _name_books.get(key)
            if cached and cached[0] == stamp:
                return cached[1]
        book = build()
        with _book_lock:
            _name_books[key] = (stamp, book)
        return book

    def namebook(self) -> names.NameBook:
        """Every card name, cached until the cards table changes."""
        return self._stamped("names", lambda: names.NameBook(
            (r["card_id"], r["name"]) for r in self.conn.execute("SELECT card_id, name FROM cards")))

    def textbook(self) -> names.TextBook:
        """Every card's printed text, cached until the cards table changes."""
        return self._stamped("texts", lambda: names.TextBook(
            (r["card_id"], r["card_text"]) for r in self.conn.execute("SELECT card_id, card_text FROM cards")))

    # -- settings
    def setting(self, key: str, default=None):
        try:
            r = self.conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return json.loads(r["value"]) if r else default
        except Exception:
            return default
