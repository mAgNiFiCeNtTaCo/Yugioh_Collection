"""Set codes, passcodes and edition words from OCR text. Standard library only (rapidfuzz is not needed).

OCR never reads a set code reliably: Windows OCR writes EN001 as ENOOI every time. So the raw string is never
trusted. Both the read text and every real code are turned into a KEY in which look-alike characters are one
and the same (O D Q -> 0, I L -> 1, S -> 5, B -> 8, Z -> 2, G -> 6), and keys are compared. Different codes
keep different keys: LOB-001, LOB-E001 and LOB-EN001 stay three codes.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

FOLD = {"O": "0", "D": "0", "Q": "0", "I": "1", "L": "1", "S": "5", "B": "8", "Z": "2", "G": "6"}
_FOLD_TABLE = str.maketrans(FOLD)
_DASHES = "-‐‑‒–—―−_~"
_DASH_RE = re.compile("[" + re.escape(_DASHES) + "]+")
_SPLIT_RE = re.compile(r"[^A-Z0-9\-]+")
_CODE_RE = re.compile(r"(?<![A-Z0-9])([A-Z0-9]{2,5})-([A-Z0-9]{3,6})(?![A-Z0-9])")
REGIONS2 = ("EN", "FR", "DE", "IT", "PT", "SP", "JP", "JA", "AE", "KR", "TC", "SC")
REGIONS1 = ("E", "G", "A", "F", "C", "I", "P", "S", "J", "K")


def key(code: str) -> str:
    """The comparison key of a set code or of read text: upper case, no dash or spaces, look-alikes folded."""
    return re.sub(r"[^A-Z0-9]", "", code.upper()).translate(_FOLD_TABLE)


def _digits(text: str) -> str | None:
    """Text as digits when every character is a digit or a look-alike of one, else None."""
    out = text.translate(_FOLD_TABLE)
    return out if out.isdigit() else None


def clean(text: str) -> str:
    """Upper case, every dash-like sign as '-', no spaces around it."""
    text = _DASH_RE.sub("-", text.upper())
    return re.sub(r"\s*-\s*", "-", text)


def guess(raw: str) -> str | None:
    """Best-effort corrected code for a read string when no real code is known for it (a new set).
    Folds look-alikes on the number side only. None when the text does not have a set-code shape."""
    m = _CODE_RE.fullmatch(clean(raw).replace(" ", ""))
    if not m:
        return None
    prefix, suffix = m.group(1), m.group(2)
    trailing_k = ""
    for attempt in (suffix, suffix[:-1] if suffix.endswith("K") and len(suffix) > 3 else None):
        if attempt is None:
            continue
        if attempt is not suffix:
            trailing_k = "K"
        for region_len in (2, 1, 0):
            region, number = attempt[:region_len], attempt[region_len:]
            if region_len == 2 and region not in REGIONS2:
                continue
            if region_len == 1 and region not in REGIONS1:
                continue
            if not region.isalpha() and region:
                continue
            if len(number) != 3:
                continue
            d = _digits(number)
            if d is not None:                                  # EN001, E001, 001
                return f"{prefix}-{region}{d}{trailing_k}"
            if number in ("TKN", "10K"):
                return f"{prefix}-{region}{number}{trailing_k}"
            d2 = _digits(number[1:])
            if number[0].isalpha() and d2 is not None:         # ENG01, ENA01, ENK01
                return f"{prefix}-{region}{number[0]}{d2}{trailing_k}"
            d1 = _digits(number[2:])
            if number[:2].isalpha() and d1 is not None:        # ENSP1, ENSE1, ENDE1
                return f"{prefix}-{region}{number[:2]}{d1}{trailing_k}"
    return None


def extract(lines) -> list[str]:
    """Strings in OCR lines that could be a set code, most code-like first. Each is cleaned (see clean())."""
    found: list[str] = []

    def add(s: str) -> None:
        if s and s not in found:
            found.append(s)

    loose: list[str] = []
    for line in lines:
        text = clean(str(line))
        for m in _CODE_RE.finditer(text):
            add(m.group(0))
        squeezed = re.sub(r"\s+", "", text)                    # "RA01 - EN 008", "LOB- OOI"
        for m in _CODE_RE.finditer(squeezed):
            add(m.group(0))
        tokens = [t for t in _SPLIT_RE.split(text) if t]
        for i, tok in enumerate(tokens):                        # dash lost: "RA01EN008", or "RA01 EN008"
            bare = tok.replace("-", "")
            if 6 <= len(bare) <= 11 and "-" not in tok:
                loose.append(bare)
            if i + 1 < len(tokens):
                pair = bare + tokens[i + 1].replace("-", "")
                if 6 <= len(pair) <= 11 and 2 <= len(bare) <= 5:
                    loose.append(bare + "-" + tokens[i + 1].replace("-", ""))
    for s in loose:
        add(s)
    return found


def extract_strict(lines) -> list[str]:
    """Only the strings that stood in the text with their dash, as a set code is printed."""
    found: list[str] = []
    for line in lines:
        for m in _CODE_RE.finditer(clean(str(line))):
            if m.group(0) not in found:
                found.append(m.group(0))
    return found


def edit_distance(a: str, b: str, limit: int = 3) -> int:
    """Levenshtein distance, stopping early above limit (returns limit + 1)."""
    if a == b:
        return 0
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        best = i
        for j, cb in enumerate(b, 1):
            v = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            cur.append(v)
            if v < best:
                best = v
        if best > limit:
            return limit + 1
        prev = cur
    return prev[-1]


@dataclass
class Match:
    code: str | None            # the real code, when exactly one fits
    raw: str                    # what was read
    exact: bool = False         # the keys are equal (only look-alike characters differed)
    distance: int = 0           # edits between the keys (0 when exact)
    options: list[str] = field(default_factory=list)   # several real codes fit equally well: show them all

    @property
    def clean_read(self) -> bool:
        return self.code is not None and self.exact


def match(raw: str, codes, max_distance: int = 1) -> Match | None:
    """Match one read string against real set codes. None when nothing is near enough.

    Exact key first; then the nearest key within max_distance edits. When several real codes are equally
    near (LOB-E003 and LOB-EN003 for a read that is one off from both), code is None and options lists them.
    """
    k = key(raw)
    if len(k) < 5:
        return None
    by_key: dict[str, list[str]] = {}
    for code in codes:
        by_key.setdefault(key(code), []).append(code)
    if k in by_key:
        same = sorted(set(by_key[k]))
        if len(same) == 1:
            return Match(same[0], raw, exact=True)
        literal = [c for c in same if re.sub(r"[^A-Z0-9]", "", c.upper()) == re.sub(r"[^A-Z0-9]", "", raw.upper())]
        if len(literal) == 1:
            return Match(literal[0], raw, exact=True)
        return Match(None, raw, exact=True, options=same)
    if max_distance <= 0:
        return None
    best_d, best = max_distance + 1, []
    for other, real in by_key.items():
        d = edit_distance(k, other, max_distance)
        if d < best_d:
            best_d, best = d, list(real)
        elif d == best_d and d <= max_distance:
            best.extend(real)
    if best_d > max_distance or not best:
        return None
    best = sorted(set(best))
    if len(best) == 1:
        return Match(best[0], raw, exact=False, distance=best_d)
    return Match(None, raw, exact=False, distance=best_d, options=best)


def best_match(raws, codes, max_distance: int = 1) -> Match | None:
    """The best match of several read strings against one list of real codes: exact beats near, a single
    code beats a choice of several."""
    best: Match | None = None
    codes = list(codes)
    if not codes:
        return None
    for raw in raws:
        m = match(raw, codes, max_distance)
        if m is None:
            continue
        rank = (0 if m.exact else 1, 0 if m.code else 1, m.distance)
        if best is None or rank < (0 if best.exact else 1, 0 if best.code else 1, best.distance):
            best = m
    return best


class CodeBook:
    """Every real set code, for looking a read string up without knowing the card. Built once from the
    printings table (rows of set_code, card_id)."""

    def __init__(self, rows):
        self.by_key: dict[str, set[str]] = {}
        self.cards: dict[str, set[int]] = {}
        self._by_prefix: dict[str, set[str]] = {}
        self._by_suffix: dict[str, set[str]] = {}
        for code, card_id in rows:
            if not code:
                continue
            self.cards.setdefault(code, set()).add(card_id)
            self.by_key.setdefault(key(code), set()).add(code)
            head, _, tail = code.partition("-")
            self._by_prefix.setdefault(key(head), set()).add(code)
            self._by_suffix.setdefault(key(tail), set()).add(code)

    def __len__(self) -> int:
        return len(self.cards)

    def lookup(self, raw: str, max_distance: int = 0) -> Match | None:
        """Exact (key) lookup among all codes; with max_distance 1 also near codes that share the read
        string's set letters or its number part."""
        k = key(raw)
        if k in self.by_key:
            return match(raw, self.by_key[k], 0)
        if max_distance <= 0:
            return None
        head, sep, tail = clean(raw).partition("-")
        pool: set[str] = set()
        if sep:
            pool |= self._by_prefix.get(key(head), set())
            pool |= self._by_suffix.get(key(tail), set())
        return match(raw, pool, max_distance) if pool else None


_PASS_RE = re.compile(r"(?<![0-9])([0-9]{8})(?![0-9])")


def find_passcode(lines) -> tuple[str | None, bool]:
    """(passcode, read_as_plain_digits) from OCR lines. The passcode is exactly eight digits. Look-alike
    letters are folded back to digits; the flag says whether that was needed (False = it was)."""
    folded_hit = None
    for line in lines:
        text = str(line).upper()
        m = _PASS_RE.search(text) or _PASS_RE.search(re.sub(r"(?<=[0-9])\s(?=[0-9])", "", text))
        if m:
            return m.group(1), True
        for token in re.split(r"[^A-Z0-9]+", text):
            if len(token) == 8:
                d = _digits(token)
                if d is not None and sum(ch.isdigit() for ch in token) >= 5 and folded_hit is None:
                    folded_hit = d
    return (folded_hit, False) if folded_hit else (None, False)


def find_edition(lines) -> str | None:
    """'1st Edition' or 'Limited' when the words are in the OCR lines, else None. Never 'Unlimited':
    nothing is printed for it, so absence is judged elsewhere (the spot must have been read clearly)."""
    for line in lines:
        text = re.sub(r"[^A-Z0-9 ]", " ", str(line).upper())
        squeezed = re.sub(r"\s+", "", text)
        if "EDITION" not in squeezed and "EDITI0N" not in squeezed and "EDIT1ON" not in squeezed \
                and edit_distance_in(squeezed, "EDITION") > 1:
            continue
        if "LIMITED" in squeezed or "LIM1TED" in squeezed or "L1M1TED" in squeezed \
                or edit_distance_in(squeezed, "LIMITEDEDITION") <= 2:
            return "Limited"
        if re.search(r"(1|I|L|\|)\s?(ST|5T|SI)", text) or edit_distance_in(squeezed, "1STEDITION") <= 2:
            return "1st Edition"
    return None


_EDITION_WORD_RE = re.compile(r"(?<![A-Za-z])Edition(?![A-Za-z])")


def edition_word(lines) -> str | None:
    """The word 'Edition' alone, without what stands before it.
    'mixed': written 'Edition' as on '1st Edition' (a Limited card prints LIMITED EDITION in capitals), so
    most likely 1st Edition. 'some': the word in another spelling. None: not there. Either way the card is
    not Unlimited, which prints nothing."""
    found = None
    for line in lines:
        text = str(line)
        if _EDITION_WORD_RE.search(text):
            return "mixed"
        if edit_distance_in(re.sub(r"[^A-Z0-9]", "", text.upper()), "EDITION") <= 1:
            found = "some"
    return found


def edition_is_clean(lines) -> bool:
    """The edition words were read letter for letter (no guessing needed)."""
    for line in lines:
        squeezed = re.sub(r"[^A-Z0-9]", "", str(line).upper())
        if "1STEDITION" in squeezed or "LIMITEDEDITION" in squeezed:
            return True
    return False


def edit_distance_in(text: str, word: str) -> int:
    """Smallest edit distance between word and any stretch of text of the same length (plus or minus one)."""
    best = len(word)
    n = len(word)
    if len(text) < n - 1:
        return best
    for size in (n - 1, n, n + 1):
        for i in range(0, max(1, len(text) - size + 1)):
            d = edit_distance(text[i:i + size], word, 3)
            if d < best:
                best = d
                if best == 0:
                    return 0
    return best
