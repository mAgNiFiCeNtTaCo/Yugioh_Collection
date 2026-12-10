"""The decision rules: picture candidates + what was read from the card -> the answer shown to the owner.

Standard library only, and no database: everything it needs to know comes through a small 'ref' object
(lookup.Ref in the app, a fake in tests).

Rules (a blank beats a wrong guess):
- picture and set code agree                         -> confident;
- a cleanly read set code and another READING of the same card (its passcode, or its printed name or text
  matched against every card) agree                  -> confident, whatever the picture says: on a card
  whose whole face is foil the picture match is worth little and the print is what can be trusted;
- a cleanly read set code of ANOTHER card            -> both are shown, not confident;
- no set code                                        -> the card from the passcode, the printed name or the
  picture, its printings newest first, never confident;
- the passcode (exact 8 digits that exist) and the printed name are votes for the card, never for the
  printing; a weak picture alone never names a card.
"""
from __future__ import annotations

import difflib
import re

from . import printcode

# Picture scores (verify.combined: half the embedding's cosine, half the fitting points). Measured on
# 2026-12-09 against the real 14,686-picture index (specs/SCAN-ACCURACY.md): the RIGHT card scored 0.81 or
# more on every one of 286 synthetic and 116 real camera crops; the best WRONG card scored under 0.48 on 95
# in 100 synthetic photos and at most 0.44 on the real crops, with a tail up to 0.88 for cards whose artwork
# is nearly the same as another card's. The first guesses (0.42 / 0.22) sat inside the wrong cards' range.
STRONG_PICTURE = 0.65     # from here the picture alone names the card (never as 'confident')
WEAK_PICTURE = 0.50       # below this the picture says nothing: it is most likely not this card
LOOKALIKE_GAP = 0.10      # two cards this close in the picture cannot be told apart by it
NAME_MATCH = 0.82         # how alike the read name and a card name must be
FOIL_FULL = 0.60          # foil.measure()["full"] from here on: the whole face is foil
FOIL_STRONG_PICTURE = 0.80   # on such a card the picture alone names a card only from here (see SCAN-ACCURACY.md)
MAX_CANDIDATES = 5
MAX_PRINTINGS = 80

# Rarities by how they look in one flat photo (a light check, used only to order what the set code allows).
_PLAIN = {"Common", "Short Print", "Super Short Print", "Normal Parallel Rare", "Duel Terminal Normal Parallel Rare"}
_NAME_ONLY = {"Rare", "Duel Terminal Rare Parallel Rare"}
_ART_ONLY = {"Super Rare", "Super Parallel Rare", "Duel Terminal Super Parallel Rare"}
_FULL_FACE = {"Starlight Rare", "Quarter Century Secret Rare", "Platinum Secret Rare", "Collector's Rare",
              "Prismatic Collector's Rare", "Prismatic Ultimate Rare", "Starfoil Rare", "Shatterfoil Rare",
              "Mosaic Rare", "Ghost Rare", "Ghost/Gold Rare", "Platinum Rare", "Ultra Parallel Rare",
              "Duel Terminal Ultra Parallel Rare", "Grand Master Rare"}
RARITY_ORDER = ["Common", "Short Print", "Super Short Print", "Rare", "Super Rare", "Ultra Rare", "Secret Rare",
                "Ultimate Rare", "Ghost Rare", "Starlight Rare", "Quarter Century Secret Rare", "Collector's Rare",
                "Prismatic Secret Rare", "Prismatic Ultimate Rare", "Prismatic Collector's Rare", "Platinum Rare",
                "Platinum Secret Rare", "Gold Rare", "Gold Secret Rare", "Premium Gold Rare", "Ghost/Gold Rare"]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^A-Z0-9 ]", " ", str(text).upper())).strip()


def name_vote(name_lines, named):
    """Which of the (card_id, name) pairs the read name bar means, or None. One clear winner only."""
    best_id, best, second = None, 0.0, 0.0
    lines = [_norm(t) for t in name_lines if len(_norm(t)) >= 4]
    if not lines:
        return None
    for card_id, name in named:
        target = _norm(name)
        if not target:
            continue
        score = max(difflib.SequenceMatcher(None, line, target).ratio() for line in lines)
        if score > best:
            if card_id != best_id:
                second = best
            best_id, best = card_id, score
        elif score > second and card_id != best_id:
            second = score
    if best >= NAME_MATCH and best - second >= 0.05:
        return best_id
    return None


def decide(candidates, code_raws, passcode, name_lines, ref, guess_raws=None, problems=(), reading=None,
           foil: float = 0.0):
    """candidates: [{"card_id", "image_id", "name", "score"}] best picture match first, one per card.
    code_raws: strings read that look like a set code, most often read first.
    passcode: (digits or None, read_as_plain_digits). name_lines: text read from the name bar.
    guess_raws: the read strings that may be shown as the guessed code of a set the app does not know
    (default: all of code_raws).
    problems: photo-quality problems of this card ('blur', 'dark', 'glare', 'angle', 'small').
    reading: {"card_id", "exact", "source"} when the printed name or text, matched against EVERY card
    (names.NameBook / TextBook), names one card; source is 'name', 'text' or 'name and text'.
    foil: 0..1, how much the whole face looks like foil (foil.measure 'full'). On such a card the picture
    alone names nothing unless it is far ahead (FOIL_STRONG_PICTURE).

    Returns {"candidates", "set_code", "passcode", "printing_ids", "best"} as in the ScanResult."""
    cands = [dict(c) for c in candidates]
    top = cands[0] if cands else None
    picture_top_id = top["card_id"] if top else None

    def rank(card_id):
        for i, c in enumerate(cands):
            if c["card_id"] == card_id:
                return i
        return None

    def put(card_id, at, source):
        """Move (or add) a card to position 'at' of the candidates."""
        i = rank(card_id)
        entry = cands.pop(i) if i is not None else {
            "card_id": card_id, "image_id": ref.image_of(card_id), "name": ref.card_name(card_id),
            "score": 0.0, "source": source}
        cands.insert(min(at, len(cands)), entry)

    pass_digits, pass_plain = passcode or (None, False)
    pass_card = ref.card_of_passcode(pass_digits) if pass_digits else None
    passcode_out = pass_digits if (pass_card is not None or pass_plain) else None
    read_card = reading.get("card_id") if reading else None
    read_word = (reading.get("source") or "name") if reading else "name"
    strong = FOIL_STRONG_PICTURE if foil >= FOIL_FULL else STRONG_PICTURE

    pool: dict[str, list[int]] = {}
    for c in cands[:10]:
        for code in ref.codes_of(c["card_id"]):
            pool.setdefault(code, []).append(c["card_id"])
    for cid in (read_card, pass_card):             # the cards the print names: their codes count as well
        if cid is not None and rank(cid) is None:
            for code in ref.codes_of(cid):
                if cid not in pool.setdefault(code, []):
                    pool[code].append(cid)
    code_raws = list(code_raws)
    local = printcode.best_match(code_raws, pool.keys(), 1) if pool and code_raws else None
    book = None
    glob = None
    if code_raws and not (local and local.exact):
        book = ref.codebook()
        for raw in code_raws:
            g = book.lookup(raw, 0)
            if g is not None:
                glob = g
                break
    hit = glob if (glob is not None and not (local and local.exact)) else local
    if hit is None:
        # nothing fits as read. When the print names the card, a read code with the right number part and
        # nearly the right set letters is that card's code, misread (GINF-EN003 for GLVI-EN003).
        for cid in (pass_card, read_card):
            if cid is None or hit is not None:
                continue
            for raw in code_raws:
                head, dash, tail = printcode.clean(raw).partition("-")
                if not dash:
                    # read without its dash (BL1BEN048): only for a card with one set code
                    only = ref.codes_of(cid)
                    if len(only) == 1 and len(printcode.key(raw)) >= 7 \
                            and printcode.key(only[0])[-3:] == printcode.key(raw)[-3:] \
                            and printcode.edit_distance(printcode.key(only[0]), printcode.key(raw), 3) <= 3:
                        hit = printcode.Match(only[0], raw, exact=False, distance=3)
                        break
                    continue
                same = [c for c in ref.codes_of(cid) if "-" in c and printcode.key(c.partition("-")[2]) == printcode.key(tail)
                        and printcode.edit_distance(printcode.key(c.partition("-")[0]), printcode.key(head), 2) <= 2]
                if len(same) == 1:
                    hit = printcode.Match(same[0], raw, exact=False, distance=2)
                    break
                # the card has one set code only, and the read has its number and is close to it all over
                only = ref.codes_of(cid)
                if len(only) == 1 and printcode.key(only[0])[-3:] == printcode.key(tail)[-3:] \
                        and printcode.edit_distance(printcode.key(only[0]), printcode.key(raw), 3) <= 3:
                    hit = printcode.Match(only[0], raw, exact=False, distance=3)
                    break

    set_code = {"text": None, "raw": (hit.raw if hit else (code_raws[0] if code_raws else None)), "confident": False}
    best = {"card_id": None, "printing_id": None, "confident": False, "why": ""}
    printing_ids: list[int] = []
    code_for_printings = None

    def owners_of(code):
        if code in pool:
            return list(pool[code])
        return sorted((book or ref.codebook()).cards.get(code, []))

    def named_cards(extra=()):
        pairs = [(c["card_id"], c["name"]) for c in cands[:10]]
        pairs += [(cid, ref.card_name(cid)) for cid in extra if rank(cid) is None]
        return pairs

    def voted(owners=()):
        """The card the printed name says: the reading over all cards, else the name bar among the candidates."""
        return read_card if read_card is not None else name_vote(name_lines, named_cards(owners))

    def read_support(cid, name_card):
        return [word for word, card in (("passcode", pass_card), (read_word, name_card)) if card == cid]

    def by_reading(cid, code, support, exact):
        """The print names this card twice over (set code + passcode / name), the picture does not lead."""
        other = top is not None and top["card_id"] != cid and top["score"] >= strong
        # a set code that only nearly fits counts when the passcode names the card and the card has no other code
        sure = (exact or ("passcode" in support and len(ref.codes_of(cid)) == 1)) and not other
        put(cid, 0, "set_code")
        word = support[0]
        if word == "passcode":
            why, lead = "set code and passcode agree", "The passcode names this card"
        elif word == "name and text":
            why, lead = "set code, printed name and text agree", "The printed name and text name this card"
        else:
            why, lead = f"set code and printed {word} agree", f"The printed {word} names this card"
        if other:
            why += f", but the picture looks like {top['name']}. Check the card."
        elif not sure:
            why = f"{lead}, and the set code looks like {code}. Check the set code."
        best.update(card_id=cid, confident=sure, why=why)
        set_code.update(text=code, confident=sure)

    if hit is not None and hit.code:
        code = hit.code
        owners = owners_of(code)
        among = [cid for cid in owners if rank(cid) is not None]
        name_card = voted(owners)
        apart = [cid for cid in owners if rank(cid) is None and cid in (read_card, pass_card)]
        if apart and not (among and min(among, key=rank) == picture_top_id and hit.exact):
            # the code belongs to a card the print names and the picture did not offer
            cid = apart[0]
            by_reading(cid, code, read_support(cid, name_card), hit.exact)
            code_for_printings = code
        elif among:
            cid = min(among, key=rank)
            support = read_support(cid, name_card)
            if cid == picture_top_id and (hit.exact or top["score"] >= WEAK_PICTURE):
                best.update(card_id=cid, confident=True, why="picture and set code agree")
                set_code.update(text=code, confident=True)
                code_for_printings = code
            elif cid == picture_top_id:
                # a poor picture match and a set code that only nearly fits: two weak signs are not one sure one
                best.update(card_id=cid, why=f"The set code looks like {code} and the picture is a weak match. Check the card.")
                set_code.update(text=code)
                code_for_printings = code
            elif hit.exact and support:
                put(cid, 0, "set_code")
                best.update(card_id=cid, confident=True,
                            why=f"set code and {support[0]} agree, and the picture is a close match")
                set_code.update(text=code, confident=True)
                code_for_printings = code
            elif support and read_card == cid:
                by_reading(cid, code, support, False)
                code_for_printings = code
            elif hit.exact:
                other = top["name"] if top else ""
                put(cid, 0, "set_code")
                best.update(card_id=cid, why=f"The set code {code} belongs to {ref.card_name(cid)}, but the picture "
                                             f"looks more like {other}. Check which card it is.")
                set_code.update(text=code)
                code_for_printings = code
            # a near (not exact) match to a lower candidate is too weak to act on: handled as no code below
        elif len(owners) == 1:
            cid = owners[0]
            support = read_support(cid, name_card)
            set_code.update(text=code)
            if support:
                by_reading(cid, code, support, hit.exact)
                code_for_printings = code
            elif top is None or top["score"] < WEAK_PICTURE:
                put(cid, 0, "set_code")
                best.update(card_id=cid, why="card from the set code; the picture did not match anything well")
                code_for_printings = code
            else:
                put(cid, 1, "set_code")
                best.update(why=f"The set code {code} belongs to {ref.card_name(cid)}, but the picture looks like "
                                f"{top['name']}. Pick the right one.")
    elif hit is not None and hit.options:
        set_code["options"] = list(hit.options)
        owners = {cid for code in hit.options for cid in owners_of(code)}
        if picture_top_id is not None and owners == {picture_top_id}:
            best.update(card_id=picture_top_id,
                        why="The set code could be " + " or ".join(hit.options) + ". Pick the right one.")
            for p in ref.printings(picture_top_id):
                if p["set_code"] in hit.options:
                    printing_ids.append(p["printing_id"])

    if best["card_id"] is not None and code_for_printings:
        printing_ids = [p["printing_id"] for p in ref.printings(best["card_id"]) if p["set_code"] == code_for_printings]
        if len(printing_ids) == 1:
            best["printing_id"] = printing_ids[0]
    elif not best["why"]:
        # no usable set code: the card comes from the passcode, the name or the picture
        name_card = voted()
        if pass_card is not None:
            was_top = pass_card == picture_top_id
            put(pass_card, 0, "passcode")
            also = " and the picture" if was_top else f" and its printed {read_word}" if read_card == pass_card else ""
            best.update(card_id=pass_card, why="card from the passcode" + also + "; set code not read")
        elif read_card is not None:
            # the printed name or text, matched against every card
            if top is not None and top["card_id"] != read_card and top["score"] >= strong:
                put(read_card, 1, read_word.split()[0])
                best.update(why=f"The printed {read_word} reads like {ref.card_name(read_card)}, but the picture looks "
                                f"like {top['name']}. Pick the right one.")
            else:
                was_top = read_card == picture_top_id and top["score"] >= WEAK_PICTURE
                put(read_card, 0, read_word.split()[0])
                best.update(card_id=read_card, why=(f"card from the picture and its printed {read_word}" if was_top
                                                    else f"card from its printed {read_word}") + "; set code not read")
        elif name_card is not None and top is not None and (name_card == picture_top_id or top["score"] < STRONG_PICTURE
                                                            or cands[rank(name_card)]["score"] >= WEAK_PICTURE):
            was_top = name_card == picture_top_id
            put(name_card, 0, "name")
            best.update(card_id=name_card, why=("card from the picture and its name" if was_top
                                                else "card from its printed name; the picture was a close match")
                        + "; set code not read")
        elif top is not None and top["score"] >= strong and len(cands) > 1 \
                and top["score"] - cands[1]["score"] < LOOKALIKE_GAP:
            best.update(why=f"{top['name']} and {cands[1]['name']} look almost the same in the picture, and the "
                            "set code was not read. Pick the right one.")
        elif top is not None and top["score"] >= strong:
            best.update(card_id=picture_top_id, why="card from the picture; set code not read")
        elif top is not None:
            best.update(why="Not sure which card this is. Pick it from the closest matches or search for it.")
        else:
            best.update(why="No match found. Search for the card by name or set code.")
        if best["card_id"] is not None:
            all_p = ref.printings(best["card_id"])
            printing_ids = [p["printing_id"] for p in all_p][:MAX_PRINTINGS]
            if len(all_p) == 1:
                best["printing_id"] = all_p[0]["printing_id"]
        # a set the app does not know yet: show the code as read. Not when the read is close to a code the
        # card does have: that is a misread of it, and a blank beats a wrong guess.
        if set_code["text"] is None:
            own = [printcode.key(c) for c in ref.codes_of(best["card_id"])] if best["card_id"] is not None else []
            for raw in (code_raws if guess_raws is None else guess_raws):
                g = printcode.guess(raw)
                if g and not any(printcode.edit_distance(printcode.key(g), k, 3) <= 3 for k in own):
                    set_code.update(text=g, raw=raw)
                    break

    if pass_card is None and best["card_id"] is not None:
        passcode_out = None      # eight digits that are no card's number, on a card that was named: a misread
    return {"candidates": cands[:MAX_CANDIDATES], "set_code": set_code, "passcode": passcode_out,
            "printing_ids": printing_ids, "best": best}


def edition(found: str | None, times: int, clear_under_art: bool, clear_bottom: bool, era: str | None, problems=()):
    """The edition block. found: '1st Edition' / 'Limited' when those words were read (times = in how many
    reads). 'Unlimited' is only offered when the place the words would be was read clearly and held
    nothing: the bottom line on 2014+ cards (era 'new'), under the art on older ones (era 'old'), both
    when the card's age is not known. Never on a blurry or dark photo (problems): there "nothing was read"
    does not mean "nothing is printed" (all 6 wrong editions of the first measured run were this case).
    Otherwise unknown."""
    if found:
        return {"value": found, "confident": times >= 2}
    if "blur" in problems or "dark" in problems:
        return {"value": None, "confident": False}
    clear = {"new": clear_bottom, "old": clear_under_art}.get(era, clear_bottom and clear_under_art)
    if clear:
        return {"value": "Unlimited", "confident": False}
    return {"value": None, "confident": False}


def rarity_hints(rarities, foil):
    """Order the rarities a set code allows by a light foil check. foil: {"name", "art", "full"} each 0..1
    (how much the name, the artwork and the whole face look like foil) or None when not measured.
    Never a decision: with weak signals the usual order (Common first) is kept."""
    uniq = []
    for r in rarities:
        if r and r not in uniq:
            uniq.append(r)
    if not uniq:
        return []
    if len(uniq) == 1:
        return [{"rarity": uniq[0], "score": 1.0}]
    f = foil or {"name": 0.5, "art": 0.5, "full": 0.5}
    name, art, full = f.get("name", 0.5), f.get("art", 0.5), f.get("full", 0.5)

    def score(r):
        if r in _PLAIN:
            return (1 - name) * (1 - art)
        if r in _NAME_ONLY:
            return name * (1 - art)
        if r in _ART_ONLY:
            return (1 - name) * art
        if r in _FULL_FACE:
            return full * max(art, 0.5)
        return name * art * (1 - 0.5 * full)          # Ultra, Secret, Ultimate, Gold ...

    def usual(r):
        return RARITY_ORDER.index(r) if r in RARITY_ORDER else len(RARITY_ORDER)

    scored = sorted(((round(score(r), 3), r) for r in uniq), key=lambda sr: (-sr[0], usual(sr[1])))
    return [{"rarity": r, "score": s} for s, r in scored]
