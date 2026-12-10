"""Read-only look-ups on the reference side: cards, sets, printings. Stdlib only.

Used by api_ref.py and by the scanner, phone and import code. Nothing here writes to the database.

Set codes are compared in a look-alike tolerant way: capitals, no dashes or spaces, the letter O read as the
digit 0 and the letter I as the digit 1 on both sides. So 'ra01-enoo8', 'RA01EN008' and 'RA01-EN008' are the
same code.
"""
from __future__ import annotations

import json
import os
import re

from . import __version__, paths, tcgcsv

# CONTRACT.md section 5, in its order.
RARITIES = (
    "Common", "Short Print", "Super Short Print", "Rare", "Super Rare", "Ultra Rare", "Secret Rare",
    "Ultimate Rare", "Ghost Rare", "Starlight Rare", "Quarter Century Secret Rare", "Collector's Rare",
    "Prismatic Secret Rare", "Prismatic Ultimate Rare", "Prismatic Collector's Rare", "Platinum Rare",
    "Platinum Secret Rare", "Gold Rare", "Gold Secret Rare", "Premium Gold Rare", "Ghost/Gold Rare",
    "Mosaic Rare", "Shatterfoil Rare", "Starfoil Rare", "Duel Terminal Normal Parallel Rare",
    "Duel Terminal Rare Parallel Rare", "Duel Terminal Super Parallel Rare", "Duel Terminal Ultra Parallel Rare",
    "Normal Parallel Rare", "Super Parallel Rare", "Ultra Parallel Rare", "Ultra Pharaoh's Rare",
    "Secret Pharaoh's Rare", "Extra Secret Rare", "Ultra Secret Rare", "10000 Secret Rare", "Grand Master Rare",
    "Emblazoned Ultra Rare", "Emblazoned Secret Rare", "20th Secret Rare", "Millennium Rare",
    "Millennium Ultra Rare", "Holographic Parallel Rare", "Extra Secret Parallel Rare",
    "Kaiba Corporation Common",
)
EDITION_ORDER = ("1st Edition", "Unlimited", "Limited")

# The same normalising, once in SQL and once in Python.
NORM_SQL = "REPLACE(REPLACE(REPLACE(REPLACE(UPPER(%s), '-', ''), ' ', ''), 'O', '0'), 'I', '1')"
_CODE_LIKE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 -]{1,19}")

PRINTING_SELECT = """
SELECT p.printing_id, p.card_id, c.name, p.set_code, p.set_name, p.rarity, p.region, p.source,
       (SELECT group_concat(e.edition, '|') FROM printing_editions e WHERE e.printing_id = p.printing_id) AS editions,
       p.tcg_product_id, s.tcg_date,
       (SELECT a.image_id FROM artworks a WHERE a.card_id = p.card_id
         ORDER BY (a.image_id <> a.card_id), a.image_id LIMIT 1) AS image_id
FROM printings p
JOIN cards c ON c.card_id = p.card_id
LEFT JOIN sets s ON s.set_name = p.set_name
"""


def norm_code(text) -> str:
    """A set code the way it is compared: 'ra01-enoo8' -> 'RA01EN008'."""
    return (str(text or "").upper().replace("-", "").replace(" ", "").replace("O", "0").replace("I", "1"))


def like_escape(text: str) -> str:
    """Make typed text safe inside LIKE ... ESCAPE '\\'."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _printing(row) -> dict:
    out = dict(row)
    have = set((out.get("editions") or "").split("|")) - {""}
    out["editions"] = [e for e in EDITION_ORDER if e in have] + sorted(have - set(EDITION_ORDER))
    return out


def printings_where(conn, where: str, params=(), tail: str = "") -> list:
    """PrintingViews. Each carries `products`: empty as a rule, and the list of TCGplayer products (name, set
    name, whether it is the main one, newest prices per edition) when the printing is sold as more than one."""
    sql = PRINTING_SELECT + " WHERE " + where + " " + tail
    rows = [_printing(r) for r in conn.execute(sql, tuple(params))]
    if rows:
        choices = tcgcsv.product_choices(conn, [r["printing_id"] for r in rows])
        for r in rows:
            r["products"] = choices.get(r["printing_id"], [])
    return rows


def printing_view(conn, printing_id) -> dict | None:
    rows = printings_where(conn, "p.printing_id = ?", (printing_id,))
    return rows[0] if rows else None


def by_code(conn, code) -> list:
    """Printings for one set code. The code as typed first; if nothing has it, the look-alike reading."""
    code = str(code or "").strip().upper()
    if not code or len(code) > 24:
        return []
    rows = printings_where(conn, "p.set_code = ?", (code,), "ORDER BY p.rarity")
    if not rows:
        rows = printings_where(conn, (NORM_SQL % "p.set_code") + " = ?", (norm_code(code),),
                               "ORDER BY p.set_code, p.rarity")
    return rows


def search(conn, q, limit=20) -> dict:
    """Cards by name (or passcode) and printings by set code or set name."""
    q = " ".join(str(q or "").split())[:80]
    try:
        limit = max(1, min(100, int(limit)))
    except (TypeError, ValueError):
        limit = 20
    if len(q) < 2:
        return {"cards": [], "printings": []}
    like = "%" + like_escape(q) + "%"
    starts = like_escape(q) + "%"
    card_sql = """
        SELECT c.card_id, c.name, c.kind, c.frame,
               (SELECT a.image_id FROM artworks a WHERE a.card_id = c.card_id
                 ORDER BY (a.image_id <> a.card_id), a.image_id LIMIT 1) AS image_id,
               (SELECT COUNT(*) FROM printings p WHERE p.card_id = c.card_id) AS printings_count
        FROM cards c WHERE %s
        ORDER BY (c.name = ? COLLATE NOCASE) DESC, (c.name LIKE ? ESCAPE '\\') DESC, c.name COLLATE NOCASE
        LIMIT ?"""
    cards = [dict(r) for r in conn.execute(card_sql % "c.name LIKE ? ESCAPE '\\'", (like, q, starts, limit))]
    if q.isdigit() and 4 <= len(q) <= 9:
        seen = {c["card_id"] for c in cards}
        for r in conn.execute(card_sql % "c.card_id = ?", (int(q), q, starts, 1)):
            if r["card_id"] not in seen:
                cards.insert(0, dict(r))
        cards = cards[:limit]

    printings, seen = [], set()

    def take(rows):
        for row in rows:
            if row["printing_id"] not in seen and len(printings) < limit:
                seen.add(row["printing_id"])
                printings.append(row)

    key = norm_code(q)
    if _CODE_LIKE.fullmatch(q) and len(key) >= 2:
        norm = NORM_SQL % "p.set_code"
        key_like = like_escape(key)
        # one pass over the codes: the whole code first, then codes that start with it, then codes that hold it
        # (ids first, so the full view is built only for the few rows that are shown)
        holds = ("%" if len(key) >= 3 else "") + key_like + "%"
        ids = [r[0] for r in conn.execute(
            "SELECT p.printing_id FROM printings p WHERE " + norm + " LIKE ? ESCAPE '\\' "
            "ORDER BY (" + norm + " = ?) DESC, (" + norm + " LIKE ? ESCAPE '\\') DESC, p.set_code, p.rarity "
            "LIMIT ?", (holds, key, key_like + "%", limit))]
        if ids:
            found = {p["printing_id"]: p for p in printings_where(
                conn, "p.printing_id IN (%s)" % ", ".join("?" * len(ids)), ids)}
            take([found[i] for i in ids if i in found])
    if len(printings) < limit and len(q) >= 3:
        take(printings_where(conn, "p.set_name LIKE ? ESCAPE '\\'", (like,),
                             "ORDER BY s.tcg_date DESC, p.set_code, p.rarity LIMIT %d" % limit))
    return {"cards": cards, "printings": printings}


SET_MAX = 2000              # no set comes near this many printings


def sets_search(conn, q, limit=8) -> dict:
    """The sets whose name holds the typed text, with how many printings each has, so the page can offer
    the whole set (a search shows only the first few printings; a set has a hundred or more)."""
    q = " ".join(str(q or "").split())[:80]
    try:
        limit = max(1, min(30, int(limit)))
    except (TypeError, ValueError):
        limit = 8
    if len(q) < 3:
        return {"sets": []}
    rows = conn.execute(
        "SELECT p.set_name, COUNT(*) AS printings, s.tcg_date FROM printings p "
        "LEFT JOIN sets s ON s.set_name = p.set_name WHERE p.set_name LIKE ? ESCAPE '\\' "
        "GROUP BY p.set_name ORDER BY (p.set_name = ? COLLATE NOCASE) DESC, s.tcg_date DESC, p.set_name "
        "LIMIT ?", ("%" + like_escape(q) + "%", q, limit))
    return {"sets": [dict(r) for r in rows]}


def set_printings(conn, name) -> dict:
    """Every printing of one set, by its exact name (capitals do not matter), in set code order."""
    name = " ".join(str(name or "").split())[:200]
    rows = printings_where(conn, "p.set_name = ? COLLATE NOCASE", (name,),
                           "ORDER BY p.set_code, p.rarity LIMIT %d" % SET_MAX) if name else []
    return {"set_name": rows[0]["set_name"] if rows else name, "printings": rows, "total": len(rows)}


def card_detail(conn, card_id) -> dict | None:
    row = conn.execute("SELECT * FROM cards WHERE card_id = ?", (card_id,)).fetchone()
    if row is None:
        return None
    arts = [r[0] for r in conn.execute(
        "SELECT image_id FROM artworks WHERE card_id = ? ORDER BY (image_id <> ?), image_id", (card_id, card_id))]
    sets, by_key = [], {}
    rows = printings_where(conn, "p.card_id = ?", (card_id,),
                           "ORDER BY (s.tcg_date IS NULL), s.tcg_date DESC, p.set_code, p.rarity")
    for p in rows:
        key = (p["set_code"], p["set_name"])
        if key not in by_key:
            by_key[key] = {"set_code": p["set_code"], "set_name": p["set_name"], "tcg_date": p["tcg_date"],
                           "printings": []}
            sets.append(by_key[key])
        by_key[key]["printings"].append(p)
    return {"card": dict(row), "artworks": arts, "sets": sets}


def _guide_lines() -> dict:
    """The 'how to tell' lines from web/guide/rarities.json (B5's file), in whichever simple shape it has."""
    try:
        with open(paths.WEB_DIR / "guide" / "rarities.json", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if isinstance(data, dict) and isinstance(data.get("rarities"), (list, dict)):
        data = data["rarities"]
    out = {}
    if isinstance(data, dict):
        data = [dict(v, name=k) if isinstance(v, dict) else {"name": k, "how": v} for k, v in data.items()]
    if isinstance(data, list):
        for entry in data:
            if not isinstance(entry, dict):
                continue
            name = entry.get("name") or entry.get("rarity")
            if isinstance(name, str):
                out[name.replace("’", "'")] = entry
    return out


def rarities() -> list:
    """The canonical rarities, each with its short 'how to tell' line ('' when the guide is not there yet)."""
    guide = _guide_lines()
    out = []
    for name in RARITIES:
        entry = guide.get(name) or {}
        how = entry.get("how") or entry.get("how_to_tell") or entry.get("tell") or entry.get("text") or ""
        row = {k: v for k, v in entry.items() if k not in ("name", "rarity")}
        row.update({"name": name, "how": how if isinstance(how, str) else ""})
        out.append(row)
    return out


def owned_filters(conn) -> dict:
    """What the filter boxes may offer: only values the owner's own cards have. One pass over the owned rows:
    first which printings and temporary cards are owned, then their card and set details."""
    archetypes, attributes, levels, set_names, rarities_found = set(), set(), set(), set(), set()

    def take(rows):
        for archetype, attribute, level, set_name, rarity_name in rows:
            if archetype:
                archetypes.add(archetype)
            if attribute:
                attributes.add(attribute)
            if level is not None and level != "":
                levels.add(level)
            if set_name:
                set_names.add(set_name)
            if rarity_name:
                rarities_found.add(rarity_name)

    take(conn.execute(
        "SELECT DISTINCT c.archetype, c.attribute, c.level, p.set_name, p.rarity "
        "FROM (SELECT DISTINCT printing_id FROM items WHERE status = 'owned' AND printing_id IS NOT NULL) o "
        "JOIN printings p ON p.printing_id = o.printing_id LEFT JOIN cards c ON c.card_id = p.card_id"))
    take(conn.execute(
        "SELECT DISTINCT c.archetype, c.attribute, c.level, m.set_name, m.rarity "
        "FROM (SELECT DISTINCT manual_id FROM items WHERE status = 'owned' AND printing_id IS NULL) o "
        "JOIN manual_cards m ON m.manual_id = o.manual_id LEFT JOIN cards c ON c.card_id = m.card_id"))
    years = set()
    if set_names:
        for set_name, year in conn.execute("SELECT set_name, CAST(substr(tcg_date, 1, 4) AS INTEGER) FROM sets "
                                           "WHERE tcg_date IS NOT NULL AND tcg_date <> ''"):
            if set_name in set_names and year:
                years.add(year)
    rarity_order = {name: n for n, name in enumerate(RARITIES)}
    return {
        "archetypes": sorted(archetypes, key=lambda v: (v.casefold(), v)),
        "attributes": sorted(attributes),
        "levels": sorted(levels),
        "sets": sorted(set_names, key=lambda v: (v.casefold(), v)),
        "years": sorted(years, reverse=True),
        "rarities": sorted(rarities_found, key=lambda r: (rarity_order.get(r, 999), r)),
    }


def scanner_state() -> str:
    """'ready' | 'loading' | 'off'. Asks the scanner only if its route module is already loaded."""
    import sys
    for name in ("ygocol.api_scan", "ygocol.scan"):
        mod = sys.modules.get(name)
        fn = getattr(mod, "scanner_state", None) if mod is not None else None
        if callable(fn):
            try:
                state = fn()
            except Exception:
                return "off"
            return state if state in ("ready", "loading", "off") else "off"
    return "off"


def status(conn) -> dict:
    folder = paths.data_dir()
    sources = []
    for row in conn.execute("SELECT * FROM source_status ORDER BY source"):
        entry = dict(row)
        try:
            entry["detail"] = json.loads(entry["detail"]) if entry["detail"] else None
        except ValueError:
            pass
        sources.append(entry)
    return {
        "version": __version__,
        "cards": conn.execute("SELECT COUNT(*) FROM cards").fetchone()[0],
        "printings": conn.execute("SELECT COUNT(*) FROM printings").fetchone()[0],
        "pictures": conn.execute("SELECT COUNT(*) FROM artworks WHERE has_small = 1").fetchone()[0],
        "scanner": scanner_state(),
        "data_dir_ok": bool(folder.is_dir() and os.access(folder, os.W_OK)),
        "sources": sources,
    }
