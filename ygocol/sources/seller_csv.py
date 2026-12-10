"""The owner's own TCGplayer seller pricing export (a CSV the owner downloads by hand). Stdlib only.

    seller_csv.run(conn, csv_bytes, dry_run=True)     preview; dry_run=False also stores price_obs rows

The exact columns of the export are not confirmed, so headers are matched through aliases and every header
the app does not know is listed in the preview. A row gives up to two observations for its printing,
condition and edition: 'TCG Market Price' (kind market) and 'TCG Low Price' (kind asking). The seller's own
listing price ('TCG Marketplace Price') is the owner's own ask and is not stored.
"""
from __future__ import annotations

import csv
import io
import re
from datetime import date

from .. import db, money, rarity
from ..tcgcsv import fold_name, strip_brackets
from . import status
from .whatnot_sales import revalue_printings

SOURCE = "seller_csv"
MAX_ROWS = 60000

# our field -> header spellings (lower case, letters and digits only)
ALIASES = {
    "product_id": ("tcgplayerid", "tcgplayer id", "productid", "product id", "tcgid", "tcg id",
                   "tcgplayerproductid"),
    "product_line": ("productline", "product line", "game", "category"),
    "set_name": ("setname", "set name", "set", "expansion"),
    "name": ("productname", "product name", "title", "name", "cardname", "card name"),
    "number": ("number", "cardnumber", "card number", "setcode", "set code"),
    "rarity": ("rarity",),
    "condition": ("condition",),
    "market": ("tcgmarketprice", "tcg market price", "marketprice", "market price"),
    "low": ("tcglowprice", "tcg low price", "lowprice", "low price"),
    "low_shipped": ("tcglowpricewithshipping", "tcg low price with shipping"),
    "direct_low": ("tcgdirectlow", "tcg direct low"),
    "own_price": ("tcgmarketplaceprice", "tcg marketplace price", "marketplaceprice"),
    "quantity": ("totalquantity", "total quantity", "quantity"),
    "add_quantity": ("addtoquantity", "add to quantity"),
    "photo": ("photourl", "photo url"),
}
_BY_HEADER = {re.sub(r"[^a-z0-9]", "", alias): field for field, aliases in ALIASES.items() for alias in aliases}

CONDITION_WORDS = (("near mint", "NM"), ("lightly played", "LP"), ("moderately played", "MP"),
                   ("heavily played", "HP"), ("damaged", "DMG"), ("nm", "NM"), ("lp", "LP"), ("mp", "MP"),
                   ("hp", "HP"), ("dmg", "DMG"))
EDITION_WORDS = (("1st edition", "1st Edition"), ("first edition", "1st Edition"), ("unlimited", "Unlimited"),
                 ("limited", "Limited"))


def split_condition(text):
    """'Near Mint 1st Edition' -> ('NM', '1st Edition'); 'Lightly Played' -> ('LP', None);
    something else -> (None, None)."""
    low = re.sub(r"\s+", " ", str(text or "").strip().lower())
    condition = edition = None
    for words, code in CONDITION_WORDS:
        if low == words or low.startswith(words + " "):
            condition = code
            low = low[len(words):].strip(" -")
            break
    if condition is None:
        return None, None
    for words, name in EDITION_WORDS:
        if low.startswith(words):
            edition = name
            break
    return condition, edition


def parse_dollars(text):
    """'$1,234.50' -> 123450 cents; blank, zero, negative and anything the app would have to guess at
    ('12,5', '1.234', '1e3', '12.505') -> None. The same reader as the CSV import (money.parse)."""
    try:
        cents = money.parse(text)
    except money.MoneyError:
        return None
    return cents if cents else None


def _decode(data) -> str:
    if isinstance(data, str):
        return data
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


class _Products:
    def __init__(self, conn):
        self.conn = conn

    def by_id(self, product_id, name):
        row = self.conn.execute("SELECT product_id, name, printing_id FROM tcg_products WHERE product_id = ?",
                                (product_id,)).fetchone()
        if row is None:
            return None
        if name and fold_name(strip_brackets(name)) != fold_name(strip_brackets(row["name"])):
            return None                         # the id is something else (a listing id): do not guess
        return row

    def by_text(self, name, set_name, number, rarity_raw):
        if number:
            code = re.sub(r"\s+", "", number).upper()
            rows = self.conn.execute("SELECT product_id, name, printing_id, rarity, group_name FROM tcg_products "
                                     "WHERE number = ?", (code,)).fetchall()
        elif name and set_name:
            rows = self.conn.execute("SELECT product_id, name, printing_id, rarity, group_name FROM tcg_products "
                                     "WHERE group_name = ? COLLATE NOCASE", (set_name.strip(),)).fetchall()
        else:
            return None
        if name:
            exact = [r for r in rows if fold_name(r["name"]) == fold_name(name)]
            loose = [r for r in rows if fold_name(strip_brackets(r["name"])) == fold_name(strip_brackets(name))]
            rows = exact or loose
        if rarity_raw:
            wanted = rarity.canon(rarity_raw, None, "tcgcsv")
            rows = [r for r in rows if r["rarity"] == wanted] or rows
        if set_name:
            rows = [r for r in rows if fold_name(r["group_name"]) == fold_name(set_name)] or rows
        return rows[0] if len(rows) == 1 else None


def run(conn, data, dry_run=True, day=None) -> dict:
    """Read the export. Returns the preview; with dry_run False the good rows are stored as price_obs.
    day: the date the file was exported from TCGplayer ('YYYY-MM-DD'): the prices are that day's, and an
    old file must not count as today's prices. Default: today. A date after today is refused."""
    text = _decode(data)
    today = db.today()
    if day in (None, ""):
        day = today
    else:
        try:
            day = date.fromisoformat(str(day).strip()).isoformat()
        except ValueError:
            return _refuse("The export date must be a date like 2026-12-08.")
        if day > today:
            return _refuse("The export date (%s) is in the future. Pick the day you downloaded the file "
                           "from TCGplayer." % day)
    reader = csv.reader(io.StringIO(text, newline=""), dialect="excel")
    try:
        header = next(reader)
    except (StopIteration, csv.Error):
        return _refuse("The file is empty.")
    fields, unknown = {}, []
    for index, title in enumerate(header):
        field = _BY_HEADER.get(re.sub(r"[^a-z0-9]", "", str(title).lower()))
        if field:
            fields.setdefault(field, index)       # a second column of the same kind (Title) is known, not used
        elif str(title).strip():
            unknown.append(str(title).strip())
    if "condition" not in fields or not ({"market", "low"} & set(fields)) \
            or not ({"product_id", "name"} & set(fields)):
        return _refuse("This does not look like a TCGplayer pricing export: it needs a Condition column, a "
                       "TCG Market Price or TCG Low Price column, and TCGplayer Id or Product Name.",
                       unknown=unknown, headers=fields)
    products = _Products(conn)
    rows, counts, to_store = [], {"ok": 0, "error": 0, "unknown_card": 0, "skipped": 0}, []

    def cell(record, field):
        index = fields.get(field)
        return record[index].strip() if index is not None and index < len(record) else ""

    line = 1
    try:
        for record in reader:
            line += 1
            if line > MAX_ROWS + 1:
                rows.append({"line": line, "status": "error", "message": "The file is too long; the rest was not read.",
                             "parsed": None})
                counts["error"] += 1
                break
            if not any(c.strip() for c in record):
                continue
            entry = {"line": line, "status": "ok", "message": "", "parsed": None}
            rows.append(entry)
            game = cell(record, "product_line")
            if game and re.sub(r"[^a-z]", "", game.lower()) != "yugioh":
                entry.update(status="skipped", message="Not a Yu-Gi-Oh! card (%s)." % game[:30])
                counts["skipped"] += 1
                continue
            condition, edition = split_condition(cell(record, "condition"))
            if condition is None:
                entry.update(status="error", message="The condition '%s' was not understood." % cell(record, "condition")[:40])
                counts["error"] += 1
                continue
            market, low = parse_dollars(cell(record, "market")), parse_dollars(cell(record, "low"))
            if market is None and low is None:
                entry.update(status="skipped", message="No market or low price in this row.")
                counts["skipped"] += 1
                continue
            name = cell(record, "name")
            product = None
            raw_id = cell(record, "product_id")
            if raw_id.isdigit():
                product = products.by_id(int(raw_id), name)
            if product is None:
                product = products.by_text(name, cell(record, "set_name"), cell(record, "number"),
                                           cell(record, "rarity"))
            if product is None or product["printing_id"] is None:
                entry.update(status="unknown_card", message="This product is not tied to a card in the app yet.")
                counts["unknown_card"] += 1
                continue
            entry["parsed"] = {"printing_id": product["printing_id"], "product_id": product["product_id"],
                               "name": product["name"], "condition": condition, "edition": edition,
                               "market_cents": market, "low_cents": low, "observed_on": day}
            counts["ok"] += 1
            to_store.append(entry["parsed"])
    except csv.Error:
        rows.append({"line": line + 1, "status": "error", "message": "The file is damaged from this line on.",
                     "parsed": None})
        counts["error"] += 1
    written = 0
    if not dry_run and to_store:
        written = _store(conn, to_store, day)
    return {"ok": True, "dry_run": bool(dry_run), "headers": {field: header[i] for field, i in fields.items()},
            "unknown_headers": unknown, "rows": rows, "counts": counts, "written": written, "export_day": day,
            "message": ("Nothing was stored (preview). The prices will be dated %s." % day if dry_run
                        else "%d prices stored, dated %s." % (written, day))}


def _refuse(message, unknown=(), headers=None) -> dict:
    return {"ok": False, "dry_run": True, "headers": headers or {}, "unknown_headers": list(unknown), "rows": [],
            "counts": {"ok": 0, "error": 0, "unknown_card": 0, "skipped": 0}, "written": 0, "message": message}


def _store(conn, parsed_rows, day) -> int:
    now = db.now_iso()
    label = "TCGplayer price for this condition, from your own seller export of %s" % day
    written, printing_ids = 0, set()
    with db.tx(conn):
        for p in parsed_rows:
            for kind, cents, what in (("market", p["market_cents"], "TCG Market Price"),
                                      ("asking", p["low_cents"], "TCG Low Price")):
                if cents is None:
                    continue
                key = "%s|%s|%s|%s|%s" % (p["product_id"], p["condition"], p["edition"] or "-", kind, day)
                conn.execute(
                    "INSERT INTO price_obs (printing_id, edition, language, condition, source, kind, amount_cents, "
                    "currency, usd_cents, observed_on, fetched_at, label, note, ext_key) "
                    "VALUES (?,?,'EN',?,?,?,?,'USD',?,?,?,?,?,?) ON CONFLICT(source, ext_key) DO UPDATE SET "
                    "amount_cents = excluded.amount_cents, usd_cents = excluded.usd_cents, "
                    "fetched_at = excluded.fetched_at, printing_id = excluded.printing_id",
                    (p["printing_id"], p["edition"], p["condition"], SOURCE, kind, cents, cents, day, now, label,
                     what, key))
                written += 1
            printing_ids.add(p["printing_id"])
        status.ok(conn, SOURCE, {"export_day": day, "prices_stored": written})
    revalue_printings(conn, printing_ids)
    return written
