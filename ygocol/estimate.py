"""The best estimate for one card (CONTRACT.md section 7). Pure: no database, no clock, no randomness.

estimate(observations, target, today, config=None) -> Estimate

The numbers the owner may want to tune are in DEFAULTS just below. Pass config={...} with the same keys to
override any of them (the two tables are merged key by key).

How the number is made, in order:
 1. Drop prices that are not for this exact card: another version (the caller says so with not_for),
    another edition, another language, graded versus raw, another grader or grade, a date in the future.
    A price that does not SAY its language is used only when the card's language is the printing's own
    language; a price that does not say its edition is used only when the printing was made in one edition
    (or the source is one of exact_sources). Otherwise it is listed and not used, with the reason.
    A graded card with no price for its own grader and grade has no price data.
 2. Drop prices older than max_age_days, unless nothing newer exists (then the estimate is marked stale).
 3. Edition "Unknown": when the prices name one edition, that one is used. When they name several, the
    cheapest edition is used, the assumption is written down and confidence is capped at low.
 4. Bring every price that states a condition to Near Mint (divide by its condition factor). A price with no
    condition (TCGplayer market via TCGCSV) is treated as Near Mint. Graded cards skip this step.
 5. Outliers. 4 or more prices: drop those further from the median than outlier_mads scaled median absolute
    deviations (and never closer than outlier_min_band_pct of the median, so a tight cluster does not throw
    out a normal price). 2 or 3 prices: drop at most one ASKING price that is over small_set_ratio times, or
    under 1 / small_set_ratio of, the median of the others (the furthest one; on a tie the higher one,
    because parked high asking prices are the usual problem).
 6. Weight = source weight x 0.5 ^ (age in days / half_life_days).
 7. Value = weighted median. Range = weighted 25th to 75th percentile, widened to at least plus/minus
    range_min_pct; with one price plus/minus single_range_pct.
 8. Scale value and range from Near Mint to the card's own condition.
 9. Confidence: high needs high_min_obs prices from at least high_min_families INDEPENDENT sources, one of
    them sold-based and newer than high_sold_max_age days, and a tight range. medium = a sold-based price
    newer than medium_sold_max_age days. Otherwise low. An estimate that rests only on old prices is low.
10. Asking prices alone are never the value. With no sold-based price left, value_cents is null, the basis
    says "no sold-based price", and the asking price is reported on its own under "asking" (cents, how
    many, label, date). It does not count toward any total.

Weighted percentile used here: sort by price, add up the weights; the answer is the first price where the
running weight passes the wanted share of the total. When the running weight lands exactly on the share, the
answer is halfway between that price and the next (so two equal-weight prices give their midpoint).
"""
from __future__ import annotations

import math
from datetime import date
from fractions import Fraction

DEFAULTS = {
    # Weight by "source:kind". Looked up as: exact, then "*:asking" for any asking price, then "source:*",
    # then "*:kind", then default_weight. Sold-based numbers count more than asking numbers.
    "source_weights": {
        "whatnot_own:sold": 1.0,     # the owner's own sale
        "manual:sold": 1.0,          # a sold price the owner typed in
        "*:sold": 1.0,
        "pricecharting:*": 0.8,      # built from eBay sold listings
        "tcgcsv:market": 0.6,        # TCGplayer market price (recent sales), via TCGCSV
        "seller_csv:market": 0.5,    # the owner's TCGplayer seller export
        "*:market": 0.5,
        "*:guide": 0.5,
        "cardmarket:*": 0.3,
        "*:asking": 0.2,             # asking / low / listed median
    },
    "default_weight": 0.3,
    "half_life_days": 14,            # a price counts half as much every 14 days
    "max_age_days": 180,             # older prices are ignored unless nothing else exists
    # The app's own assumption, shown to the owner. Not market data.
    "condition_factors": {"NM": 1.00, "LP": 0.85, "MP": 0.70, "HP": 0.50, "DMG": 0.35},
    "outlier_min_n": 4,
    "outlier_mads": 3.0,
    "mad_scale": 1.4826,             # makes the median absolute deviation comparable to a standard deviation
    "outlier_min_band_pct": 20,      # a price within 20% of the median is never called an outlier
    "small_set_ratio": 3.0,
    "range_min_pct": 10,
    "single_range_pct": 25,
    "high_min_obs": 3,
    "high_sold_max_age": 30,
    "high_range_pct": 25,
    "medium_sold_max_age": 60,
    "sold_based_kinds": ["sold", "market", "guide"],
    # Sources that are the same data under another name count once for "high" confidence. A source not
    # listed is its own family. TCGplayer through TCGCSV and through the seller export is ONE source.
    "source_families": {"tcgcsv": "tcgplayer", "seller_csv": "tcgplayer"},
    # Sources where every sold price is a separate sale (each one is independent evidence).
    "per_sale_sources": ["manual", "whatnot_own"],
    "high_min_families": 2,          # "high" needs at least this many independent sources
    # Sources that say exactly which product and edition a price is for even when the edition field is
    # empty: TCGplayer's own price line of the product, and a price the owner typed for the card in hand.
    # A price from any other source that does not state its edition or language is listed and not used,
    # unless the printing leaves no doubt (see step 1 in the text above).
    "exact_sources": ["tcgcsv", "seller_csv", "manual"],
    "source_stale_days": 3,          # used by valuation.py: a TCGCSV price last seen longer ago is stale
}

CONDITION_NAMES = {"NM": "Near Mint", "LP": "Lightly Played", "MP": "Moderately Played",
                   "HP": "Heavily Played", "DMG": "Damaged"}

NO_DATA = "no price data"

# Plain one-line statements (research/R2-prices.md section 4), used when an observation has no label.
LABELS = {
    "tcgcsv:market": "TCGplayer market price via TCGCSV, updated daily, per rarity and edition, not per "
                     "condition; based on recent TCGplayer sales.",
    "tcgcsv:asking": "Lowest TCGplayer asking price via TCGCSV; this is what sellers ask, not what buyers "
                     "paid.",
    "tcgcsv:asking_only": "Lowest TCGplayer asking price via TCGCSV; no recent sales, so this is what "
                          "sellers ask, not what buyers paid.",
    "seller_csv": "TCGplayer price for this condition, from your own seller export of {date}.",
    "pricecharting:raw": "PriceCharting ungraded price, from eBay sold listings, updated daily.",
    "pricecharting:graded": "PriceCharting price for {grader} {grade}, from eBay sold listings, updated "
                            "daily.",
    "whatnot_own": "Your own Whatnot sale: {money} on {date}.",
    "cardmarket": "Cardmarket 7-day average in EUR, converted at the ECB rate of {fx_date}.",
    "manual:sold": "Sold price you typed in, {date}.",
    "manual:asking": "Asking price you typed in, {date}.",
    "condition": "Estimated from the Near Mint price using this app's own condition factors; not market data.",
}

_EDITIONS = {"1st edition": "1st Edition", "1st": "1st Edition", "first edition": "1st Edition",
             "unlimited": "Unlimited", "unlimited edition": "Unlimited",
             "limited": "Limited", "limited edition": "Limited"}


# ------------------------------------------------------------------------------------------- small helpers

def money(cents) -> str:
    cents = int(cents)
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}${cents // 100:,}.{cents % 100:02d}"


def norm_edition(value):
    """'1st Edition' | 'Unlimited' | 'Limited' | another name as given | None when not known."""
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() == "unknown":
        return None
    return _EDITIONS.get(text.lower(), text)


def _norm_upper(value):
    if value is None:
        return None
    text = str(value).strip().upper()
    return text or None


def _norm_grade(value):
    """'10', '10.0' and 10 are the same grade; '9.5' stays '9.5'."""
    if value is None:
        return None
    text = str(value).strip().upper()
    if not text:
        return None
    try:
        number = Fraction(text)
    except (ValueError, ZeroDivisionError):
        return text
    return str(number.numerator) if number.denominator == 1 else str(float(number))


def _day(value):
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _round(value) -> int:
    """Round half up to whole cents."""
    return math.floor(Fraction(value) + Fraction(1, 2))


def _config(config):
    cfg = {k: (dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v)
           for k, v in DEFAULTS.items()}
    for key, value in (config or {}).items():
        if isinstance(value, dict) and isinstance(cfg.get(key), dict):
            cfg[key].update(value)
        else:
            cfg[key] = value
    return cfg


def source_weight(source, kind, cfg=None) -> float:
    table = (cfg or DEFAULTS)["source_weights"]
    keys = [f"{source}:{kind}"]
    if kind == "asking":
        keys.append("*:asking")
    keys += [f"{source}:*", f"*:{kind}"]
    for key in keys:
        if key in table:
            return float(table[key])
    return float((cfg or DEFAULTS)["default_weight"])


def default_label(obs) -> str:
    """The plain statement for an observation that came without a label."""
    source, kind = obs.get("source"), obs.get("kind")
    original = obs.get("original") or {}
    fields = {"date": obs.get("observed_on") or "", "grader": obs.get("grader") or "",
              "grade": obs.get("grade") or "", "fx_date": original.get("fx_date") or "",
              "money": money(obs["usd_cents"]) if isinstance(obs.get("usd_cents"), int) else ""}
    if source == "tcgcsv":
        key = "tcgcsv:asking" if kind == "asking" else "tcgcsv:market"
    elif source == "pricecharting":
        key = "pricecharting:graded" if obs.get("grader") else "pricecharting:raw"
    elif source == "manual":
        key = "manual:asking" if kind == "asking" else "manual:sold"
    elif source in LABELS:
        key = source
    else:
        return f"{source or 'Unknown source'} {kind or 'price'}, {fields['date']}".strip(", ")
    return LABELS[key].format(**fields)


def weighted_percentile(pairs, share):
    """pairs: [(value, weight)]. share: 0..1. See the module text for the exact rule."""
    ordered = sorted(pairs, key=lambda p: p[0])
    total = 0.0
    for _, weight in ordered:
        total += weight
    want = share * total
    eps = 1e-12 * total
    running = 0.0
    for i, (value, weight) in enumerate(ordered):
        running += weight
        if running > want + eps:
            return value
        if abs(running - want) <= eps:
            if i + 1 < len(ordered):
                return (Fraction(value) + Fraction(ordered[i + 1][0])) / 2
            return value
    return ordered[-1][0]


def _median(values):
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    return ordered[mid] if n % 2 else (ordered[mid - 1] + ordered[mid]) / 2


def _plural(n, word):
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


# -------------------------------------------------------------------------------------------- the estimate

def estimate(observations, target, today, config=None):
    """Work out the Estimate (CONTRACT.md section 7) for one item from the prices seen for its printing.

    observations: list of dicts with source, kind, usd_cents, observed_on, edition, language, condition,
      grader, grade, sample_n, label; optional: stale (bool), original ({amount_cents, currency, fx_rate,
      fx_date}), obs_id, not_for (plain words: the caller already knows this price is for another version
      of the card; it is listed with that reason and not used). Never changed by this function.
    target: dict with edition, language, condition, is_graded, grader, grade; optional: printing_language
      (the language the printing itself is in; default EN) and editions (the editions the printing was
      made in; default: not known).
    today: 'YYYY-MM-DD' (or a date).
    """
    cfg = _config(config)
    today_d = _day(today)
    if today_d is None:
        raise ValueError("today must be a date like 2026-12-08")
    factors = {k: Fraction(str(v)) for k, v in cfg["condition_factors"].items()}
    sold_kinds = set(cfg["sold_based_kinds"])

    t_edition = norm_edition(target.get("edition"))
    t_language = _norm_upper(target.get("language"))
    t_condition = _norm_upper(target.get("condition"))
    if t_condition not in factors:
        t_condition = "NM"
    t_graded = bool(target.get("is_graded"))
    t_grader = _norm_upper(target.get("grader"))
    t_grade = _norm_grade(target.get("grade"))
    p_language = _norm_upper(target.get("printing_language")) or "EN"
    p_editions = [norm_edition(x) for x in (target.get("editions") or []) if norm_edition(x)]
    exact_sources = set(cfg["exact_sources"])
    slab = " ".join(x for x in (t_grader, t_grade) if x) or "graded"

    assumptions = []
    entries = []
    for obs in observations:
        entry = {"obs": obs, "why_not": None, "age": None, "nm": None, "weight": None}
        entries.append(entry)
        if obs.get("not_for"):
            entry["why_not"] = str(obs["not_for"])
            continue
        cents = obs.get("usd_cents")
        if isinstance(cents, bool) or not isinstance(cents, int) or cents <= 0:
            entry["why_not"] = "no usable amount"
            continue
        seen = _day(obs.get("observed_on"))
        if seen is None:
            entry["why_not"] = "no usable date"
            continue
        if seen > today_d:
            entry["why_not"] = f"dated in the future ({seen.isoformat()}), so it is not used"
            continue
        entry["age"] = (today_d - seen).days
        o_grader = _norm_upper(obs.get("grader"))
        o_grade = _norm_grade(obs.get("grade"))
        if t_graded:
            if not o_grader:
                entry["why_not"] = ("price for an ungraded card; a graded card uses only prices for the same "
                                    "grader and grade")
                continue
            if o_grader != t_grader or o_grade != t_grade:
                other = " ".join(x for x in (o_grader, o_grade) if x)
                entry["why_not"] = f"other grade ({other}); this card is {slab}"
                continue
        elif o_grader:
            other = " ".join(x for x in (o_grader, o_grade) if x)
            entry["why_not"] = f"price for a graded card ({other}); this card is not graded"
            continue
        o_language = _norm_upper(obs.get("language"))
        exact = obs.get("source") in exact_sources
        if t_language and o_language and o_language != t_language:
            entry["why_not"] = f"other language ({o_language})"
            continue
        if t_language and not o_language and not exact and t_language != p_language:
            entry["why_not"] = (f"this price does not say which language it is for, and your card is "
                                f"{t_language}")
            continue
        o_edition = norm_edition(obs.get("edition"))
        if t_edition and o_edition and o_edition != t_edition:
            entry["why_not"] = f"other edition ({o_edition})"
            continue
        if t_edition and not o_edition and not exact and p_editions != [t_edition]:
            entry["why_not"] = ("this price does not say which edition it is for, and this printing "
                                + ("was made in more than one" if len(p_editions) > 1
                                   else "has no known list of editions"))
            continue

    def alive():
        return [e for e in entries if e["why_not"] is None]

    # ---- age (rule 3)
    old_only = False
    limit = cfg["max_age_days"]
    fresh = [e for e in alive() if e["age"] <= limit]
    if fresh:
        for e in alive():
            if e["age"] > limit:
                e["why_not"] = f"too old ({e['age']} days; prices older than {limit} days are not used)"
    elif alive():
        old_only = True

    # ---- edition not chosen
    confidence_cap = None
    if t_edition is None:
        by_edition = {}
        for e in alive():
            name = norm_edition(e["obs"].get("edition"))
            if name:
                by_edition.setdefault(name, []).append(e)
        if len(by_edition) == 1:
            only = next(iter(by_edition))
            assumptions.append(f"Edition not chosen: priced as {only}, the only edition with prices.")
        elif len(by_edition) > 1:
            def cheapest_ref(group):
                for kinds in (("market",), tuple(sold_kinds), None):
                    picks = [g["obs"]["usd_cents"] for g in group
                             if kinds is None or g["obs"].get("kind") in kinds]
                    if picks:
                        return min(picks)
            chosen = min(sorted(by_edition), key=lambda name: cheapest_ref(by_edition[name]))
            for name, group in by_edition.items():
                if name != chosen:
                    for e in group:
                        e["why_not"] = (f"other edition ({name}); the edition is not chosen, so the "
                                        f"cheapest one ({chosen}) is used")
            assumptions.append(f"Edition not chosen: priced as {chosen}, the cheapest edition with prices. "
                               "Choose the edition for a better estimate.")
            confidence_cap = "low"

    # ---- condition: bring to Near Mint (rule 6)
    brought = []
    unstated = False
    for e in alive():
        cents = Fraction(e["obs"]["usd_cents"])
        cond = _norm_upper(e["obs"].get("condition"))
        if t_graded or cond not in factors:
            e["nm"] = cents
            unstated = unstated or (not t_graded and cond not in factors)
        else:
            e["nm"] = cents / factors[cond]
            if cond != "NM" and cond not in brought:
                brought.append(cond)

    # ---- outliers (rule 4)
    kept = alive()
    if len(kept) >= cfg["outlier_min_n"]:
        mid = _median([e["nm"] for e in kept])
        mad = _median([abs(e["nm"] - mid) for e in kept])
        band = max(Fraction(str(cfg["outlier_mads"])) * Fraction(str(cfg["mad_scale"])) * mad,
                   mid * Fraction(str(cfg["outlier_min_band_pct"])) / 100)
        for e in kept:
            if abs(e["nm"] - mid) > band:
                e["why_not"] = "outlier: far from the other prices"
    elif len(kept) in (2, 3):
        ratio = Fraction(str(cfg["small_set_ratio"]))
        worst = None
        for e in kept:
            if e["obs"].get("kind") != "asking":
                continue
            others = _median([o["nm"] for o in kept if o is not e])
            if e["nm"] > others * ratio or e["nm"] * ratio < others:
                off = max(e["nm"] / others, others / e["nm"])
                if worst is None or (off, e["nm"]) > (worst[0], worst[1]["nm"]):
                    worst = (off, e)
        if worst:
            worst[1]["why_not"] = "outlier: asking price far from the other prices"
    kept = alive()

    # ---- weights, value, range (rules 2, 3, 5, 7)
    value = low = high = confidence = asking = price_on = None
    stale = False
    if kept:
        half_life = float(cfg["half_life_days"])
        for e in kept:
            e["weight"] = (source_weight(e["obs"].get("source"), e["obs"].get("kind"), cfg)
                           * 0.5 ** (e["age"] / half_life))
        pairs = [(e["nm"], e["weight"]) for e in kept]
        if sum(w for _, w in pairs) <= 0:            # every weight underflowed or was set to 0
            pairs = [(v, 1.0) for v, _ in pairs]
        mid = Fraction(weighted_percentile(pairs, 0.5))
        if len(kept) == 1:
            pct = Fraction(str(cfg["single_range_pct"])) / 100
            lo, hi = mid * (1 - pct), mid * (1 + pct)
        else:
            pct = Fraction(str(cfg["range_min_pct"])) / 100
            lo = min(Fraction(weighted_percentile(pairs, 0.25)), mid * (1 - pct))
            hi = max(Fraction(weighted_percentile(pairs, 0.75)), mid * (1 + pct))
        factor = Fraction(1) if t_graded else factors[t_condition]
        value = max(1, _round(mid * factor))
        low = max(1, min(value, _round(lo * factor)))
        high = max(value, _round(hi * factor))
        stale = old_only or all(bool(e["obs"].get("stale")) for e in kept)
        price_on = max(str(e["obs"].get("observed_on"))[:10] for e in kept)

        # ---- confidence (rule 8): "high" needs independent sources, not the same data twice
        sold_ages = [e["age"] for e in kept if e["obs"].get("kind") in sold_kinds]
        families = set()
        for n, e in enumerate(kept):
            source = e["obs"].get("source")
            if source in cfg["per_sale_sources"] and e["obs"].get("kind") == "sold":
                families.add((source, n))
            else:
                families.add(cfg["source_families"].get(source, source))
        tight = Fraction(str(cfg["high_range_pct"])) / 100
        if (len(kept) >= cfg["high_min_obs"] and len(families) >= cfg["high_min_families"]
                and sold_ages and min(sold_ages) <= cfg["high_sold_max_age"]
                and mid - lo <= mid * tight and hi - mid <= mid * tight):
            confidence = "high"
        elif sold_ages and min(sold_ages) <= cfg["medium_sold_max_age"]:
            confidence = "medium"
        else:
            confidence = "low"
        if confidence_cap == "low" or stale:
            confidence = "low"

        if not t_graded:
            if t_condition != "NM":
                assumptions.append(f"{LABELS['condition']} {CONDITION_NAMES.get(t_condition, t_condition)} "
                                   f"counts as {_pct(factors[t_condition])} of Near Mint.")
            for cond in brought:
                assumptions.append(f"A {CONDITION_NAMES.get(cond, cond)} price was brought to Near Mint by "
                                   f"dividing by {float(factors[cond]):.2f} (this app's own condition "
                                   "factor).")
            if unstated:
                assumptions.append("Prices that do not state a condition are treated as Near Mint.")
        if old_only:
            assumptions.append(f"Only prices older than {limit} days exist, so this estimate is out of date.")

        # ---- asking prices alone are not a value (rule 10)
        if not sold_ages:
            newest = max(kept, key=lambda e: str(e["obs"].get("observed_on"))[:10])["obs"]
            asking = {"cents": value, "low_cents": low, "high_cents": high, "count": len(kept),
                      "source": newest.get("source"),
                      "label": newest.get("label") or default_label(newest),
                      "observed_on": price_on}
            value = low = high = confidence = None
            assumptions.append("An asking price is what a seller wants, not what a card sold for. With no "
                               "sold-based price the app gives no value, and the card adds nothing to the "
                               "collection total.")
    elif t_graded and any(e["why_not"] and e["why_not"].startswith(("price for an ungraded", "other grade"))
                          for e in entries):
        assumptions.append(f"No price for {slab} was found. Prices for ungraded cards or other grades are "
                           "never used for a graded card.")

    basis = _basis(kept, sold_kinds, old_only, limit)

    sources = []
    for e in entries:
        obs = e["obs"]
        used = e["why_not"] is None
        original = obs.get("original")
        row = {
            "source": obs.get("source"),
            "label": obs.get("label") or default_label(obs),
            "kind": obs.get("kind"),
            "usd_cents": obs.get("usd_cents"),
            "observed_on": obs.get("observed_on"),
            "used": used,
            "why_not": e["why_not"],
            "stale": bool(obs.get("stale")) or (e["age"] is not None and e["age"] > limit),
            "original": dict(original) if original else None,
            "edition": obs.get("edition"),
            "language": obs.get("language"),
            "condition": obs.get("condition"),
            "grader": obs.get("grader"),
            "grade": obs.get("grade"),
            "sample_n": obs.get("sample_n"),
            "obs_id": obs.get("obs_id"),
            "weight": round(e["weight"], 6) if used and e["weight"] is not None else None,
            "near_mint_cents": _round(e["nm"]) if used and e["nm"] is not None else None,
        }
        sources.append(row)

    if asking is not None:
        if asking["count"] == 1:
            basis = f"no sold-based price; asking price only: {money(asking['cents'])} from {price_on}"
        else:
            basis = (f"no sold-based price; {asking['count']} asking prices, middle "
                     f"{money(asking['cents'])}, newest {price_on}")
        if old_only:
            basis += f" (older than {limit} days)"
    return {"value_cents": value, "low_cents": low, "high_cents": high, "confidence": confidence,
            "basis": basis, "stale": stale, "price_on": price_on, "asking": asking,
            "as_of": today_d.isoformat(), "sources": sources, "assumptions": assumptions}


def _pct(fraction) -> str:
    return f"{float(fraction * 100):g}%"


def _basis(kept, sold_kinds, old_only, limit) -> str:
    if not kept:
        return NO_DATA
    words = [("sold", "sold price"), ("market", "market price"), ("guide", "price guide number"),
             ("asking", "asking price")]
    counts = []
    known = 0
    for kind, word in words:
        n = sum(1 for e in kept if e["obs"].get("kind") == kind)
        known += n
        if n:
            counts.append(_plural(n, word))
    if known < len(kept):
        counts.append(_plural(len(kept) - known, "other price"))
    newest = max(str(e["obs"].get("observed_on"))[:10] for e in kept)
    asking_only = not any(e["obs"].get("kind") in sold_kinds for e in kept)
    if len(kept) == 1:
        text = f"{counts[0]} from {newest}"
    else:
        text = f"{_plural(len(kept), 'price')}: {', '.join(counts)}; newest {newest}"
    if asking_only:
        text = f"asking prices only: {counts[0]} from {newest}" if len(kept) == 1 else \
            f"asking prices only: {', '.join(counts)}; newest {newest}"
    if old_only:
        text += f" (older than {limit} days)"
    return text
