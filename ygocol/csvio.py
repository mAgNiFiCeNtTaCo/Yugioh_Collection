"""CSV export and import. Stdlib only.

Exports (all UTF-8 with a BOM so Excel reads them, CRLF rows, dollars with two decimals, an empty cell
where there is no price data, never 0). A value carries the date of the price it rests on (not the day of
the export) and a mark when that price is old. Rows a file leaves out are counted, with the reason, in
"skipped" and in the first line of "notes":

    export(conn, fmt, list_id=None, status=None) -> dict with "filename", "bytes", "header", "rows",
                                                    "skipped" (rows left out, each with a plain reason)
    fmt: full | insurance | ledger | sold | store | tcgplayer | whatnot

Import:

    import_csv(conn, data, dry_run=True, add_duplicates=False, manual_unknown=False, list_id=None) -> dict

A dry run writes nothing. A real import first takes a backup, then adds every row through
collection.add_item with one batch id, so one undo removes the whole import.

Text a person typed (names, notes) that starts with = + - or @ gets a leading apostrophe on the way out, so
a spreadsheet shows it as text instead of running it as a formula. The import takes that apostrophe off
again. Numbers this module formats itself (money, counts) are written as they are.
"""
from __future__ import annotations

import csv
import io
import json
import re
import secrets
from datetime import date

from . import db, money as money_rules

MAX_ROWS = 20000                   # a bigger file is refused (the app is built for 1,000 to 10,000 cards)
MAX_BYTES = 8 * 1024 * 1024

EDITIONS = ("1st Edition", "Unlimited", "Limited", "Unknown")
LANGUAGES = ("EN", "JP", "AE", "FR", "DE", "IT", "PT", "SP", "KR")
CONDITIONS = ("NM", "LP", "MP", "HP", "DMG")
GRADERS = ("PSA", "BGS", "CGC", "SGC", "Other")
CONDITION_WORDS = {"NM": "Near Mint", "LP": "Lightly Played", "MP": "Moderately Played",
                   "HP": "Heavily Played", "DMG": "Damaged"}
LANGUAGE_WORDS = {"EN": "English", "JP": "Japanese", "AE": "Asian-English", "FR": "French", "DE": "German",
                  "IT": "Italian", "PT": "Portuguese", "SP": "Spanish", "KR": "Korean"}

# ---- headers other programs fix (copied from research/R4-local-projects.md sections 2.3 and 2.6)
STORE_HEADER = ["kind", "sku", "title", "set_code", "rarity", "edition", "language", "condition", "price",
                "stock", "product_type", "set", "contents", "pack_count", "release_date", "upc",
                "weight_grams", "status", "featured", "staple"]
LEDGER_HEADER = ["Date", "Item", "Price paid", "Shipping", "Sales tax", "Quantity", "Bought from", "Order #",
                 "Card game", "Type", "Status", "Paid with", "Notes"]
STORE_SET_CODE = re.compile(r"^[A-Z0-9]{2,6}-(?:[A-Z]{1,2})?\d{3}$")
STORE_EDITION = {"1st Edition": "1st Edition", "Unlimited": "Unlimited", "Limited": "Limited Edition"}
STORE_LANGUAGE = {"EN": "EN", "FR": "FR", "DE": "DE", "IT": "IT", "PT": "PT", "SP": "ES", "JP": "JP",
                  "AE": "AE", "KR": "KR"}

# ---- this app's own headers
FULL_HEADER = ["Item id", "Card name", "Set code", "Set", "Rarity", "Edition", "Language", "Condition",
               "Quantity", "List", "Graded", "Grader", "Grade", "Cert number", "Extended art",
               "Flagged fake", "Notes", "Acquired on", "Paid total", "Grading fee", "Grading shipping",
               "Insurance", "Cost total", "Value each", "Value low", "Value high", "Total value",
               "Value basis", "Value date", "Value confidence", "Gain", "Status", "Sold total", "Sold fees",
               "Sold platform", "Sold on", "Card id", "Artwork id", "Printing id", "Manual id", "Photo",
               "Created at", "Updated at", "Version", "Version (TCGplayer product id)", "Old price",
               "Asking price (not a value)"]
INSURANCE_HEADER = ["Card name", "Set code", "Set", "Rarity", "Edition", "Condition", "Language", "Grader",
                    "Grade", "Cert number", "Quantity", "Value each", "Total value", "Value date",
                    "Value basis", "Old price"]
SOLD_HEADER = ["Date", "Platform", "Card", "Quantity", "Sold", "Fees", "Cost", "Profit"]
TCGPLAYER_HEADER = ["TCGplayer Id", "Product Name", "Set Name", "Number", "Rarity", "Condition", "Language",
                    "Quantity", "Suggested Price", "Price Basis", "Price Date", "Old price"]
WHATNOT_HEADER = ["Title", "Quantity", "Suggested Start Price", "Price Basis", "Price Date", "SKU", "Old price"]
OLD_PRICE = "yes, check it"             # the cell of the Old price column when the price is stale
NO_PURCHASE_DATE = "No purchase date entered"

FORMATS = ("full", "insurance", "ledger", "sold", "store", "tcgplayer", "whatnot")
NO_PRICE = "no price data"


class ImportRefused(Exception):
    """The whole file (or request) cannot be used. The message is plain words for the owner."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


# ------------------------------------------------------------------------------------------- small helpers

def money(cents) -> str:
    """Whole cents -> dollars with two decimals. None -> an empty cell (never 0)."""
    if cents is None:
        return ""
    cents = int(cents)
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return "%s%d.%02d" % (sign, cents // 100, cents % 100)


_RISKY = ("=", "+", "-", "@", "\t", "\r")


def protect(value) -> str:
    """Text for a cell. A leading = + - @ (or tab / return) gets an apostrophe in front."""
    if value is None:
        return ""
    text = str(value)
    if text.startswith(_RISKY) or (text.startswith("'") and text[1:2] in _RISKY):
        return "'" + text
    return text


def unprotect(text: str) -> str:
    if len(text) >= 2 and text[0] == "'" and text[1] in ("=", "+", "-", "@", "\t", "\r", "'"):
        return text[1:]
    return text


def to_csv_bytes(header, rows) -> bytes:
    out = io.StringIO(newline="")
    writer = csv.writer(out, dialect=csv.excel, lineterminator="\r\n")
    writer.writerow(header)
    writer.writerows(rows)
    return b"\xef\xbb\xbf" + out.getvalue().encode("utf-8")


def _yes(flag) -> str:
    return "yes" if flag else ""


def _setting(conn, key, default=None):
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if row is None:
        return default
    try:
        return json.loads(row[0])
    except ValueError:
        return default


def language_from_code(set_code: str) -> str:
    """The language a set code prints: LOB-EN001 -> EN, LOB-G001 -> DE, LOB-001 -> EN."""
    match = re.match(r"^[A-Z0-9]+-([A-Z]{0,2})", (set_code or "").upper())
    letters = match.group(1) if match else ""
    table = {"EN": "EN", "E": "EN", "": "EN", "JP": "JP", "J": "JP", "AE": "AE", "FR": "FR", "F": "FR",
             "DE": "DE", "G": "DE", "IT": "IT", "I": "IT", "PT": "PT", "P": "PT", "SP": "SP", "S": "SP",
             "KR": "KR", "K": "KR"}
    return table.get(letters, "EN")


# ---------------------------------------------------------------------------------------- reading the items

_ITEM_SQL = """
SELECT i.*, COALESCE(c.name, m.name) AS name, COALESCE(p.card_id, m.card_id) AS card_id,
       COALESCE(p.set_code, m.set_code) AS set_code, COALESCE(p.set_name, m.set_name) AS set_name,
       COALESCE(p.rarity, m.rarity) AS rarity, p.rarity_raw AS rarity_raw, p.source AS printing_source,
       COALESCE(i.tcg_product_id, p.tcg_product_id) AS price_product_id, l.name AS list_name,
       ic.est_cents AS est_cents, ic.low_cents AS low_cents, ic.high_cents AS high_cents,
       ic.confidence AS confidence, ic.basis AS basis, ic.as_of AS as_of,
       %s AS stale, %s AS price_on, %s AS asking_cents,
       tp.name AS tcg_name, tp.group_name AS tcg_set, tp.number AS tcg_number, tp.rarity_raw AS tcg_rarity
FROM items i
LEFT JOIN printings p ON p.printing_id = i.printing_id
LEFT JOIN cards c ON c.card_id = p.card_id
LEFT JOIN manual_cards m ON m.manual_id = i.manual_id
LEFT JOIN lists l ON l.list_id = i.list_id
LEFT JOIN item_current ic ON ic.item_id = i.item_id
LEFT JOIN tcg_products tp ON tp.product_id = COALESCE(i.tcg_product_id, p.tcg_product_id)
""" % (money_rules.STALE_SQL, money_rules.PRICE_ON_SQL, money_rules.ASKING_SQL)


def fetch_items(conn, statuses=("owned",), list_id=None) -> list[dict]:
    """Every item with the names and the newest estimate, plus worked-out cost, value and gain."""
    marks = ",".join("?" for _ in statuses)
    sql = _ITEM_SQL + " WHERE i.status IN (%s)" % marks
    args = list(statuses)
    if list_id is not None:
        sql += " AND i.list_id = ?"
        args.append(list_id)
    sql += " ORDER BY name COLLATE NOCASE, set_code, i.item_id"
    out = []
    for row in conn.execute(sql, args):
        it = dict(row)
        it["name"] = it["name"] or ""
        it["cost_known"] = it["paid_total_cents"] is not None
        it["cost_total_cents"] = sum(it[k] or 0 for k in ("paid_total_cents", "grading_fee_cents",
                                                          "grading_ship_cents", "insurance_cents"))
        if it["status"] != "owned":                      # an old estimate says nothing about a card that left
            for key in ("est_cents", "low_cents", "high_cents", "confidence", "basis", "as_of", "price_on",
                        "asking_cents"):
                it[key] = None
            it["stale"] = 0
        it["stale"] = bool(it["stale"]) and it["est_cents"] is not None
        # the date of the newest price the value rests on; the day the sum was done only as a last resort
        it["value_date"] = (it["price_on"] or (it["as_of"] or "")[:10]) if it["est_cents"] is not None else ""
        est = it["est_cents"]
        it["total_value_cents"] = est * it["quantity"] if est is not None else None
        gain = None
        if it["cost_known"]:
            if it["status"] == "sold" and it["sold_total_cents"] is not None:
                gain = it["sold_total_cents"] - (it["sold_fees_cents"] or 0) - it["cost_total_cents"]
            elif it["status"] == "owned" and est is not None:
                gain = it["total_value_cents"] - it["cost_total_cents"]
        it["gain_cents"] = gain
        out.append(it)
    return out


def describe(it) -> str:
    """Name - Set code - Rarity - Edition - Condition (a graded card shows its grade instead)."""
    parts = [it["name"], it.get("set_code") or "", it.get("rarity") or ""]
    if it["edition"] != "Unknown":
        parts.append(it["edition"])
    if it["is_graded"]:
        parts.append(("%s %s" % (it["grader"] or "Graded", it["grade"] or "")).strip())
    else:
        parts.append(CONDITION_WORDS.get(it["condition"], it["condition"]))
    if it["language"] != "EN":
        parts.append(LANGUAGE_WORDS.get(it["language"], it["language"]))
    return " - ".join(p for p in parts if p)


def _basis(it) -> str:
    if it["est_cents"] is None:
        return NO_PRICE
    return it["basis"] or "the app's estimate"


def _old(it) -> str:
    return OLD_PRICE if it["stale"] else ""


def _skip(skipped, it, reason):
    skipped.append({"item_id": it["item_id"], "name": it["name"], "set_code": it.get("set_code"),
                    "quantity": it.get("quantity") or 0, "reason": reason})


def skipped_sentence(rows, skipped) -> str:
    """One plain line: how many rows are in the file and how many cards were left out, by reason."""
    if not skipped:
        return ""
    reasons = {}
    for entry in skipped:
        reasons[entry["reason"]] = reasons.get(entry["reason"], 0) + 1
    parts = ["%d: %s" % (n, reason.rstrip(".")) for reason, n in sorted(reasons.items(), key=lambda kv: -kv[1])]
    cards = sum(entry.get("quantity") or 0 for entry in skipped)
    return ("%d %s in the file. %d %s of your collection (%d %s) %s left out. %s."
            % (len(rows), "row is" if len(rows) == 1 else "rows are", len(skipped),
               "row" if len(skipped) == 1 else "rows", cards, "card" if cards == 1 else "cards",
               "is" if len(skipped) == 1 else "are", "; ".join(parts)))


# -------------------------------------------------------------------------------------------------- exports

def _full(items):
    rows = []
    for it in items:
        owned = it["status"] == "owned"
        rows.append([
            it["item_id"], protect(it["name"]), protect(it["set_code"]), protect(it["set_name"]),
            protect(it["rarity"]), it["edition"], it["language"], it["condition"], it["quantity"],
            protect(it["list_name"]), _yes(it["is_graded"]), protect(it["grader"]), protect(it["grade"]),
            protect(it["cert_number"]), _yes(it["extended_art"]), _yes(it["flagged_fake"]),
            protect(it["notes"]), protect(it["acquired_on"]),
            money(it["paid_total_cents"]), money(it["grading_fee_cents"]), money(it["grading_ship_cents"]),
            money(it["insurance_cents"]), money(it["cost_total_cents"]) if it["cost_known"] else "",
            money(it["est_cents"]), money(it["low_cents"]), money(it["high_cents"]),
            money(it["total_value_cents"]), protect(_basis(it)) if owned else "",
            protect(it["value_date"]), protect(it["confidence"]), money(it["gain_cents"]),
            it["status"], money(it["sold_total_cents"]), money(it["sold_fees_cents"]),
            protect(it["sold_platform"]), protect(it["sold_on"]),
            it["card_id"] if it["card_id"] is not None else "",
            it["image_id"] if it["image_id"] is not None else "",
            it["printing_id"] if it["printing_id"] is not None else "",
            it["manual_id"] if it["manual_id"] is not None else "",
            protect(it["photo"]), protect(it["created_at"]), protect(it["updated_at"]),
            # the owner's pick of a TCGplayer product; empty = not picked (the printing's main one is used)
            protect(_version(it)) if it["tcg_product_id"] is not None else "",
            it["tcg_product_id"] if it["tcg_product_id"] is not None else "",
            _old(it), money(it["asking_cents"]) if it["est_cents"] is None else "",
        ])
    return FULL_HEADER, rows, []


def _version(it) -> str:
    name = it.get("tcg_name") or ""
    return "%s (%s)" % (name, it["tcg_set"]) if name and it.get("tcg_set") else name


def _insurance(items):
    rows, skipped = [], []
    for it in items:
        if it["flagged_fake"]:
            _skip(skipped, it, "You flagged this card as a fake or proxy.")
            continue
        rows.append([
            protect(it["name"]), protect(it["set_code"]), protect(it["set_name"]), protect(it["rarity"]),
            it["edition"], it["condition"], it["language"], protect(it["grader"]) if it["is_graded"] else "",
            protect(it["grade"]) if it["is_graded"] else "", protect(it["cert_number"]), it["quantity"],
            money(it["est_cents"]), money(it["total_value_cents"]), protect(it["value_date"]),
            protect(_basis(it)), _old(it),
        ])
    return INSURANCE_HEADER, rows, skipped


def _ledger(items):
    rows, skipped = [], []
    for it in items:
        if it["paid_total_cents"] is None:
            _skip(skipped, it, "No paid amount entered.")
            continue
        # no purchase date entered: the cell stays empty and the Notes cell says so. The day the row was
        # typed into the app is not the day the card was bought.
        day = it["acquired_on"] or ""
        rows.append([
            protect(day), protect(describe(it)), money(it["paid_total_cents"]), "", "", it["quantity"],
            "", "", "Yu-Gi-Oh", "Singles", "Sold" if it["status"] == "sold" else "In stock", "",
            protect("Yugioh_Collection item %d%s" % (it["item_id"], "" if day else ". " + NO_PURCHASE_DATE)),
        ])
    return LEDGER_HEADER, rows, skipped


def _sold(items):
    rows = []
    for it in items:
        rows.append([
            protect(it["sold_on"]), protect(it["sold_platform"]), protect(describe(it)), it["quantity"],
            money(it["sold_total_cents"]), money(it["sold_fees_cents"]),
            money(it["cost_total_cents"]) if it["cost_known"] else "", money(it["gain_cents"]),
        ])
    return SOLD_HEADER, rows, []


def _sale_block(it):
    """Why a row cannot go into a sale file, or None."""
    if it["flagged_fake"]:
        return "You flagged this card as a fake or proxy."
    if it["est_cents"] is None:
        if it.get("asking_cents") is not None:
            return "Only an asking price is known, no sold-based price, so there is no price to suggest."
        return "No price data, so there is no price to suggest."
    return None


def _store(items):
    """The planned store's stock import: one row per printing + edition + language + condition."""
    groups, order, skipped = {}, [], []
    for it in items:
        reason = _sale_block(it)
        code = (it["set_code"] or "").upper()
        if reason is None and it["printing_id"] is None:
            reason = "A temporary manual entry: the store needs a printing from the card data."
        if reason is None and it["is_graded"]:
            reason = "Graded: the store's file has no column for a grade."
        if reason is None and it["edition"] not in STORE_EDITION:
            reason = "The edition is not set."
        if reason is None and not STORE_SET_CODE.match(code):
            reason = "The store does not accept this kind of set code yet."
        if reason is not None:
            _skip(skipped, it, reason)
            continue
        rarity = it["rarity_raw"] if it["printing_source"] == "ygoprodeck" and it["rarity_raw"] else it["rarity"]
        key = (it["printing_id"], it["edition"], it["language"], it["condition"])
        if key not in groups:
            groups[key] = ["single", "", protect(it["name"]), code, protect(rarity),
                           STORE_EDITION[it["edition"]], STORE_LANGUAGE[it["language"]], it["condition"],
                           money(it["est_cents"]), 0, "", "", "", "", "", "", "", "draft", "no", "no"]
            order.append(key)
        groups[key][9] += it["quantity"]
    return STORE_HEADER, [groups[k] for k in order], skipped


def _tcgplayer(items):
    groups, order, skipped = {}, [], []
    for it in items:
        reason = _sale_block(it)
        if reason is None and it["price_product_id"] is None:
            reason = "No TCGplayer Id is known for this printing."
        if reason is None and it["is_graded"]:
            reason = "Graded cards are left out of this sheet."
        if reason is not None:
            _skip(skipped, it, reason)
            continue
        condition = CONDITION_WORDS[it["condition"]]
        if it["edition"] != "Unknown":
            condition += " " + it["edition"]
        key = (it["price_product_id"], it["edition"], it["language"], it["condition"])
        if key not in groups:
            groups[key] = [it["price_product_id"], protect(it["tcg_name"] or it["name"]),
                           protect(it["tcg_set"] or it["set_name"]), protect(it["tcg_number"] or it["set_code"]),
                           protect(it["tcg_rarity"] or it["rarity"]), condition,
                           LANGUAGE_WORDS[it["language"]], 0, money(it["est_cents"]), protect(_basis(it)),
                           protect(it["value_date"]), _old(it)]
            order.append(key)
        groups[key][7] += it["quantity"]
    return TCGPLAYER_HEADER, [groups[k] for k in order], skipped


def _whatnot(items):
    rows, skipped = [], []
    for it in items:
        if it["flagged_fake"]:
            _skip(skipped, it, "You flagged this card as a fake or proxy.")
            continue
        rows.append([protect(describe(it)), it["quantity"], money(it["est_cents"]), protect(_basis(it)),
                     protect(it["value_date"]), it["item_id"], _old(it)])
    return WHATNOT_HEADER, rows, skipped


def _statuses(fmt, status):
    status = (status or "").strip().lower()
    if fmt == "sold":
        return ("sold",)
    if fmt in ("store", "tcgplayer", "whatnot", "insurance"):
        return ("owned",)
    if status == "all":
        return ("owned", "sold", "deleted") if fmt == "full" else ("owned", "sold")
    if status in ("owned", "sold", "deleted"):
        return (status,)
    if status:
        raise ImportRefused("The status must be owned, sold, deleted or all.")
    return ("owned", "sold") if fmt == "ledger" else ("owned",)


def export(conn, fmt="full", list_id=None, status=None, today=None) -> dict:
    fmt = (fmt or "full").strip().lower()
    if fmt not in FORMATS:
        raise ImportRefused("Unknown export. Pick one of: %s." % ", ".join(FORMATS))
    notes = []
    if isinstance(list_id, str):
        list_id = list_id.strip().lower()
    if list_id in ("all", "0", 0):                     # every list, also for the store file
        list_id = None
    elif list_id in (None, ""):
        list_id = None
        if fmt == "store":
            row = conn.execute("SELECT list_id FROM lists WHERE name = 'For sale' COLLATE NOCASE").fetchone()
            if row is None:
                raise ImportRefused("There is no list called For sale. Pick the list to export.")
            list_id = row[0]
            notes.append("Only the cards on your For sale list are in this file.")
    if list_id is not None:
        try:
            list_id = int(list_id)
        except (TypeError, ValueError):
            raise ImportRefused("That list does not exist.") from None
        if conn.execute("SELECT 1 FROM lists WHERE list_id = ?", (list_id,)).fetchone() is None:
            raise ImportRefused("That list does not exist.", 404)
    items = fetch_items(conn, _statuses(fmt, status), list_id)
    builder = {"full": _full, "insurance": _insurance, "ledger": _ledger, "sold": _sold, "store": _store,
               "tcgplayer": _tcgplayer, "whatnot": _whatnot}[fmt]
    header, rows, skipped = builder(items)
    if skipped:
        notes.insert(0, skipped_sentence(rows, skipped))
    if fmt != "ledger" and fmt != "sold":
        old = sum(1 for it in items if it["stale"] and not any(sk["item_id"] == it["item_id"] for sk in skipped))
        if old:
            notes.append("%d %s in this file %s priced from old data%s. The Value date is the date of the "
                         "price, not of this export." % (
                             old, "row" if old == 1 else "rows", "is" if old == 1 else "are",
                             "" if fmt == "store" else " (marked in the Old price column)"))
    if fmt == "ledger":
        undated = sum(1 for it in items if it["paid_total_cents"] is not None and not it["acquired_on"])
        if undated:
            notes.append("%d %s no purchase date entered: the Date cell is empty and the Notes cell says so. "
                         "Enter the date on the card's page and export again." % (
                             undated, "row has" if undated == 1 else "rows have"))
    if fmt == "tcgplayer":
        notes.append("This is a helper sheet with plain column names. It is not checked against TCGplayer's "
                     "own seller upload file: compare it with a real seller export before uploading.")
    if fmt == "whatnot":
        notes.append("This is a plain listing sheet. It is not checked against Whatnot's own bulk upload "
                     "file. The SKU is the item's number in this app, so a sale can be tied back to it.")
    if fmt in ("store", "tcgplayer", "whatnot"):
        notes.append("Prices are the app's estimate, a suggestion to check before you list.")
    if fmt == "store":
        notes.append("The store sets its stock and price to this file's numbers. Rows are marked draft.")
    if fmt == "ledger":
        notes.append("The tax tracker knows a line by its date, item text and total. After you sell part "
                     "of a row the two halves are new lines there, so export a purchase once.")
    reasons = {}
    for entry in skipped:
        reasons[entry["reason"]] = reasons.get(entry["reason"], 0) + 1
    return {"format": fmt, "filename": "yugioh-collection-%s-%s.csv" % (fmt, today or db.today()),
            "header": header, "rows": rows, "skipped": skipped, "skipped_reasons": reasons, "notes": notes,
            "bytes": to_csv_bytes(header, rows)}


# --------------------------------------------------------------------------------------------------- import

def _norm(text) -> str:
    return re.sub(r"[^a-z0-9#]+", "", str(text or "").replace("’", "'").casefold())


_ALIASES = {
    "name": ["name", "card name", "card", "title", "product name", "card title"],
    "set_code": ["set code", "number", "code", "card number", "set number", "card code", "set #", "#"],
    "set_name": ["set", "set name", "expansion"],
    "rarity": ["rarity"],
    "edition": ["edition", "printing"],
    "condition": ["condition", "cond"],
    "language": ["language", "lang"],
    "quantity": ["quantity", "qty", "count", "copies", "stock"],
    "paid": ["paid", "cost", "price paid", "paid total", "total paid", "purchase price", "total cost"],
    "paid_each": ["paid each", "cost each", "price each", "unit cost", "cost per card", "paid per card"],
    "list": ["list", "location", "binder"],
    "graded": ["graded"],
    "grader": ["grader", "grading company"],
    "grade": ["grade"],
    "cert": ["cert", "cert number", "cert #", "certification", "certification number", "cert no"],
    "notes": ["notes", "note", "comment", "comments"],
    "date": ["date", "acquired", "acquired on", "date acquired", "purchase date", "bought", "bought on",
             "date bought"],
    "extended_art": ["extended art", "overframe"],
    "flagged_fake": ["flagged fake", "fake", "proxy"],
    "grading_fee": ["grading fee"],
    "grading_ship": ["grading shipping"],
    "insurance": ["insurance"],
    "status": ["status"],
    "card_id": ["card id", "passcode"],
    "image_id": ["artwork id"],
    "photo": ["photo"],
    "tcg_product_id": ["version (tcgplayer product id)", "version id", "tcgplayer product id",
                       "picked tcgplayer product"],
    "version_name": ["version"],                      # the product's name: for reading, not read back
}
_FIELD_BY_HEADER = {_norm(alias): field for field, names in _ALIASES.items() for alias in names}

_EDITION_WORDS = {"1st": "1st Edition", "1stedition": "1st Edition", "first": "1st Edition",
                  "firstedition": "1st Edition", "1e": "1st Edition", "1sted": "1st Edition",
                  "unlimited": "Unlimited", "unl": "Unlimited", "unlimitededition": "Unlimited",
                  "limited": "Limited", "limitededition": "Limited", "le": "Limited", "ltd": "Limited",
                  "unknown": "Unknown", "": "Unknown"}
_CONDITION_WORDS = {"nm": "NM", "nearmint": "NM", "mint": "NM", "m": "NM", "nmm": "NM",
                    "lp": "LP", "lightlyplayed": "LP", "lightplayed": "LP", "excellent": "LP",
                    "mp": "MP", "moderatelyplayed": "MP", "moderateplayed": "MP", "played": "MP",
                    "hp": "HP", "heavilyplayed": "HP", "heavyplayed": "HP",
                    "dmg": "DMG", "damaged": "DMG", "d": "DMG", "poor": "DMG"}
_LANGUAGE_WORDS = {"en": "EN", "english": "EN", "jp": "JP", "ja": "JP", "japanese": "JP", "ae": "AE",
                   "asianenglish": "AE", "fr": "FR", "french": "FR", "de": "DE", "german": "DE",
                   "it": "IT", "italian": "IT", "pt": "PT", "portuguese": "PT", "sp": "SP", "es": "SP",
                   "spanish": "SP", "kr": "KR", "ko": "KR", "korean": "KR"}
_GRADER_WORDS = {"psa": "PSA", "bgs": "BGS", "beckett": "BGS", "cgc": "CGC", "sgc": "SGC", "other": "Other"}
_RARITY_SHORT = {"c": "Common", "r": "Rare", "sr": "Super Rare", "ur": "Ultra Rare", "scr": "Secret Rare",
                 "sec": "Secret Rare", "utr": "Ultimate Rare", "ulti": "Ultimate Rare", "gr": "Ghost Rare",
                 "str": "Starlight Rare", "qcsr": "Quarter Century Secret Rare",
                 "qcr": "Quarter Century Secret Rare", "cr": "Collector's Rare",
                 "pscr": "Prismatic Secret Rare", "sp": "Short Print", "ssp": "Super Short Print",
                 "gur": "Gold Rare", "pgr": "Premium Gold Rare", "plr": "Platinum Rare",
                 "plscr": "Platinum Secret Rare"}
_TRUE = {"yes", "y", "1", "true", "x", "graded"}
_FALSE = {"", "no", "n", "0", "false"}
_CODE_LIKE = re.compile(r"^[A-Za-z0-9]{2,6}-[A-Za-z]{0,3}\d{2,4}$")
_PHOTO_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,120}$")


def _decode(data: bytes) -> str:
    if not data or not data.strip():
        raise ImportRefused("The file is empty.")
    if len(data) > MAX_BYTES:
        raise ImportRefused("The file is too big (over %d MB). Split it into smaller files."
                            % (MAX_BYTES // (1024 * 1024)))
    if data[:4] == b"PK\x03\x04":
        raise ImportRefused("This is an Excel workbook or a zip, not a CSV file. In Excel choose "
                            "Save As and pick CSV UTF-8.")
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            raise ImportRefused("The file cannot be read as text. Save it again as CSV UTF-8.") from None
    if b"\x00" in data[:4096] or data[:4] in (b"%PDF", b"\x89PNG", b"\xd0\xcf\x11\xe0") or data[:2] == b"\xff\xd8":
        raise ImportRefused("This is not a text file. Pick a CSV file (in Excel: Save As, CSV UTF-8).")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ImportRefused("The file is not saved as UTF-8, so some letters would come out wrong. "
                            "In Excel choose Save As and pick CSV UTF-8, then try again.") from None
    if any(ord(ch) < 32 and ch not in "\t\r\n" for ch in text[:4096]):
        raise ImportRefused("This is not a text file. Pick a CSV file (in Excel: Save As, CSV UTF-8).")
    return text


def _delimiter(text: str) -> str:
    """Only the separator is guessed, from the first line; quoting is always the standard kind."""
    first = next((line for line in text.splitlines() if line.strip()), "")
    plain = re.sub(r'"[^"]*"', "", first)
    best = max(",;\t|", key=lambda ch: plain.count(ch))
    return best if plain.count(best) else ","


def read_table(data: bytes):
    """-> (columns: {field: index}, records: [(line, cells)], unknown header names)."""
    text = _decode(data)

    class _Dialect(csv.excel):
        delimiter = _delimiter(text)

    reader = csv.reader(io.StringIO(text, newline=""), dialect=_Dialect)
    header, records, last_line = None, [], 0
    try:
        for cells in reader:
            line, last_line = last_line + 1, reader.line_num
            if not any(cell.strip() for cell in cells):
                continue
            if header is None:
                header = cells
                continue
            records.append((line, cells))
            if len(records) > MAX_ROWS:
                raise ImportRefused("The file has more than %s rows. The most one import takes is %s: "
                                    "split the file." % (format(MAX_ROWS, ","), format(MAX_ROWS, ",")))
    except csv.Error:
        raise ImportRefused("The file is not a readable CSV (line %d). Save it again as CSV UTF-8."
                            % (reader.line_num or 1)) from None
    columns, unknown = {}, []
    for index, title in enumerate(header or []):
        field = _FIELD_BY_HEADER.get(_norm(unprotect(title.strip())))
        if field is None:
            if title.strip():
                unknown.append(title.strip())
        elif field not in columns:
            columns[field] = index
    if "name" not in columns and "set_code" not in columns:
        shown = ", ".join(c.strip()[:30] for c in (header or [])[:6])
        raise ImportRefused("The first row must hold column names, with at least Name or Set code "
                            "(others: Rarity, Edition, Condition, Language, Quantity, Paid, List, Notes, "
                            "Date). The first row here is: %s" % (shown or "empty"))
    if not records:
        raise ImportRefused("The file has column names but no rows of cards.")
    return columns, records, unknown


def _money_in(text):
    """Typed dollars -> whole cents, None for an empty cell (or only a $ sign). Raises money.MoneyError,
    whose text says what the app would not guess at. The same reader as the seller export uses."""
    return money_rules.parse(text, max_cents=1_000_000_000)


def _whole_text(text) -> bool:
    """Plain digits that int() can take: not a superscript 2, not a 5000-digit number."""
    return text.isascii() and text.isdigit() and len(text) <= 12


class _FutureDate(ValueError):
    pass


def _date_in(text, today=None):
    text = text.strip()
    if not text:
        return None
    match = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", text)
    if match:
        y, m, d = (int(g) for g in match.groups())
    else:
        match = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", text)          # US style month/day/year
        if not match:
            raise ValueError(text)
        m, d, y = (int(g) for g in match.groups())
    day = date(y, m, d).isoformat()                                          # ValueError when not a real day
    if day > (today or db.today()):
        raise _FutureDate(day)
    return day


class _Lookup:
    """Reference look-ups for one import, cached."""

    def __init__(self, conn):
        self.conn = conn
        self._by_code, self._by_name = {}, {}
        self.lists = {row["name"].casefold(): (row["list_id"], row["name"])
                      for row in conn.execute("SELECT list_id, name FROM lists")}

    _SQL = ("SELECT p.printing_id, p.card_id, p.set_code, p.set_name, p.rarity, p.rarity_raw, c.name "
            "FROM printings p JOIN cards c ON c.card_id = p.card_id ")

    def by_code(self, code):
        if code not in self._by_code:
            self._by_code[code] = [dict(r) for r in self.conn.execute(
                self._SQL + "WHERE p.set_code = ? COLLATE NOCASE ORDER BY p.printing_id", (code,))]
        return self._by_code[code]

    def by_name(self, name):
        key = name.casefold()
        if key not in self._by_name:
            self._by_name[key] = [dict(r) for r in self.conn.execute(
                self._SQL + "WHERE c.name = ? COLLATE NOCASE ORDER BY p.printing_id", (name,))]
        return self._by_name[key]

    def products(self, printing_id) -> set:
        """Ids of the TCGplayer products tied to a printing (the versions the owner can pick from)."""
        from . import tcgcsv
        return {p["product_id"] for p in tcgcsv.products_for_printing(self.conn, printing_id)}

    def card_id_for(self, name):
        row = self.conn.execute("SELECT card_id FROM cards WHERE name = ? COLLATE NOCASE", (name,)).fetchone()
        return row[0] if row else None


def _match_rarity(text, printings):
    """The printings whose rarity is what the cell says (canonical name, the source's spelling, a short form)."""
    want = _norm(text)
    wants = {want, _norm(_RARITY_SHORT.get(want, "")), want + "rare"} - {""}
    return [p for p in printings if _norm(p["rarity"]) in wants or _norm(p["rarity_raw"]) in wants]


def _names(printings):
    return sorted({p["name"] for p in printings})


def _rarities(printings):
    return ", ".join(sorted({p["rarity"] for p in printings}))


def _parse_row(look, columns, line, cells, default_list):
    def cell(field):
        index = columns.get(field)
        if index is None or index >= len(cells):
            return ""
        return unprotect(cells[index].strip()).strip().replace("\r\n", "\n").replace("\r", "\n")

    parsed, notes = {}, []
    row = {"line": line, "status": "ok", "message": "", "parsed": parsed}

    def fail(message, status="error"):
        row["status"], row["message"] = status, message
        return row

    name, code, rarity_text = cell("name"), cell("set_code").upper().replace(" ", ""), cell("rarity")
    set_name = cell("set_name")
    if not code and _CODE_LIKE.match(set_name) and "set_code" not in columns:
        code, set_name = set_name.upper(), ""
    parsed.update(name=name, set_code=code, set_name=set_name, rarity=rarity_text)

    state = cell("status").casefold()
    if state in ("sold", "deleted"):
        return fail("This row is a %s card. Sold and deleted cards come back with a backup restore, "
                    "not with a CSV import." % state)
    if not name and not code:
        return fail("The row has no set code and no card name.")

    # ---- the plain fields first, so every mistake in the row is worded the same way with or without a match
    try:
        edition = _EDITION_WORDS[_norm(cell("edition"))]
    except KeyError:
        return fail("Unknown edition: %s. Use 1st Edition, Unlimited or Limited (or leave it empty)."
                    % cell("edition")[:40])
    condition_text = cell("condition")
    if not condition_text:
        condition = _setting(look.conn, "default_condition", "NM")
        condition = condition if condition in CONDITIONS else "NM"
        notes.append("No condition given: taken as %s." % CONDITION_WORDS[condition])
    else:
        condition = _CONDITION_WORDS.get(_norm(condition_text))
        if condition is None:
            return fail("Unknown condition: %s. Use NM, LP, MP, HP or DMG." % condition_text[:40])
    language_text = cell("language")
    if language_text:
        language = _LANGUAGE_WORDS.get(_norm(language_text))
        if language is None:
            return fail("Unknown language: %s. Use one of: %s." % (language_text[:40], ", ".join(LANGUAGES)))
    else:
        language = language_from_code(code)
    quantity_text = cell("quantity")
    if not quantity_text:
        quantity = 1
    else:
        match = re.fullmatch(r"(-?[0-9]{1,12})(?:\.0{1,6})?\s*[xX]?", quantity_text)
        if not match:
            return fail("The quantity must be a whole number, not: %s." % quantity_text[:40])
        quantity = int(match.group(1))
        if quantity < 1:
            return fail("The quantity is %d. It must be 1 or more." % quantity)
        if quantity > 100000:
            return fail("The quantity %d is too large to be one row of cards." % quantity)
    costs = {}
    for field, key, label in (("paid", "paid_total_cents", "paid amount"),
                              ("grading_fee", "grading_fee_cents", "grading fee"),
                              ("grading_ship", "grading_ship_cents", "grading shipping"),
                              ("insurance", "insurance_cents", "insurance amount")):
        try:
            costs[key] = _money_in(cell(field))
        except money_rules.MoneyError as exc:
            return fail("The %s %s" % (label, exc))
    if costs["paid_total_cents"] is None and cell("paid_each"):
        try:
            each = _money_in(cell("paid_each"))
        except money_rules.MoneyError as exc:
            return fail("The paid amount for each card %s" % exc)
        if each is not None:                           # a cell with only a $ sign is "not entered"
            costs["paid_total_cents"] = each * quantity
    try:
        acquired = _date_in(cell("date"))
    except _FutureDate as exc:
        return fail("The date %s is in the future. A card cannot be bought on a day that has not come yet."
                    % exc)
    except ValueError:
        return fail("The date must look like 2026-03-15 or 3/15/2026, not: %s." % cell("date")[:40])
    grader_text, grade = cell("grader"), cell("grade")
    graded_flag = _norm(cell("graded"))
    if graded_flag not in _TRUE and graded_flag not in _FALSE:
        return fail("Graded must be yes or no, not: %s." % cell("graded")[:40])
    grader = None
    if grader_text or grade or graded_flag in _TRUE:
        grader = _GRADER_WORDS.get(_norm(grader_text))
        if grader is None:
            return fail("A graded card needs a grader (one of: %s)%s." % (
                ", ".join(GRADERS), ", not: " + grader_text[:40] if grader_text else ""))
        if not grade:
            return fail("A graded card needs its grade, for example 9.5.")
        if len(grade) > 20:
            return fail("The grade is too long.")
    flags = {}
    for field in ("extended_art", "flagged_fake"):
        value = _norm(cell(field))
        if value not in _TRUE and value not in _FALSE:
            return fail("%s must be yes or no, not: %s." % (field.replace("_", " ").capitalize(),
                                                            cell(field)[:40]))
        flags[field] = value in _TRUE

    list_text = cell("list")
    if list_text:
        known = look.lists.get(list_text.casefold())
        parsed["list"] = known[1] if known else list_text[:80]
        parsed["list_id"] = known[0] if known else None
        if not known:
            parsed["list_new"] = True
            notes.append("The list %s is new and will be made." % list_text[:80])
    else:
        parsed["list"], parsed["list_id"] = default_list[1], default_list[0]

    parsed.update(edition=edition, language=language, condition=condition, quantity=quantity,
                  acquired_on=acquired, is_graded=grader is not None, grader=grader,
                  grade=grade if grader else None, cert_number=cell("cert") or None,
                  notes=cell("notes") or None, printing_id=None, **costs, **flags)

    # ---- which printing
    def unknown(message):
        parsed["manual"] = bool(name)
        return fail(message, "unknown_card")

    if code:
        found = look.by_code(code)
        if not found:
            return unknown("The set code %s is not in the card data%s." % (
                code, " (it can be added as a temporary entry)" if name else
                ". Add the card name to keep it as a temporary entry"))
        if name:
            same = [p for p in found if _norm(p["name"]) == _norm(name)]
            if same:
                found = same
            elif len({p["card_id"] for p in found}) == 1:
                notes.append("The file calls this card %s; the card data says %s is %s."
                             % (name[:60], code, found[0]["name"]))
            else:
                return fail("%s belongs to more than one card (%s) and the name %s matches none of them."
                            % (code, "; ".join(_names(found)), name[:60]))
    else:
        found = look.by_name(name)
        if not found:
            return unknown("The row has no set code and the card data has no printing of a card called "
                           "%s." % name[:60])
        if len(found) > 1 and not (rarity_text and len(_match_rarity(rarity_text, found)) == 1
                                   and len({p["set_code"] for p in found}) == 1):
            return fail("The set code is missing. %s has %d printings, so the app cannot tell which "
                        "one this is." % (found[0]["name"], len(found)))
    if rarity_text:
        fits = _match_rarity(rarity_text, found)
        if not fits:
            return fail("%s does not come as %s. It comes as: %s." % (
                code or found[0]["name"], rarity_text[:40], _rarities(found)))
        found = fits
    if len({p["card_id"] for p in found}) > 1:
        return fail("%s belongs to more than one card (%s). Add the card name."
                    % (code, "; ".join(_names(found))))
    if len(found) > 1:
        return fail("%s comes in more than one rarity (%s). Add the rarity." % (
            code or found[0]["name"], _rarities(found)))
    hit = found[0]
    if not rarity_text:
        notes.append("Rarity filled in: %s." % hit["rarity"])
    parsed.update(printing_id=hit["printing_id"], card_id=hit["card_id"], name=hit["name"],
                  set_code=hit["set_code"], set_name=hit["set_name"] or set_name, rarity=hit["rarity"])

    image = cell("image_id")
    if _whole_text(image) and look.conn.execute("SELECT 1 FROM artworks WHERE image_id = ? AND card_id = ?",
                                             (int(image), hit["card_id"])).fetchone():
        parsed["image_id"] = int(image)
    version = cell("tcg_product_id")
    if version:
        if _whole_text(version) and int(version) in look.products(hit["printing_id"]):
            parsed["tcg_product_id"] = int(version)
        else:
            notes.append("The version in the file does not belong to this printing, so it is left open.")
    photo = cell("photo")
    if photo and _PHOTO_NAME.match(photo):
        from . import paths
        if (paths.photos_dir() / photo).is_file():
            parsed["photo"] = photo
    row["message"] = " ".join(notes)
    return row


def _fingerprint(identity, d, list_name):
    return (identity, d.get("edition") or "Unknown", d.get("language") or "EN", d.get("condition") or "NM",
            1 if d.get("is_graded") else 0, d.get("grader") or "", d.get("grade") or "",
            d.get("cert_number") or "", 1 if d.get("extended_art") else 0, int(d.get("quantity") or 0),
            d.get("paid_total_cents"), d.get("acquired_on") or "", (list_name or "").casefold(),
            d.get("notes") or "", d.get("tcg_product_id") or 0)


def _existing_fingerprints(conn) -> set:
    """What is in the collection now, plus what earlier imports added (so a row the owner edited after an
    import is still recognised). Deleted rows and undone imports do not count."""
    lists = {r["list_id"]: r["name"] for r in conn.execute("SELECT list_id, name FROM lists")}
    manual = {r["manual_id"]: ("m", _norm(r["name"]), (r["set_code"] or "").upper())
              for r in conn.execute("SELECT manual_id, name, set_code FROM manual_cards")}

    def identity(d):
        if d.get("printing_id") is not None:
            return ("p", d["printing_id"])
        return manual.get(d.get("manual_id"))

    seen, alive = set(), set()
    for r in conn.execute("SELECT * FROM items WHERE status = 'owned'"):
        d = dict(r)
        alive.add(d["item_id"])
        seen.add(_fingerprint(identity(d), d, lists.get(d["list_id"])))
    for r in conn.execute("SELECT item_id, after_json FROM change_log WHERE action = 'import' AND undone = 0 "
                          "AND after_json IS NOT NULL"):
        if r["item_id"] not in alive:
            continue
        try:
            d = json.loads(r["after_json"])
        except ValueError:
            continue
        if isinstance(d, dict):
            seen.add(_fingerprint(identity(d), d, lists.get(d.get("list_id"))))
    return seen


def _row_identity(parsed):
    if parsed.get("printing_id") is not None:
        return ("p", parsed["printing_id"])
    return ("m", _norm(parsed.get("name")), (parsed.get("set_code") or "").upper())


def preview(conn, data: bytes, *, add_duplicates=False, manual_unknown=False, list_id=None) -> dict:
    """Read and judge every row. Writes nothing."""
    columns, records, unknown_columns = read_table(data)
    look = _Lookup(conn)
    default_list = (None, None)
    if list_id is None:
        list_id = _setting(conn, "default_list_id")
    if list_id is None:
        from . import collection
        list_id = collection.home_list_id(conn)          # every card is in a profile
    if list_id is not None:
        found = conn.execute("SELECT list_id, name FROM lists WHERE list_id = ?", (list_id,)).fetchone()
        if found is None:
            raise ImportRefused("That list does not exist.", 404)
        default_list = (found["list_id"], found["name"])
    seen = _existing_fingerprints(conn)
    rows = []
    for line, cells in records:
        row = _parse_row(look, columns, line, cells, default_list)
        parsed = row["parsed"]
        row["will_add"] = False
        if row["status"] == "ok" or (row["status"] == "unknown_card" and parsed.get("manual")):
            mark = _fingerprint(_row_identity(parsed), parsed, parsed.get("list"))
            if mark in seen:
                row["was"] = row["status"]
                row["status"] = "duplicate"
                row["message"] = ("The same card with the same details is already in the collection or "
                                  "earlier in this file." + (" Added anyway, as you asked." if add_duplicates
                                                             else " Left out."))
                row["will_add"] = add_duplicates and (row["was"] == "ok" or manual_unknown)
            else:
                seen.add(mark)
                row["will_add"] = row["status"] == "ok" or manual_unknown
        rows.append(row)
    counts = {"total": len(rows), "ok": 0, "error": 0, "duplicate": 0, "unknown_card": 0}
    for row in rows:
        counts[row["status"]] += 1
    counts["will_add"] = sum(1 for r in rows if r["will_add"])
    counts["cards"] = sum(r["parsed"]["quantity"] for r in rows if r["will_add"])
    notes = ["A paid amount is read as the total for the row, not per card.",
             "Imported rows are kept as their own rows; nothing is merged into cards you already have."]
    if unknown_columns:
        notes.append("Columns the app does not use: %s." % ", ".join(c[:30] for c in unknown_columns[:12]))
    return {"rows": rows, "counts": counts, "batch_id": None, "dry_run": True, "notes": notes,
            "limit_rows": MAX_ROWS}


def _collection():
    try:
        from . import collection
    except ImportError:
        raise ImportRefused("The collection part of the app is not installed, so nothing can be added.",
                            503) from None
    return collection


def _item_fields(parsed, list_id):
    fields = {"edition": parsed["edition"], "language": parsed["language"], "condition": parsed["condition"],
              "quantity": parsed["quantity"], "merge": False}
    if list_id is not None:
        fields["list_id"] = list_id
    if parsed["is_graded"]:
        fields.update(is_graded=True, grader=parsed["grader"], grade=parsed["grade"])
    for key in ("cert_number", "notes", "acquired_on", "image_id", "photo", "paid_total_cents",
                "grading_fee_cents", "grading_ship_cents", "insurance_cents", "tcg_product_id"):
        if parsed.get(key) is not None:
            fields[key] = parsed[key]
    for key in ("extended_art", "flagged_fake"):
        if parsed.get(key):
            fields[key] = True
    return fields


def ensure_list(conn, name) -> int:
    row = conn.execute("SELECT list_id FROM lists WHERE name = ? COLLATE NOCASE", (name,)).fetchone()
    if row:
        return row[0]
    sort = conn.execute("SELECT COALESCE(MAX(sort), 0) + 1 FROM lists").fetchone()[0]
    return conn.execute("INSERT INTO lists (name, sort) VALUES (?, ?)", (name, sort)).lastrowid


def _ensure_manual(conn, look, parsed) -> int:
    code = parsed.get("set_code") or None
    for r in conn.execute("SELECT manual_id, name, set_code, rarity FROM manual_cards "
                          "WHERE linked_printing_id IS NULL"):
        if (_norm(r["name"]) == _norm(parsed["name"]) and (r["set_code"] or "").upper() == (code or "")
                and _norm(r["rarity"]) == _norm(parsed.get("rarity"))):
            return r["manual_id"]
    return conn.execute(
        "INSERT INTO manual_cards (name, card_id, set_code, set_name, rarity, note, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (parsed["name"], look.card_id_for(parsed["name"]), code, parsed.get("set_name") or None,
         parsed.get("rarity") or None, "Made by a CSV import", db.now_iso())).lastrowid


def new_batch_id() -> str:
    return "import-" + secrets.token_hex(6)


def _public(result):
    for row in result["rows"]:
        row.pop("was", None)
    return result


class _Undo(Exception):
    """Raised inside the trial transaction of a dry run so everything in it is rolled back."""


def _apply(conn, collection, result, look, keep: bool) -> list:
    """Add every row marked will_add in ONE transaction. keep=False is the dry run's trial: the same checks
    the real import runs (collection.add_item's own), then all of it rolled back, so nothing is written.
    -> the new item ids."""
    todo = [r for r in result["rows"] if r["will_add"]]
    batch_id = new_batch_id()
    added, item_ids, lists = {"rows": 0, "cards": 0}, [], {}
    result["change_id"] = None
    try:
        with db.tx(conn):
            for row in todo:
                parsed = row["parsed"]
                fields = _item_fields(parsed, parsed.get("list_id"))
                if parsed.get("list") and parsed.get("list_id") is None:
                    key = parsed["list"].casefold()
                    if key not in lists:
                        lists[key] = ensure_list(conn, parsed["list"])
                    fields["list_id"] = lists[key]
                if parsed.get("printing_id") is not None:
                    fields["printing_id"] = parsed["printing_id"]
                else:
                    fields["manual_id"] = _ensure_manual(conn, look, parsed)
                try:
                    answer = collection.add_item(conn, fields, batch_id=batch_id, action="import")
                except collection.ValidationError as exc:
                    row["status"], row["message"], row["will_add"] = "error", str(exc), False
                    continue
                added["rows"] += 1
                added["cards"] += parsed["quantity"]
                if keep:
                    row["item_id"] = (answer.get("item") or {}).get("item_id")
                    item_ids.append(row["item_id"])
                    result["change_id"] = answer.get("change_id", result["change_id"])
                    if parsed.get("list_new"):
                        parsed["list_id"] = fields["list_id"]
                    if row["status"] == "unknown_card":
                        row["message"] = ("Added as a temporary entry. Link it when the set shows up in "
                                          "the card data.")
            if not keep:
                raise _Undo()
    except _Undo:
        pass
    counts = {"total": len(result["rows"]), "ok": 0, "error": 0, "duplicate": 0, "unknown_card": 0}
    for row in result["rows"]:
        counts[row["status"]] += 1
    counts["will_add"], counts["cards"] = added["rows"], added["cards"]
    result["counts"] = counts
    if keep:
        result["added"] = added
        result["batch_id"] = batch_id if added["rows"] else None
    return item_ids


def import_csv(conn, data: bytes, *, dry_run=True, add_duplicates=False, manual_unknown=False,
               list_id=None) -> dict:
    result = preview(conn, data, add_duplicates=add_duplicates, manual_unknown=manual_unknown,
                     list_id=list_id)
    look = _Lookup(conn)
    if dry_run:
        try:
            collection = _collection()
        except ImportRefused:
            return _public(result)                     # judged by this module's own checks only
        _apply(conn, collection, result, look, keep=False)
        return _public(result)
    collection = _collection()
    result.update(dry_run=False, added={"rows": 0, "cards": 0}, backup=None, change_id=None)
    if not any(r["will_add"] for r in result["rows"]):
        result["message"] = "Nothing was added: no row in the file can be imported as it is."
        return _public(result)

    from . import backup
    try:
        result["backup"] = backup.create("before-import")["name"]
    except Exception as exc:                                   # no safety copy, no import
        raise ImportRefused("The backup before the import could not be made, so nothing was imported "
                            "(%s)." % (str(exc)[:200] or "the reason is not known"), 500) from None
    item_ids = _apply(conn, collection, result, look, keep=True)
    revalue(conn, item_ids)
    result["message"] = ("Added %d cards in %d rows. One undo takes the whole import out again. "
                         "A backup was made first: %s." % (result["added"]["cards"], result["added"]["rows"],
                                                           result["backup"]))
    return _public(result)


def revalue(conn, item_ids) -> None:
    """Price the new rows (the collection module skips this inside a transaction). Never stops an import."""
    if not item_ids:
        return
    try:
        from . import valuation
        valuation.revalue(conn, item_ids)
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
