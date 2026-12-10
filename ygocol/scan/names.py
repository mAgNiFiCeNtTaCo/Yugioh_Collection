"""The printed card name, matched against every card name there is.

The name line is the largest print on a card and stays readable where foil hides the picture, so on foil
cards it is the main way to tell which card it is. OCR drops spaces and adds stray signs, so names are
compared as KEYS: upper case, letters and digits only. rapidfuzz does the fuzzy part; without it only exact
keys match.

A name alone never makes a result 'confident' (decide.py): it says which card, not which printing.
"""
from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, field

try:
    from rapidfuzz import fuzz, process
except Exception:                                   # pragma: no cover - the package is in the project environment
    fuzz = process = None

MIN_KEY = 3             # shorter read strings say nothing
FUZZY_MIN_KEY = 6       # a short read string must match letter for letter
SCORE_MIN = 86.0        # how alike (0-100) a read line and a card name must be
GAP_MIN = 4.0           # ... and how far ahead of the next best other name
# Words printed beside the name (the attribute) that the reader sometimes joins to the name line.
_TAIL_WORDS = ("DARK", "LIGHT", "EARTH", "WATER", "FIRE", "WIND", "DIVINE", "SPELL", "TRAP")


def key(text: str) -> str:
    """Comparison key of a name or a read line: accents dropped, upper case, letters and digits only."""
    plain = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^A-Z0-9]", "", plain.upper())


@dataclass
class NameHit:
    card_id: int | None         # the card, when exactly one name fits
    name: str                   # that card's name ("" when several fit)
    score: float                # 0-100; 100 = letter for letter
    exact: bool                 # the keys are equal
    line: str                   # the read text it came from
    options: list[int] = field(default_factory=list)    # several cards fit equally well (nearly the same name)

    @property
    def sure(self) -> bool:
        return self.card_id is not None


class NameBook:
    """Every card name. rows: (card_id, name)."""

    def __init__(self, rows):
        self.by_key: dict[str, list[int]] = {}
        self.names: dict[int, str] = {}
        for card_id, name in rows:
            k = key(name or "")
            if not k:
                continue
            self.names[card_id] = name
            self.by_key.setdefault(k, []).append(card_id)
        self._keys = list(self.by_key)

    def __len__(self) -> int:
        return len(self.names)

    def _exact(self, k: str, line: str) -> NameHit | None:
        ids = self.by_key.get(k)
        if not ids:
            return None
        if len(ids) == 1:
            return NameHit(ids[0], self.names[ids[0]], 100.0, True, line)
        return NameHit(None, "", 100.0, True, line, options=sorted(ids))

    def match(self, text: str) -> NameHit | None:
        """The card whose name this read line is, or None. Exact key first (so 'Dark Magician' is that card
        although 'Dark Magician Girl' starts the same); then the closest name, only when it is clearly ahead
        of every other name. When two names are equally close the hit has no card_id and lists both."""
        k = key(text)
        if len(k) < MIN_KEY:
            return None
        tries = [k]
        for word in _TAIL_WORDS:                    # 'KURIBOHDARK': the attribute was read as part of the line
            if k.endswith(word) and len(k) - len(word) >= MIN_KEY:
                tries.append(k[:-len(word)])
        for t in tries:
            hit = self._exact(t, text)
            if hit is not None:
                return hit
        if process is None or len(k) < FUZZY_MIN_KEY:
            return None
        best: NameHit | None = None
        for t in tries:
            found = process.extract(t, self._keys, scorer=fuzz.ratio, limit=4, score_cutoff=SCORE_MIN - GAP_MIN)
            if not found or found[0][1] < SCORE_MIN:
                continue
            top_key, top_score = found[0][0], float(found[0][1])
            close = [f[0] for f in found if top_score - float(f[1]) < GAP_MIN]
            ids = sorted({cid for ck in close for cid in self.by_key[ck]})
            if len(ids) == 1:
                hit = NameHit(ids[0], self.names[ids[0]], top_score, False, text)
            else:
                hit = NameHit(None, "", top_score, False, text, options=ids)
            if best is None or (hit.sure, hit.score) > (best.sure, best.score):
                best = hit
        return best

    def best_of(self, lines) -> NameHit | None:
        """The best hit among several read lines: one card beats a choice, exact beats near."""
        best = None
        for line in lines:
            hit = self.match(line)
            if hit is None:
                continue
            if best is None or (hit.sure, hit.exact, hit.score) > (best.sure, best.exact, best.score):
                best = hit
        return best


# ---------------------------------------------------------------------------------------- the card's text

_WORD_RE = re.compile(r"[A-Z]{4,}")
TEXT_MIN_WORDS = 6        # fewer known words than this say nothing
TEXT_SHARE_MIN = 0.62     # share of the read words' weight the best card must hold
TEXT_GAP_MIN = 0.12       # ... and how far ahead of the next card it must be (same unit)


class TextBook:
    """Every card's printed text, for telling a card by the text box when its name cannot be read (full-art
    cards print the name over the picture). Words of four letters or more; rare words weigh more. One card
    must hold most of the read words and be clearly ahead of the next one, so two cards of one family that
    share most of their text are not confused. rows: (card_id, text)."""

    def __init__(self, rows):
        self.index: dict[str, list[int]] = {}
        count = 0
        for card_id, text in rows:
            words = set(_WORD_RE.findall(str(text or "").upper()))
            if not words:
                continue
            count += 1
            for w in words:
                self.index.setdefault(w, []).append(card_id)
        self.count = count
        self.weight = {w: math.log(1.0 + count / len(ids)) for w, ids in self.index.items()}

    def __len__(self) -> int:
        return self.count

    def match(self, lines):
        """{"card_id", "share", "gap", "words"} for the one card these read lines are the text of, or None."""
        words = {w for line in lines for w in _WORD_RE.findall(str(line).upper())}
        known = [w for w in words if w in self.index]
        if len(known) < TEXT_MIN_WORDS:
            return None
        total = sum(self.weight[w] for w in known)
        scores: dict[int, float] = {}
        for w in known:
            for card_id in self.index[w]:
                scores[card_id] = scores.get(card_id, 0.0) + self.weight[w]
        ranked = sorted(scores.items(), key=lambda kv: -kv[1])[:2]
        best_id, best = ranked[0]
        second = ranked[1][1] if len(ranked) > 1 else 0.0
        share, gap = best / total, (best - second) / total
        if share < TEXT_SHARE_MIN or gap < TEXT_GAP_MIN:
            return None
        return {"card_id": best_id, "share": round(share, 3), "gap": round(gap, 3), "words": len(known)}
