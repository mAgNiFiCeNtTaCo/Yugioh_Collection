"""Projected sale price for a card that has no sale price of its own (the owner asked for it on 2026-12-10,
for Grand Master Rares that TCGplayer has never recorded a sale of).

How it is made, only from TCGplayer market prices (recent sales, via TCGCSV):
 1. The base: the same card under the same set code in ANOTHER rarity, with a market price for the same
    edition (Clear Wing Synchro Dragon MAMS-EN014 Starlight Rare: $124).
 2. Similar sales: other cards that have BOTH rarities with a market price, same edition, seen in the last
    MAX_AGE_DAYS days. Each gives a ratio (Galaxy-Eyes Photon Change Dragon GMR $2,000 / its Starlight $98).
    With 3 or more, a ratio more than OUTLIER_FACTOR times off the median is dropped (a $20 "sale" of a
    Grand Master Rare). At least MIN_PAIRS ratios must be left, or there is no projection.
    Fewer than QUARTILES_FROM left that differ by more than OUTLIER_FACTOR times: no projection either.
 3. Projected = base x median ratio; range = base x smallest to largest ratio, or the middle half of them
    with QUARTILES_FROM or more (at least +-RANGE_MIN_PCT).
    Scaled to the card's condition like every other price. Never above the card's own cheapest TCGplayer
    listing: nobody buys it for more than that.
 4. When several other rarities could be the base, the one with the most similar sales wins.

The result always says it is projected, and from which sales. Confidence is low. It is only used when the
card has no value of its own (valuation.estimate_item); a price the owner types in wins over it.
"""
from __future__ import annotations

from datetime import date, timedelta
from statistics import median

MIN_PAIRS = 2
OUTLIER_FACTOR = 3.0
MAX_AGE_DAYS = 30
RANGE_MIN_PCT = 10
QUARTILES_FROM = 5
SHOW_PAIRS = 10                 # similar sales kept in the result (the ones nearest the middle)


def _edition(name):
    text = (name or "").lower()
    if "1st" in text:
        return "1st Edition"
    if "unlimited" in text:
        return "Unlimited"
    if "limited" in text:
        return "Limited"
    return None


def _latest_markets(conn, where, args, today):
    """{(card_id, set_code, rarity, edition): {"cents", "on", "name"}} from the newest tcg_prices row of each
    printing's main product and edition, seen in the last MAX_AGE_DAYS days, with a market price."""
    since = (date.fromisoformat(today) - timedelta(days=MAX_AGE_DAYS)).isoformat()
    rows = conn.execute(
        "SELECT p.card_id, p.set_code, p.rarity, c.name, t.edition, t.market_cents, t.last_seen"
        " FROM printings p JOIN cards c ON c.card_id = p.card_id"
        " JOIN tcg_prices t ON t.product_id = p.tcg_product_id"
        " JOIN (SELECT product_id, edition, MAX(first_seen) AS fs FROM tcg_prices"
        "       WHERE first_seen <= ? AND product_id IN (SELECT tcg_product_id FROM printings p WHERE " + where + ")"
        "       GROUP BY product_id, edition) m ON m.product_id = t.product_id AND m.edition = t.edition"
        "       AND m.fs = t.first_seen"
        " WHERE " + where + " AND t.last_seen >= ? AND t.market_cents > 0",
        [today] + list(args) + list(args) + [since]).fetchall()
    out = {}
    for r in rows:
        key = (r["card_id"], r["set_code"], r["rarity"], _edition(r["edition"]))
        if key[3] is None:
            continue
        out[key] = {"cents": int(r["market_cents"]), "on": min(r["last_seen"], today), "name": r["name"]}
    return out


def _ratios(conn, rarity, other, edition, today, memo):
    """Similar sales: [{"set_code", "name", "cents", "base_cents", "ratio", "on"}] for cards with both rarities."""
    key = (rarity, other, edition, today)
    if key in memo:
        return memo[key]
    markets = _latest_markets(conn, "p.rarity IN (?, ?)", (rarity, other), today)
    pairs = []
    for (card_id, code, r, ed), top in markets.items():
        if r != rarity or ed != edition:
            continue
        base = markets.get((card_id, code, other, ed))
        if base is None:
            continue
        pairs.append({"set_code": code, "name": top["name"], "cents": top["cents"], "base_cents": base["cents"],
                      "ratio": top["cents"] / base["cents"], "on": max(top["on"], base["on"])})
    pairs.sort(key=lambda p: p["set_code"])
    memo[key] = pairs
    return pairs


def _keep(pairs):
    """Drop ratios far off the median (3 or more pairs only). -> (kept, dropped)."""
    if len(pairs) < 3:
        return pairs, []
    mid = median(p["ratio"] for p in pairs)
    kept = [p for p in pairs if max(p["ratio"] / mid, mid / p["ratio"]) <= OUTLIER_FACTOR]
    return kept, [p for p in pairs if p not in kept]


def project(conn, printing_id, edition, today, condition_factor=1.0, ask_cents=None, memo=None):
    """The projection for one owned card, or None. edition: the card's edition ('1st Edition', 'Unlimited',
    'Limited', or anything else = not known: the base edition with the most similar sales is used).
    ask_cents: the card's own cheapest TCGplayer listing (Near Mint) for that edition, if any.

    -> {"cents", "low_cents", "high_cents", "on", "rarity", "from_rarity", "edition", "ratio", "base":
       {"set_code", "rarity", "cents", "on"}, "pairs": [...], "dropped": [...], "capped": bool}"""
    memo = {} if memo is None else memo
    me = conn.execute("SELECT card_id, set_code, rarity FROM printings WHERE printing_id = ?", (printing_id,)).fetchone()
    if me is None or not me["rarity"]:
        return None
    markets = _latest_markets(conn, "p.card_id = ? AND p.set_code = ?", (me["card_id"], me["set_code"]), today)
    best = None
    for (card_id, code, rarity, ed), base in markets.items():
        if rarity == me["rarity"] or (edition in ("1st Edition", "Unlimited", "Limited") and ed != edition):
            continue
        kept, dropped = _keep(_ratios(conn, me["rarity"], rarity, ed, today, memo))
        if len(kept) < MIN_PAIRS:
            continue
        spread = [p["ratio"] for p in kept]
        if len(kept) < QUARTILES_FROM and max(spread) > OUTLIER_FACTOR * min(spread):
            continue                     # a few sales that disagree this much say nothing
        if best is None or len(kept) > len(best[2]):
            best = (rarity, ed, kept, dropped, base)
    if best is None:
        return None
    other, ed, kept, dropped, base = best
    ratios = sorted(p["ratio"] for p in kept)
    ratio = median(ratios)
    lo_r, hi_r = ratios[0], ratios[-1]
    if len(ratios) >= QUARTILES_FROM:
        lo_r, hi_r = ratios[(len(ratios) - 1) // 4], ratios[(3 * (len(ratios) - 1) + 3) // 4]
    value = base["cents"] * ratio * condition_factor
    low = min(base["cents"] * lo_r * condition_factor, value * (1 - RANGE_MIN_PCT / 100))
    high = max(base["cents"] * hi_r * condition_factor, value * (1 + RANGE_MIN_PCT / 100))
    capped = False
    if ask_cents:
        cap = ask_cents * condition_factor
        if value > cap:
            value, capped = cap, True
        high = min(high, cap)
        low = min(low, value)
    return {"cents": int(round(value)), "low_cents": int(round(low)), "high_cents": int(round(high)),
            "on": max([base["on"]] + [p["on"] for p in kept]), "rarity": me["rarity"], "from_rarity": other,
            "edition": ed, "ratio": round(ratio, 2), "ratio_words": times(ratio),
            "base": {"set_code": me["set_code"], "rarity": other, "cents": base["cents"], "on": base["on"]},
            "pair_count": len(kept), "dropped_count": len(dropped),
            "pairs": [dict(p, ratio=round(p["ratio"], 2)) for p in _middle(kept, ratio)],
            "dropped": [dict(p, ratio=round(p["ratio"], 2)) for p in dropped[:SHOW_PAIRS]], "capped": capped}


def _middle(pairs, ratio):
    near = sorted(pairs, key=lambda p: abs(p["ratio"] - ratio))[:SHOW_PAIRS]
    return sorted(near, key=lambda p: p["set_code"])


def basis(p) -> str:
    """One line for the card and the collection list."""
    return ("projected from similar sales: %d %s cards sold for about %sx their %s; this card's %s sells for %s"
            % (p["pair_count"], p["rarity"], times(p["ratio"]), p["from_rarity"], p["from_rarity"],
               "$%s" % format(p["base"]["cents"] / 100, ",.2f")))


def times(ratio) -> str:
    """22 for 21.96, 2.5 for 2.47: how many times as much, in plain words."""
    return ("%.1f" % ratio).rstrip("0").rstrip(".") if ratio < 10 else "%d" % round(ratio)
