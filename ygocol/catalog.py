"""The card catalogue from YGOPRODeck: cards, artworks, sets, printings. Stdlib only.

    catalog.sync(conn)                  ask checkDBVer; download the full list only when the version changed
    catalog.import_cards(conn, cards, sets)     the database part on its own (tests use it with made-up cards)

Rules (CONTRACT.md sections 4, 5, 9; research/R1-card-data.md):
- checkDBVer first; the full list at most once a day (the download is kept in the cache for 23 hours).
- printing_id is stable: rows are upserted on (card_id, set_code, rarity) and never renumbered.
- A printing an item, a price or a manual card points to is never deleted.
- Junk rarity rows ("New", "2", "Reprint"...) are dropped; the set codes that lose every row that way are
  remembered (meta 'catalog_junk_codes') so the TCGplayer join can still find the card by set code.
- Rush Duel cards are skipped. Skill Cards and tokens are kept, with their own kind.
"""
from __future__ import annotations

import html
import json
import re

from . import db, net, rarity
from .sources import status

BASE = "https://db.ygoprodeck.com/api/v7/"
URL_VERSION = BASE + "checkDBVer.php"
URL_CARDS = BASE + "cardinfo.php?misc=yes"
URL_SETS = BASE + "cardsets.php"
ONE_DAY_CACHE = 23 * 3600
FULL_LIST_MIN = 5000          # fewer cards than this is not the full list: nothing is pruned

REGIONS2 = ("EN", "JP", "AE", "FR", "DE", "IT", "PT", "SP", "KR", "TC", "SC", "JA")
_SPACES = re.compile(r"\s+")


def clean_text(value) -> str:
    """Set and card names: web codes such as &apos; turned into the real character, spaces tidied."""
    s = html.unescape(html.unescape(str(value or ""))).replace(" ", " ")
    return _SPACES.sub(" ", s).strip()


def norm_code(value) -> str:
    return _SPACES.sub("", str(value or "")).upper()


def parse_region(set_code) -> str:
    """The region letters of a set code: 'RA01-EN008' -> 'EN', 'LOB-E001' -> 'E', 'LOB-001' -> '',
    'SGX3-ENA11' -> 'EN' (an English sub-series), 'RC02-JP009' -> 'JP', 'DB49' -> ''."""
    code = norm_code(set_code)
    if "-" not in code:
        return ""
    tail = code.split("-", 1)[1]
    m = re.match(r"[A-Z]+", tail)
    if not m:
        return ""
    letters = m.group(0)
    if len(letters) == len(tail):          # no number at all, e.g. a placeholder
        return letters[:2] if letters[:2] in REGIONS2 else ""
    if letters[:2] in REGIONS2:
        return letters[:2]
    if len(letters) == 1:
        return letters
    return letters[:2]


def _kind(card) -> str:
    typ = str(card.get("type") or "")
    frame = str(card.get("frameType") or "").lower()
    if frame == "spell" or typ == "Spell Card":
        return "Spell"
    if frame == "trap" or typ == "Trap Card":
        return "Trap"
    if frame == "skill" or typ == "Skill Card":
        return "Skill"
    if frame == "token" or typ == "Token":
        return "Token"
    return "Monster"


def _misc(card) -> dict:
    misc = card.get("misc_info")
    if isinstance(misc, list) and misc and isinstance(misc[0], dict):
        return misc[0]
    return {}


def is_rush(card) -> bool:
    formats = _misc(card).get("formats") or []
    if formats and all(str(f).lower() == "rush duel" for f in formats):
        return True
    return "rush" in str(card.get("type") or "").lower() or str(card.get("frameType") or "").lower().startswith("rush")


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _date(value):
    s = str(value or "")[:10]
    return s if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s) and s != "0000-00-00" else None


def check_version(client=None) -> dict:
    client = client or net.default_client()
    reply = client.get_json(URL_VERSION)
    row = reply[0] if isinstance(reply, list) and reply else reply
    if not isinstance(row, dict) or "database_version" not in row:
        raise net.NetError("YGOPRODeck's version check gave an answer the app did not expect.")
    return {"database_version": str(row["database_version"]), "last_update": str(row.get("last_update") or "")}


def sync(conn, client=None, progress=None, force=False) -> dict:
    """Bring the catalogue up to date. Returns {"changed": bool, ...}. On failure the old data stays,
    source_status gets last_error, and the error is raised again."""
    client = client or net.default_client()
    say = progress or (lambda fraction, message: None)
    status.tried(conn, "ygoprodeck")
    try:
        say(0.02, "Asking YGOPRODeck whether anything changed")
        ver = check_version(client)
        saved = status.meta_get(conn, "ygoprodeck_version")
        have = conn.execute("SELECT COUNT(*) FROM cards").fetchone()[0]
        if have and saved == ver["database_version"] and not force:
            status.ok(conn, "ygoprodeck")
            return {"changed": False, "version": saved, "message": "The card list is already up to date."}
        say(0.05, "Downloading the card list (about 25 MB)")
        reply = client.get(URL_CARDS, cache_age=ONE_DAY_CACHE, timeout=300)
        if reply.from_cache:
            file_version = status.meta_get(conn, "ygoprodeck_file_version") or ver["database_version"]
            if have and saved == file_version and not force:
                status.ok(conn, "ygoprodeck")
                return {"changed": False, "version": saved,
                        "message": "A newer card list exists; it is downloaded at most once a day."}
        else:
            file_version = ver["database_version"]
            status.meta_set(conn, "ygoprodeck_file_version", file_version)
        body = reply.json()
        cards = body.get("data") if isinstance(body, dict) else None
        if not isinstance(cards, list) or not cards:
            client.forget(URL_CARDS)
            raise net.NetError("YGOPRODeck's card list came back empty or broken. The old list is kept.")
        say(0.35, "Downloading the set list")
        sets = client.get_json(URL_SETS, cache_age=ONE_DAY_CACHE)
        if not isinstance(sets, list):
            sets = []
        result = import_cards(conn, cards, sets, progress=lambda f, m: say(0.4 + 0.6 * f, m))
        result.update(version=file_version, last_update=ver["last_update"], changed=True)
        status.meta_set(conn, "ygoprodeck_version", file_version)
        status.ok(conn, "ygoprodeck", result)
        return result
    except net.NetError as e:
        status.failed(conn, "ygoprodeck", e)
        raise


def import_cards(conn, cards, sets=(), *, prune=None, progress=None) -> dict:
    """Upsert a card list (YGOPRODeck card records) and a set list into the database, in one transaction.

    prune: remove printings and cards that are no longer in the list (never one that an item, a price or a
    manual card points to). Default: only when the list is clearly the full one.
    """
    say = progress or (lambda fraction, message: None)
    if prune is None:
        prune = len(cards) >= FULL_LIST_MIN
    now = db.now_iso()
    card_rows, art_rows, printing_rows = [], [], {}
    set_names, set_first_code = {}, {}
    dropped, unknown, rush = {}, {}, 0
    code_cards, code_kept = {}, set()

    for card in cards:
        card_id = _int(card.get("id"))
        if card_id is None or not card.get("name"):
            continue
        if is_rush(card):
            rush += 1
            continue
        misc = _misc(card)
        frame = str(card.get("frameType") or "").lower() or None
        ban = (card.get("banlist_info") or {}).get("ban_tcg")
        if ban not in ("Forbidden", "Limited", "Semi-Limited"):
            ban = None
        card_rows.append((
            card_id, clean_text(card["name"]), card.get("type"), _kind(card), frame,
            1 if frame and "pendulum" in frame else 0, card.get("race"), card.get("attribute"),
            _int(card.get("level")), _int(card.get("linkval")), _int(card.get("atk")), _int(card.get("def")),
            card.get("archetype"), card.get("desc"), ban, _date(misc.get("tcg_date")),
            _date(misc.get("ocg_date")), _int(misc.get("konami_id")), now))
        image_ids = {card_id}
        for image in card.get("card_images") or []:
            image_id = _int(image.get("id")) if isinstance(image, dict) else None
            if image_id is not None:
                image_ids.add(image_id)
        if not card.get("card_images"):
            image_ids.discard(card_id)           # no picture exists for this card
        art_rows.extend((image_id, card_id) for image_id in sorted(image_ids))
        for row in card.get("card_sets") or []:
            code = norm_code(row.get("set_code"))
            if not code:
                continue
            code_cards.setdefault(code, set()).add(card_id)
            set_name = clean_text(row.get("set_name"))
            raw = clean_text(row.get("set_rarity"))
            name = rarity.canon(raw, rarity.set_prefix_of(code), "ygoprodeck")
            if name is None:
                bucket = dropped if rarity.known(raw) else unknown
                bucket[raw] = bucket.get(raw, 0) + 1
                continue
            code_kept.add(code)
            if set_name:
                set_names.setdefault(set_name, None)
                set_first_code.setdefault(set_name, code)
            printing_rows.setdefault((card_id, code, name), (set_name or None, raw, parse_region(code)))

    set_rows = {}
    for row in sets or []:
        name = clean_text(row.get("set_name")) if isinstance(row, dict) else ""
        if name:
            set_rows[name] = (name, (row.get("set_code") or None), _date(row.get("tcg_date")),
                              _int(row.get("num_of_cards")))
    for name in set_names:
        if name not in set_rows:
            set_rows[name] = (name, rarity.set_prefix_of(set_first_code[name]) or None, None, None)

    junk_codes = {code: sorted(ids) for code, ids in code_cards.items() if code not in code_kept}
    shared = sum(1 for ids in code_cards.values() if len(ids) > 1)

    say(0.1, "Saving %d cards" % len(card_rows))
    with db.tx(conn):
        before = conn.execute("SELECT COUNT(*) FROM printings").fetchone()[0]
        conn.executemany(
            "INSERT INTO cards (card_id, name, type, kind, frame, is_pendulum, race, attribute, level, linkval, "
            "atk, def, archetype, card_text, ban_tcg, tcg_date, ocg_date, konami_id, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(card_id) DO UPDATE SET "
            "name=excluded.name, type=excluded.type, kind=excluded.kind, frame=excluded.frame, "
            "is_pendulum=excluded.is_pendulum, race=excluded.race, attribute=excluded.attribute, "
            "level=excluded.level, linkval=excluded.linkval, atk=excluded.atk, def=excluded.def, "
            "archetype=excluded.archetype, card_text=excluded.card_text, ban_tcg=excluded.ban_tcg, "
            "tcg_date=excluded.tcg_date, ocg_date=excluded.ocg_date, konami_id=excluded.konami_id, "
            "updated_at=excluded.updated_at", card_rows)
        conn.executemany(
            "INSERT INTO artworks (image_id, card_id) VALUES (?, ?) "
            "ON CONFLICT(image_id) DO UPDATE SET card_id = excluded.card_id", art_rows)
        conn.executemany(
            "INSERT INTO sets (set_name, set_prefix, tcg_date, num_cards) VALUES (?,?,?,?) "
            "ON CONFLICT(set_name) DO UPDATE SET set_prefix = COALESCE(excluded.set_prefix, sets.set_prefix), "
            "tcg_date = COALESCE(excluded.tcg_date, sets.tcg_date), "
            "num_cards = COALESCE(excluded.num_cards, sets.num_cards)", list(set_rows.values()))
        say(0.5, "Saving %d printings" % len(printing_rows))
        conn.executemany(
            "INSERT INTO printings (card_id, set_code, rarity, set_name, rarity_raw, region, source) "
            "VALUES (?,?,?,?,?,?,'ygoprodeck') ON CONFLICT(card_id, set_code, rarity) DO UPDATE SET "
            "set_name = COALESCE(excluded.set_name, printings.set_name), rarity_raw = excluded.rarity_raw, "
            "region = excluded.region, source = 'ygoprodeck'",
            [key + value for key, value in printing_rows.items()])
        after = conn.execute("SELECT COUNT(*) FROM printings").fetchone()[0]
        removed = kept = cards_removed = 0
        if prune:
            say(0.8, "Tidying printings that left the list")
            removed, kept = _prune_printings(conn, set(printing_rows))
            cards_removed = _prune_cards(conn, {row[0] for row in card_rows})
        if conn.execute("SELECT 1 FROM banlist LIMIT 1").fetchone() is not None:
            # The banlist file is newer than YGOPRODeck's own flag: it wins once it has been loaded.
            conn.execute("UPDATE cards SET ban_tcg = (SELECT status FROM banlist b WHERE b.card_id = cards.card_id)")
        status.meta_set(conn, "catalog_junk_codes", json.dumps(junk_codes))
    say(1.0, "Card list saved")
    return {
        "cards": len(card_rows), "artworks": len(art_rows), "sets": len(set_rows),
        "printings": len(printing_rows), "printings_added": after - before,
        "printings_removed": removed, "printings_kept_because_used": kept, "cards_removed": cards_removed,
        "rush_skipped": rush, "junk_rarity_rows_dropped": dropped, "unknown_rarity_rows_dropped": unknown,
        "set_codes_shared_by_two_cards": shared,
    }


def _prune_printings(conn, seen) -> tuple[int, int]:
    used = set()
    for sql in ("SELECT DISTINCT printing_id FROM items WHERE printing_id IS NOT NULL",
                "SELECT DISTINCT printing_id FROM price_obs WHERE printing_id IS NOT NULL",
                "SELECT DISTINCT linked_printing_id FROM manual_cards WHERE linked_printing_id IS NOT NULL"):
        used.update(row[0] for row in conn.execute(sql))
    removed = kept = 0
    rows = conn.execute("SELECT printing_id, card_id, set_code, rarity, tcg_product_id FROM printings "
                        "WHERE source = 'ygoprodeck'").fetchall()
    for printing_id, card_id, code, name, product_id in rows:
        if (card_id, code, name) in seen:
            continue
        if product_id is not None:
            # TCGplayer still sells it: the printing stays, now on TCGplayer's word alone.
            conn.execute("UPDATE printings SET source = 'tcgcsv' WHERE printing_id = ?", (printing_id,))
            continue
        if printing_id in used:
            kept += 1
            continue
        conn.execute("DELETE FROM printing_editions WHERE printing_id = ?", (printing_id,))
        conn.execute("UPDATE tcg_products SET printing_id = NULL WHERE printing_id = ?", (printing_id,))
        conn.execute("DELETE FROM printings WHERE printing_id = ?", (printing_id,))
        removed += 1
    return removed, kept


def _prune_cards(conn, seen) -> int:
    """Cards that left the list (pre-release placeholders, mostly) and that nothing points to any more."""
    gone = 0
    rows = conn.execute(
        "SELECT card_id FROM cards c WHERE NOT EXISTS (SELECT 1 FROM printings p WHERE p.card_id = c.card_id) "
        "AND NOT EXISTS (SELECT 1 FROM manual_cards m WHERE m.card_id = c.card_id)").fetchall()
    for (card_id,) in rows:
        if card_id in seen:
            continue
        if conn.execute("SELECT 1 FROM items i JOIN artworks a ON a.image_id = i.image_id "
                        "WHERE a.card_id = ? LIMIT 1", (card_id,)).fetchone():
            continue
        conn.execute("DELETE FROM artworks WHERE card_id = ?", (card_id,))
        conn.execute("DELETE FROM cards WHERE card_id = ?", (card_id,))
        gone += 1
    return gone


def junk_codes(conn) -> dict:
    """Set codes whose YGOPRODeck rows were all junk rarities: code -> [card ids]."""
    try:
        return json.loads(status.meta_get(conn, "catalog_junk_codes") or "{}")
    except ValueError:
        return {}
