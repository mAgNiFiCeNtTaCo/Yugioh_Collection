"""PriceCharting's paid API: graded and sold-based prices. OFF unless the owner stored a key. Stdlib only.

    pricecharting.has_key()                     is a key stored (secrets.json)? The key is never returned.
    pricecharting.set_key(key)                  store it (the route does this)
    pricecharting.remove_key(conn)              forget it AND purge every pricecharting row (their terms)
    pricecharting.lookup(conn, printing_id)     ask for one printing and store what comes back
    pricecharting.refresh_owned(conn)           the printings the owner holds, oldest answers first

Per research/R2-prices.md section 2.3: token `t` in the address, 1 call a second (net.py holds the gap),
prices are whole pennies, `tcg-id` is the TCGplayer product id (our join key), the edition is the
"[1st Edition]" tag in the product name. Their data is for the owner's own use only and must be purged
when the subscription ends: removing the key does that.
The key never goes into settings, logs, error messages, the cache or the chat.
"""
from __future__ import annotations

import json
import os
import re
import urllib.parse

from .. import db, net, paths, rarity, secretstore
from . import status
from .whatnot_sales import revalue_printings

SOURCE = "pricecharting"
API = "https://www.pricecharting.com/api/"
SECRET_NAME = "pricecharting_key"
MAX_PER_RUN = 400            # two calls a printing at one a second: about 15 minutes at most

# API field -> (grader, grade, label). grader None = an ungraded card.
# 'Any' = PriceCharting's number for that grade across grading companies.
FIELDS = {
    "loose-price": (None, None, "PriceCharting ungraded price, from eBay sold listings"),
    "cib-price": ("Any", "7", "PriceCharting price for grade 7, from eBay sold listings"),
    "new-price": ("Any", "8", "PriceCharting price for grade 8, from eBay sold listings"),
    "graded-price": ("Any", "9", "PriceCharting price for grade 9, from eBay sold listings"),
    "box-only-price": ("Any", "9.5", "PriceCharting price for grade 9.5, from eBay sold listings"),
    "manual-only-price": ("PSA", "10", "PriceCharting price for PSA 10, from eBay sold listings"),
    "bgs-10-price": ("BGS", "10", "PriceCharting price for BGS 10, from eBay sold listings"),
    "condition-17-price": ("CGC", "10", "PriceCharting price for CGC 10, from eBay sold listings"),
    "condition-18-price": ("SGC", "10", "PriceCharting price for SGC 10, from eBay sold listings"),
}
_TAG = re.compile(r"\[([^\[\]]+)\]")


class NotEnabled(net.NetError):
    """No key stored: PriceCharting is off."""


# ------------------------------------------------------------------------------------------ the key

def _read_secrets() -> dict:
    """Every entry of secrets.json through the one shared lock. A missing or damaged file reads as empty
    (the source is then simply off); writing goes through secretstore.update, which refuses a damaged file."""
    try:
        return secretstore.read()
    except (OSError, ValueError):
        return {}


def has_key() -> bool:
    return bool(_read_secrets().get(SECRET_NAME))


def set_key(key) -> None:
    key = str(key or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_\-]{16,128}", key):
        raise ValueError("That does not look like a PriceCharting API key.")
    secretstore.update(lambda data: data.__setitem__(SECRET_NAME, key))


def remove_key(conn) -> int:
    """Forget the key and purge every PriceCharting price. Returns how many rows were purged."""
    secretstore.update(lambda data: data.pop(SECRET_NAME, None))
    return purge(conn)


def purge(conn) -> int:
    printing_ids = {r[0] for r in conn.execute(
        "SELECT DISTINCT printing_id FROM price_obs WHERE source = ? AND printing_id IS NOT NULL", (SOURCE,))}
    with db.tx(conn):
        gone = conn.execute("DELETE FROM price_obs WHERE source = ?", (SOURCE,)).rowcount
        conn.execute("DELETE FROM source_status WHERE source = ?", (SOURCE,))
    revalue_printings(conn, printing_ids)
    return gone


# ------------------------------------------------------------------------------------------ the API

def _call(client, endpoint, **params):
    key = _read_secrets().get(SECRET_NAME)
    if not key:
        raise NotEnabled("PriceCharting is off: no key is stored.")
    query = urllib.parse.urlencode(dict(params, t=key))
    try:
        reply = client.get_json(API + endpoint + "?" + query)       # never cached: the address holds the key
    except net.NetError as e:
        if e.status in (401, 402):
            raise net.NetError("PriceCharting did not accept the key (is the subscription active?).",
                               status=e.status) from None
        raise
    if not isinstance(reply, dict) or reply.get("status") != "success":
        message = str(reply.get("error-message") or "no reason given")[:120] if isinstance(reply, dict) else "bad reply"
        raise net.NetError("PriceCharting answered with an error: %s" % message)
    return reply


def read_tags(product_name) -> dict:
    """'Blue-Eyes White Dragon [1st Edition] LOB-001' -> {"edition": "1st Edition", "rarity": None}.
    An untagged name gives edition None: PriceCharting does not say which edition it is."""
    edition = rarity_name = None
    for tag in _TAG.findall(str(product_name or "")):
        low = tag.strip().lower()
        if low in ("1st edition", "first edition"):
            edition = "1st Edition"
        elif low in ("limited", "limited edition"):
            edition = "Limited"
        elif low == "unlimited":
            edition = "Unlimited"
        elif rarity.known(tag):
            rarity_name = tag.strip()
    return {"edition": edition, "rarity": rarity_name}


def _fits(product, printing, rarities_of_code) -> bool:
    """Is this PriceCharting product the given printing? tcg-id decides when it is there."""
    tcg_id = str(product.get("tcg-id") or "").strip()
    if tcg_id.isdigit() and printing["tcg_product_id"]:
        return int(tcg_id) == printing["tcg_product_id"]
    name = str(product.get("product-name") or "").upper()
    if printing["set_code"] not in re.split(r"[^A-Z0-9\-]+", name):
        return False
    if not str(product.get("console-name") or "").lower().startswith("yugioh"):
        return False
    tag = read_tags(product.get("product-name"))["rarity"]
    if tag:
        return rarity.canon(tag, rarity.set_prefix_of(printing["set_code"])) == printing["rarity"]
    return len(rarities_of_code) == 1          # untagged = the set's base rarity: only safe when there is one


def observations(product, printing_id, day, now) -> list:
    """price_obs rows (as dicts) for one PriceCharting product record."""
    edition = read_tags(product.get("product-name"))["edition"]
    try:
        volume = int(product.get("sales-volume"))
    except (TypeError, ValueError):
        volume = None
    rows = []
    for field, (grader, grade, label) in FIELDS.items():
        cents = product.get(field)
        if isinstance(cents, bool) or not isinstance(cents, int) or cents <= 0:
            continue
        rows.append({"printing_id": printing_id, "edition": edition, "language": None, "condition": None,
                     "grader": grader, "grade": grade, "source": SOURCE, "kind": "guide", "amount_cents": cents,
                     "currency": "USD", "usd_cents": cents, "observed_on": day, "fetched_at": now,
                     "sample_n": volume if grader is None else None, "label": label,
                     "note": str(product.get("product-name") or "")[:200],
                     "ext_key": "%s:%s" % (product.get("id"), field)})
    return rows


def lookup(conn, printing_id, client=None) -> dict:
    """Ask PriceCharting about one printing and store its prices. Returns {"products": n, "prices": n}."""
    client = client or net.default_client()
    printing = conn.execute(
        "SELECT p.printing_id, p.set_code, p.rarity, p.tcg_product_id, c.name FROM printings p "
        "JOIN cards c ON c.card_id = p.card_id WHERE p.printing_id = ?", (printing_id,)).fetchone()
    if printing is None:
        raise net.NetError("That printing does not exist.")
    rarities = {r[0] for r in conn.execute("SELECT rarity FROM printings WHERE set_code = ?", (printing["set_code"],))}
    found = _call(client, "products", q="%s %s" % (printing["name"], printing["set_code"])).get("products") or []
    day, now = db.today(), db.now_iso()
    rows, products = [], 0
    for hit in found[:6]:
        if not isinstance(hit, dict) or hit.get("id") is None:
            continue
        name = str(hit.get("product-name") or "").upper()
        if printing["set_code"] not in re.split(r"[^A-Z0-9\-]+", name):
            continue
        full = _call(client, "product", id=hit["id"])
        if _fits(full, printing, rarities):
            products += 1
            rows.extend(observations(full, printing["printing_id"], day, now))
    with db.tx(conn):
        for r in rows:
            conn.execute(
                "INSERT INTO price_obs (printing_id, edition, language, condition, grader, grade, source, kind, "
                "amount_cents, currency, usd_cents, observed_on, fetched_at, sample_n, label, note, ext_key) "
                "VALUES (:printing_id, :edition, :language, :condition, :grader, :grade, :source, :kind, "
                ":amount_cents, :currency, :usd_cents, :observed_on, :fetched_at, :sample_n, :label, :note, "
                ":ext_key) ON CONFLICT(source, ext_key) DO UPDATE SET printing_id = excluded.printing_id, "
                "edition = excluded.edition, amount_cents = excluded.amount_cents, usd_cents = excluded.usd_cents, "
                "observed_on = excluded.observed_on, fetched_at = excluded.fetched_at, "
                "sample_n = excluded.sample_n, note = excluded.note", r)
    return {"products": products, "prices": len(rows)}


def refresh_owned(conn, client=None, progress=None, limit=MAX_PER_RUN) -> dict:
    """Look up the printings the owner holds, the ones asked longest ago first."""
    if not has_key():
        raise NotEnabled("PriceCharting is off: no key is stored.")
    say = progress or (lambda fraction, message: None)
    ids = [r[0] for r in conn.execute(
        "SELECT i.printing_id, MAX(o.fetched_at) AS seen FROM items i LEFT JOIN price_obs o "
        "ON o.printing_id = i.printing_id AND o.source = ? WHERE i.status = 'owned' AND i.printing_id IS NOT NULL "
        "GROUP BY i.printing_id ORDER BY seen IS NOT NULL, seen LIMIT ?", (SOURCE, int(limit)))]
    status.tried(conn, SOURCE)
    prices = 0
    try:
        for n, printing_id in enumerate(ids):
            say(n / max(1, len(ids)), "PriceCharting: card %d of %d" % (n + 1, len(ids)))
            prices += lookup(conn, printing_id, client)["prices"]
    except net.NetError as e:
        status.failed(conn, SOURCE, e)
        raise
    status.ok(conn, SOURCE, {"printings_asked": len(ids), "prices_stored": prices})
    revalue_printings(conn, set(ids))
    return {"changed": bool(prices), "printings_asked": len(ids), "prices_stored": prices}
