"""The owner's collection: add, edit, delete, restore, sell, move, merge, undo. Stdlib only.

Rules (CONTRACT.md section 4):
  - An item is one exact printing + edition + language + condition + graded details + list, with a quantity of
    1 or more and cost totals for the whole row. Different printings are never merged.
  - Every change writes a change_log row (the whole row before and after) in the same transaction.
  - Deleting is soft (status 'deleted'). Selling part of a row splits it; costs are shared out in whole cents
    and the row that stays keeps the rounding difference, so no cent is ever lost.
  - Undo puts the row back exactly as it was. It is refused when the row changed since.
  - A cost that was not entered is unknown, never 0: copies with a paid amount and copies without one are
    kept as two rows (add and merge), and totals come from money.py, the same sums the Value screen uses.
  - A sold row is a record of a sale: only its sale details, costs and notes can be corrected.

Every function takes an open connection. When the caller is already inside `with db.tx(conn):` the work joins
that transaction (an import can wrap many add_item calls in one); otherwise each call is its own transaction.
Prices are worked out again after a change (valuation.revalue) only when the call owns its transaction: a
caller that wraps its own transaction calls valuation.revalue itself after it commits.

Refusals raise ValidationError (plain words for the owner; .http_status says 400, 404 or 409).
"""
from __future__ import annotations

import json
import re
import secrets
import sys
from contextlib import contextmanager
from datetime import date

from . import db, money, refdata, settings, tcgcsv, tcgphoto

EDITIONS = ("1st Edition", "Unlimited", "Limited", "Unknown")
LANGUAGES = settings.LANGUAGES
CONDITIONS = settings.CONDITIONS
GRADERS = ("PSA", "BGS", "CGC", "SGC", "Other")
PLATFORMS = ("Whatnot", "TCGplayer", "eBay", "In person", "Other")
STATUSES = ("owned", "sold", "deleted")
CONDITION_NAMES = {"NM": "Near Mint", "LP": "Lightly Played", "MP": "Moderately Played", "HP": "Heavily Played",
                   "DMG": "Damaged"}

ITEM_COLUMNS = (
    "item_id", "printing_id", "manual_id", "edition", "language", "condition", "quantity", "list_id", "is_graded",
    "grader", "grade", "cert_number", "extended_art", "image_id", "tcg_product_id", "flagged_fake", "notes",
    "photo", "cutout", "picture_pick", "paid_total_cents", "grading_fee_cents", "grading_ship_cents",
    "insurance_cents", "ask_cents", "acquired_on", "status",
    "sold_total_cents", "sold_fees_cents", "sold_on", "sold_platform", "created_at", "updated_at",
)
COST_COLUMNS = ("paid_total_cents", "grading_fee_cents", "grading_ship_cents", "insurance_cents")
INPUT_FIELDS = (
    "printing_id", "manual_id", "edition", "language", "condition", "quantity", "list_id", "is_graded", "grader",
    "grade", "cert_number", "extended_art", "image_id", "tcg_product_id", "flagged_fake", "notes", "photo",
    "cutout", "picture_pick", "paid_total_cents", "grading_fee_cents", "grading_ship_cents", "insurance_cents",
    "ask_cents", "acquired_on",
)
SOLD_FIELDS = ("sold_total_cents", "sold_fees_cents", "sold_on", "sold_platform")
UNDOABLE = ("add", "edit", "delete", "restore", "merge", "move", "sell", "import", "link")

MAX_QUANTITY = 100_000
MAX_CENTS = 100_000_000_00            # $100,000,000: anything above is a typing slip
PHOTO_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}\.(?:jpg|jpeg|png|heic|heif|webp)")
CUTOUT_NAME = re.compile(r"[0-9a-f]{32}\.jpg")       # the names scan/cutout.py gives
# The owner's own choice of picture for a row: an artwork (image_id), their photo (cutout), or TCGplayer's
# photo of the printing. None = they chose nothing, and the order rule in _picture() decides.
PICTURE_PICKS = ("art", "photo", "tcg")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_GRADE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .+-]{0,11}")
_SET_CODE = re.compile(r"[A-Z0-9][A-Z0-9-]{1,19}")

LABELS = {
    "printing_id": "printing", "manual_id": "temporary card", "edition": "edition", "language": "language",
    "condition": "condition", "quantity": "quantity", "list_id": "list", "is_graded": "graded", "grader": "grader",
    "grade": "grade", "cert_number": "certificate number", "extended_art": "extended art", "image_id": "picture",
    "tcg_product_id": "version",
    "flagged_fake": "fake / proxy flag", "notes": "notes", "photo": "photo", "cutout": "your photo as the picture",
    "picture_pick": "picture",
    "paid_total_cents": "price paid",
    "grading_fee_cents": "grading fee", "grading_ship_cents": "grading shipping", "insurance_cents": "insurance",
    "ask_cents": "your asking price",
    "acquired_on": "date bought", "sold_total_cents": "sold for", "sold_fees_cents": "selling fees",
    "sold_on": "date sold", "sold_platform": "place it was sold",
}
# what can still be corrected on a row that was sold
SOLD_EDITABLE = SOLD_FIELDS + COST_COLUMNS + ("acquired_on", "notes")
# the details an estimate depends on: when one changes, the row's stored daily values are for another card
PRICE_KEYS = ("printing_id", "manual_id", "edition", "language", "condition", "is_graded", "grader", "grade",
              "tcg_product_id", "flagged_fake")


class ValidationError(ValueError):
    """A change that is refused. The message is plain words the owner can read."""
    http_status = 400


class NotFound(ValidationError):
    http_status = 404


class Clash(ValidationError):
    """An undo that would overwrite something that changed since."""
    http_status = 409


# ------------------------------------------------------------------------------------------- small helpers

@contextmanager
def _tx(conn):
    """Join the caller's transaction when there is one, else open our own."""
    if conn.in_transaction:
        yield conn
    else:
        with db.tx(conn):
            yield conn


def _revalue(conn, item_ids) -> None:
    """Ask B3's valuation to price these items again. Never stops a change that is already saved."""
    ids = [i for i in dict.fromkeys(item_ids or []) if i is not None]
    if not ids or conn.in_transaction:
        return
    try:
        from . import valuation
    except Exception:
        return
    try:
        valuation.revalue(conn, ids)
    except Exception as exc:                                    # noqa: BLE001  another module's code
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        print("%s collection: prices were not worked out again (%s: %s)" % (
            db.now_iso(), type(exc).__name__, exc), file=sys.stderr, flush=True)


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _row(conn, item_id):
    if not _is_int(item_id):
        return None
    return db.row_dict(conn.execute("SELECT * FROM items WHERE item_id = ?", (item_id,)).fetchone())


def _need(conn, item_id) -> dict:
    row = _row(conn, item_id)
    if row is None:
        raise NotFound("That card is not in the collection.")
    return row


def _insert(conn, row: dict) -> int:
    cols = [c for c in ITEM_COLUMNS if c != "item_id" or row.get("item_id") is not None]
    cur = conn.execute("INSERT INTO items (%s) VALUES (%s)" % (", ".join(cols), ", ".join("?" * len(cols))),
                       [row.get(c) for c in cols])
    return cur.lastrowid


def _write(conn, row: dict) -> None:
    cols = [c for c in ITEM_COLUMNS if c != "item_id"]
    conn.execute("UPDATE items SET %s WHERE item_id = ?" % ", ".join(c + " = ?" for c in cols),
                 [row.get(c) for c in cols] + [row["item_id"]])


def _remove(conn, item_id) -> None:
    """Take a row out for good (only an undo of an add, a merge or a split does this)."""
    conn.execute("DELETE FROM items WHERE item_id = ?", (item_id,))
    conn.execute("DELETE FROM item_current WHERE item_id = ?", (item_id,))


def _log(conn, item_id, action, before, after, summary, batch_id=None) -> int:
    cur = conn.execute(
        "INSERT INTO change_log (at, batch_id, item_id, action, before_json, after_json, summary) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (db.now_iso(), batch_id, item_id, action,
         json.dumps(before, sort_keys=True) if before is not None else None,
         json.dumps(after, sort_keys=True) if after is not None else None, summary[:300]))
    return cur.lastrowid


def new_batch_id() -> str:
    return secrets.token_hex(8)


def _label(conn, row) -> str:
    """'Card name (SET-CODE, Rarity)' for the history lines."""
    found = None
    if row.get("printing_id") is not None:
        found = conn.execute("SELECT c.name, p.set_code, p.rarity FROM printings p JOIN cards c ON c.card_id = "
                             "p.card_id WHERE p.printing_id = ?", (row["printing_id"],)).fetchone()
    if found is None and row.get("manual_id") is not None:
        found = conn.execute("SELECT name, set_code, rarity FROM manual_cards WHERE manual_id = ?",
                             (row["manual_id"],)).fetchone()
    if found is None:
        return "a card"
    extra = ", ".join(x for x in (found[1], found[2]) if x)
    return "%s (%s)" % (found[0], extra) if extra else found[0]


def _add_cents(a, b):
    if a is None and b is None:
        return None
    return (a or 0) + (b or 0)


# ------------------------------------------------------------------------------------------- field checks

def _flag(value, name) -> int:
    if value is True or value is False:
        return int(value)
    if _is_int(value) and value in (0, 1):
        return value
    raise ValidationError("The %s must be yes or no." % LABELS[name])


def _cents(value, name):
    if value is None:
        return None
    if not _is_int(value):
        raise ValidationError("The %s must be an amount in whole cents." % LABELS[name])
    if value < 0:
        raise ValidationError("The %s cannot be negative." % LABELS[name])
    if value > MAX_CENTS:
        raise ValidationError("The %s is too large. Check the number." % LABELS[name])
    return value


def _date(value, name):
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not _DATE.fullmatch(value):
        raise ValidationError("The %s must be a date like 2026-12-08." % LABELS[name])
    try:
        date.fromisoformat(value)
    except ValueError:
        raise ValidationError("The %s is not a real date." % LABELS[name]) from None
    if value > db.today():
        raise ValidationError("The %s (%s) is in the future. Pick today or an earlier day."
                              % (LABELS[name], value))
    return value


def _text(value, name, limit):
    label = LABELS.get(name, name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValidationError("The %s must be text." % label)
    value = value.strip()
    if len(value) > limit:
        raise ValidationError("The %s is too long (at most %d characters)." % (label, limit))
    if any(ord(ch) < 32 and ch not in "\n\t" for ch in value):
        raise ValidationError("The %s has characters that cannot be saved." % label)
    return value or None


def _choice(value, name, allowed):
    if value not in allowed:
        raise ValidationError("The %s must be one of: %s." % (LABELS[name], ", ".join(allowed)))
    return value


def _quantity(value):
    if not _is_int(value):
        raise ValidationError("Quantity must be a whole number, 1 or more.")
    if value < 1:
        raise ValidationError("Quantity must be 1 or more. To take the card out of the collection, delete it.")
    if value > MAX_QUANTITY:
        raise ValidationError("That quantity is too large. Check the number.")
    return value


def _clean(conn, fields: dict, base: dict | None) -> dict:
    """The whole row after applying `fields` to `base` (None = a new row), checked. Raises ValidationError."""
    if not isinstance(fields, dict):
        raise ValidationError("Send the card's details as one object.")
    allowed = set(INPUT_FIELDS) | {"rarity"}
    if base is not None and base["status"] == "sold":
        allowed |= set(SOLD_FIELDS)
    for key in fields:
        if key not in allowed:
            if key in SOLD_FIELDS:
                raise ValidationError("Sale details can only be changed on a card that was sold.")
            raise ValidationError("The app does not know the detail called %s." % str(key)[:40])
    if base is not None and base["status"] == "sold":
        for key in fields:
            if key in SOLD_EDITABLE or key == "rarity" or fields[key] == base.get(key):
                continue
            if key == "quantity":
                raise ValidationError("The quantity of a sold row is the number of copies that were sold, so it "
                                      "cannot be changed. If the sale was entered wrong, undo it or remove it "
                                      "and mark the card as sold again.")
            raise ValidationError("This card was sold. Only the sale details, the costs and the notes can be "
                                  "corrected; the %s cannot." % LABELS.get(key, key))

    now = db.now_iso()
    if base is None:
        prefs = settings.get(conn)
        row = {c: None for c in ITEM_COLUMNS}
        row.update(edition="Unknown", language=prefs["default_language"], condition=prefs["default_condition"],
                   quantity=1, list_id=prefs["default_list_id"], is_graded=0, extended_art=0, flagged_fake=0,
                   status="owned", created_at=now)
    else:
        row = dict(base)
    row["updated_at"] = now

    # which card
    for key in ("printing_id", "manual_id"):
        if key in fields:
            if fields[key] is not None and not _is_int(fields[key]):
                raise ValidationError("The %s is not valid." % LABELS[key])
            row[key] = fields[key]
    printing = manual = None
    if row["manual_id"] is not None:
        manual = conn.execute("SELECT * FROM manual_cards WHERE manual_id = ?", (row["manual_id"],)).fetchone()
        if manual is None:
            raise ValidationError("That temporary card does not exist.")
        if row["printing_id"] is None and manual["linked_printing_id"] is not None and "printing_id" not in fields:
            row["printing_id"] = manual["linked_printing_id"]
    if row["printing_id"] is not None:
        printing = conn.execute("SELECT * FROM printings WHERE printing_id = ?", (row["printing_id"],)).fetchone()
        if printing is None:
            raise ValidationError("That printing is not in the card data. Search for the card again.")
    if printing is None and manual is None:
        raise ValidationError("Pick a card first (a printing, or a temporary card for a set that is not listed yet).")
    if fields.get("rarity") is not None:
        fixed = printing["rarity"] if printing is not None else manual["rarity"]
        if fields["rarity"] != fixed:
            raise ValidationError("The rarity comes with the printing (this one is %s). To change it, pick the "
                                  "printing of this card that has the rarity you want." % (fixed or "not set"))

    if "edition" in fields:
        row["edition"] = _choice(fields["edition"], "edition", EDITIONS)
    # an edition the printing was never made in would sit at "no price data" for ever (Unknown stays allowed)
    if printing is not None and row["edition"] != "Unknown" and (
            base is None or row["edition"] != base["edition"] or row["printing_id"] != base["printing_id"]):
        made = [r[0] for r in conn.execute("SELECT edition FROM printing_editions WHERE printing_id = ? "
                                           "ORDER BY edition", (row["printing_id"],))]
        if made and row["edition"] not in made:
            raise ValidationError("%s (%s) was not printed as %s. It comes as: %s. Pick one of those, or "
                                  "Unknown when you are not sure." % (
                                      printing["set_code"], printing["rarity"], row["edition"], ", ".join(made)))
    if "language" in fields:
        row["language"] = _choice(fields["language"], "language", LANGUAGES)
    if "condition" in fields:
        row["condition"] = _choice(fields["condition"], "condition", CONDITIONS)
    if "quantity" in fields:
        row["quantity"] = _quantity(fields["quantity"])
    if "list_id" in fields:
        row["list_id"] = fields["list_id"]
        if row["list_id"] is not None and not _is_int(row["list_id"]):
            raise ValidationError("The list is not valid.")
    if row["list_id"] is not None and (base is None or row["list_id"] != base["list_id"]):
        if conn.execute("SELECT 1 FROM lists WHERE list_id = ?", (row["list_id"],)).fetchone() is None:
            if "list_id" in fields:
                raise ValidationError("That list does not exist.")
            row["list_id"] = None
    if row["list_id"] is None and (base is None or "list_id" in fields):     # every card is in a profile
        if base is not None and base["list_id"] is not None:
            raise ValidationError(STAY_IN_PROFILE)
        row["list_id"] = home_list_id(conn, create=True)
        if row["list_id"] is None:
            raise ValidationError(NEED_PROFILE)

    # graded details
    if "is_graded" in fields:
        row["is_graded"] = _flag(fields["is_graded"], "is_graded")
    if row["is_graded"]:
        if "grader" in fields:
            row["grader"] = fields["grader"]
        if "grade" in fields:
            row["grade"] = fields["grade"]
        if "cert_number" in fields:
            row["cert_number"] = _text(fields["cert_number"], "cert_number", 40)
        if row["grader"] is None or row["grade"] is None or row["grade"] == "":
            raise ValidationError("A graded card needs its grader (PSA, BGS, CGC, SGC or Other) and its grade.")
        _choice(row["grader"], "grader", GRADERS)
        if _is_int(row["grade"]) or isinstance(row["grade"], float):
            row["grade"] = ("%g" % row["grade"])
        if not isinstance(row["grade"], str) or not _GRADE.fullmatch(row["grade"].strip()):
            raise ValidationError("The grade must be short, like 10, 9.5 or 8.")
        row["grade"] = row["grade"].strip()
    else:
        for key in ("grader", "grade", "cert_number"):
            if fields.get(key) not in (None, ""):
                raise ValidationError("Tick Graded first to enter a %s." % LABELS[key])
            row[key] = None

    if "extended_art" in fields:
        row["extended_art"] = _flag(fields["extended_art"], "extended_art")
    if "flagged_fake" in fields:
        row["flagged_fake"] = _flag(fields["flagged_fake"], "flagged_fake")
    if "image_id" in fields:
        row["image_id"] = fields["image_id"]
        if row["image_id"] is not None:
            card_id = printing["card_id"] if printing is not None else manual["card_id"]
            art = None
            if _is_int(row["image_id"]):
                art = conn.execute("SELECT card_id FROM artworks WHERE image_id = ?", (row["image_id"],)).fetchone()
            if art is None or (card_id is not None and art["card_id"] != card_id):
                raise ValidationError("That picture does not belong to this card.")
    # which version (TCGplayer product), when the printing is sold as more than one
    moved = base is not None and row["printing_id"] != base["printing_id"]
    if "tcg_product_id" in fields:
        row["tcg_product_id"] = fields["tcg_product_id"]
    elif moved:
        row["tcg_product_id"] = None                      # another printing: the old pick says nothing about it
    if row["tcg_product_id"] is not None and ("tcg_product_id" in fields or moved):
        if printing is None:
            raise ValidationError("A temporary card has no versions to pick from. Leave the version empty.")
        allowed_ids = [p["product_id"] for p in tcgcsv.products_for_printing(conn, row["printing_id"])]
        if not _is_int(row["tcg_product_id"]) or row["tcg_product_id"] not in allowed_ids:
            raise ValidationError("That version does not belong to this printing. Pick one of the versions listed "
                                  "for it, or leave it open.")
    if "notes" in fields:
        row["notes"] = _text(fields["notes"], "notes", 2000)
    if "photo" in fields:
        row["photo"] = fields["photo"] or None
        if row["photo"] is not None and (not isinstance(row["photo"], str) or not PHOTO_NAME.fullmatch(row["photo"])):
            raise ValidationError("The photo name is not valid.")
    if "cutout" in fields:
        row["cutout"] = fields["cutout"] or None
        if row["cutout"] is not None and (not isinstance(row["cutout"], str) or not CUTOUT_NAME.fullmatch(row["cutout"])):
            raise ValidationError("The photo name is not valid.")
    if "picture_pick" in fields:
        row["picture_pick"] = fields["picture_pick"] or None
        if row["picture_pick"] is not None and row["picture_pick"] not in PICTURE_PICKS:
            raise ValidationError("The picture choice is not valid.")
    if moved and row["picture_pick"] == "tcg" and "picture_pick" not in fields:
        row["picture_pick"] = None                        # another printing has another photo
    for key in COST_COLUMNS:
        if key in fields:
            row[key] = _cents(fields[key], key)
    if "ask_cents" in fields:                       # what the owner asks for one copy; never the value
        row["ask_cents"] = _cents(fields["ask_cents"], "ask_cents")
    if "acquired_on" in fields:
        row["acquired_on"] = _date(fields["acquired_on"], "acquired_on")

    # sale details (only reachable on a sold row)
    if "sold_total_cents" in fields:
        row["sold_total_cents"] = _cents(fields["sold_total_cents"], "sold_total_cents")
        if row["sold_total_cents"] is None:
            raise ValidationError("Enter what it sold for (0 is fine for a giveaway).")
    if "sold_fees_cents" in fields:
        row["sold_fees_cents"] = _cents(fields["sold_fees_cents"], "sold_fees_cents")
    if "sold_on" in fields:
        row["sold_on"] = _date(fields["sold_on"], "sold_on") or row["sold_on"]
    if "sold_platform" in fields:
        row["sold_platform"] = None if fields["sold_platform"] in (None, "") else _choice(
            fields["sold_platform"], "sold_platform", PLATFORMS)
    return row


# ------------------------------------------------------------------------------------------- reading

_COST = money.COST_SQL
_GAIN = money.GAIN_SQL
_NAME = "COALESCE(c.name, m.name)"
_SET_CODE_SQL = "COALESCE(p.set_code, m.set_code)"
_SET_NAME_SQL = "COALESCE(p.set_name, m.set_name)"
_RARITY_SQL = "COALESCE(p.rarity, m.rarity)"

_FROM = """
FROM items i
LEFT JOIN printings p ON p.printing_id = i.printing_id
LEFT JOIN manual_cards m ON m.manual_id = i.manual_id
LEFT JOIN cards c ON c.card_id = COALESCE(p.card_id, m.card_id)
LEFT JOIN lists l ON l.list_id = i.list_id
LEFT JOIN item_current ic ON ic.item_id = i.item_id
"""
_FROM_SETS = "LEFT JOIN sets s ON s.set_name = " + _SET_NAME_SQL + "\n"
# the product the row is priced from: the owner's pick, else the printing's main one (only the views need it)
_VIEW_FROM = _FROM + "LEFT JOIN tcg_products tp ON tp.product_id = COALESCE(i.tcg_product_id, p.tcg_product_id)\n"

_VIEW = (
    "SELECT i.*, i.image_id AS own_image_id, " + _NAME + " AS name, COALESCE(p.card_id, m.card_id) AS card_id, "
    + _SET_CODE_SQL + " AS set_code, " + _SET_NAME_SQL + " AS set_name, " + _RARITY_SQL + " AS rarity, "
    "c.kind, c.frame, c.attribute, c.level, c.archetype, l.name AS list_name, "
    "COALESCE(i.image_id, (SELECT a.image_id FROM artworks a WHERE a.card_id = c.card_id "
    "  ORDER BY (a.image_id <> a.card_id), a.image_id LIMIT 1)) AS view_image_id, "
    "(SELECT COUNT(*) FROM artworks a WHERE a.card_id = c.card_id) AS art_count, "
    "(i.printing_id IS NULL) AS is_manual, "
    "ic.est_cents, ic.low_cents, ic.high_cents, ic.confidence, ic.basis, ic.as_of, "
    + money.STALE_SQL + " AS stale, " + money.PRICE_ON_SQL + " AS price_on, "
    + money.ASKING_SQL + " AS asking_cents, json_extract(ic.detail_json, '$.asking.label') AS asking_label, "
    + money.PROJECTED_SQL + " AS projected, "
    "json_extract(ic.detail_json, '$.asking.observed_on') AS asking_on, "
    + money.LISTED_ASKING_SQL + " AS tcg_low_cents, " + money.LISTED_ASKING_ON_SQL + " AS tcg_low_on, "
    "ic.est_cents * i.quantity AS total_value_cents, " + _COST + " AS cost_total_cents, "
    "(i.paid_total_cents IS NOT NULL) AS cost_known, " + _GAIN + " AS gain_cents, "
    "tp.product_id AS price_product_id, tp.name AS product_name, tp.group_name AS product_set_name "
)

_SORTS = {
    "name": _NAME + " COLLATE NOCASE",
    "set_code": _SET_CODE_SQL,
    "rarity": _RARITY_SQL,
    "value": "ic.est_cents",
    "total_value": "(ic.est_cents * i.quantity)",
    "quantity": "i.quantity",
    "added": "i.created_at",
    "gain": _GAIN,
}
_FRAMES = ("fusion", "synchro", "xyz", "link", "ritual", "pendulum", "effect", "normal", "spell", "trap", "token",
           "skill")


def _picture(out, photos_on) -> None:
    """Which picture a row shows (CONTRACT.md section 12, the picture order rule):
      1. the owner's own pick: an artwork, their photo, or the photo of the printing;
      2. else TCGplayer's photo of the exact printing, when it is on disk and the owner's switch is on;
      3. else the artwork the scanner was sure of;
      4. else the owner's photo cut to the card;
      5. else the card's first artwork.
    A pick that cannot be shown (its file is gone, the switch is off) falls through to 2 to 5.
    Fills tcg_photo (the kept printing photo's path, or None), picture (a path on this server, or None when
    an artwork is the picture) and picture_source ('tcg', 'photo' or 'art')."""
    product_id = out.get("price_product_id")
    tcg = tcgphoto.url_of(product_id) if photos_on and product_id is not None and tcgphoto.have(product_id) else None
    cut = "/photo/" + out["cutout"] if out["cutout"] else None
    own, pick = out["own_image_id"], out.get("picture_pick")
    if pick == "tcg" and tcg:
        shown = (tcg, "tcg")
    elif pick == "art" and own is not None:
        shown = (None, "art")
    elif pick == "photo" and cut:
        shown = (cut, "photo")
    elif tcg:
        shown = (tcg, "tcg")
    elif own is not None:
        shown = (None, "art")
    elif cut:
        shown = (cut, "photo")
    else:
        shown = (None, "art")
    out["tcg_photo"] = tcg
    out["picture"], out["picture_source"] = shown


def _view(row, photos_on=False) -> dict:
    out = dict(row)
    out["image_id"] = out.pop("view_image_id")
    # image_id: the row's own artwork, else the card's first one (what a page falls back to when the
    # picture's file is gone). picture: what to show instead of it, by the order rule in _picture().
    _picture(out, photos_on)
    out["has_photo"] = bool(out["cutout"] or out["photo"])
    out["is_manual"] = bool(out["is_manual"])
    out["cost_known"] = bool(out["cost_known"])
    out["stale"] = bool(out["stale"])
    out["projected"] = bool(out["projected"])
    if out["status"] != "owned":                     # today's estimate says nothing about a card that left
        for key in ("est_cents", "low_cents", "high_cents", "confidence", "basis", "as_of", "price_on",
                    "asking_cents", "asking_label", "asking_on", "total_value_cents"):
            out[key] = None
        out["stale"] = False
        out["projected"] = False
    out["product_count"] = 0
    out["product_pick_open"] = False
    return out


def _mark_products(conn, views) -> None:
    """Fill product_count and product_pick_open: a printing sold as several TCGplayer products whose row has
    no pick yet. One query for all the rows."""
    ids = sorted({v["printing_id"] for v in views if v["printing_id"] is not None})
    counts = {}
    for start in range(0, len(ids), 500):
        part = ids[start:start + 500]
        for printing_id, n in conn.execute(
                "SELECT p.printing_id, COUNT(*) FROM printings p JOIN tcg_products t ON "
                + tcgcsv.PRODUCT_OF_PRINTING + " WHERE p.printing_id IN (%s) GROUP BY p.printing_id"
                % ", ".join("?" * len(part)), part):
            counts[printing_id] = n
    for v in views:
        v["product_count"] = counts.get(v["printing_id"], 0)
        v["product_pick_open"] = v["product_count"] > 1 and v["tcg_product_id"] is None


def get_item(conn, item_id) -> dict:
    """One ItemView (CONTRACT.md section 6). Raises NotFound."""
    row = None
    if _is_int(item_id):
        row = conn.execute(_VIEW + _VIEW_FROM + " WHERE i.item_id = ?", (item_id,)).fetchone()
    if row is None:
        raise NotFound("That card is not in the collection.")
    view = _view(row, tcgphoto.switch_on(conn))
    _mark_products(conn, [view])
    return view


def _num(filters, key, lo=None, hi=None):
    """A whole number from a filter value that may be text (from the address) or a number. None when absent."""
    value = filters.get(key)
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        value = int(value)
    if isinstance(value, str):
        text = value.strip()
        if not re.fullmatch(r"-?\d{1,12}", text):
            raise ValidationError("%s must be a whole number." % key)
        value = int(text)
    if not _is_int(value):
        raise ValidationError("%s must be a whole number." % key)
    if (lo is not None and value < lo) or (hi is not None and value > hi):
        raise ValidationError("%s is out of range." % key)
    return value


def _where(filters: dict):
    """(sql, params, needs_sets_join) for the list filters."""
    parts, params, sets = [], [], False
    status = filters.get("status") or "owned"
    if status not in STATUSES:
        raise ValidationError("status must be owned, sold or deleted.")
    parts.append("i.status = ?")
    params.append(status)

    list_id = _num(filters, "list_id", 0)
    if list_id is not None:
        if list_id == 0:
            parts.append("i.list_id IS NULL")
        else:
            parts.append("i.list_id = ?")
            params.append(list_id)

    q = " ".join(str(filters.get("q") or "").split())[:80]
    if q:
        like = "%" + refdata.like_escape(q) + "%"
        ors = [_NAME + " LIKE ? ESCAPE '\\'", _SET_NAME_SQL + " LIKE ? ESCAPE '\\'"]
        qp = [like, like]
        key = refdata.norm_code(q)
        if len(key) >= 2 and re.fullmatch(r"[A-Za-z0-9 -]+", q):
            ors.append((refdata.NORM_SQL % _SET_CODE_SQL) + " LIKE ? ESCAPE '\\'")
            qp.append("%" + refdata.like_escape(key) + "%")
        parts.append("(" + " OR ".join(ors) + ")")
        params += qp

    kind = filters.get("kind")
    if kind:
        if kind not in ("Monster", "Spell", "Trap", "Skill", "Token"):
            raise ValidationError("kind must be Monster, Spell or Trap.")
        parts.append("c.kind = ?")
        params.append(kind)
    frame = str(filters.get("frame") or "").lower()
    if frame:
        if frame not in _FRAMES:
            raise ValidationError("frame must be one of: fusion, synchro, xyz, link, ritual, pendulum.")
        if frame == "pendulum":
            parts.append("(c.is_pendulum = 1 OR c.frame LIKE '%pendulum')")
        else:
            parts.append("(c.frame = ? OR c.frame = ?)")
            params += [frame, frame + "_pendulum"]
    for key, expr in (("archetype", "c.archetype"), ("attribute", "c.attribute"), ("set", _SET_NAME_SQL),
                      ("rarity", _RARITY_SQL), ("edition", "i.edition"), ("condition", "i.condition"),
                      ("language", "i.language")):
        value = filters.get(key)
        if value:
            parts.append(expr + " = ?" + (" COLLATE NOCASE" if key in ("archetype", "attribute") else ""))
            params.append(str(value)[:120])
    level = _num(filters, "level", 0, 13)
    if level is not None:
        parts.append("c.level = ?")
        params.append(level)
    year = _num(filters, "year", 1990, 2200)
    if year is not None:
        sets = True
        parts.append("substr(s.tcg_date, 1, 4) = ?")
        params.append("%04d" % year)
    graded = _num(filters, "graded", 0, 1)
    if graded is not None:
        parts.append("i.is_graded = ?")
        params.append(graded)
    low = _num(filters, "min_value", 0)
    if low is not None:
        parts.append("ic.est_cents >= ?")
        params.append(low)
    high = _num(filters, "max_value", 0)
    if high is not None:
        parts.append("ic.est_cents <= ?")
        params.append(high)
    if _num(filters, "flagged", 0, 1):
        parts.append("i.flagged_fake = 1")
    if _num(filters, "no_cost", 0, 1):                      # rows with no paid amount entered (unknown, not 0)
        parts.append("NOT " + money.COST_KNOWN_SQL)
    return " WHERE " + " AND ".join(parts), params, sets


def list_items(conn, filters: dict | None = None) -> dict:
    """A page of ItemViews plus totals for the whole filtered set (CONTRACT.md section 6, GET /api/items)."""
    filters = dict(filters or {})
    where, params, sets = _where(filters)
    source = _FROM + (_FROM_SETS if sets else "")
    sort = filters.get("sort") or "added"
    if sort not in _SORTS:
        raise ValidationError("sort must be one of: %s." % ", ".join(_SORTS))
    direction = str(filters.get("dir") or ("desc" if sort in ("added", "value", "total_value", "gain") else "asc")).lower()
    if direction not in ("asc", "desc"):
        raise ValidationError("dir must be asc or desc.")
    page = _num(filters, "page", 1, 1_000_000) or 1
    page_size = _num(filters, "page_size", 1, 100_000)
    if page_size is None:
        page_size = settings.get(conn)["page_size"]
    page_size = min(page_size, 200)

    totals = _totals(conn, filters.get("status") or "owned", source + where, params)
    expr = _SORTS[sort]
    order = " ORDER BY (%s) IS NULL, %s %s, i.item_id %s" % (expr, expr, direction.upper(), direction.upper())
    # two steps: order the ids first, then build the full view only for the rows of this page
    ids = [r[0] for r in conn.execute("SELECT i.item_id " + source + where + order + " LIMIT ? OFFSET ?",
                                      params + [page_size, (page - 1) * page_size])]
    by_id = {}
    if ids:
        photos_on = tcgphoto.switch_on(conn)
        for r in conn.execute(_VIEW + _VIEW_FROM + " WHERE i.item_id IN (%s)" % ", ".join("?" * len(ids)), ids):
            by_id[r["item_id"]] = _view(r, photos_on)
        _mark_products(conn, list(by_id.values()))
    return {
        "items": [by_id[i] for i in ids if i in by_id],
        "total": totals["rows"], "page": page, "page_size": page_size, "totals": totals,
    }


def _totals(conn, status, source, params) -> dict:
    """Totals for the whole filtered set, from the same sums the Value screen uses (money.py).

    owned: cards, value_cents, cost_cents (cards with a cost entered), cost_unknown_cards, gain_cents (only
    cards with both a price and a cost; gain_cards of them), priced, unpriced, asking_only_cards,
    stale_cards. sold: cards, sold_cents, fees_cents, cost_cents, cost_unknown_cards, profit_cents (only
    cards with a cost; profit_cards of them). deleted: cards."""
    if status == "sold":
        out = money.sold_totals(conn, source, params)
    elif status == "owned":
        out = money.owned_totals(conn, source, params)
    else:
        row = conn.execute("SELECT COUNT(*) AS rows, COALESCE(SUM(i.quantity), 0) AS cards " + source,
                           params).fetchone()
        out = dict(row)
    out["status"] = status
    return out


# ------------------------------------------------------------------------------------------- add / edit

_SAME_CARD = "(i.printing_id IS ? AND (i.printing_id IS NOT NULL OR i.manual_id IS ?))"


def _merge_target(conn, row):
    """An owned row the new copies can join: same printing, edition, language, condition, graded details,
    extended art, flag, list and version (TCGplayer product; an open pick only joins an open pick). Copies
    with a paid amount never join a row without one, or the other way round: the cost of the row would
    then look known when part of it was never entered."""
    return db.row_dict(conn.execute(
        "SELECT i.* FROM items i WHERE i.status = 'owned' AND " + _SAME_CARD + " AND i.edition = ? AND i.language = ? "
        "AND i.condition = ? AND i.is_graded = ? AND i.grader IS ? AND i.grade IS ? AND i.cert_number IS ? "
        "AND i.extended_art = ? AND i.flagged_fake = ? AND i.list_id IS ? AND i.tcg_product_id IS ? "
        "AND (i.paid_total_cents IS NULL) = ? "
        "ORDER BY i.item_id LIMIT 1",
        (row["printing_id"], row["manual_id"], row["edition"], row["language"], row["condition"], row["is_graded"],
         row["grader"], row["grade"], row["cert_number"], row["extended_art"], row["flagged_fake"],
         row["list_id"], row["tcg_product_id"], 1 if row["paid_total_cents"] is None else 0)).fetchone())


def _fill_gaps(after: dict, row: dict) -> None:
    """Rows that join: what the kept row does not know yet comes from the other one. A row that shows the
    owner's own photo (no artwork, a cut-out) keeps showing it: it takes no artwork from the other row."""
    if after["image_id"] is None and after["cutout"] is None:
        after["image_id"] = row["image_id"]
        if after.get("picture_pick") is None and row.get("picture_pick") == "art":
            after["picture_pick"] = "art"
    for key in ("photo", "cutout", "acquired_on"):
        if after[key] is None:
            after[key] = row[key]


def add_item(conn, fields: dict, *, batch_id=None, action="add") -> dict:
    """Add copies of a card. Answers {"item": ItemView, "merged": bool, "change_id": n}.

    fields: as POST /api/items. `merge` (default True) lets the copies join a matching owned row.
    action: "add", or "import" for a row of an import batch (give the batch's batch_id).
    """
    if action not in ("add", "import"):
        raise ValueError("action must be 'add' or 'import'")
    fields = dict(fields) if isinstance(fields, dict) else fields
    merge = True
    if isinstance(fields, dict) and "merge" in fields:
        merge = fields.pop("merge")
        if not isinstance(merge, bool):
            raise ValidationError("merge must be yes or no.")
    with _tx(conn):
        row = _clean(conn, fields, None)
        target = _merge_target(conn, row) if merge else None
        if target is not None:
            after = dict(target)
            after["quantity"] = target["quantity"] + row["quantity"]
            if after["quantity"] > MAX_QUANTITY:
                raise ValidationError("That quantity is too large. Check the number.")
            for key in COST_COLUMNS:
                after[key] = _add_cents(target[key], row[key])
            _fill_gaps(after, row)
            if row["notes"] and row["notes"] != target["notes"]:
                after["notes"] = ((target["notes"] + "\n") if target["notes"] else "") + row["notes"]
                after["notes"] = after["notes"][:2000]
            after["updated_at"] = row["updated_at"]
            _write(conn, after)
            item_id = target["item_id"]
            change_id = _log(conn, item_id, action, target, after, "Added %d more of %s (now %d)" % (
                row["quantity"], _label(conn, after), after["quantity"]), batch_id)
        else:
            item_id = _insert(conn, row)
            row["item_id"] = item_id
            change_id = _log(conn, item_id, action, None, row,
                             "Added %d x %s" % (row["quantity"], _label(conn, row)), batch_id)
    _revalue(conn, [item_id])
    return {"item": get_item(conn, item_id), "merged": target is not None, "change_id": change_id}


def _forget_values(conn, before, after) -> None:
    """Correcting the card's own details (edition, condition, language, grading, version, printing) is not
    a market move. The row's stored daily values were worked out for the old details, so they are dropped:
    gainers, losers and price alerts then only ever compare like with like."""
    if before is None or after is None or any(before.get(k) != after.get(k) for k in PRICE_KEYS):
        item_id = (after or before)["item_id"]
        conn.execute("DELETE FROM item_values WHERE item_id = ?", (item_id,))


def _diff_words(before, after) -> str:
    words = []
    for key in INPUT_FIELDS + SOLD_FIELDS:
        if before.get(key) == after.get(key):
            continue
        old, new = before.get(key), after.get(key)
        if key.endswith("_cents"):
            old, new = (None if v is None else "$%d.%02d" % divmod(v, 100) for v in (old, new))
        if key in ("notes", "photo", "cutout", "picture_pick", "printing_id", "manual_id", "list_id", "image_id",
                   "tcg_product_id"):
            words.append(LABELS[key])
        else:
            words.append("%s %s to %s" % (LABELS[key], "none" if old is None else old, "none" if new is None else new))
    return ", ".join(dict.fromkeys(words))


def update_item(conn, item_id, fields: dict) -> dict:
    """Change a row. Answers {"item": ItemView, "change_id": n} (change_id None when nothing changed)."""
    with _tx(conn):
        before = _need(conn, item_id)
        if before["status"] == "deleted":
            raise ValidationError("This card was deleted. Restore it first, then change it.")
        if isinstance(fields, dict) and fields.get("quantity") == 0:
            raise ValidationError("Quantity must be 1 or more. To take the card out of the collection, delete it.")
        after = _clean(conn, fields, before)
        same = all(before[k] == after[k] for k in ITEM_COLUMNS if k != "updated_at")
        change_id = None
        if not same:
            _write(conn, after)
            change_id = _log(conn, item_id, "edit", before, after,
                             "Changed %s: %s" % (_label(conn, after), _diff_words(before, after)))
            _forget_values(conn, before, after)
    if change_id is not None:
        _revalue(conn, [item_id])
    return {"item": get_item(conn, item_id), "change_id": change_id}


def delete_item(conn, item_id) -> dict:
    """Soft delete: the row stays, marked deleted. Answers {"change_id": n}."""
    with _tx(conn):
        before = _need(conn, item_id)
        if before["status"] == "deleted":
            raise ValidationError("This card is already deleted.")
        after = dict(before, status="deleted", updated_at=db.now_iso())
        _write(conn, after)
        change_id = _log(conn, item_id, "delete", before, after,
                         "Deleted %d x %s" % (before["quantity"], _label(conn, before)))
    return {"change_id": change_id}


def restore_item(conn, item_id) -> dict:
    """Bring a deleted row back as it was (owned, or sold when it was a sold row)."""
    with _tx(conn):
        before = _need(conn, item_id)
        if before["status"] != "deleted":
            raise ValidationError("This card is not deleted, so there is nothing to restore.")
        status = "sold" if before["sold_total_cents"] is not None and before["sold_on"] is not None else "owned"
        after = dict(before, status=status, updated_at=db.now_iso())
        if after["list_id"] is None or conn.execute(
                "SELECT 1 FROM lists WHERE list_id = ?", (after["list_id"],)).fetchone() is None:
            after["list_id"] = home_list_id(conn, create=True)      # its profile is gone: the home profile
        _write(conn, after)
        change_id = _log(conn, item_id, "restore", before, after,
                         "Restored %d x %s" % (before["quantity"], _label(conn, before)))
    _revalue(conn, [item_id])
    return {"item": get_item(conn, item_id), "change_id": change_id}


# ------------------------------------------------------------------------------------------- sell

def sell_item(conn, item_id, fields: dict) -> dict:
    """Sell some or all copies of a row.

    fields: quantity (default: all), sold_total_cents (for the copies sold, required), sold_fees_cents,
    sold_on (default today), sold_platform. Answers {"sold_item", "remaining_item"|None, "change_id"}.
    Selling part of a row splits it: the sold copies become a new row with their share of each cost
    (rounded down to the cent); the row that stays keeps the rest.
    """
    if not isinstance(fields, dict):
        raise ValidationError("Send the sale as one object.")
    for key in fields:
        if key not in ("quantity",) + SOLD_FIELDS:
            raise ValidationError("The app does not know the sale detail called %s." % str(key)[:40])
    with _tx(conn):
        before = _need(conn, item_id)
        if before["status"] != "owned":
            raise ValidationError("Only a card you own can be sold (this one is %s)." % before["status"])
        quantity = _quantity(fields["quantity"]) if "quantity" in fields else before["quantity"]
        if quantity > before["quantity"]:
            raise ValidationError("You only have %d of this card, so %d cannot be sold." % (
                before["quantity"], quantity))
        total = _cents(fields.get("sold_total_cents"), "sold_total_cents")
        if total is None:
            raise ValidationError("Enter what it sold for (0 is fine for a giveaway).")
        sale = {
            "status": "sold", "sold_total_cents": total,
            "sold_fees_cents": _cents(fields.get("sold_fees_cents"), "sold_fees_cents"),
            "sold_on": _date(fields.get("sold_on"), "sold_on") or db.today(),
            "sold_platform": None if fields.get("sold_platform") in (None, "") else _choice(
                fields["sold_platform"], "sold_platform", PLATFORMS),
        }
        now = db.now_iso()
        label = _label(conn, before)
        money = "$%d.%02d" % divmod(total, 100)
        if quantity == before["quantity"]:
            sold = dict(before, updated_at=now, **sale)
            _write(conn, sold)
            change_id = _log(conn, item_id, "sell", before, sold, "Sold %d x %s for %s" % (quantity, label, money))
            sold_id, remaining_id = item_id, None
        else:
            batch = new_batch_id()
            remaining = dict(before, quantity=before["quantity"] - quantity, updated_at=now)
            sold = dict(before, quantity=quantity, updated_at=now, **sale)
            sold["item_id"] = None
            for key in COST_COLUMNS:
                if before[key] is not None:
                    share = before[key] * quantity // before["quantity"]
                    sold[key] = share
                    remaining[key] = before[key] - share        # keeps the rounding difference
            _write(conn, remaining)
            sold_id = sold["item_id"] = _insert(conn, sold)
            summary = "Sold %d of %d x %s for %s" % (quantity, before["quantity"], label, money)
            change_id = _log(conn, item_id, "sell", before, remaining, summary, batch)
            _log(conn, sold_id, "sell", None, sold, summary + " (the sold copies)", batch)
            remaining_id = item_id
    _revalue(conn, [sold_id, remaining_id])
    return {"sold_item": get_item(conn, sold_id),
            "remaining_item": get_item(conn, remaining_id) if remaining_id is not None else None,
            "change_id": change_id}


# ------------------------------------------------------------------------------------------- move / merge

def _id_list(item_ids, least=1) -> list:
    if not isinstance(item_ids, (list, tuple)) or not all(_is_int(i) for i in item_ids):
        raise ValidationError("Pick the cards first.")
    ids = list(dict.fromkeys(item_ids))
    if len(ids) < least:
        raise ValidationError("Pick at least %d cards." % least if least > 1 else "Pick the cards first.")
    if len(ids) > 5000:
        raise ValidationError("That is too many cards at once (at most 5,000).")
    return ids


FIRST_PROFILE = "My collection"
NEED_PROFILE = ("Pick which profile this card goes into: choose one of your profiles at the top of the page "
                "(on the phone, at the top of the Scan tab) and try again.")
STAY_IN_PROFILE = "A card always stays in a profile. Pick the profile to move it to."


def home_list_id(conn, create=False):
    """The profile a new card goes into when none was picked (the owner's rule of 2026-12-11: every card is
    in a profile, never only under All cards): the default profile setting, else the first profile in the
    owner's order. create=True makes a first profile when there is none at all (call it inside the caller's
    transaction); without it the answer is None then."""
    pref = settings.get_value(conn, "default_list_id")
    if pref is not None and conn.execute("SELECT 1 FROM lists WHERE list_id = ?", (pref,)).fetchone():
        return pref
    ids = [r[0] for r in conn.execute("SELECT list_id FROM lists ORDER BY sort, list_id LIMIT 1")]
    if ids:
        return ids[0]
    if not ids and create:
        return conn.execute("INSERT INTO lists (name, sort) VALUES (?, 0)", (FIRST_PROFILE,)).lastrowid
    return None


def move_items(conn, item_ids, list_id) -> dict:
    """Put rows in another profile. Answers {"moved": n, "change_id": n|None, "batch_id"}."""
    ids = _id_list(item_ids)
    if list_id is None:
        raise ValidationError(STAY_IN_PROFILE)
    if not _is_int(list_id):
        raise ValidationError("The list is not valid.")
    with _tx(conn):
        name = "no list"
        if list_id is not None:
            found = conn.execute("SELECT name FROM lists WHERE list_id = ?", (list_id,)).fetchone()
            if found is None:
                raise ValidationError("That list does not exist.")
            name = found["name"]
        batch, first, moved, now = new_batch_id(), None, 0, db.now_iso()
        for item_id in ids:
            before = _need(conn, item_id)
            if before["status"] == "deleted":
                raise ValidationError("A deleted card cannot be moved. Restore it first.")
            if before["list_id"] == list_id:
                continue
            after = dict(before, list_id=list_id, updated_at=now)
            _write(conn, after)
            change_id = _log(conn, item_id, "move", before, after,
                             "Moved %s to %s" % (_label(conn, before), name), batch)
            first = first or change_id
            moved += 1
    return {"moved": moved, "change_id": first, "batch_id": batch if moved else None}


_MERGE_KEYS = ("edition", "language", "condition", "is_graded", "grader", "grade", "cert_number")
_MERGE_WORDS = {"edition": "edition", "language": "language", "condition": "condition", "is_graded": "graded details",
                "grader": "graded details", "grade": "graded details", "cert_number": "graded details",
                "extended_art": "extended art tick", "flagged_fake": "fake / proxy flag",
                "tcg_product_id": "version (pick the same version on each row first)"}


def _card_key(row):
    return ("p", row["printing_id"]) if row["printing_id"] is not None else ("m", row["manual_id"])


def merge_items(conn, item_ids) -> dict:
    """Join owned rows of the same printing, edition, language, condition and graded details into the first one.

    Quantities and costs are added up. The other rows are taken out (an undo splits them back).
    Answers {"item": ItemView, "change_id": n, "merged": how many rows were joined}.
    """
    ids = _id_list(item_ids, 2)
    with _tx(conn):
        rows = [_need(conn, i) for i in ids]
        first = rows[0]
        for row in rows:
            if row["status"] != "owned":
                raise ValidationError("Only cards you own can be merged.")
            if _card_key(row) != _card_key(first):
                raise ValidationError("These are different printings, and different printings are never merged.")
            for key in _MERGE_KEYS + ("extended_art", "flagged_fake", "tcg_product_id"):
                if row[key] != first[key]:
                    raise ValidationError("These rows cannot be merged: their %s is not the same."
                                          % _MERGE_WORDS[key])
            if (row["paid_total_cents"] is None) != (first["paid_total_cents"] is None):
                raise ValidationError("These rows cannot be merged yet: one has a paid amount and another has "
                                      "none, so the cost of the merged row would be wrong. Enter what you paid "
                                      "on each row first (0.00 when it was free).")
        after = dict(first, updated_at=db.now_iso())
        after["quantity"] = sum(r["quantity"] for r in rows)
        if after["quantity"] > MAX_QUANTITY:
            raise ValidationError("That quantity is too large. Check the number.")
        for key in COST_COLUMNS:
            after[key] = None
            for row in rows:
                after[key] = _add_cents(after[key], row[key])
        notes = []
        for row in rows:
            if row["notes"] and row["notes"] not in notes:
                notes.append(row["notes"])
            _fill_gaps(after, row)
        after["notes"] = "\n".join(notes)[:2000] or None
        batch = new_batch_id()
        label = _label(conn, first)
        _write(conn, after)
        change_id = _log(conn, first["item_id"], "merge", first, after,
                         "Merged %d rows of %s (now %d)" % (len(rows), label, after["quantity"]), batch)
        for row in rows[1:]:
            _remove(conn, row["item_id"])
            _log(conn, row["item_id"], "merge", row, None,
                 "Merged %d x %s into another row" % (row["quantity"], label), batch)
    _revalue(conn, [first["item_id"]])
    return {"item": get_item(conn, first["item_id"]), "change_id": change_id, "merged": len(rows)}


def duplicates(conn) -> dict:
    """Groups of owned rows that could be merged (same card and details; they may sit on different lists).
    Rows with a paid amount and rows without one are never offered together."""
    key = ("COALESCE('p' || i.printing_id, 'm' || i.manual_id), i.edition, i.language, i.condition, i.is_graded, "
           "COALESCE(i.grader, ''), COALESCE(i.grade, ''), COALESCE(i.cert_number, ''), i.extended_art, "
           "i.flagged_fake, COALESCE(i.tcg_product_id, 0), (i.paid_total_cents IS NULL)")
    groups = []
    photos_on = tcgphoto.switch_on(conn)
    for found in conn.execute("SELECT group_concat(i.item_id) AS ids FROM items i WHERE i.status = 'owned' "
                              "GROUP BY " + key + " HAVING COUNT(*) > 1 ORDER BY MIN(i.item_id) LIMIT 500").fetchall():
        ids = sorted(int(x) for x in found["ids"].split(","))
        rows = conn.execute(_VIEW + _VIEW_FROM + " WHERE i.item_id IN (%s) ORDER BY i.item_id"
                            % ", ".join("?" * len(ids)), ids).fetchall()
        items = [_view(r, photos_on) for r in rows]
        _mark_products(conn, items)
        groups.append({"item_ids": ids, "items": items, "quantity": sum(i["quantity"] for i in items),
                       "name": items[0]["name"], "set_code": items[0]["set_code"], "rarity": items[0]["rarity"]})
    return {"groups": groups}


# ------------------------------------------------------------------------------------------- undo / history

_CLASH = "This card was changed after that, so it cannot be undone. Undo the newer changes first."


def _change(row) -> dict:
    out = dict(row)
    for key in ("before_json", "after_json"):
        text = out.pop(key)
        out[key[:-5]] = json.loads(text) if text else None
    out["undone"] = bool(out["undone"])
    out["can_undo"] = (not out["undone"]) and out["action"] in UNDOABLE
    return out


def _undo_one(conn, change, batch) -> int | None:
    """Put one change back. Returns the item id that still exists afterwards (None when the row is gone)."""
    before, after, item_id = change["before"], change["after"], change["item_id"]
    current = _row(conn, item_id)
    if after is None:
        if current is not None:
            raise Clash(_CLASH)
    elif current is None or any(current.get(k) != v for k, v in after.items()):
        raise Clash(_CLASH)
    summary = "Undid: " + change["summary"]
    if before is None:
        _remove(conn, item_id)
        _log(conn, item_id, "undo", current, None, summary, batch)
        restored = None
    else:
        restored = {c: before.get(c) for c in ITEM_COLUMNS}
        if restored["list_id"] is not None and conn.execute(
                "SELECT 1 FROM lists WHERE list_id = ?", (restored["list_id"],)).fetchone() is None:
            restored["list_id"] = None                           # its list was removed in the meantime
        if current is None:
            _insert(conn, restored)
        else:
            _write(conn, restored)
        _log(conn, item_id, "undo", current, restored, summary, batch)
        if current is not None:
            _forget_values(conn, current, restored)
        if change["action"] == "link" and restored["printing_id"] is None and restored["manual_id"] is not None:
            conn.execute("UPDATE manual_cards SET linked_printing_id = NULL WHERE manual_id = ?",
                         (restored["manual_id"],))
    conn.execute("UPDATE change_log SET undone = 1 WHERE change_id = ?", (change["change_id"],))
    return item_id if restored is not None else None


def undo(conn, change_id=None) -> dict:
    """Undo one change, or the newest one that can be undone. A change that was part of one action (an import,
    a merge, a split sale, a move of many cards) is undone together with the rest of that action.
    Answers {"undone": change, "changes": how many log rows were put back}."""
    with _tx(conn):
        marks = ", ".join("?" * len(UNDOABLE))
        if change_id is None:
            row = conn.execute("SELECT * FROM change_log WHERE undone = 0 AND action IN (%s) "
                               "ORDER BY change_id DESC LIMIT 1" % marks, UNDOABLE).fetchone()
            if row is None:
                raise ValidationError("There is nothing to undo.")
        else:
            row = conn.execute("SELECT * FROM change_log WHERE change_id = ?", (change_id,)).fetchone() \
                if _is_int(change_id) else None
            if row is None:
                raise NotFound("That change is not in the history.")
            if row["action"] not in UNDOABLE:
                raise ValidationError("An undo cannot be undone. Make the change again instead.")
            if row["undone"]:
                raise ValidationError("That change was already undone.")
        group = [row]
        if row["batch_id"]:
            group = conn.execute("SELECT * FROM change_log WHERE batch_id = ? AND undone = 0 AND action IN (%s) "
                                 "ORDER BY change_id DESC" % marks, (row["batch_id"],) + UNDOABLE).fetchall()
        batch = new_batch_id() if len(group) > 1 else None
        alive = [_undo_one(conn, _change(c), batch) for c in group]
        answer = _change(conn.execute("SELECT * FROM change_log WHERE change_id = ?", (row["change_id"],)).fetchone())
    _revalue(conn, [i for i in alive if i is not None and _row(conn, i) is not None])
    return {"undone": answer, "changes": len(group)}


def changes(conn, item_id=None, page=1, page_size=50) -> dict:
    """The change history, newest first. Answers {"changes": [...], "total", "page", "page_size"}."""
    page = _num({"page": page}, "page", 1, 1_000_000) or 1
    page_size = min(_num({"page_size": page_size}, "page_size", 1, 100_000) or 50, 200)
    where, params = "", []
    item_id = _num({"item_id": item_id}, "item_id", 0)
    if item_id is not None:
        where, params = " WHERE item_id = ?", [item_id]
    total = conn.execute("SELECT COUNT(*) FROM change_log" + where, params).fetchone()[0]
    rows = conn.execute("SELECT * FROM change_log" + where + " ORDER BY change_id DESC LIMIT ? OFFSET ?",
                        params + [page_size, (page - 1) * page_size]).fetchall()
    return {"changes": [_change(r) for r in rows], "total": total, "page": page, "page_size": page_size}


# ------------------------------------------------------------------------------------------- lists

def _list_name(conn, name, skip_id=None) -> str:
    if not isinstance(name, str) or not name.strip():
        raise ValidationError("Give the list a name.")
    name = " ".join(name.split())
    if len(name) > 40:
        raise ValidationError("The list name is too long (at most 40 characters).")
    clash = conn.execute("SELECT list_id FROM lists WHERE name = ? COLLATE NOCASE", (name,)).fetchone()
    if clash is not None and clash["list_id"] != skip_id:
        raise ValidationError("There is already a list called %s." % name)
    return name


def lists(conn) -> dict:
    """Every list with its card count and value (owned cards only), plus the cards on no list."""
    sql = ("SELECT %s COUNT(i.item_id) AS rows, COALESCE(SUM(i.quantity), 0) AS cards, "
           "SUM(ic.est_cents * i.quantity) AS value_cents, "
           "COALESCE(SUM(CASE WHEN i.item_id IS NOT NULL AND ic.est_cents IS NULL THEN i.quantity ELSE 0 END), 0) "
           "AS unpriced %s")
    rows = conn.execute(sql % (
        "l.list_id, l.name, l.sort,",
        "FROM lists l LEFT JOIN items i ON i.list_id = l.list_id AND i.status = 'owned' "
        "LEFT JOIN item_current ic ON ic.item_id = i.item_id GROUP BY l.list_id ORDER BY l.sort, l.name")).fetchall()
    loose = conn.execute(sql % (
        "", "FROM items i LEFT JOIN item_current ic ON ic.item_id = i.item_id "
            "WHERE i.status = 'owned' AND i.list_id IS NULL")).fetchone()
    return {"lists": [dict(r) for r in rows], "unlisted": dict(loose)}


def add_list(conn, name) -> dict:
    with _tx(conn):
        name = _list_name(conn, name)
        order = conn.execute("SELECT COALESCE(MAX(sort), -1) + 1 FROM lists").fetchone()[0]
        list_id = conn.execute("INSERT INTO lists (name, sort) VALUES (?, ?)", (name, order)).lastrowid
    return {"list_id": list_id, "name": name, "sort": order}


def update_list(conn, list_id, fields: dict) -> dict:
    if not isinstance(fields, dict) or not set(fields) <= {"name", "sort"}:
        raise ValidationError("A list has a name and a place in the order, nothing else.")
    with _tx(conn):
        row = conn.execute("SELECT * FROM lists WHERE list_id = ?", (list_id,)).fetchone() if _is_int(list_id) else None
        if row is None:
            raise NotFound("That list does not exist.")
        name, order = row["name"], row["sort"]
        if "name" in fields:
            name = _list_name(conn, fields["name"], list_id)
        if "sort" in fields:
            if not _is_int(fields["sort"]) or not 0 <= fields["sort"] <= 100_000:
                raise ValidationError("The place in the order must be a whole number.")
            order = fields["sort"]
        conn.execute("UPDATE lists SET name = ?, sort = ? WHERE list_id = ?", (name, order, list_id))
    return {"list_id": list_id, "name": name, "sort": order}


def delete_list(conn, list_id) -> dict:
    """Remove an empty list. Refused while it holds cards you own. Sold and deleted rows that were on it are
    kept and simply lose the list (logged, so the history stays whole)."""
    with _tx(conn):
        row = conn.execute("SELECT * FROM lists WHERE list_id = ?", (list_id,)).fetchone() if _is_int(list_id) else None
        if row is None:
            raise NotFound("That list does not exist.")
        held = conn.execute("SELECT COALESCE(SUM(quantity), 0) FROM items WHERE list_id = ? AND status = 'owned'",
                            (list_id,)).fetchone()[0]
        if held:
            raise ValidationError("%s still holds %d card%s. Move them to another list first." % (
                row["name"], held, "" if held == 1 else "s"))
        batch, now = new_batch_id(), db.now_iso()
        for item in conn.execute("SELECT * FROM items WHERE list_id = ?", (list_id,)).fetchall():
            before = dict(item)
            after = dict(before, list_id=None, updated_at=now)
            _write(conn, after)
            _log(conn, before["item_id"], "move", before, after,
                 "The list %s was removed; %s is on no list now" % (row["name"], _label(conn, before)), batch)
        stored = conn.execute("SELECT value FROM settings WHERE key = 'default_list_id'").fetchone()
        if stored is not None and stored["value"] == json.dumps(list_id):
            conn.execute("DELETE FROM settings WHERE key = 'default_list_id'")
        conn.execute("DELETE FROM lists WHERE list_id = ?", (list_id,))
    return {"deleted": True, "list_id": list_id}


# ------------------------------------------------------------------------------------------- manual cards

def _manual_view(conn, row) -> dict:
    out = dict(row)
    counts = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(quantity), 0) AS cards FROM items "
                          "WHERE manual_id = ? AND status = 'owned'", (out["manual_id"],)).fetchone()
    out["items"], out["cards"] = counts["n"], counts["cards"]
    return out


def add_manual_card(conn, fields: dict) -> dict:
    """A temporary card for a set that is not in the data yet. Answers the manual_cards row."""
    if not isinstance(fields, dict):
        raise ValidationError("Send the card as one object.")
    for key in fields:
        if key not in ("name", "card_id", "set_code", "set_name", "rarity", "note"):
            raise ValidationError("Unknown field: %s." % str(key)[:40])
    name = _text(fields.get("name"), "card name", 200)
    set_name = _text(fields.get("set_name"), "set name", 200)
    note = _text(fields.get("note"), "note", 2000)
    if not name:
        raise ValidationError("Type the card's name.")
    card_id = fields.get("card_id")
    if card_id is not None:
        if not _is_int(card_id) or conn.execute("SELECT 1 FROM cards WHERE card_id = ?", (card_id,)).fetchone() is None:
            raise ValidationError("That card is not in the card data. Leave the card empty and type its name.")
    set_code = fields.get("set_code")
    if set_code in (None, ""):
        set_code = None
    else:
        set_code = str(set_code).strip().upper() if isinstance(set_code, str) else ""
        if not _SET_CODE.fullmatch(set_code):
            raise ValidationError("The set code should look like RA01-EN008.")
    rarity = fields.get("rarity")
    if rarity in (None, ""):
        rarity = None
    else:
        rarity = rarity.replace("’", "'").strip() if isinstance(rarity, str) else rarity
        if rarity not in refdata.RARITIES:
            raise ValidationError("That rarity is not one the app knows. Pick one from the list.")
    with _tx(conn):
        manual_id = conn.execute(
            "INSERT INTO manual_cards (name, card_id, set_code, set_name, rarity, note, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)", (name, card_id, set_code, set_name, rarity, note, db.now_iso())).lastrowid
    return _manual_view(conn, conn.execute("SELECT * FROM manual_cards WHERE manual_id = ?", (manual_id,)).fetchone())


def manual_cards(conn) -> dict:
    rows = conn.execute("SELECT * FROM manual_cards ORDER BY manual_id DESC").fetchall()
    return {"manual_cards": [_manual_view(conn, r) for r in rows]}


def link_manual_card(conn, manual_id, printing_id) -> dict:
    """The real printing has appeared: point the temporary card's rows at it (manual_id is kept for the record).
    Answers {"manual": row, "printing": PrintingView, "items_linked": n, "change_id": n|None}."""
    with _tx(conn):
        manual = conn.execute("SELECT * FROM manual_cards WHERE manual_id = ?", (manual_id,)).fetchone() \
            if _is_int(manual_id) else None
        if manual is None:
            raise NotFound("That temporary card does not exist.")
        printing = refdata.printing_view(conn, printing_id) if _is_int(printing_id) else None
        if printing is None:
            raise ValidationError("That printing is not in the card data. Search for the card again.")
        if manual["card_id"] is not None and manual["card_id"] != printing["card_id"]:
            raise ValidationError("That printing is a different card (%s)." % printing["name"])
        if manual["linked_printing_id"] not in (None, printing_id):
            raise ValidationError("This temporary card is already linked to another printing.")
        conn.execute("UPDATE manual_cards SET linked_printing_id = ? WHERE manual_id = ?", (printing_id, manual_id))
        batch, first, linked, now = new_batch_id(), None, [], db.now_iso()
        for item in conn.execute("SELECT * FROM items WHERE manual_id = ? AND printing_id IS NULL",
                                 (manual_id,)).fetchall():
            before = dict(item)
            after = dict(before, printing_id=printing_id, updated_at=now)
            _write(conn, after)
            change_id = _log(conn, before["item_id"], "link", before, after, "Linked %s to %s (%s, %s)" % (
                manual["name"], printing["name"], printing["set_code"], printing["rarity"]), batch)
            first = first or change_id
            linked.append(before["item_id"])
        row = conn.execute("SELECT * FROM manual_cards WHERE manual_id = ?", (manual_id,)).fetchone()
    _revalue(conn, linked)
    return {"manual": _manual_view(conn, row), "printing": printing, "items_linked": len(linked), "change_id": first}


def manual_suggestions(conn) -> dict:
    """Temporary cards whose set code is now in the card data, each with the printings that carry that code."""
    out = []
    for manual in conn.execute("SELECT * FROM manual_cards WHERE linked_printing_id IS NULL AND set_code IS NOT NULL "
                               "ORDER BY manual_id").fetchall():
        found = refdata.by_code(conn, manual["set_code"])
        if manual["card_id"] is not None:
            found = [p for p in found if p["card_id"] == manual["card_id"]]
        if found:
            out.append({"manual": _manual_view(conn, manual), "printings": found})
    return {"suggestions": out}
