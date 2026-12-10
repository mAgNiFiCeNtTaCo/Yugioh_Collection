"""Import a .ydk deck file as a list. Stdlib only.

A deck file is passcodes only: it says which cards, not which set, rarity or edition. The app never guesses
a printing. So the flow is:

1. Preview (dry run): every card in the file with its counts (main / extra / side) and the printings the
   card data has for it. Nothing is written.
2. The owner picks a printing for the cards they want added. A card with no pick is listed as not added.
3. The real import adds the picked cards to the named list as ONE batch (one undo removes it), with the
   edition left as Unknown unless the pick says otherwise. The owner then finishes edition and condition.
4. The same deck twice does not double the cards: a picked printing that is already on the deck list is
   left out (status "already_there"), and when the list holds fewer copies than the deck names only the
   missing ones are added. add_duplicates=True adds every copy anyway (the owner's "add anyway" tick).

    import_ydk(conn, data, dry_run=True, list_name=None, picks=None, add_duplicates=False) -> dict
    picks: {card_id: printing_id} or {card_id: {"printing_id", "edition", "condition", "language"}}
"""
from __future__ import annotations

from . import csvio, db

MAX_BYTES = 256 * 1024
MAX_CARDS = 500                 # lines of cards; a legal deck has at most 90
SECTIONS = ("main", "extra", "side")
DEFAULT_LIST = "Deck"

Refused = csvio.ImportRefused


def parse(data: bytes) -> dict:
    """-> {"main": [passcodes], "extra": [...], "side": [...], "bad_lines": [line numbers]}"""
    if not data or not data.strip():
        raise Refused("The deck file is empty.")
    if len(data) > MAX_BYTES or b"\x00" in data:
        raise Refused("This is not a .ydk deck file.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise Refused("This is not a .ydk deck file.") from None
    deck = {name: [] for name in SECTIONS}
    bad, section, marked = [], "main", False
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        low = line.lower()
        if low in ("#main", "#extra", "!side"):
            section, marked = low[1:], True
            continue
        if line.startswith(("#", "!")):
            continue
        if line.isascii() and line.isdigit() and len(line) <= 10:
            deck[section].append(int(line))                 # int() drops the leading zeros
        else:
            bad.append(number)
    total = sum(len(deck[name]) for name in SECTIONS)
    if total == 0 or (not marked and bad):
        raise Refused("This is not a .ydk deck file: it has no card numbers.")
    if total > MAX_CARDS:
        raise Refused("The deck file lists %d cards. The most one import takes is %d." % (total, MAX_CARDS))
    deck["bad_lines"] = bad
    return deck


def _card_for(conn, passcode):
    """Any picture id (alternate arts have their own) -> (main card id, name), or None."""
    row = conn.execute("SELECT c.card_id, c.name FROM artworks a JOIN cards c ON c.card_id = a.card_id "
                       "WHERE a.image_id = ?", (passcode,)).fetchone()
    if row is None:
        row = conn.execute("SELECT card_id, name FROM cards WHERE card_id = ?", (passcode,)).fetchone()
    return (row["card_id"], row["name"]) if row else None


def _clean_picks(picks) -> dict:
    out = {}
    if picks is None:
        return out
    if not isinstance(picks, dict):
        raise Refused("The picks must be one printing per card.")
    for key, value in picks.items():
        choice = dict(value) if isinstance(value, dict) else {"printing_id": value}
        try:
            card_id, choice["printing_id"] = int(key), int(choice.get("printing_id"))
        except (TypeError, ValueError):
            raise Refused("A pick is not a card and a printing.") from None
        out[card_id] = choice
    return out


def parse_picks_text(text) -> dict:
    """The query form: 1001:17,1002:44 (card id : printing id)."""
    picks = {}
    for part in (text or "").split(","):
        if part.strip():
            card, _, printing = part.partition(":")
            picks[card.strip()] = printing.strip()
    return picks


def preview(conn, data: bytes, list_name=None, picks=None, add_duplicates=False) -> dict:
    deck = parse(data)
    picks = _clean_picks(picks)
    list_name = (list_name or "").strip()[:80] or DEFAULT_LIST
    cards, order, unknown = {}, [], {}
    for section in SECTIONS:
        for passcode in deck[section]:
            known = _card_for(conn, passcode)
            if known is None:
                entry = unknown.setdefault(passcode, {"card_id": passcode, "name": None, "main": 0,
                                                      "extra": 0, "side": 0, "count": 0, "printings": [],
                                                      "picked": None, "status": "unknown_card",
                                                      "message": "This card number is not in the card data."})
            else:
                card_id, name = known
                if card_id not in cards:
                    cards[card_id] = {"card_id": card_id, "name": name, "main": 0, "extra": 0, "side": 0,
                                      "count": 0, "printings": [], "picked": None, "status": "not_added",
                                      "message": "No printing picked: not added."}
                    order.append(card_id)
                entry = cards[card_id]
            entry[section] += 1
            entry["count"] += 1
    for card_id in order:
        entry = cards[card_id]
        entry["printings"] = [dict(r) for r in conn.execute(
            "SELECT p.printing_id, p.set_code, p.set_name, p.rarity, s.tcg_date FROM printings p "
            "LEFT JOIN sets s ON s.set_name = p.set_name WHERE p.card_id = ? "
            "ORDER BY s.tcg_date DESC, p.set_code, p.rarity", (card_id,))]
        if not entry["printings"]:
            entry["message"] = "The card data has no printing of this card yet: not added."
        choice = picks.pop(card_id, None)
        if choice is not None:
            if choice["printing_id"] not in {p["printing_id"] for p in entry["printings"]}:
                raise Refused("The printing picked for %s is not a printing of that card." % entry["name"])
            for key, allowed in (("edition", csvio.EDITIONS), ("condition", csvio.CONDITIONS),
                                 ("language", csvio.LANGUAGES)):
                if choice.get(key) is not None and choice[key] not in allowed:
                    raise Refused("The %s picked for %s is not one the app knows." % (key, entry["name"]))
            entry["picked"] = choice
            entry["status"] = "ready"
            entry["message"] = ""
    if picks:
        raise Refused("A printing was picked for a card that is not in this deck file.")
    exists = conn.execute("SELECT list_id FROM lists WHERE name = ? COLLATE NOCASE", (list_name,)).fetchone()
    for card_id in order:                               # what is already on the deck list is not added twice
        entry = cards[card_id]
        entry["have"], entry["to_add"] = 0, entry["count"]
        if entry["status"] != "ready" or exists is None:
            continue
        entry["have"] = conn.execute(
            "SELECT COALESCE(SUM(quantity), 0) FROM items WHERE status = 'owned' AND list_id = ? "
            "AND printing_id = ?", (exists[0], entry["picked"]["printing_id"])).fetchone()[0]
        if not entry["have"]:
            continue
        if add_duplicates:
            entry["message"] = ("The list %s already holds %d of this printing. You ticked add anyway, so "
                                "%d more will be added." % (list_name, entry["have"], entry["count"]))
        elif entry["have"] >= entry["count"]:
            entry["status"], entry["to_add"] = "already_there", 0
            entry["message"] = ("Already on the list %s (%d there, the deck names %d): not added again. "
                                "Tick add anyway to add it once more." % (list_name, entry["have"], entry["count"]))
        else:
            entry["to_add"] = entry["count"] - entry["have"]
            entry["message"] = ("The list %s already holds %d of the %d: only the missing %d will be added."
                                % (list_name, entry["have"], entry["count"], entry["to_add"]))
    rows = [cards[c] for c in order] + list(unknown.values())
    counts = {"cards": len(rows), "copies": sum(r["count"] for r in rows),
              "ready": sum(1 for r in rows if r["status"] == "ready"),
              "already_there": sum(1 for r in rows if r["status"] == "already_there"),
              "not_added": sum(1 for r in rows if r["status"] == "not_added"),
              "unknown_card": len(unknown),
              "main": len(deck["main"]), "extra": len(deck["extra"]), "side": len(deck["side"])}
    notes = ["A deck file names cards only, not the set, rarity or edition. Pick the printing you really "
             "hold for each card you want added; cards with no pick are not added.",
             "Added cards get the edition Unknown and the condition Near Mint unless you say otherwise: "
             "check them afterwards."]
    if deck["bad_lines"]:
        notes.append("Lines the app could not read were skipped: %s."
                     % ", ".join(str(n) for n in deck["bad_lines"][:20]))
    notes.append("A card whose picked printing is already on the deck list is not added a second time, "
                 "unless you tick add anyway.")
    return {"list_name": list_name, "list_exists": exists is not None, "cards": rows, "counts": counts,
            "batch_id": None, "dry_run": True, "add_duplicates": bool(add_duplicates), "notes": notes}


def import_ydk(conn, data: bytes, *, dry_run=True, list_name=None, picks=None, add_duplicates=False) -> dict:
    result = preview(conn, data, list_name, picks, add_duplicates)
    if dry_run:
        return result
    collection = csvio._collection()
    ready = [c for c in result["cards"] if c["status"] == "ready"]
    result.update(dry_run=False, added={"rows": 0, "cards": 0}, backup=None, change_id=None)
    if not ready:
        there = result["counts"]["already_there"]
        if there:
            result["message"] = ("Nothing was added: the %d picked %s already on the list %s. Tick add "
                                 "anyway if you really hold more copies."
                                 % (there, "card is" if there == 1 else "cards are", result["list_name"]))
        else:
            result["message"] = "Nothing was added: no printing was picked for any card."
        return result
    from . import backup
    try:
        result["backup"] = backup.create("before-import")["name"]
    except Exception as exc:
        raise Refused("The backup before the import could not be made, so nothing was imported (%s)."
                      % (str(exc)[:200] or "the reason is in the app's log"), 500) from None
    codes = {p["printing_id"]: p["set_code"] for c in ready for p in c["printings"]}
    batch_id = csvio.new_batch_id()
    item_ids = []
    with db.tx(conn):                                   # the whole deck in one go
        list_id = csvio.ensure_list(conn, result["list_name"])
        for card in ready:
            choice = card["picked"]
            where = ", ".join("%s %d" % (name, card[name]) for name in SECTIONS if card[name])
            fields = {"printing_id": choice["printing_id"], "quantity": card["to_add"], "list_id": list_id,
                      "edition": choice.get("edition") or "Unknown",
                      "condition": choice.get("condition") or "NM",
                      "language": choice.get("language")
                      or csvio.language_from_code(codes[choice["printing_id"]]),
                      "notes": "From a deck file (%s). Check edition and condition." % where, "merge": False}
            try:
                answer = collection.add_item(conn, fields, batch_id=batch_id, action="import")
            except collection.ValidationError as exc:
                card["status"], card["message"] = "error", str(exc)
                continue
            card["status"] = "added"
            if card["to_add"] == card["count"] and not card["have"]:
                card["message"] = ""
            elif card["to_add"] < card["count"]:
                card["message"] = ("%d of the %d were already on the list: %d added."
                                   % (card["have"], card["count"], card["to_add"]))
            else:
                card["message"] = ("Added %d more (the list already held %d)." % (card["to_add"], card["have"]))
            card["item_id"] = (answer.get("item") or {}).get("item_id")
            item_ids.append(card["item_id"])
            result["change_id"] = answer.get("change_id", result["change_id"])
            result["added"]["rows"] += 1
            result["added"]["cards"] += card["to_add"]
    csvio.revalue(conn, item_ids)
    result["list_id"], result["list_exists"] = list_id, True
    result["batch_id"] = batch_id if result["added"]["rows"] else None
    result["message"] = ("Added %d cards in %d rows to the list %s. One undo takes them out again. "
                         "A backup was made first: %s." % (result["added"]["cards"], result["added"]["rows"],
                                                           result["list_name"], result["backup"]))
    there = sum(1 for c in result["cards"] if c["status"] == "already_there")
    if there:
        result["message"] += (" %d picked %s already on the list and not added again."
                              % (there, "card was" if there == 1 else "cards were"))
    return result
