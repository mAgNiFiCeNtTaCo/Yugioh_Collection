"""The owner's own Whatnot sales as sold prices. Stdlib only.

Reads the WhatnotAnalytics database READ ONLY (sqlite 'mode=ro'), and only that one file. Off unless the
setting whatnot_sales_enabled is on (the route checks it). Nothing is stored until the owner confirms a line:

    whatnot_sales.candidates(conn)            sold lines that look like one single card, each with a
                                              suggested printing (set code in the title, else card name)
    whatnot_sales.confirm(conn, rows)         the confirmed ones become price_obs rows (source whatnot_own)

Lots, playsets, bundles, packs, boxes and anything with a quantity word are dropped before they can reach
an estimate. Price and date always come from the sales database, never from the page.
"""
from __future__ import annotations

import os
import re
import sqlite3
import urllib.parse
from pathlib import Path

from .. import db, rarity
from ..tcgcsv import fold_name
from . import status

SOURCE = "whatnot_own"
LABEL = "Your Whatnot sale"
EDITIONS = ("1st Edition", "Unlimited", "Limited")
CONDITIONS = ("NM", "LP", "MP", "HP", "DMG")
LANGUAGES = ("EN", "JP", "AE", "FR", "DE", "IT", "PT", "SP", "KR")


class SourceError(Exception):
    """The sales database could not be used. Plain words for the owner."""


def default_path() -> Path:
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local) / "WhatnotAnalytics" / "data" / "analytics.db"


# Words that mean "not one single card". Checked on the lower-case title.
_NOT_A_SINGLE = [
    (re.compile(r"\bx\s?\d+\b|\b\d+\s?x\b|\b\d+\s?(?:cards|copies|ct|count|pcs|pc)\b"), "more than one card"),
    # "Dark Magician (3)", "pair of", "duo", "trio", "both", "A + B". Not "&": Ash Blossom & Joyous Spring
    # is one card. A number in front ("3 Dark Magician") is checked apart, against the card's name.
    (re.compile(r"\(\s*(?:[2-9]|[1-9]\d)\s*\)|\bpairs?\b|\bduo\b|\btrio\b|\bboth\b"
                r"|\ball (?:three|four|five|3|4|5)\b|\s\+\s|\band more\b"),
     "more than one card"),
    (re.compile(r"\bfull sets?\b|\bcomplete sets?\b|\bwhole set\b|\bmaster set\b"), "a full set"),
    (re.compile(r"\blots?\b|\blot of\b|\bset of\b|\bbulk\b|\bcollection\b"), "a lot"),
    (re.compile(r"\bplay\s?sets?\b"), "a playset"),
    (re.compile(r"\bbundles?\b|\bcombo\b"), "a bundle"),
    (re.compile(r"\bre-?packs?\b|\bmystery\b|\brandom\b|\bgrab bag\b|\bchase\b"), "a repack or mystery item"),
    (re.compile(r"\bpacks?\b|\bboosters?\b|\bblisters?\b"), "a pack"),
    (re.compile(r"\bbox(?:es)?\b|\bcase\b|\bdisplay\b|\btins?\b|\bsealed\b|\bstructure decks?\b|\bstarter decks?\b"),
     "a box or sealed product"),
    (re.compile(r"\bbreaks?\b|\bspots?\b|\brip\b|\bpulls?\b|\bgiveaway\b|\bgivvy\b"), "a break or giveaway"),
]

_CODE = re.compile(r"\b([A-Z0-9]{2,5})-([A-Z]{0,4})([0-9OI]{1,4}[A-Z0-9]{0,2})\b")
_GRADED = re.compile(r"\b(PSA|BGS|CGC|SGC)\s*-?\s*(10|[1-9](?:\.5)?)\b", re.I)
_RARITY_SHORT = {"qcsr": "Quarter Century Secret Rare", "qcr": "Quarter Century Secret Rare",
                 "quarter century": "Quarter Century Secret Rare", "starlight": "Starlight Rare",
                 "ghost": "Ghost Rare", "ultimate": "Ultimate Rare", "utr": "Ultimate Rare",
                 "collector": "Collector's Rare", "collectors": "Collector's Rare",
                 "platinum secret": "Platinum Secret Rare", "prismatic secret": "Prismatic Secret Rare",
                 "secret": "Secret Rare", "scr": "Secret Rare", "ultra": "Ultra Rare", "ur": "Ultra Rare",
                 "super": "Super Rare", "common": "Common"}


_LEADING_COUNT = re.compile(r"^\s*((?:[2-9]|[1-9]\d))\s+(?!of\b)[a-z]")


def leading_count(title, card_name=None) -> bool:
    """Does the title start with a count ("3 Dark Magician")? Not when the card's own name starts with that
    number ("7 Colored Fish"). card_name None: the card is not known, so any number in front counts."""
    m = _LEADING_COUNT.match(str(title or "").lower())
    if not m:
        return False
    return not (card_name and fold_name(card_name).split()[:1] == [m.group(1)])


def not_a_single(title, card_name=None, leading=True) -> str | None:
    """Why a sold line is not one single card, or None when it may be one. card_name: the card the line
    was matched to, when known. leading=False leaves the number-in-front check to the caller."""
    low = str(title or "").lower()
    for pattern, why in _NOT_A_SINGLE:
        if pattern.search(low):
            return why
    if leading and leading_count(title, card_name):
        return "more than one card"
    codes = {m.group(0) for m in _CODE.finditer(str(title or "").upper()) if re.search(r"\d", m.group(3))}
    if len(codes) > 1:
        return "more than one card (two set codes in the title)"
    return None


def read_details(title) -> dict:
    """Edition, condition and grading words in a title. Anything not said stays None."""
    text = str(title or "")
    low = text.lower()
    out = {"edition": None, "condition": None, "grader": None, "grade": None}
    if re.search(r"\b1st\b|\bfirst ed", low):
        out["edition"] = "1st Edition"
    elif re.search(r"\bunlimited\b|\bunl\b", low):
        out["edition"] = "Unlimited"
    elif re.search(r"\blimited ed", low):
        out["edition"] = "Limited"
    for code, pattern in (("NM", r"\bnm\b|\bnear mint\b|\bmint\b"), ("LP", r"\blp\b|\blightly played\b"),
                          ("MP", r"\bmp\b|\bmoderately played\b"), ("HP", r"\bhp\b|\bheavily played\b"),
                          ("DMG", r"\bdmg\b|\bdamaged\b")):
        if re.search(pattern, low):
            out["condition"] = code
            break
    m = _GRADED.search(text)
    if m:
        out["grader"], out["grade"] = m.group(1).upper(), m.group(2)
        out["condition"] = None
    return out


def read_sales(path=None) -> list:
    """Every sold line of the sales database, read only. Raises SourceError in plain words."""
    path = Path(path) if path is not None else default_path()
    if not path.is_file():
        raise SourceError("The Whatnot sales database was not found on this PC.")
    uri = "file:" + urllib.parse.quote(str(path).replace("\\", "/"), safe="/:") + "?mode=ro"
    try:
        src = sqlite3.connect(uri, uri=True, timeout=5)
    except sqlite3.Error:
        raise SourceError("The Whatnot sales database could not be opened.") from None
    try:
        src.execute("PRAGMA query_only = ON")
        rows = src.execute(
            "SELECT i.order_id, i.line_no, i.title, i.quantity, i.unit_price_cents, o.created_at, o.status, "
            "o.transaction_type FROM order_items i LEFT JOIN orders o ON o.order_id = i.order_id "
            "ORDER BY o.created_at DESC, i.order_id, i.line_no").fetchall()
    except sqlite3.Error:
        raise SourceError("The Whatnot sales database has a layout this app does not know. "
                          "Nothing was read.") from None
    finally:
        src.close()
    out = []
    for order_id, line_no, title, quantity, cents, created, state, kind in rows:
        out.append({"ext_key": "%s:%s" % (order_id, line_no), "title": str(title or "").strip(),
                    "quantity": quantity, "unit_price_cents": cents, "sold_on": str(created or "")[:10],
                    "status": str(state or "").lower(), "transaction_type": str(kind or "").lower()})
    return out


def skip_reason(sale, card_name=None, leading=True) -> str | None:
    if sale["transaction_type"] == "giveaway":
        return "a giveaway"
    if any(word in sale["status"] for word in ("cancel", "refund", "fail", "void")):
        return "cancelled or refunded"
    if not isinstance(sale["unit_price_cents"], int) or sale["unit_price_cents"] <= 0:
        return "no price"
    if sale["quantity"] not in (1, None):
        return "more than one card"
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", sale["sold_on"] or ""):
        return "no sale date"
    if not sale["title"]:
        return "no title"
    return not_a_single(sale["title"], card_name, leading)


class _Finder:
    """Finds a printing for a title: set code first, else the longest card name in the title."""

    def __init__(self, conn):
        self.conn = conn
        self.names = {}
        for card_id, name in conn.execute("SELECT card_id, name FROM cards"):
            folded = fold_name(name)
            if len(folded) >= 4:
                self.names[folded] = card_id if folded not in self.names else None
        self.max_words = max((len(n.split()) for n in self.names), default=1)

    def _printings(self, where, args):
        rows = self.conn.execute(
            "SELECT p.printing_id, p.card_id, c.name, p.set_code, p.set_name, p.rarity FROM printings p "
            "JOIN cards c ON c.card_id = p.card_id WHERE %s ORDER BY p.set_code, p.printing_id LIMIT 60" % where,
            args).fetchall()
        return [dict(r) for r in rows]

    def by_code(self, title):
        for m in _CODE.finditer(str(title).upper()):
            head, letters, tail = m.groups()
            for candidate in ("%s-%s%s" % (head, letters, tail),
                              "%s-%s%s" % (head, letters, tail.replace("O", "0").replace("I", "1"))):
                rows = self._printings("p.set_code = ?", (candidate,))
                if rows:
                    return rows
        return []

    def by_name(self, title):
        words = fold_name(title).split()
        for size in range(min(self.max_words, len(words)), 0, -1):
            for start in range(0, len(words) - size + 1):
                card_id = self.names.get(" ".join(words[start:start + size]))
                if card_id is not None:
                    return self._printings("p.card_id = ?", (card_id,))
        return []

    def suggest(self, title):
        """-> (suggestion or None, choices, how)."""
        rows, how = self.by_code(title), "set code in the title"
        if rows and len({r["card_id"] for r in rows}) > 1:
            words = fold_name(title)
            named = [r for r in rows if fold_name(r["name"]) in words]
            rows = named or rows
        if not rows:
            rows, how = self.by_name(title), "card name in the title"
        if not rows:
            return None, [], None
        pick = rows[0] if len(rows) == 1 else self._by_rarity(title, rows)
        return pick, rows[:12], how

    @staticmethod
    def _by_rarity(title, rows):
        low = " " + fold_name(title) + " "
        wanted = None
        for words, name in sorted(_RARITY_SHORT.items(), key=lambda kv: -len(kv[0])):
            if " %s " % words in low:
                wanted = name
                break
        if wanted is None:
            return None
        hits = [r for r in rows if r["rarity"] == wanted or r["rarity"] == rarity.canon(
            wanted, rarity.set_prefix_of(r["set_code"]))]
        return hits[0] if len(hits) == 1 else None


def candidates(conn, path=None) -> dict:
    """Sold lines that look like one single card and are not stored yet. Nothing is written."""
    sales = read_sales(path)
    stored = {r[0] for r in conn.execute("SELECT ext_key FROM price_obs WHERE source = ?", (SOURCE,))}
    finder = _Finder(conn)
    out, skipped, already = [], {}, 0
    for sale in sales:
        if sale["ext_key"] in stored:
            already += 1
            continue
        why = skip_reason(sale, leading=False)
        if why is None:
            pick, choices, how = finder.suggest(sale["title"])
            if not choices:
                why = "no card recognised in the title"
            elif leading_count(sale["title"], choices[0]["name"]):
                why = "more than one card"
        if why is not None:
            skipped[why] = skipped.get(why, 0) + 1
            continue
        entry = {"ext_key": sale["ext_key"], "title": sale["title"], "unit_price_cents": sale["unit_price_cents"],
                 "sold_on": sale["sold_on"], "suggestion": pick, "found_by": how, "choices": choices}
        entry.update(read_details(sale["title"]))
        out.append(entry)
    return {"candidates": out, "skipped": skipped, "already_confirmed": already, "lines_read": len(sales),
            "note": "Nothing is stored until you confirm a line."}


def confirm(conn, rows, path=None) -> dict:
    """Store the lines the owner confirmed. rows: [{"ext_key", "printing_id", "edition"?, "condition"?,
    "language"?, "grader"?, "grade"?}]. Price and date are read again from the sales database."""
    if not isinstance(rows, list) or not rows:
        raise SourceError("Pick at least one sale to confirm.")
    sales = {s["ext_key"]: s for s in read_sales(path)}
    added, refused, printing_ids = 0, [], set()
    now = db.now_iso()
    with db.tx(conn):
        for row in rows:
            if not isinstance(row, dict):
                continue
            key = str(row.get("ext_key") or "")
            sale = sales.get(key)
            why = None
            if sale is None:
                why = "That sale is not in the sales database."
            elif skip_reason(sale, leading=False):
                why = "That sale is %s, not one single card." % skip_reason(sale, leading=False)
            printing = None
            if why is None:
                try:
                    printing = conn.execute(
                        "SELECT p.printing_id, c.name FROM printings p JOIN cards c ON c.card_id = p.card_id "
                        "WHERE p.printing_id = ?", (int(row.get("printing_id")),)).fetchone()
                except (TypeError, ValueError):
                    printing = None
                if printing is None:
                    why = "Pick the exact printing for this sale first."
                elif leading_count(sale["title"], printing[1]):
                    why = "That sale is more than one card, not one single card."
            edition = row.get("edition") if row.get("edition") in EDITIONS else None
            condition = row.get("condition") if row.get("condition") in CONDITIONS else None
            language = row.get("language") if row.get("language") in LANGUAGES else None
            grader = row.get("grader") if row.get("grader") in ("PSA", "BGS", "CGC", "SGC", "Other") else None
            grade = str(row.get("grade"))[:6] if grader and row.get("grade") not in (None, "") else None
            if why is None and grader and not grade:
                why = "A graded sale needs its grade."
            if why is not None:
                refused.append({"ext_key": key, "message": why})
                continue
            cur = conn.execute(
                "INSERT OR IGNORE INTO price_obs (printing_id, edition, language, condition, grader, grade, source, "
                "kind, amount_cents, currency, usd_cents, observed_on, fetched_at, sample_n, label, note, ext_key) "
                "VALUES (?,?,?,?,?,?,?,'sold',?,'USD',?,?,?,1,?,?,?)",
                (printing[0], edition, language, None if grader else condition, grader, grade, SOURCE,
                 sale["unit_price_cents"], sale["unit_price_cents"], sale["sold_on"], now, LABEL,
                 sale["title"][:200], key))
            if cur.rowcount:
                added += 1
                printing_ids.add(printing[0])
            else:
                refused.append({"ext_key": key, "message": "That sale was already stored."})
        if added:
            status.ok(conn, SOURCE, {"stored_sales": conn.execute(
                "SELECT COUNT(*) FROM price_obs WHERE source = ?", (SOURCE,)).fetchone()[0]})
    revalue_printings(conn, printing_ids)
    return {"added": added, "refused": refused}


def revalue_printings(conn, printing_ids) -> None:
    """Ask the value module (when it is there) to work out the items of these printings again."""
    if not printing_ids:
        return
    try:
        from .. import valuation
    except Exception:
        return
    marks = ",".join("?" * len(printing_ids))
    ids = [r[0] for r in conn.execute("SELECT item_id FROM items WHERE status = 'owned' AND printing_id IN (%s)"
                                      % marks, tuple(printing_ids))]
    if ids:
        try:
            valuation.revalue(conn, ids)
        except Exception:
            pass
