"""Collection value: gathers the prices for an item, keeps item_current up to date, writes the daily value
snapshots and answers the value questions (summary, history, movers, most valuable, sold profit).

Stdlib only. Every function takes the connection; none starts a download.

Totals never count a card with no price as 0: they say how many cards are priced and how many are not.
Value, cost, gain and profit are added up in money.py (owned_totals, sold_totals), the same functions the
Collection screen uses, so the two screens cannot disagree. A cost that was not entered is unknown, never 0.
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from fractions import Fraction

from . import db, money, projection, tcgcsv
from . import estimate as est

COST_SQL = money.COST_SQL
# the cost of a row when one was entered, else 0 (the row is then counted under "no cost entered")
KNOWN_COST_SQL = "(CASE WHEN " + money.COST_KNOWN_SQL + " THEN " + money.COST_SQL + " ELSE 0 END)"
LOOK_BACK_SLACK_DAYS = 3      # "7 days ago" may use a snapshot up to 3 days older when that day has none
FAKE_NOTE = "You flagged this card as fake or proxy, so it is not valued."
EXTENDED_ART_NOTE = ("This card is marked extended art. The TCGplayer price shown may be for the regular "
                     "version, which TCGplayer lists separately.")


# ------------------------------------------------------------------------------------------- small helpers

class _Tx:
    """A transaction, or nothing when the caller already opened one (db.tx is not re-entrant)."""

    def __init__(self, conn):
        self.conn = conn
        self.own = not conn.in_transaction

    def __enter__(self):
        if self.own:
            self.conn.execute("BEGIN IMMEDIATE")
        return self.conn

    def __exit__(self, exc_type, exc, tb):
        if self.own:
            self.conn.execute("ROLLBACK" if exc_type else "COMMIT")
        return False


def _d(day) -> date:
    return date.fromisoformat(str(day)[:10])


def _shift(day, days) -> str:
    return (_d(day) + timedelta(days=days)).isoformat()


def _int(value, default, low, high):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _pct(now, then):
    if not then:
        return None
    return round((now - then) * 100.0 / then, 1)


# --------------------------------------------------------------------------------- gather and estimate

def target_of(item, facts=None) -> dict:
    """The item as the estimate's target. facts: printing_facts() of its printing, when there is one."""
    out = {"edition": item["edition"], "language": item["language"], "condition": item["condition"],
           "is_graded": bool(item["is_graded"]), "grader": item["grader"], "grade": item["grade"],
           # no printing (a temporary entry): its prices were typed in for this very card
           "printing_language": item["language"], "editions": []}
    if facts:
        out.update(printing_language=facts["language"], editions=list(facts["editions"]))
    return out


_CODE_LANGUAGE = {"EN": "EN", "E": "EN", "": "EN", "JP": "JP", "J": "JP", "AE": "AE", "FR": "FR", "F": "FR",
                  "DE": "DE", "G": "DE", "IT": "IT", "I": "IT", "PT": "PT", "P": "PT", "SP": "SP", "S": "SP",
                  "KR": "KR", "K": "KR"}


def printing_facts(conn, printing_ids) -> dict:
    """{printing_id: {"language" (the language the set code prints: LOB-EN001 EN, LOB-G001 DE, LOB-001 EN),
    "editions" (the editions the printing was made in; empty = not known), "main_product"}}."""
    ids = sorted({int(i) for i in printing_ids if i is not None})
    out = {}
    for start in range(0, len(ids), 500):
        part = ids[start:start + 500]
        marks = ",".join("?" * len(part))
        for r in conn.execute("SELECT printing_id, set_code, tcg_product_id FROM printings"
                              f" WHERE printing_id IN ({marks})", part):
            letters = ""
            code = (r["set_code"] or "").upper()
            if "-" in code:
                tail = code.split("-", 1)[1]
                letters = tail[:len(tail) - len(tail.lstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ"))][:2]
            out[r["printing_id"]] = {"language": _CODE_LANGUAGE.get(letters, "EN"), "editions": [],
                                     "main_product": r["tcg_product_id"]}
        for r in conn.execute("SELECT printing_id, edition FROM printing_editions"
                              f" WHERE printing_id IN ({marks}) ORDER BY edition", part):
            if r["printing_id"] in out:
                out[r["printing_id"]]["editions"].append(r["edition"])
    return out


def _tcg_edition(name):
    """TCGCSV subTypeName -> our edition name, or None when it does not name one (e.g. 'Normal')."""
    text = (name or "").lower()
    if "1st" in text:
        return "1st Edition"
    if "unlimited" in text:
        return "Unlimited"
    if "limited" in text:
        return "Limited"
    return None


def latest_tcg_rows(conn, product_id, today="9999-12-31"):
    """The newest tcg_prices row (not after today) for each edition of a product."""
    return conn.execute(
        "SELECT p.* FROM tcg_prices p JOIN (SELECT edition, MAX(first_seen) AS fs FROM tcg_prices"
        " WHERE product_id = ? AND first_seen <= ? GROUP BY edition) m"
        " ON m.edition = p.edition AND m.fs = p.first_seen"
        " WHERE p.product_id = ? ORDER BY p.edition", (product_id, today, product_id)).fetchall()


def _version_words(product) -> str:
    """'Name (TCGplayer set name)' for the assumption lines."""
    if not product:
        return "the version you picked"
    name = product.get("name") or "TCGplayer product %s" % product.get("product_id")
    return "%s (%s)" % (name, product["set_name"]) if product.get("set_name") else name


def price_product(conn, item, choices=None) -> dict:
    """Which TCGplayer product an item's prices come from.

    -> {"product_id" (None = the printing has no product), "picked" (the owner chose it), "several" (the
    printing is sold as more than one product), "product" (name and set name when known), "others" (ids of
    the printing's other products)}. choices: tcgcsv.product_choices() for this printing when the caller
    already has it (a revalue of many items asks once for all of them)."""
    out = {"product_id": None, "picked": False, "several": False, "product": None, "others": []}
    printing_id = item["printing_id"]
    if printing_id is None:
        return out
    if choices is None:
        choices = tcgcsv.product_choices(conn, [printing_id])
    products = choices.get(printing_id) or []
    pick = item["tcg_product_id"] if "tcg_product_id" in item.keys() else None
    out["several"] = len(products) > 1
    if pick is not None:
        out.update(product_id=pick, picked=True,
                   product=next((p for p in products if p["product_id"] == pick), None))
        if out["product"] is None:                       # a pick TCGplayer no longer lists under this printing
            row = conn.execute("SELECT product_id, name, group_name AS set_name FROM tcg_products "
                               "WHERE product_id = ?", (pick,)).fetchone()
            out["product"] = dict(row) if row else None
    elif products:
        main = next((p for p in products if p["is_main"]), products[0])
        out.update(product_id=main["product_id"], product=main)
    else:
        row = conn.execute("SELECT tcg_product_id FROM printings WHERE printing_id = ?",
                           (printing_id,)).fetchone()
        out["product_id"] = row["tcg_product_id"] if row else None
    out["others"] = [p["product_id"] for p in products if p["product_id"] != out["product_id"]]
    return out


def _named_product(row):
    """The TCGplayer product a stored price names, or None. The seller export names one (its key starts
    with the product id); so does a price the owner typed in for a card whose version was picked (key
    "p<product id>|...")."""
    head = str(row["ext_key"] or "").split("|", 1)[0]
    if row["source"] == "seller_csv":
        return int(head) if head.isdigit() else None
    if row["source"] == "manual" and head[:1] == "p":
        return int(head[1:]) if head[1:].isdigit() else None
    return None


NOT_YOUR_VERSION = "this price is for another version of the card than yours"
VERSION_NOT_SAID = ("this printing is sold as more than one version, and this price does not say which one "
                    "it is for")
TYPED_BEFORE_PICK = ("you typed this price in before you picked which version yours is; type it again if "
                     "it is for the version you picked")


def _version_block(row, chosen, main_product):
    """Why a stored price cannot be used for the item's version of the card, or None. A price is used
    only for the exact product it was seen for; when that cannot be known it is listed and not used."""
    if not chosen["several"]:
        return None
    named = _named_product(row)
    if named is None and row["source"] == "pricecharting":
        named = main_product                              # PriceCharting is matched to the main product
    if named is not None:
        return None if named == chosen["product_id"] else NOT_YOUR_VERSION
    if row["source"] == "manual":                         # typed for the owner's card, no version picked then
        return TYPED_BEFORE_PICK if chosen["picked"] else None
    return VERSION_NOT_SAID


def gather(conn, item, today=None, config=None, choices=None, facts=None):
    """All price observations for the item, as CONTRACT.md section 7 dicts. TCGplayer prices come from the
    product the owner picked for the row, else from the printing's main product. A stored price that is
    for another version (or does not say which) carries not_for and is listed, not used."""
    today = today or db.today()
    stale_days = (config or {}).get("source_stale_days", est.DEFAULTS["source_stale_days"])
    observations = []
    printing_id, manual_id = item["printing_id"], item["manual_id"]
    chosen = price_product(conn, item, choices)
    if facts is None and printing_id is not None:
        facts = printing_facts(conn, [printing_id]).get(printing_id)
    main_product = (facts or {}).get("main_product")

    if printing_id is not None:
        product_id = chosen["product_id"]
        if product_id is not None:
            for price in latest_tcg_rows(conn, product_id, today):
                edition = _tcg_edition(price["edition"])
                seen = min(price["last_seen"], today)
                stale = (_d(today) - _d(seen)).days > stale_days
                tail = f" Last seen {seen}, so it may be out of date." if stale else ""
                base = {"source": "tcgcsv", "observed_on": seen, "edition": edition, "language": "EN",
                        "condition": None, "grader": None, "grade": None, "sample_n": None,
                        "stale": stale, "original": None, "obs_id": None}
                has_market = bool(price["market_cents"]) and price["market_cents"] > 0
                if has_market:
                    observations.append(dict(base, kind="market", usd_cents=price["market_cents"],
                                             label=est.LABELS["tcgcsv:market"] + tail))
                if price["low_cents"] and price["low_cents"] > 0:
                    key = "tcgcsv:asking" if has_market else "tcgcsv:asking_only"
                    observations.append(dict(base, kind="asking", usd_cents=price["low_cents"],
                                             label=est.LABELS[key] + tail))

    where, args = [], []
    if printing_id is not None:
        where.append("printing_id = ?")
        args.append(printing_id)
    if manual_id is not None:
        where.append("manual_id = ?")
        args.append(manual_id)
    if where:
        for row in conn.execute(f"SELECT * FROM price_obs WHERE {' OR '.join(where)}"
                                " ORDER BY observed_on, obs_id", args):
            original = None
            if (row["currency"] or "USD").upper() != "USD":
                original = {"amount_cents": row["amount_cents"], "currency": row["currency"],
                            "fx_rate": row["fx_rate"], "fx_date": row["fx_date"]}
            obs = {"source": row["source"], "kind": row["kind"], "usd_cents": row["usd_cents"],
                   "observed_on": row["observed_on"], "edition": row["edition"],
                   "language": row["language"], "condition": row["condition"], "grader": row["grader"],
                   "grade": row["grade"], "sample_n": row["sample_n"], "label": row["label"],
                   "stale": False, "original": original, "obs_id": row["obs_id"]}
            if not obs["label"]:
                obs["label"] = est.default_label(obs)
            blocked = _version_block(row, chosen, main_product)
            if blocked:
                obs["not_for"] = blocked
            observations.append(obs)
    return observations


def estimate_item(conn, item, today=None, config=None, choices=None, facts=None, memo=None) -> dict:
    """The full Estimate for one items row (or an item id), worked out now. facts: printing_facts() for
    the item's printing when the caller already has it. memo: a dict shared over many items, so similar
    sales for projections are looked up once."""
    if not hasattr(item, "keys"):
        item = conn.execute("SELECT * FROM items WHERE item_id = ?", (item,)).fetchone()
        if item is None:
            return None
    today = today or db.today()
    if choices is None and item["printing_id"] is not None:
        choices = tcgcsv.product_choices(conn, [item["printing_id"]])
    if facts is None and item["printing_id"] is not None:
        facts = printing_facts(conn, [item["printing_id"]])
    mine = (facts or {}).get(item["printing_id"])
    result = est.estimate(gather(conn, item, today, config, choices, mine), target_of(item, mine), today,
                          config)
    chosen = price_product(conn, item, choices)
    result["product"] = {"product_id": chosen["product_id"], "picked": chosen["picked"],
                         "several": chosen["several"],
                         "name": (chosen["product"] or {}).get("name"),
                         "set_name": (chosen["product"] or {}).get("set_name")}
    if chosen["several"] and not chosen["picked"]:
        result["assumptions"].append(
            "TCGplayer sells this set code and rarity as %d different versions. The TCGplayer price here is "
            "for %s. If yours is another version, pick it under Which version is yours? and the price follows."
            % (len(chosen["others"]) + 1, _version_words(chosen["product"])))
    elif chosen["picked"] and chosen["several"]:
        result["assumptions"].append("The TCGplayer price is for the version you picked: %s."
                                     % _version_words(chosen["product"]))
    if item["extended_art"] and any(s["source"] == "tcgcsv" and s["used"] for s in result["sources"]):
        result["assumptions"].append(EXTENDED_ART_NOTE)
    if item["flagged_fake"]:
        for source in result["sources"]:
            if source["used"]:
                source.update(used=False, why_not="this card is flagged as fake or proxy", weight=None,
                              near_mint_cents=None)
        result.update(value_cents=None, low_cents=None, high_cents=None, confidence=None,
                      basis=est.NO_DATA, stale=False, price_on=None, asking=None, assumptions=[FAKE_NOTE])
    elif result["value_cents"] is None:
        _project(conn, item, result, chosen, mine, today, config, memo)
    result["item_id"] = item["item_id"]
    return result


def _project(conn, item, result, chosen, facts, today, config, memo):
    """No value of its own: a projected sale price from similar sales (projection.py), when there is one.
    Not for temporary entries or a card in another language than its printing. A graded card gets the
    ungraded projection as a floor (the owner's choice, 2026-12-10): no condition factor, no cap at an
    ungraded listing, and a graded price the owner types in replaces it."""
    if item["printing_id"] is None or (facts and item["language"] != facts["language"]):
        return
    graded = bool(item["is_graded"])
    factors = dict(est.DEFAULTS["condition_factors"], **((config or {}).get("condition_factors") or {}))
    ask = None
    if chosen["product_id"] is not None and not graded:
        for row in latest_tcg_rows(conn, chosen["product_id"], today):
            if row["low_cents"] and (_tcg_edition(row["edition"]) == item["edition"] or ask is None):
                ask = row["low_cents"]
    p = projection.project(conn, item["printing_id"], item["edition"], today,
                           condition_factor=1.0 if graded else factors.get(item["condition"] or "NM", 1.0),
                           ask_cents=ask, memo=memo)
    if p is None:
        return
    result.update(value_cents=p["cents"], low_cents=p["low_cents"], high_cents=p["high_cents"], confidence="low",
                  basis=projection.basis(p), stale=False, price_on=p["on"], projected=p)
    result["assumptions"] = [a for a in result["assumptions"]
                             if not a.startswith(("An asking price is what", "No price for "))]
    if graded:
        slab = " ".join(x for x in (item["grader"], item["grade"]) if x) or "graded card"
        p["graded_floor"] = slab
        result["basis"] += "; ungraded, as a floor for the " + slab
        result["assumptions"].append(
            "No price for %s was found, so this is the projection for an UNGRADED copy, used as a floor: a %s "
            "is likely worth more. Type a %s price on this card and it replaces the projection." % (slab, slab, slab))
    result["assumptions"].append(
        "No sale of this exact card is known, so the price is projected from similar sales: other %s cards "
        "sold for about %sx the same card's %s (%d sales). It counts in the collection value and is shown "
        "apart as projected. A price you type in replaces it." % (p["rarity"], projection.times(p["ratio"]),
                                                                    p["from_rarity"], p["pair_count"]))
    if p["capped"]:
        result["assumptions"].append("Lowered to this card's cheapest TCGplayer listing: nobody pays more than that.")


def price_history(conn, item_id, days=365, today=None):
    """The TCGplayer price line of one item for the card page chart, or None when the item does not exist.

    -> {"points": [{"day", "market_cents", "low_cents"}], "product": {...}|None, "edition": name|None,
    "note": plain words|None}. The line is for the item's product (its pick, else the printing's main one)
    and its edition. Edition not set: the only edition with prices, else the cheapest one today, and the
    note says which. No rows: an empty list, never zeros."""
    item = conn.execute("SELECT * FROM items WHERE item_id = ?", (item_id,)).fetchone()
    if item is None:
        return None
    days = _int(days, 365, 1, 3650)
    chosen = price_product(conn, item)
    product = None
    if chosen["product_id"] is not None:
        product = {"product_id": chosen["product_id"], "picked": chosen["picked"], "several": chosen["several"],
                   "name": (chosen["product"] or {}).get("name"),
                   "set_name": (chosen["product"] or {}).get("set_name")}
    out = {"points": [], "product": product, "edition": None, "note": None, "days": days}
    if product is None:
        out["note"] = ("A temporary entry has no price history." if item["printing_id"] is None
                       else "TCGplayer has no product for this printing, so there is no price history.")
        return out
    latest = latest_tcg_rows(conn, product["product_id"], today or db.today())
    if not latest:
        out["note"] = "No TCGplayer prices are stored for this card yet."
        return out
    by_name = {}
    for row in latest:
        by_name.setdefault(_tcg_edition(row["edition"]), []).append(row)
    wanted = est.norm_edition(item["edition"])
    if wanted is None:
        def cheapest(name):
            cents = [r["market_cents"] or r["low_cents"] for r in by_name[name]
                     if (r["market_cents"] or r["low_cents"])]
            return min(cents) if cents else float("inf")
        wanted = min(sorted(by_name, key=lambda n: n or ""), key=cheapest)
        if wanted is not None:
            out["note"] = ("The edition of this card is not set. The line shows %s, %s."
                           % (wanted, "the only edition with prices" if len(by_name) == 1
                              else "the cheapest edition today"))
    rows = by_name.get(wanted)
    if rows is None and None in by_name and wanted is not None:
        rows = by_name[None]                               # TCGplayer names no edition for this product
    if not rows:
        out["edition"] = wanted
        out["note"] = "TCGplayer has no %s prices for this card." % wanted
        return out
    out["edition"] = wanted
    raw = rows[0]["edition"]
    out["points"] = [{"day": day, "market_cents": market or None, "low_cents": low or None}
                     for day, market, low in tcgcsv.history(conn, product["product_id"], raw, days)]
    return out


# ------------------------------------------------------------------------------------ revalue, snapshot

def _revalue_rows(conn, rows, today, config=None) -> int:
    count = 0
    for start in range(0, len(rows), 500):
        part = rows[start:start + 500]
        choices = tcgcsv.product_choices(conn, [item["printing_id"] for item in part])
        facts = printing_facts(conn, [item["printing_id"] for item in part])
        memo = {}
        with _Tx(conn):
            for item in part:
                if item["status"] != "owned":             # an estimate says nothing about a card that left
                    conn.execute("DELETE FROM item_current WHERE item_id = ?", (item["item_id"],))
                    continue
                result = estimate_item(conn, item, today, config, choices, facts, memo)
                conn.execute(
                    "INSERT INTO item_current (item_id, est_cents, low_cents, high_cents, confidence, basis,"
                    " detail_json, as_of) VALUES (?,?,?,?,?,?,?,?)"
                    " ON CONFLICT(item_id) DO UPDATE SET est_cents=excluded.est_cents,"
                    " low_cents=excluded.low_cents, high_cents=excluded.high_cents,"
                    " confidence=excluded.confidence, basis=excluded.basis,"
                    " detail_json=excluded.detail_json, as_of=excluded.as_of",
                    (item["item_id"], result["value_cents"], result["low_cents"], result["high_cents"],
                     result["confidence"], result["basis"], json.dumps(result, ensure_ascii=False),
                     result["as_of"]))
                count += 1
    return count


def revalue(conn, item_ids=None, today=None, config=None) -> int:
    """Write item_current. No ids: every owned item. Then refresh today's snapshot (and, after a full
    run, check the alerts). Returns how many items were worked out."""
    today = today or db.today()
    if item_ids is None:
        rows = conn.execute("SELECT * FROM items WHERE status = 'owned' ORDER BY item_id").fetchall()
    else:
        ids = sorted({int(i) for i in item_ids})
        rows = []
        for start in range(0, len(ids), 500):
            part = ids[start:start + 500]
            rows += conn.execute(f"SELECT * FROM items WHERE item_id IN ({','.join('?' * len(part))})"
                                 " ORDER BY item_id", part).fetchall()
    count = _revalue_rows(conn, rows, today, config)
    snapshot(conn, today)
    if item_ids is None:
        try:
            from . import alerts
            alerts.check(conn, today=today)
        except Exception:      # alerts must never stop a price refresh
            pass
    return count


def snapshot(conn, day=None, _fill_missing=True) -> dict:
    """Write item_values for every owned item and value_snapshots (whole collection = list 0, and each
    list) for the day, from the current estimates. Running it again the same day replaces the rows."""
    day = day or db.today()
    if _fill_missing:
        missing = conn.execute(
            "SELECT i.* FROM items i LEFT JOIN item_current c ON c.item_id = i.item_id"
            " WHERE i.status = 'owned' AND c.item_id IS NULL ORDER BY i.item_id").fetchall()
        if missing:
            _revalue_rows(conn, missing, day)
    agg = (f"COALESCE(SUM(CASE WHEN c.est_cents IS NOT NULL THEN c.est_cents * i.quantity ELSE 0 END),0),"
           f" COALESCE(SUM({KNOWN_COST_SQL}),0), COALESCE(SUM(i.quantity),0),"
           " COALESCE(SUM(CASE WHEN c.est_cents IS NOT NULL THEN i.quantity ELSE 0 END),0),"
           " COALESCE(SUM(CASE WHEN c.est_cents IS NULL THEN i.quantity ELSE 0 END),0)")
    with _Tx(conn):
        conn.execute("DELETE FROM item_values WHERE day = ?", (day,))
        conn.execute(
            "INSERT INTO item_values (item_id, day, est_cents, quantity)"
            " SELECT i.item_id, ?, c.est_cents, i.quantity FROM items i"
            " LEFT JOIN item_current c ON c.item_id = i.item_id WHERE i.status = 'owned'", (day,))
        conn.execute("DELETE FROM value_snapshots WHERE day = ?", (day,))
        conn.execute(
            "INSERT INTO value_snapshots (day, list_id, total_cents, cost_cents, cards, priced, unpriced)"
            f" SELECT ?, 0, {agg} FROM items i LEFT JOIN item_current c ON c.item_id = i.item_id"
            " WHERE i.status = 'owned'", (day,))
        conn.execute(
            "INSERT INTO value_snapshots (day, list_id, total_cents, cost_cents, cards, priced, unpriced)"
            f" SELECT ?, l.list_id, {agg} FROM lists l"
            " LEFT JOIN items i ON i.list_id = l.list_id AND i.status = 'owned'"
            " LEFT JOIN item_current c ON c.item_id = i.item_id GROUP BY l.list_id", (day,))
    row = conn.execute("SELECT * FROM value_snapshots WHERE day = ? AND list_id = 0", (day,)).fetchone()
    return dict(row)


# ------------------------------------------------------------------------------------------------ summary

def _past_snapshot(conn, list_id, today, days):
    target = _shift(today, -days)
    return conn.execute(
        "SELECT * FROM value_snapshots WHERE list_id = ? AND day <= ? AND day >= ?"
        " ORDER BY day DESC LIMIT 1",
        (list_id, target, _shift(target, -LOOK_BACK_SLACK_DAYS))).fetchone()


def _price_moves(conn, list_id, day):
    """How much of the change since `day` is prices moving: over the rows held on both days with a value
    on both, (value per copy now - value per copy then) x copies held now. -> (cents, value then of those
    copies, how many cards). Rows added, sold, deleted or corrected since are not in it."""
    sql = ("SELECT COALESCE(SUM((c.est_cents - v.est_cents) * i.quantity), 0) AS moved,"
           " COALESCE(SUM(v.est_cents * i.quantity), 0) AS base, COALESCE(SUM(i.quantity), 0) AS cards"
           " FROM items i JOIN item_current c ON c.item_id = i.item_id"
           " JOIN item_values v ON v.item_id = i.item_id AND v.day = ?"
           " WHERE i.status = 'owned' AND c.est_cents IS NOT NULL AND v.est_cents IS NOT NULL")
    args = [day]
    if list_id is not None:
        sql += " AND i.list_id = ?"
        args.append(list_id)
    row = conn.execute(sql, args).fetchone()
    return row["moved"], row["base"], row["cards"]


def summary(conn, list_id=None, today=None) -> dict:
    """Totals for the whole collection or one list. total_cents is null when no card has a price.

    cost_cents covers the cards that have a cost entered (cost_unknown_cards says how many do not).
    gain_cents covers only the cards with BOTH a price and a cost (gain_cards of them).
    change[...]: {"cents" (total now minus total then), "pct", "since" (the day really compared with),
    "exact" (that is the day asked for), "price_cents" / "price_pct" (the part that is prices moving, on
    the cards held on both days), "holdings_cents" (the rest: cards added, sold, removed or corrected)}."""
    today = today or db.today()
    list_id = int(list_id) if list_id not in (None, "", 0, "0") else None
    source = money.OWNED_FROM + " WHERE i.status = 'owned'"
    t = money.owned_totals(conn, source + (" AND i.list_id = ?" if list_id is not None else ""),
                           [list_id] if list_id is not None else [])
    per_list = money.owned_totals(conn, source, group="i.list_id")
    total = t["value_cents"]
    change = {}
    for label, days in (("1d", 1), ("7d", 7), ("30d", 30)):
        past = _past_snapshot(conn, list_id or 0, today, days)
        if total is None or past is None or not past["priced"]:
            change[label] = None
            continue
        moved, base, cards = _price_moves(conn, list_id, past["day"])
        cents = total - past["total_cents"]
        change[label] = {"cents": cents, "pct": _pct(total, past["total_cents"]), "since": past["day"],
                         "exact": past["day"] == _shift(today, -days),
                         "price_cents": moved, "price_pct": _pct(base + moved, base), "price_cards": cards,
                         "holdings_cents": cents - moved}
    lists = []
    for row in conn.execute("SELECT list_id, name FROM lists ORDER BY sort, list_id"):
        g = per_list.get(row["list_id"])
        lists.append({"list_id": row["list_id"], "name": row["name"],
                      "total_cents": g["value_cents"] if g else None,
                      "cards": g["cards"] if g else 0, "priced": g["priced"] if g else 0,
                      "unpriced": g["unpriced"] if g else 0})
    return {"total_cents": total, "cost_cents": t["cost_cents"], "gain_cents": t["gain_cents"],
            "gain_cards": t["gain_cards"], "gain_value_cents": t["gain_value_cents"],
            "gain_cost_cents": t["gain_cost_cents"], "cost_unknown_cards": t["cost_unknown_cards"],
            "cards": t["cards"], "priced": t["priced"], "unpriced": t["unpriced"],
            "asking_only_cards": t["asking_only_cards"], "stale_cards": t["stale_cards"],
            "projected_cards": t["projected_cards"], "projected_cents": t["projected_cents"],
            "price_on": t["price_on"], "oldest_price_on": t["oldest_price_on"],
            "as_of": t["as_of"], "change": change, "lists": lists, "list_id": list_id,
            "listed": money.listed_totals(conn, " AND i.list_id = ?" if list_id is not None else "",
                                          [list_id] if list_id is not None else [])}


# ------------------------------------------------------------------------------------------------ history

def history(conn, list_id=None, days=90, today=None) -> dict:
    """Value over time from value_snapshots. Days before the first snapshot are drawn from the TCGplayer
    price history for the cards owned today and flagged: estimated_history true, each such point
    estimated true. Those points are worked out on the fly, never stored."""
    today = today or db.today()
    days = _int(days, 90, 1, 3650)
    list_id = int(list_id) if list_id not in (None, "", 0, "0") else None
    start = _shift(today, -days)
    rows = conn.execute("SELECT * FROM value_snapshots WHERE list_id = ? AND day >= ? AND day <= ?"
                        " ORDER BY day", (list_id or 0, start, today)).fetchall()
    points = [{"day": r["day"], "total_cents": r["total_cents"] if r["priced"] else None,
               "cost_cents": r["cost_cents"], "cards": r["cards"], "unpriced": r["unpriced"],
               "estimated": False} for r in rows]
    first_real = conn.execute("SELECT MIN(day) FROM value_snapshots WHERE list_id = ?",
                              (list_id or 0,)).fetchone()[0]
    until = _shift(first_real, -1) if first_real else today
    estimated = _estimated_points(conn, list_id, start, min(until, today)) if until >= start else []
    out = {"points": estimated + points, "estimated_history": bool(estimated)}
    if estimated:
        out["estimated_note"] = ("Days marked estimated show the cards you own today at the TCGplayer "
                                 "prices of that day (via TCGCSV). They are not a record of what you owned "
                                 "then.")
    return out


def _estimated_points(conn, list_id, start, end):
    """Today's holdings at past TCGplayer prices, one point per day from start to end (both included)."""
    sql = ("SELECT i.*, COALESCE(i.tcg_product_id, p.tcg_product_id) AS product_id FROM items i"
           " LEFT JOIN printings p ON p.printing_id = i.printing_id WHERE i.status = 'owned'")
    args = []
    if list_id is not None:
        sql += " AND i.list_id = ?"
        args.append(list_id)
    items = conn.execute(sql, args).fetchall()
    if not items:
        return []
    products = sorted({i["product_id"] for i in items if i["product_id"] is not None})
    steps = {}                                   # product_id -> edition -> [(first_seen, cents)]
    earliest = None
    for start_i in range(0, len(products), 500):
        part = products[start_i:start_i + 500]
        for r in conn.execute(
                "SELECT product_id, edition, first_seen, market_cents, low_cents FROM tcg_prices"
                f" WHERE product_id IN ({','.join('?' * len(part))}) AND first_seen <= ?"
                " ORDER BY product_id, edition, first_seen", part + [end]):
            cents = r["market_cents"]              # never the asking price: that is not a value
            steps.setdefault(r["product_id"], {}).setdefault(_tcg_edition(r["edition"]), []).append(
                (r["first_seen"], cents if cents and cents > 0 else None))
            if earliest is None or r["first_seen"] < earliest:
                earliest = r["first_seen"]
    if earliest is None:
        return []
    start = max(start, earliest)
    if start > end:
        return []
    start_d, n = _d(start), (_d(end) - _d(start)).days + 1
    value_diff, priced_diff = [0] * (n + 1), [0] * (n + 1)
    factors = est.DEFAULTS["condition_factors"]
    cards = cost = 0
    for item in items:
        cards += item["quantity"]
        if item["paid_total_cents"] is not None:  # a cost that was not entered is not 0
            cost += sum(item[k] or 0 for k in ("paid_total_cents", "grading_fee_cents",
                                               "grading_ship_cents", "insurance_cents"))
        if item["is_graded"] or item["flagged_fake"] or (item["language"] or "EN").upper() != "EN":
            continue                             # TCGplayer raw English prices do not apply
        editions = steps.get(item["product_id"])
        if not editions:
            continue
        wanted = est.norm_edition(item["edition"])
        if wanted is None:                       # edition not chosen: the only one, else the cheapest now
            def last_price(name):
                cents = [c for _, c in editions[name] if c]
                return cents[-1] if cents else float("inf")
            wanted = min(sorted(editions, key=lambda x: x or ""), key=last_price)
        series = editions.get(wanted) or editions.get(None)
        if not series:
            continue
        factor = Fraction(str(factors.get((item["condition"] or "NM").upper(), 1.0)))
        for k, (first_seen, cents) in enumerate(series):
            if cents is None:
                continue
            a = max(0, (_d(first_seen) - start_d).days)
            b = n if k + 1 == len(series) else min(n, max(0, (_d(series[k + 1][0]) - start_d).days))
            if a >= b:
                continue
            worth = est._round(Fraction(cents) * factor) * item["quantity"]
            value_diff[a] += worth
            value_diff[b] -= worth
            priced_diff[a] += item["quantity"]
            priced_diff[b] -= item["quantity"]
    points = []
    value = priced = 0
    for k in range(n):
        value += value_diff[k]
        priced += priced_diff[k]
        points.append({"day": (start_d + timedelta(days=k)).isoformat(),
                       "total_cents": value if priced else None, "cost_cents": cost, "cards": cards,
                       "unpriced": cards - priced, "estimated": True})
    return points


# ------------------------------------------------------------------------------------- movers, top, sold

def past_values(conn, today, days):
    """({item_id: cents per copy}, day used) from item_values about `days` ago. Items with no value that
    day are left out."""
    target = _shift(today, -days)
    row = conn.execute("SELECT MAX(day) FROM item_values WHERE day <= ? AND day >= ?",
                       (target, _shift(target, -LOOK_BACK_SLACK_DAYS))).fetchone()
    if row[0] is None:
        return {}, None
    values = {r["item_id"]: r["est_cents"] for r in conn.execute(
        "SELECT item_id, est_cents FROM item_values WHERE day = ? AND est_cents IS NOT NULL", (row[0],))}
    return values, row[0]


def item_views(conn, item_ids) -> dict:
    """{item_id: view}. The full ItemView from B1 when its module is there, else the items row plus name,
    set code, set name, rarity and the current estimate."""
    try:
        from . import collection
        getter = collection.get_item
    except Exception:
        getter = None
    out = {}
    for item_id in item_ids:
        view = None
        if getter is not None:
            try:
                view = getter(conn, item_id)
            except Exception:
                view = None
        if view is None:
            row = conn.execute(
                "SELECT i.*, COALESCE(k.name, m.name) AS name, COALESCE(p.card_id, m.card_id) AS card_id,"
                " COALESCE(p.set_code, m.set_code) AS set_code, COALESCE(p.set_name, m.set_name) AS set_name,"
                " COALESCE(p.rarity, m.rarity) AS rarity, l.name AS list_name,"
                " c.est_cents, c.low_cents, c.high_cents, c.confidence, c.basis, c.as_of"
                " FROM items i LEFT JOIN printings p ON p.printing_id = i.printing_id"
                " LEFT JOIN cards k ON k.card_id = p.card_id"
                " LEFT JOIN manual_cards m ON m.manual_id = i.manual_id"
                " LEFT JOIN lists l ON l.list_id = i.list_id"
                " LEFT JOIN item_current c ON c.item_id = i.item_id WHERE i.item_id = ?",
                (item_id,)).fetchone()
            if row is None:
                continue
            view = dict(row)
            view["is_manual"] = view["printing_id"] is None
            view["total_value_cents"] = (view["est_cents"] * view["quantity"]
                                         if view["est_cents"] is not None else None)
        out[item_id] = dict(view)
    return out


def movers(conn, kind="gainers", days=7, limit=10, list_id=None, by="pct", today=None) -> dict:
    """gainers / losers: owned items whose value per copy changed against about `days` ago. An item with
    no value then or now is left out (it is not a 100% move). top: the most valuable owned items."""
    today = today or db.today()
    days = _int(days, 7, 1, 3650)
    limit = _int(limit, 10, 1, 200)
    if kind not in ("gainers", "losers", "top"):
        raise ValueError("kind must be gainers, losers or top")
    sql = ("SELECT i.item_id, i.quantity, c.est_cents FROM items i JOIN item_current c"
           " ON c.item_id = i.item_id WHERE i.status = 'owned' AND c.est_cents IS NOT NULL")
    args = []
    if list_id not in (None, "", 0, "0"):
        sql += " AND i.list_id = ?"
        args.append(int(list_id))
    now_rows = conn.execute(sql, args).fetchall()
    then, then_day = past_values(conn, today, days)
    rows = []
    for r in now_rows:
        before = then.get(r["item_id"])
        if kind != "top" and (before is None or before <= 0):
            continue
        change = (r["est_cents"] - before) if before is not None else None
        rows.append({"item_id": r["item_id"], "then_cents": before, "now_cents": r["est_cents"],
                     "change_cents": change,
                     "change_pct": _pct(r["est_cents"], before) if before else None})
    key = "change_cents" if by == "cents" else "change_pct"
    if kind == "gainers":
        rows = [r for r in rows if r["change_cents"] > 0]
        rows.sort(key=lambda r: (-r[key], -r["change_cents"], r["item_id"]))
    elif kind == "losers":
        rows = [r for r in rows if r["change_cents"] < 0]
        rows.sort(key=lambda r: (r[key], r["change_cents"], r["item_id"]))
    else:
        rows.sort(key=lambda r: (-r["now_cents"], r["item_id"]))
    rows = rows[:limit]
    views = item_views(conn, [r["item_id"] for r in rows])
    items = [dict(views.get(r["item_id"], {}), **r) for r in rows]
    return {"items": items, "kind": kind, "days": days, "compared_with": then_day}


def most_valuable(conn, limit=10, list_id=None, today=None) -> dict:
    return movers(conn, "top", limit=limit, list_id=list_id, today=today)


def sold(conn, year=None, page=1, page_size=60) -> dict:
    """Sold rows, newest first, one page at a time, with totals for all of them, per year and per
    platform. Profit = sold total - fees - costs, and only for a row that has a cost entered: a row with
    no cost has profit null and is counted in cost_unknown_cards, never as cost 0. A row with no sold
    total is counted in no_amount."""
    page = _int(page, 1, 1, 10 ** 6)
    page_size = _int(page_size, 60, 1, 200)
    where, args = "i.status = 'sold'", []
    if year not in (None, ""):
        where += " AND substr(i.sold_on, 1, 4) = ?"
        args.append(str(year)[:4])
    source = "FROM items i WHERE " + where
    totals = money.sold_totals(conn, source, args)
    rows = conn.execute(
        f"SELECT i.*, {COST_SQL} AS cost_total_cents, {money.GAIN_SQL} AS profit_cents,"
        " COALESCE(k.name, m.name) AS name,"
        " COALESCE(p.set_code, m.set_code) AS set_code, COALESCE(p.rarity, m.rarity) AS rarity"
        " FROM items i LEFT JOIN printings p ON p.printing_id = i.printing_id"
        " LEFT JOIN cards k ON k.card_id = p.card_id"
        " LEFT JOIN manual_cards m ON m.manual_id = i.manual_id"
        " LEFT JOIN item_current ic ON ic.item_id = i.item_id"
        f" WHERE {where} ORDER BY i.sold_on DESC, i.item_id DESC LIMIT ? OFFSET ?",
        args + [page_size, (page - 1) * page_size]).fetchall()
    items = []
    for r in rows:
        view = dict(r)
        view["cost_known"] = r["paid_total_cents"] is not None
        items.append(view)
    years = money.sold_totals(conn, source, args, group="COALESCE(NULLIF(substr(i.sold_on, 1, 4), ''), 'No date')")
    platforms = money.sold_totals(conn, source, args, group="COALESCE(i.sold_platform, 'Not set')")
    return {"items": items, "total": totals["rows"], "page": page, "page_size": page_size, "totals": totals,
            "by_year": [dict(v, year=k) for k, v in sorted(years.items(), reverse=True)],
            "by_platform": [dict(v, platform=k) for k, v in sorted(platforms.items())]}
