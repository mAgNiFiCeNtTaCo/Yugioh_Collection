"""TCGplayer products, editions and prices through TCGCSV (category 2 = Yu-Gi-Oh!). Stdlib only.

    tcgcsv.sync(conn)                              one sync per TCGCSV update (last-updated.txt is asked first)
    tcgcsv.latest_price(conn, product_id, edition) -> row or None
    tcgcsv.history(conn, product_id, edition, days) -> [(day, market_cents, low_cents)]
    tcgcsv.backfill(conn, days)                    optional, never automatic: old days from the daily archives

How it fits together:
- tcg_products holds every TCGplayer product of the category (sealed ones too, with no number).
- join_all() ties single-card products to printings on set code + canonical rarity. A product TCGplayer
  has and YGOPRODeck lacks becomes a printing with source 'tcgcsv' when the card can be told by set code or
  exact name; otherwise the product stays unjoined and is counted, with the reason.
- tcg_prices follows the change-only rule: a new row only when the market or the low price changed, else
  last_seen moves (mid, high and direct low are then kept up to date in place on that row).
  A missing market price is stored as NULL, never 0.
- printing_editions is filled from the price sub types (1st Edition, Unlimited, Limited).

TCGCSV's rules, enforced here and in net.py: named User-Agent, at least 120 ms between requests, one sync per
update, never from a page request, every archive at most once.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import time
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from . import catalog, db, net, paths, rarity
from .sources import status

BASE = "https://tcgcsv.com/"
CATEGORY = 2
URL_UPDATED = BASE + "last-updated.txt"
URL_GROUPS = BASE + "tcgplayer/%d/groups" % CATEGORY
URL_PRODUCTS = BASE + "tcgplayer/%d/%%d/products" % CATEGORY
URL_PRICES = BASE + "tcgplayer/%d/%%d/prices" % CATEGORY
URL_ARCHIVE = BASE + "archive/tcgplayer/prices-%s.ppmd.7z"
ARCHIVE_FIRST_DAY = "2024-02-08"
EDITIONS = ("1st Edition", "Unlimited", "Limited")
CACHE_AGE = 6 * 24 * 3600          # replies are cached under the update stamp, so a stopped sync can resume
PRICE_FIELDS = ("market_cents", "low_cents", "mid_cents", "high_cents", "direct_low_cents")

# How to find a printing's products quickly: join_all() only ever ties a product to a printing that carries
# the product's own number as its set code, and tcg_products has an index on number (none on printing_id).
PRODUCT_OF_PRINTING = "t.number = p.set_code AND t.printing_id = p.printing_id"

_BRACKET = re.compile(r"\(([^()]*)\)")
_SHORT = {"utr": "ultimate rare", "scr": "secret rare", "qcsr": "quarter century secret rare",
          "qcr": "quarter century secret rare", "str": "starlight rare", "plsr": "platinum secret rare",
          "gsr": "gold secret rare", "ghr": "ghost rare", "pur": "prismatic ultimate rare",
          "pcr": "prismatic collector's rare", "cr": "collector's rare", "sr": "super rare",
          "ur": "ultra rare", "gmr": "grand master rare"}


# ---------------------------------------------------------------------------------------------- small helpers

def to_cents(value):
    """A TCGCSV dollar number -> whole cents. None, junk and 0 or less -> None (no price, never $0)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        cents = int((Decimal(str(value)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except (InvalidOperation, ValueError):
        return None
    return cents if cents > 0 else None


def fold_name(value) -> str:
    s = str(value or "")
    for a, b in (("’", "'"), ("‘", "'"), ("“", '"'), ("”", '"')):
        s = s.replace(a, b)
    return re.sub(r"[^0-9a-z]+", " ", s.casefold()).strip()


def strip_brackets(name) -> str:
    return re.sub(r"\s+", " ", _BRACKET.sub(" ", str(name or ""))).strip()


def _repeats_rarity(word, rarity_name) -> bool:
    w = fold_name(word)
    r = fold_name(rarity_name)
    if not w or not r:
        return False
    if w == r or all(part in r.split() for part in w.split()):
        return True
    if len(w) >= 2 and w == "".join(part[0] for part in r.split()):
        return True
    return fold_name(_SHORT.get(w, "")) == r


def variant_words(product_name, rarity_name) -> list:
    """Bracketed words in a TCGplayer product name that are more than the rarity said again:
    'Ash Blossom (UR)' -> [], 'Dark Magician (Extended Art)' -> ['Extended Art']."""
    return [m.group(1).strip() for m in _BRACKET.finditer(str(product_name or ""))
            if m.group(1).strip() and not _repeats_rarity(m.group(1), rarity_name)]


def product_fields(product) -> dict:
    ext = {}
    for entry in product.get("extendedData") or []:
        if isinstance(entry, dict) and entry.get("name"):
            ext[entry["name"]] = entry.get("value")
    number = catalog.norm_code(ext.get("Number")) or None
    raw = catalog.clean_text(ext.get("Rarity")) or None
    return {"product_id": int(product["productId"]), "name": catalog.clean_text(product.get("name")),
            "number": number, "rarity_raw": raw, "url": product.get("url") or None}


def _results(reply) -> list:
    rows = reply.get("results") if isinstance(reply, dict) else None
    if not isinstance(rows, list):
        raise net.NetError("TCGCSV gave an answer the app did not expect. The last good prices are kept.")
    return rows


# ---------------------------------------------------------------------------------------------- products

def save_products(conn, group, products) -> dict:
    """Upsert one group's products. The join to printings is kept; join_all() redoes it afterwards."""
    group_id = int(group["groupId"])
    group_name = catalog.clean_text(group.get("name"))
    rows, singles = [], 0
    for product in products:
        if not isinstance(product, dict) or product.get("productId") is None:
            continue
        f = product_fields(product)
        prefix = rarity.set_prefix_of(f["number"]) if f["number"] else None
        canonical = rarity.canon(f["rarity_raw"], prefix, "tcgcsv") if f["rarity_raw"] else None
        if f["number"] or f["rarity_raw"]:
            singles += 1
        rows.append((f["product_id"], group_id, group_name, f["name"], f["number"], f["rarity_raw"],
                     canonical, f["url"]))
    conn.executemany(
        "INSERT INTO tcg_products (product_id, group_id, group_name, name, number, rarity_raw, rarity, url) "
        "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(product_id) DO UPDATE SET group_id=excluded.group_id, "
        "group_name=excluded.group_name, name=excluded.name, number=excluded.number, "
        "rarity_raw=excluded.rarity_raw, rarity=excluded.rarity, url=excluded.url", rows)
    return {"products": len(rows), "single_cards": singles}


# ---------------------------------------------------------------------------------------------- the join

def join_all(conn, groups=None) -> dict:
    """Tie every single-card product to a printing. Safe to run again: the result only depends on the data.

    Returns the join report (also what sync() stores in source_status.detail).
    """
    by_code = {}
    for row in conn.execute("SELECT printing_id, card_id, set_code, rarity, set_name, tcg_product_id "
                            "FROM printings"):
        by_code.setdefault(row["set_code"], []).append(dict(row))
    card_name, name_card = {}, {}
    for card_id, name in conn.execute("SELECT card_id, name FROM cards"):
        folded = fold_name(name)
        card_name[card_id] = folded
        name_card[folded] = card_id if folded not in name_card else None       # None = two cards, no guess
    junk = catalog.junk_codes(conn)
    products = conn.execute(
        "SELECT product_id, group_id, group_name, name, number, rarity_raw, rarity, printing_id "
        "FROM tcg_products WHERE number IS NOT NULL OR rarity_raw IS NOT NULL ORDER BY product_id").fetchall()

    def by_name(product, rows):
        """Of several printings, the ones whose card carries the product's name."""
        want = fold_name(strip_brackets(product["name"]))
        return [r for r in rows if card_name.get(r["card_id"]) == want]

    targets, to_add, reasons, unknown_rarities, fresh = {}, {}, {}, {}, {}

    def miss(product, why):
        reasons[why] = reasons.get(why, 0) + 1
        targets[product["product_id"]] = None

    for product in products:
        code, raw = product["number"], product["rarity_raw"]
        canonical = rarity.canon(raw, rarity.set_prefix_of(code), "tcgcsv") if raw else None
        fresh[product["product_id"]] = canonical
        if not code:
            miss(product, "no set code on the TCGplayer product")
            continue
        candidates = rarity.tcg_candidates(raw) if raw else ()
        if canonical is None and raw and rarity.tcg_says_nothing(raw):
            # "Promo" is not a rarity. The card list knows the real one when the code has one printing.
            rows = by_code.get(code, [])
            hits = by_name(product, rows) or rows
            if len(hits) == 1:
                targets[product["product_id"]] = ("have", hits[0]["printing_id"])
            else:
                miss(product, "TCGplayer only says Promo and the set code does not point at one printing")
            continue
        if canonical is None and not candidates:
            if raw:
                unknown_rarities[raw] = unknown_rarities.get(raw, 0) + 1
            miss(product, "rarity name not known to the app" if raw else "no rarity on the TCGplayer product")
            continue
        rows = by_code.get(code, [])
        wanted = (canonical,) if canonical else candidates
        hits = [r for r in rows if r["rarity"] in wanted]
        if len(hits) > 1:
            hits = by_name(product, hits) or hits
        if len(hits) == 1:
            targets[product["product_id"]] = ("have", hits[0]["printing_id"])
            continue
        if len(hits) > 1:
            miss(product, "set code and rarity fit several printings")
            continue
        if canonical is None:
            miss(product, "TCGplayer's rarity name fits several of ours and none is listed for the set code")
            continue
        alias = [r for r in rows if rarity.PRICED_AS.get(r["rarity"]) == canonical]
        if len(alias) > 1:
            alias = by_name(product, alias) or alias
        if alias and len({r["card_id"] for r in alias}) == 1:
            # e.g. a Short Print: TCGplayer sells it as its Common product
            targets[product["product_id"]] = ("have", alias[0]["printing_id"])
            continue
        # TCGplayer has a printing the card list lacks: find the card
        ids = {r["card_id"] for r in rows} or set(junk.get(code, ()))
        named = name_card.get(fold_name(strip_brackets(product["name"])))
        if len(ids) == 1:
            card_id = next(iter(ids))
            if named is not None and named != card_id:
                miss(product, "set code and card name point at different cards")
                continue
        elif len(ids) > 1:
            if named not in ids:
                miss(product, "set code is shared by several cards and the name did not settle it")
                continue
            card_id = named
        elif named is not None:
            card_id = named
        else:
            miss(product, "card not found by set code or exact name")
            continue
        key = (card_id, code, canonical)
        to_add.setdefault(key, {"raw": raw, "group_name": product["group_name"],
                                "set_name": next((r["set_name"] for r in rows if r["set_name"]), None)})
        targets[product["product_id"]] = ("add", key)

    group_dates = {}
    for g in groups or []:
        group_dates[catalog.clean_text(g.get("name"))] = (int(g["groupId"]), str(g.get("publishedOn") or "")[:10],
                                                          g.get("abbreviation") or None)
    added = 0
    with db.tx(conn):
        new_ids = {}
        for (card_id, code, canonical), info in to_add.items():
            set_name = info["set_name"] or info["group_name"]
            cur = conn.execute(
                "INSERT OR IGNORE INTO printings (card_id, set_code, set_name, rarity, rarity_raw, region, source) "
                "VALUES (?,?,?,?,?,?,'tcgcsv')",
                (card_id, code, set_name, canonical, info["raw"], catalog.parse_region(code)))
            added += cur.rowcount
            new_ids[(card_id, code, canonical)] = conn.execute(
                "SELECT printing_id FROM printings WHERE card_id=? AND set_code=? AND rarity=?",
                (card_id, code, canonical)).fetchone()[0]
            if not info["set_name"] and set_name:
                gid, published, abbreviation = group_dates.get(set_name, (None, "", None))
                conn.execute("INSERT OR IGNORE INTO sets (set_name, set_prefix, tcg_date, tcg_group_id) "
                             "VALUES (?,?,?,?)", (set_name, abbreviation or rarity.set_prefix_of(code),
                                                  published or None, gid))

        # which product speaks for each printing: a plain one before a variant, a newer set before an older
        # one, then the lower product id
        by_printing = {}
        final = {}
        for product in products:
            target = targets.get(product["product_id"])
            printing_id = None
            if target:
                printing_id = target[1] if target[0] == "have" else new_ids[target[1]]
            final[product["product_id"]] = printing_id
            if printing_id is not None:
                variant = bool(variant_words(product["name"], fresh[product["product_id"]] or product["rarity_raw"]))
                rank = (1 if variant else 0, -product["group_id"], product["product_id"])
                by_printing.setdefault(printing_id, []).append((rank, product["product_id"]))
        main = {printing_id: min(ranked)[1] for printing_id, ranked in by_printing.items()}
        extra = sum(len(ranked) - 1 for ranked in by_printing.values())
        clashes = sum(1 for ranked in by_printing.values()
                      if sum(1 for rank, _ in ranked if rank[0] == 0) > 1)

        conn.executemany("UPDATE tcg_products SET rarity = ? WHERE product_id = ?",
                         [(fresh[p["product_id"]], p["product_id"]) for p in products
                          if fresh[p["product_id"]] != p["rarity"]])
        conn.executemany("UPDATE tcg_products SET printing_id = ? WHERE product_id = ? AND printing_id IS NOT ?",
                         [(pid, product_id, pid) for product_id, pid in final.items()])
        # printings priced as another rarity's product (Short Print -> the Common product of the same code)
        rows = conn.execute("SELECT printing_id, card_id, set_code, rarity FROM printings").fetchall()
        index = {(r["card_id"], r["set_code"], r["rarity"]): r["printing_id"] for r in rows}
        for r in rows:
            if r["printing_id"] in main:
                continue
            stand_in = rarity.PRICED_AS.get(r["rarity"])
            other = index.get((r["card_id"], r["set_code"], stand_in)) if stand_in else None
            if other in main:
                main[r["printing_id"]] = main[other]
        current = {r[0]: r[1] for r in conn.execute("SELECT printing_id, tcg_product_id FROM printings")}
        changes = [(main.get(pid), pid) for pid, old in current.items() if main.get(pid) != old]
        conn.executemany("UPDATE printings SET tcg_product_id = ? WHERE printing_id = ?", changes)

        # sets.tcg_group_id: the group that carries most of a set's joined products
        tally = {}
        for row in conn.execute(
                "SELECT p.set_name, t.group_id, COUNT(*) FROM tcg_products t JOIN printings p "
                "ON p.printing_id = t.printing_id WHERE p.set_name IS NOT NULL GROUP BY p.set_name, t.group_id"):
            best = tally.get(row[0])
            if best is None or row[2] > best[1]:
                tally[row[0]] = (row[1], row[2])
        conn.executemany("UPDATE sets SET tcg_group_id = ? WHERE set_name = ? AND tcg_group_id IS NOT ?",
                         [(gid, name, gid) for name, (gid, _n) in tally.items()])

    per_set = {}
    for product in products:
        entry = per_set.setdefault(product["group_name"] or str(product["group_id"]), [0, 0])
        entry[0 if final[product["product_id"]] is not None else 1] += 1
    gaps = {name: {"joined": j, "unjoined": u} for name, (j, u) in per_set.items() if u}
    unjoined = sum(u for _j, u in per_set.values())
    return {
        "single_card_products": len(products),
        "joined": len(products) - unjoined,
        "unjoined": unjoined,
        "joined_as_second_product": extra,       # variants (Extended Art...) and same code + rarity in two sets
        "printings_with_two_plain_products": clashes,
        "printings_added": added,
        "printings_with_price_product": len(main),
        "unjoined_reasons": reasons,
        "unknown_rarity_names": unknown_rarities,
        "sets": len(per_set),
        "sets_joined_100pct": sum(1 for _j, u in per_set.values() if not u),
        "sets_with_gaps": dict(sorted(gaps.items(), key=lambda kv: -kv[1]["unjoined"])),
    }


def fill_editions(conn) -> int:
    """printing_editions from the price sub types. Rows are only added, never taken away."""
    marks = ",".join("?" * len(EDITIONS))
    cur = conn.execute(
        "INSERT OR IGNORE INTO printing_editions (printing_id, edition) "
        "SELECT DISTINCT p.printing_id, t.edition FROM printings p JOIN tcg_prices t "
        "ON t.product_id = p.tcg_product_id WHERE t.edition IN (%s)" % marks, EDITIONS)
    return cur.rowcount


# ---------------------------------------------------------------------------------------------- prices

def _numbers(row) -> tuple:
    return (to_cents(row.get("marketPrice")), to_cents(row.get("lowPrice")), to_cents(row.get("midPrice")),
            to_cents(row.get("highPrice")), to_cents(row.get("directLowPrice")))


def put_price(conn, product_id, edition, day, numbers) -> str:
    """Record one product + edition's prices for one day, change-only. Works for any day, old or new.

    A new row is written only when the market or the low price changed. When only mid, high or direct low
    changed, the newest row before that day takes the new numbers in place and its last_seen moves on.
    Returns 'new', 'moved' (a stretch grew), 'same', 'changed' (same day, corrected) or 'kept'."""
    numbers = tuple(numbers)
    cols = ", ".join(PRICE_FIELDS)
    minor = ("UPDATE tcg_prices SET mid_cents=?, high_cents=?, direct_low_cents=?%s "
             "WHERE product_id=? AND edition=? AND first_seen=?")
    prev = conn.execute(
        "SELECT first_seen, last_seen, %s FROM tcg_prices WHERE product_id=? AND edition=? AND first_seen<=? "
        "ORDER BY first_seen DESC LIMIT 1" % cols, (product_id, edition, day)).fetchone()
    if prev is not None:
        before = tuple(prev[2:])
        same_main = before[:2] == numbers[:2]              # market and low
        if prev["last_seen"] >= day:
            if before == numbers:
                return "same"
            if prev["first_seen"] == day == prev["last_seen"]:
                conn.execute("UPDATE tcg_prices SET market_cents=?, low_cents=?, mid_cents=?, high_cents=?, "
                             "direct_low_cents=? WHERE product_id=? AND edition=? AND first_seen=?",
                             numbers + (product_id, edition, day))
                return "changed"
            if same_main and prev["last_seen"] == day:
                conn.execute(minor % "", numbers[2:] + (product_id, edition, prev["first_seen"]))
                return "changed"
            return "kept"                 # a day inside a recorded stretch: the record stands
        if same_main:
            conn.execute(minor % ", last_seen=?", numbers[2:] + (day, product_id, edition, prev["first_seen"]))
            return "moved"
    nxt = conn.execute(
        "SELECT first_seen, %s FROM tcg_prices WHERE product_id=? AND edition=? AND first_seen>? "
        "ORDER BY first_seen LIMIT 1" % cols, (product_id, edition, day)).fetchone()
    if nxt is not None and tuple(nxt[1:3]) == numbers[:2]:
        conn.execute("UPDATE tcg_prices SET first_seen=? WHERE product_id=? AND edition=? AND first_seen=?",
                     (day, product_id, edition, nxt["first_seen"]))
        return "moved"
    conn.execute("INSERT INTO tcg_prices (product_id, edition, first_seen, last_seen, %s) "
                 "VALUES (?,?,?,?,?,?,?,?,?)" % cols, (product_id, edition, day, day) + numbers)
    return "new"


def save_prices(conn, prices, day, single_ids) -> dict:
    """Store one group's price rows for one day. Only single cards (single_ids) are kept."""
    counts = {"new": 0, "moved": 0, "same": 0, "changed": 0, "kept": 0}
    for row in prices:
        if not isinstance(row, dict):
            continue
        try:
            product_id = int(row.get("productId"))
        except (TypeError, ValueError):
            continue
        edition = str(row.get("subTypeName") or "").strip()
        if product_id not in single_ids or not edition:
            continue
        numbers = _numbers(row)
        if all(n is None for n in numbers):
            continue
        counts[put_price(conn, product_id, edition, day, numbers)] += 1
    return counts


def latest_price(conn, product_id, edition):
    """The newest price row of a product + edition (a sqlite3.Row with first_seen, last_seen and the
    *_cents columns), or None. last_seen is the date the numbers were last confirmed."""
    return conn.execute("SELECT * FROM tcg_prices WHERE product_id=? AND edition=? "
                        "ORDER BY first_seen DESC LIMIT 1", (product_id, edition)).fetchone()


def products_for_printing(conn, printing_id) -> list:
    """Every TCGplayer product tied to a printing, the one that speaks for it first. More than one means
    TCGplayer sells several things under the same set code and rarity: a reprint run ('25th Anniversary
    Edition', '2020 Date Reprint'), a colour or an extended-art version. Each has its own prices."""
    rows = conn.execute(
        "SELECT t.product_id, t.name, t.group_id, t.group_name, t.url, "
        "(t.product_id = p.tcg_product_id) AS is_main FROM printings p JOIN tcg_products t "
        "ON " + PRODUCT_OF_PRINTING + " WHERE p.printing_id = ? ORDER BY is_main DESC, t.product_id",
        (printing_id,)).fetchall()
    return [dict(r) for r in rows]


def product_choices(conn, printing_ids) -> dict:
    """{printing_id: [product, ...]} for the printings that TCGplayer sells as MORE than one product (others
    are left out). The product that speaks for the printing comes first. Each product:
    {"product_id", "name", "set_name", "is_main", "prices": [{"edition", "market_cents", "low_cents",
    "as_of"}]} with the newest price per edition; a missing price is None, never 0."""
    ids = sorted({int(i) for i in printing_ids if i is not None})
    found = {}
    for start in range(0, len(ids), 500):
        part = ids[start:start + 500]
        for r in conn.execute(
                "SELECT t.printing_id, t.product_id, t.name, t.group_name, (t.product_id = p.tcg_product_id) "
                "AS is_main FROM printings p JOIN tcg_products t ON " + PRODUCT_OF_PRINTING + " "
                "WHERE p.printing_id IN (%s) ORDER BY is_main DESC, t.product_id" % ",".join("?" * len(part)),
                part):
            found.setdefault(r["printing_id"], []).append(
                {"product_id": r["product_id"], "name": r["name"], "set_name": r["group_name"],
                 "is_main": bool(r["is_main"]), "prices": []})
    out = {pid: rows for pid, rows in found.items() if len(rows) > 1}
    by_product = {row["product_id"]: row for rows in out.values() for row in rows}
    wanted = sorted(by_product)
    order = {name: n for n, name in enumerate(EDITIONS)}
    for start in range(0, len(wanted), 500):
        part = wanted[start:start + 500]
        for r in conn.execute(
                "SELECT product_id, edition, market_cents, low_cents, last_seen, MAX(first_seen) FROM tcg_prices "
                "WHERE product_id IN (%s) GROUP BY product_id, edition" % ",".join("?" * len(part)), part):
            by_product[r["product_id"]]["prices"].append(
                {"edition": r["edition"], "market_cents": r["market_cents"] or None,
                 "low_cents": r["low_cents"] or None, "as_of": r["last_seen"]})
    for row in by_product.values():
        row["prices"].sort(key=lambda p: (order.get(p["edition"], 9), p["edition"]))
    return out


def history(conn, product_id, edition, days) -> list:
    """[(day, market_cents, low_cents)] for each of the last `days` days that a price row covers,
    oldest first. Days nothing was recorded for are left out; a missing market price is None."""
    today = date.fromisoformat(db.today())
    start = today - timedelta(days=max(0, int(days)))
    out = []
    rows = conn.execute("SELECT first_seen, last_seen, market_cents, low_cents FROM tcg_prices "
                        "WHERE product_id=? AND edition=? AND last_seen>=? ORDER BY first_seen",
                        (product_id, edition, start.isoformat())).fetchall()
    for first, last, market, low in rows:
        d = max(date.fromisoformat(first), start)
        end = min(date.fromisoformat(last), today)
        while d <= end:
            out.append((d.isoformat(), market, low))
            d += timedelta(days=1)
    return out


# ---------------------------------------------------------------------------------------------- the sync

def sync(conn, client=None, progress=None, force=False, recheck_after=1200) -> dict:
    """One sync per TCGCSV update. Returns {"changed": bool, ...}; on failure the last good prices stay,
    source_status gets last_error and the error is raised again.

    force: run the join and the price pass again for the current update (replies come from the cache, so
    nothing is downloaded twice). recheck_after: seconds before last-updated.txt may be asked again.
    """
    client = client or net.default_client()
    say = progress or (lambda fraction, message: None)
    saved = status.meta_get(conn, "tcgcsv_last_updated")
    checked = float(status.meta_get(conn, "tcgcsv_checked_at") or 0)
    if saved and not force and 0 <= time.time() - checked < recheck_after:
        return {"changed": False, "last_updated": saved,
                "message": "Prices were checked a few minutes ago; TCGplayer data of %s is in use." % saved[:10]}
    status.tried(conn, "tcgcsv")
    try:
        say(0.01, "Asking TCGCSV when it last updated")
        stamp = client.get_text(URL_UPDATED).strip()
        if not re.match(r"\d{4}-\d{2}-\d{2}T", stamp):
            raise net.NetError("TCGCSV's update stamp was not a date. The last good prices are kept.")
        status.meta_set(conn, "tcgcsv_checked_at", time.time())
        if stamp == saved and not force:
            status.ok(conn, "tcgcsv")
            return {"changed": False, "last_updated": stamp,
                    "message": "Prices are up to date (TCGplayer data of %s)." % stamp[:10]}
        day = stamp[:10]
        groups = _results(client.get_json(URL_GROUPS, cache_age=CACHE_AGE, cache_tag=stamp))
        try:
            modified = json.loads(status.meta_get(conn, "tcgcsv_group_modified") or "{}")
        except ValueError:
            modified = {}
        totals = {"new": 0, "moved": 0, "same": 0, "changed": 0, "kept": 0}
        fetched_products = 0
        for i, group in enumerate(groups):
            group_id = int(group["groupId"])
            say(0.02 + 0.9 * i / max(1, len(groups)),
                "Prices: set %d of %d (%s)" % (i + 1, len(groups), catalog.clean_text(group.get("name"))))
            known = {r[0]: r[1] for r in conn.execute(
                "SELECT product_id, (number IS NOT NULL OR rarity_raw IS NOT NULL) FROM tcg_products "
                "WHERE group_id = ?", (group_id,))}
            prices = _results(client.get_json(URL_PRICES % group_id, cache_age=CACHE_AGE, cache_tag=stamp))
            price_ids = {int(p["productId"]) for p in prices if isinstance(p, dict) and p.get("productId") is not None}
            if (force or not known or modified.get(str(group_id)) != group.get("modifiedOn")
                    or not price_ids <= set(known)):
                products = _results(client.get_json(URL_PRODUCTS % group_id, cache_age=CACHE_AGE, cache_tag=stamp))
                with db.tx(conn):
                    save_products(conn, group, products)
                fetched_products += 1
                modified[str(group_id)] = group.get("modifiedOn")
                known = {r[0]: r[1] for r in conn.execute(
                    "SELECT product_id, (number IS NOT NULL OR rarity_raw IS NOT NULL) FROM tcg_products "
                    "WHERE group_id = ?", (group_id,))}
            singles = {pid for pid, single in known.items() if single}
            with db.tx(conn):
                counts = save_prices(conn, prices, day, singles)
            for k, v in counts.items():
                totals[k] += v
        say(0.93, "Joining TCGplayer products to the card list")
        report = join_all(conn, groups)
        with db.tx(conn):
            editions_added = fill_editions(conn)
            status.meta_set(conn, "tcgcsv_group_modified", json.dumps(modified))
            status.meta_set(conn, "tcgcsv_last_updated", stamp)
        report.update({
            "changed": True, "last_updated": stamp, "price_day": day, "groups": len(groups),
            "product_lists_downloaded": fetched_products,
            "price_rows_new": totals["new"], "price_rows_moved": totals["moved"] + totals["same"],
            "price_rows_corrected": totals["changed"], "editions_added": editions_added,
            "printings_with_editions": conn.execute(
                "SELECT COUNT(DISTINCT printing_id) FROM printing_editions").fetchone()[0],
            "price_rows_total": conn.execute("SELECT COUNT(*) FROM tcg_prices").fetchone()[0],
        })
        status.ok(conn, "tcgcsv", report)
        net.prune_cache("tcgcsv.com", 3 * 24 * 3600)
        say(1.0, "Prices saved")
        return report
    except net.NetError as e:
        status.failed(conn, "tcgcsv", e)
        raise


def rejoin(conn) -> dict:
    """Run the join again without downloading anything (after a catalogue update) and save the report."""
    report = join_all(conn)
    with db.tx(conn):
        report["editions_added"] = fill_editions(conn)
    old = (status.get(conn, "tcgcsv") or {}).get("detail") or {}
    old.update(report)
    conn.execute("UPDATE source_status SET detail = ? WHERE source = 'tcgcsv'", (json.dumps(old),))
    return report


# ---------------------------------------------------------------------------------------------- archives

def archives_done(conn) -> list:
    try:
        return sorted(set(json.loads(status.meta_get(conn, "tcgcsv_archives_done") or "[]")))
    except ValueError:
        return []


def read_archive(body: bytes, day: str) -> list:
    """The Yu-Gi-Oh! price rows inside one daily archive (7-Zip; folders date/category/group/prices)."""
    try:
        import py7zr
    except ImportError:
        raise net.NetError("The older-price archives need one more program part (py7zr) that is not installed. "
                           "In the project folder run: .venv\\Scripts\\python.exe -m pip install py7zr") from None
    work = tempfile.mkdtemp(prefix="tcgcsv-", dir=str(paths.cache_dir()))
    try:
        packed = os.path.join(work, "archive.7z")
        with open(packed, "wb") as f:
            f.write(body)
        wanted = re.compile(r"^%s/%d/\d+/prices$" % (re.escape(day), CATEGORY))
        with py7zr.SevenZipFile(packed, mode="r") as archive:
            names = [n for n in archive.getnames() if wanted.match(n.replace("\\", "/"))]
            if names:
                archive.extract(path=work, targets=names)
        rows = []
        for name in names:
            path = os.path.join(work, *name.replace("\\", "/").split("/"))
            try:
                with open(path, "rb") as f:
                    rows.extend(_results(json.loads(f.read().decode("utf-8-sig"))))
            except (OSError, ValueError, net.NetError):
                continue
        return rows
    except net.NetError:
        raise
    except Exception:
        raise net.NetError("The price archive of %s could not be read (the file may be damaged)." % day) from None
    finally:
        shutil.rmtree(work, ignore_errors=True)


def backfill(conn, days, client=None, progress=None, pause=5.0) -> dict:
    """Fill price history from TCGCSV's daily archives. Optional and never automatic (tools/sync.py only).
    Each archive is downloaded at most once, ever: the days already read are kept in meta."""
    client = client or net.default_client()
    say = progress or (lambda fraction, message: None)
    done = set(archives_done(conn))
    today = db.today()
    wanted = sorted({d for d in days if ARCHIVE_FIRST_DAY <= d < today and d not in done}, reverse=True)
    singles = {r[0] for r in conn.execute(
        "SELECT product_id FROM tcg_products WHERE number IS NOT NULL OR rarity_raw IS NOT NULL")}
    if not singles:
        raise net.NetError("Run a normal price sync first: the archives only hold prices, not the products.")
    out = {"days_read": [], "days_missing": [], "days_skipped_already_read": len(set(days) & done),
           "price_rows_new": 0, "price_rows_moved": 0}
    for i, day in enumerate(wanted):
        say(i / max(1, len(wanted)), "Price archive of %s (%d of %d)" % (day, i + 1, len(wanted)))
        try:
            reply = client.get(URL_ARCHIVE % day, timeout=300)
        except net.Blocked:
            raise
        except net.NetError as e:
            if e.status != 404:
                raise
            out["days_missing"].append(day)
            rows = None
        else:
            rows = read_archive(reply.body, day)
        with db.tx(conn):
            if rows:
                counts = save_prices(conn, rows, day, singles)
                out["price_rows_new"] += counts["new"]
                out["price_rows_moved"] += counts["moved"]
                out["days_read"].append(day)
            done.add(day)
            status.meta_set(conn, "tcgcsv_archives_done", json.dumps(sorted(done)))
        if i + 1 < len(wanted):
            client.sleep(pause)
    with db.tx(conn):
        fill_editions(conn)
    say(1.0, "Archives read")
    return out
