"""Rarity names: one canonical list, and a table that maps every source spelling onto it. Stdlib only.

    canon("PLatinum Secret Rare")                       -> "Platinum Secret Rare"
    canon("Ultimate Rare", "RA01")                      -> "Prismatic Ultimate Rare"   (Rarity Collections)
    canon("Ultra Pharaoh’s Rare", source="tcgcsv")      -> "Ultra Pharaoh's Rare"
    canon("New")                                        -> None    (junk, the row is dropped)
    canon("Some Future Rare")                           -> None    (unknown; known("...") tells the two apart)

Where YGOPRODeck and TCGplayer disagree, TCGplayer's name wins, because prices join on it.
Short Print stays its own rarity for the owner; TCGplayer sells those cards as Common, so the price join
uses PRICED_AS (see tcgcsv.py).
"""
from __future__ import annotations

import html
import re

# CONTRACT.md section 5, in menu order.
CANONICAL = (
    "Common", "Short Print", "Super Short Print", "Rare", "Super Rare", "Ultra Rare", "Secret Rare",
    "Ultimate Rare", "Ghost Rare", "Starlight Rare", "Quarter Century Secret Rare", "Collector's Rare",
    "Prismatic Secret Rare", "Prismatic Ultimate Rare", "Prismatic Collector's Rare", "Platinum Rare",
    "Platinum Secret Rare", "Gold Rare", "Gold Secret Rare", "Premium Gold Rare", "Ghost/Gold Rare",
    "Mosaic Rare", "Shatterfoil Rare", "Starfoil Rare", "Duel Terminal Normal Parallel Rare",
    "Duel Terminal Rare Parallel Rare", "Duel Terminal Super Parallel Rare",
    "Duel Terminal Ultra Parallel Rare", "Normal Parallel Rare", "Super Parallel Rare",
    "Ultra Parallel Rare", "Ultra Pharaoh's Rare", "Secret Pharaoh's Rare", "Extra Secret Rare",
    "Ultra Secret Rare", "10000 Secret Rare", "Grand Master Rare",
    # added 2026-12-09: TCGplayer's Limited Pack World Championship 2025 names, then Japanese / Korean (OCG)
    # names as YAML Yugi spells them
    "Emblazoned Ultra Rare", "Emblazoned Secret Rare", "20th Secret Rare", "Millennium Rare",
    "Millennium Ultra Rare", "Holographic Parallel Rare", "Extra Secret Parallel Rare",
    "Kaiba Corporation Common",
)

JUNK = None      # reads better in the table below

# Every spelling seen in a source (lower case, plain apostrophes, single spaces) -> canonical name, or JUNK.
# The 47 YGOPRODeck spellings measured on 2026-12-08 (research/R1-card-data.md, Q4) are all here.
_SPELLINGS = {
    # --- YGOPRODeck, the clean ones (also TCGplayer's and YAML Yugi's spelling)
    "common": "Common",
    "ultra rare": "Ultra Rare",
    "super rare": "Super Rare",
    "rare": "Rare",
    "secret rare": "Secret Rare",
    "ultimate rare": "Ultimate Rare",
    "quarter century secret rare": "Quarter Century Secret Rare",
    "platinum secret rare": "Platinum Secret Rare",        # also the "PLatinum Secret Rare" typo (RA05)
    "starlight rare": "Starlight Rare",
    "collector's rare": "Collector's Rare",
    "duel terminal normal parallel rare": "Duel Terminal Normal Parallel Rare",
    "short print": "Short Print",
    "prismatic secret rare": "Prismatic Secret Rare",
    "starfoil rare": "Starfoil Rare",
    "gold rare": "Gold Rare",
    "shatterfoil rare": "Shatterfoil Rare",
    "mosaic rare": "Mosaic Rare",
    "duel terminal rare parallel rare": "Duel Terminal Rare Parallel Rare",
    "premium gold rare": "Premium Gold Rare",
    "gold secret rare": "Gold Secret Rare",
    "duel terminal super parallel rare": "Duel Terminal Super Parallel Rare",
    "duel terminal ultra parallel rare": "Duel Terminal Ultra Parallel Rare",
    "ghost rare": "Ghost Rare",
    "ultra parallel rare": "Ultra Parallel Rare",
    "platinum rare": "Platinum Rare",
    "grand master rare": "Grand Master Rare",
    "super short print": "Super Short Print",
    "normal parallel rare": "Normal Parallel Rare",
    "extra secret rare": "Extra Secret Rare",
    "ghost/gold rare": "Ghost/Gold Rare",
    "super parallel rare": "Super Parallel Rare",
    "ultra secret rare": "Ultra Secret Rare",
    "10000 secret rare": "10000 Secret Rare",
    # --- YGOPRODeck, other spellings of a real rarity
    "starfoil": "Starfoil Rare",                                      # Star Pack VRAINS
    "extra secret": "Extra Secret Rare",
    "ultra rare (pharaoh's rare)": "Ultra Pharaoh's Rare",
    "secret rare (pharaoh's rare)": "Secret Pharaoh's Rare",
    "duel terminal normal rare parallel rare": "Duel Terminal Rare Parallel Rare",
    # --- YGOPRODeck junk: wiki marks and leftovers, not rarities
    "new": JUNK,
    "2": JUNK,
    "3": JUNK,
    "reprint": JUNK,
    "new artwork": JUNK,
    "european & oceanian debut": JUNK,
    "european debut": JUNK,
    "oceanian debut": JUNK,
    "cr": JUNK,
    "force-smw": JUNK,
    # --- TCGplayer (TCGCSV) names that differ
    "prismatic ultimate rare": "Prismatic Ultimate Rare",
    "prismatic collector's rare": "Prismatic Collector's Rare",
    "ultra pharaoh's rare": "Ultra Pharaoh's Rare",
    "secret pharaoh's rare": "Secret Pharaoh's Rare",
    "quarter century secret": "Quarter Century Secret Rare",
    "starlight": "Starlight Rare",
    "shatterfoil": "Shatterfoil Rare",
    "mosaic": "Mosaic Rare",
    "ghost gold rare": "Ghost/Gold Rare",
    "gold ghost rare": "Ghost/Gold Rare",
    "duel terminal technology common": "Duel Terminal Normal Parallel Rare",
    "duel terminal technology rare": "Duel Terminal Rare Parallel Rare",
    "duel terminal technology super rare": "Duel Terminal Super Parallel Rare",
    "duel terminal technology ultra rare": "Duel Terminal Ultra Parallel Rare",
    "10,000 secret rare": "10000 Secret Rare",
    "emblazoned ultra rare": "Emblazoned Ultra Rare",           # Limited Pack World Championship 2025
    "emblazoned secret rare": "Emblazoned Secret Rare",
    # --- YAML Yugi (OCG) names, each seen in its card files on 2026-12-09
    "20th secret rare": "20th Secret Rare",
    "millennium rare": "Millennium Rare",
    "millennium ultra rare": "Millennium Ultra Rare",
    "holographic parallel rare": "Holographic Parallel Rare",
    "extra secret parallel rare": "Extra Secret Parallel Rare",
    "kaiba corporation common": "Kaiba Corporation Common",
    # --- other tidy spellings (YAML Yugi, typed in by hand)
    "collectors rare": "Collector's Rare",
    "prismatic collectors rare": "Prismatic Collector's Rare",
    "pharaoh's rare": "Ultra Pharaoh's Rare",
}

# Rarity Collections: YGOPRODeck uses the plain name, TCGplayer the Prismatic one. TCGplayer's wins.
RARITY_COLLECTION_PREFIXES = ("RA01", "RA02", "RA03", "RA04", "RA05")
_RARITY_COLLECTION = {
    "Ultimate Rare": "Prismatic Ultimate Rare",
    "Collector's Rare": "Prismatic Collector's Rare",
}

# Rarities TCGplayer has no product of their own for: they are sold (and priced) as the product on the right.
PRICED_AS = {
    "Short Print": "Common",
    "Super Short Print": "Common",
}

# A TCGplayer name that can stand for several of our rarities. The join uses it only when exactly one of
# them exists for the set code.
TCG_AMBIGUOUS = {
    "parallel rare": ("Ultra Parallel Rare", "Super Parallel Rare", "Normal Parallel Rare"),
}

# TCGplayer rarity names that are not a rarity at all. The join then takes the rarity from the card
# list, and only when the set code points at exactly one printing.
TCG_NO_RARITY = ("promo",)

SOURCES = ("ygoprodeck", "tcgcsv", "yamlyugi", "manual")


def _fold(raw) -> str:
    s = html.unescape(str(raw if raw is not None else ""))
    for curly in ("’", "‘", "ʼ", "`", "´"):
        s = s.replace(curly, "'")
    s = s.replace(" ", " ")
    return re.sub(r"\s+", " ", s).strip().casefold()


def set_prefix_of(set_code) -> str:
    """'RA01-EN008' -> 'RA01'; 'DB49' -> 'DB49'."""
    return str(set_code or "").strip().upper().split("-", 1)[0]


def known(raw) -> bool:
    """True when the spelling is in the table (a real rarity or known junk)."""
    return _fold(raw) in _SPELLINGS


def canon(raw, set_prefix=None, source="ygoprodeck"):
    """The canonical name for a source's spelling, or None for junk and for spellings not in the table.

    set_prefix: the part of the set code before the dash; the Rarity Collections need it.
    source: 'ygoprodeck', 'tcgcsv', 'yamlyugi' or 'manual'. TCGplayer's names are taken as they are.
    """
    name = _SPELLINGS.get(_fold(raw))
    if name is None:
        return None
    if source != "tcgcsv" and str(set_prefix or "").strip().upper() in RARITY_COLLECTION_PREFIXES:
        name = _RARITY_COLLECTION.get(name, name)
    return name


def tcg_candidates(raw):
    """For a TCGplayer rarity name that can mean several of ours: the candidates. Otherwise ()."""
    return TCG_AMBIGUOUS.get(_fold(raw), ())


def tcg_says_nothing(raw) -> bool:
    """True for a TCGplayer rarity name that names no rarity ('Promo')."""
    return _fold(raw) in TCG_NO_RARITY


def all_spellings() -> dict:
    """A copy of the table (tests go through it value by value)."""
    return dict(_SPELLINGS)
