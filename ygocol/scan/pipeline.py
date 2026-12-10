"""The whole scan: photo -> ScanResult (CONTRACT.md section 8).

Steps (research/R3-recognition.md section 4a): find the cards, check the photo quality, straighten each card
twice (small for matching, large for reading), match the artwork, re-check the best matches, read the set
code / passcode / edition / name, decide, then order the rarities the set code allows.

Reading first (textroute.py, added 2026-12-09 after the owner's first real photos): when the outline finder
finds no card or one card, the whole photo is read as text before anything else. The printed name and card
text are matched against every card, and the card's place is worked out from where the lines sit. If the
finder's one outline is at that place, what was read counts for it too. If there is no outline, or its
result is not confident, the same steps run on the place the text gave, and whichever result stands on more
evidence is kept. A photo in which text was read never comes back as "no card found". Photos of several
cards (two or more outlines) are handled by their outlines alone, as before.
"""
from __future__ import annotations

import time
from collections import Counter

import cv2
import numpy as np

from .. import paths
from . import decide, detect, embed, foil, intake, lookup, names, ocr, printcode, quality, textroute, verify

SETTING_OLLAMA = "scan_use_ollama"      # settings key; off unless the owner switches it on
FLIP_UNSURE = 0.03                      # the two ways up scored this close: the picture cannot tell
MAX_READ_CARDS = 4             # cards one photo can give through their text when the finder outlined one at most
MIN_SECOND_NAME = 6            # a further card's name has at least this many letters (short words are clutter)
# Which of a card's own artworks is on the photo (measured 2026-12-09, specs/REPORT-F5.md). Sure needs the
# best artwork's score (verify.combined) at ART_STRONG or more AND ART_GAP ahead of the card's next artwork.
ART_STRONG = 0.65
ART_GAP = 0.10
MAX_ARTWORKS = 24              # artworks of one card that are compared (no card has more today)
READ_NOTE = ("The card's edge was not found, so this comes from the text read on it. Check the card, the set "
             "code and the edition.")


class Pipeline:
    """Holds the model and the picture index. One instance, used by the single worker thread."""

    def __init__(self, model_name: str = embed.DEFAULT_MODEL, device: str | None = None, recheck: bool = True,
                 read_text: bool = True):
        self.model_name = model_name
        self.device = device
        self.use_recheck = recheck
        self.read_text = read_text
        self.embedder = None
        self.index = None
        self._index_stamp = None

    # ------------------------------------------------------------------ loading
    def load(self) -> None:
        if self.embedder is None:
            self.embedder = embed.Embedder(self.model_name, self.device)
        self._load_index()

    def _stamp(self):
        try:
            meta = paths.index_dir() / (embed.slug(self.model_name) + ".json")
            return (str(meta), meta.stat().st_mtime_ns)
        except OSError:
            return (str(paths.index_dir()), 0)

    def _load_index(self) -> None:
        stamp = self._stamp()
        if self.index is None or stamp != self._index_stamp:
            self.index = embed.Index(paths.index_dir(), self.model_name)
            self._index_stamp = stamp

    # ------------------------------------------------------------------ one photo
    def scan_file(self, path, conn, photo: str | None = None, debug: bool = False) -> dict:
        return self.scan(intake.read_file(path), conn, photo=photo, debug=debug)

    def scan(self, image, conn, photo: str | None = None, debug: bool = False, whole_image_is_card: bool = False) -> dict:
        """whole_image_is_card: the picture is already one straightened card (used by the accuracy tool for
        saved crops); the card finder is skipped."""
        t0 = time.perf_counter()
        self.load()
        ref = lookup.Ref(conn)
        if whole_image_is_card:
            h, w = image.shape[:2]
            quad = np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]], np.float32)
            found = [{"quad": quad, "method": "given", "aspect": round(min(w, h) / max(w, h), 4), "width_px": float(min(w, h))}]
        else:
            found = detect.find_cards(image)
        t_find = time.perf_counter()
        result = {"photo": photo, "quality": quality.none_found(), "cards": [], "message": None, "took_ms": 0}
        size = (image.shape[1], image.shape[0])

        # reading first: the whole photo's text, when it holds at most one card
        t_text = time.perf_counter()
        reading, read_engine, lines = None, None, []
        if self.read_text and not whole_image_is_card and len(found) <= 1:
            lines, read_engine = ocr.photo_lines(image)
            reading = textroute.read(lines, ref.namebook(), ref.textbook(), ref.card) if lines else None
            if found and reading is not None and _same_place(found[0]["quad"], reading["quad"]):
                found[0]["reading"] = reading
        text_s = time.perf_counter() - t_text

        smalls = [detect.warp(image, c["quad"]) for c in found]
        checks = [quality.check(s, c["quad"], size) for s, c in zip(smalls, found)]
        vecs = self.embedder.embed([w for s in smalls for w in embed.query_windows(s)]) if (len(self.index) and found) else None
        t_embed = time.perf_counter()

        for i, (card, small, check) in enumerate(zip(found, smalls, checks)):
            search = self.index.search(vecs[4 * i:4 * i + 4]) if vecs is not None else {"flip": False, "top": [], "flip_gap": 0.0}
            search["vecs"] = vecs[4 * i:4 * i + 4] if vecs is not None else None
            result["cards"].append(self._one_card(image, card, small, check, search, ref, debug))

        # the card's place from the text: nothing found, or one card that is not sure
        t_text = time.perf_counter()
        route = "outline" if found else None
        if reading is not None and not (found and result["cards"][0]["best"]["confident"]):
            got = self._text_route(image, reading, read_engine, ref, debug)
            if got is not None and _stands_on_more(got[0], result["cards"][0] if found else None, got[3]):
                result["cards"], checks, route = [got[0]], [got[1]], "text"
                if not got[2]:
                    result["message"] = READ_NOTE
        # more cards in the photo that the finder did not outline: read the text outside the cards found so
        # far again. A further card needs its printed name read exactly or its card text recognised, and a place.
        while lines and result["cards"] and len(result["cards"]) < MAX_READ_CARDS and result["message"] is None:
            lines = [ln for ln in lines if not any(_inside(ln["box"], c["corners"]) for c in result["cards"])]
            if reading is not None and reading["quad"] is not None:
                lines = [ln for ln in lines if not _inside(ln["box"], reading["quad"])]
            more = textroute.read(lines, ref.namebook(), ref.textbook(), ref.card) if lines else None
            hit = more["name_hit"] if more else None
            named = hit is not None and hit.exact and len(names.key(hit.name)) >= MIN_SECOND_NAME
            if not (more and more["card"] and more["quad"] is not None and (named or "text" in more["card"]["source"])):
                break
            got = self._text_route(image, more, read_engine, ref, debug)
            if any(c["best"]["card_id"] == got[0]["best"]["card_id"] for c in result["cards"]):
                break
            result["cards"].append(got[0])
            checks.append(got[1])
            reading = more
        if not result["cards"]:
            result["message"] = quality.TIPS["none"]
            result["took_ms"] = int((time.perf_counter() - t0) * 1000)
            return result
        result["quality"] = quality.combine(checks)
        if not len(self.index):
            result["message"] = ("The card pictures have not been indexed yet, so cards can only be told by their "
                                 "set code. Run the picture download, then tools/build_index.py.")
        elif not ref.has_cards():
            result["message"] = "The card list has not been downloaded yet, so no card can be named."
        result["took_ms"] = int((time.perf_counter() - t0) * 1000)
        if debug:
            result["debug"] = {"find_ms": int((t_find - t0) * 1000), "embed_ms": int((t_embed - t_find) * 1000),
                               "text_ms": int((text_s + time.perf_counter() - t_text) * 1000), "route": route,
                               "outlines": len(found)}
        return result

    # ------------------------------------------------------------------ the reading route
    def _text_route(self, image, reading, engine, ref, debug):
        """One card from the text read in the whole photo (textroute.read): (entry, quality block, place
        known, the print named a card)."""
        located = reading["quad"] is not None
        quad = reading["quad"] if located else textroute.whole_photo_quad(image)
        pic_quad = None
        if located and not reading["pendulum"]:
            pic_quad = textroute.find_frame(image, quad)
        card = {"quad": quad, "pic_quad": pic_quad, "method": "text" if located else "text-only", "aspect": None,
                "width_px": round(detect.card_width_px(quad), 1), "reading": reading, "located": located,
                "read_engine": engine}
        small = detect.warp(image, pic_quad if pic_quad is not None else quad)
        check = quality.check(small, quad, (image.shape[1], image.shape[0]), reading["shape"] or "unknown")
        if not located:
            # the numbers of the whole photo say nothing about the card: no tips from them
            check.update(problems=[], tips=[], ok=False)
        search = {"flip": False, "top": [], "flip_gap": 1.0}
        if located and len(self.index):
            vecs = self.embedder.embed(embed.query_windows(small)[:2])
            vecs = [vecs[0], vecs[1], vecs[0] * 0.0, vecs[1] * 0.0]          # the text says which way is up
            search = self.index.search(vecs)
            search["flip"], search["flip_gap"], search["vecs"] = False, 1.0, vecs
        return self._one_card(image, card, small, check, search, ref, debug), check, located, reading["card"] is not None

    # ------------------------------------------------------------------ which artwork
    def _artwork(self, card_id, small, flip, vecs, ref) -> dict:
        """Which of the decided card's own artworks the photo shows: {"image_id", "art_sure", "artworks"
        (the card's picture ids, best first), "ranked" (the scores, for the accuracy tool)}. One artwork:
        that one, sure. Several: sure only on a strong score with a clear gap to the next one (choose_art).
        Otherwise the card's first artwork as a stand-in, not sure."""
        if card_id is None:
            return {"image_id": None, "art_sure": False, "artworks": [], "ranked": []}
        own = ref.artworks_of(card_id)
        if len(own) <= 1:
            return {"image_id": own[0] if own else None, "art_sure": bool(own), "artworks": list(own), "ranked": []}
        ranked = []
        if vecs is not None and len(self.index):
            cos = self.index.scores_for(vecs, own[:MAX_ARTWORKS], flip)
            pairs = sorted(cos.items(), key=lambda kv: -kv[1])
            if pairs and self.use_recheck:
                ranked = verify.recheck(small, pairs, str(paths.img_dir("cropped")), flip=flip, limit=len(pairs))
            else:
                ranked = [{"image_id": i, "cosine": round(s, 4), "inliers": 0, "score": verify.combined(s, 0)}
                          for i, s in pairs]
        image_id, sure = choose_art(own, ranked)
        order = [r["image_id"] for r in ranked] + [i for i in own if i not in {r["image_id"] for r in ranked}]
        return {"image_id": image_id, "art_sure": sure, "artworks": order, "ranked": ranked}

    # ------------------------------------------------------------------ one card
    def _candidates(self, ranked, ref):
        return candidates_from(ranked, ref)

    def _one_card(self, image, card, small, check, search, ref, debug):
        t0 = time.perf_counter()
        flip = search["flip"]
        embed_rank = [{"image_id": i, "cosine": round(s, 4), "inliers": 0, "score": verify.combined(s, 0)}
                      for i, s in search["top"]]
        ranked = embed_rank
        if self.use_recheck and search["top"]:
            ranked = verify.recheck(small, search["top"], str(paths.img_dir("cropped")), flip=flip)
        cands = self._candidates(ranked, ref)
        t_match = time.perf_counter()

        read = _empty_read()
        large = None
        pre = card.get("reading")                  # what the whole photo's text said about this card
        vote = pre["card"] if pre else None
        by_text = str(card.get("method") or "").startswith("text")      # the card's place came from the text
        pool = {code for c in cands[:10] for code in ref.codes_of(c["card_id"])}
        if vote:
            pool.update(ref.codes_of(vote["card_id"]))
        if self.read_text and by_text:
            strips = textroute.bands(image, pre) if card.get("located") else None
            read = _read_print(strips, pool, ref.codebook(), pre["pendulum"], False, pre=pre, narrow=True)
        elif self.read_text:
            book = ref.codebook()
            pend = pre["pendulum"] if (pre and vote) else any(c["_pend"] for c in cands[:3])
            large = detect.warp(image, card["quad"], *detect.large_size(card["quad"]), flip=flip)
            read = _read_print(large, pool, book, pend, bool(ref.setting(SETTING_OLLAMA, False)), pre=pre)
            if not read["useful"] and search["flip_gap"] < FLIP_UNSURE:
                other = detect.warp(image, card["quad"], *detect.large_size(card["quad"]), flip=not flip)
                alt = _read_print(other, pool, book, pend, False, quick=True)
                if alt["useful"]:
                    flip, large, read = not flip, other, alt
            if vote is None:
                hit = ref.namebook().best_of(read["name_lines"]) if read["name_lines"] else None
                if hit is not None and hit.sure:
                    vote = {"card_id": hit.card_id, "exact": bool(hit.exact), "source": "name"}
        if read["passcode"][0] and ref.card_of_passcode(read["passcode"][0]) is None:
            read["clear_bottom"] = False           # digits that are no card's number: the line was not read clearly
        t_read = time.perf_counter()

        raws = [r for r, _ in read["raws"].most_common()]
        strict = [r for r in raws if r in read["strict"]]
        loose = [r for r in raws if r not in read["strict"]]
        found_ed = read["edition"].most_common(1)
        if not found_ed and read["edition_word"] == "mixed":
            found_ed = [("1st Edition", 1)]        # 'Edition' as 1st Edition writes it; a suggestion, never sure
        upright = small if not flip else cv2.rotate(small, cv2.ROTATE_180)
        shine = foil.measure(upright)
        answer, edition, chosen, code_known, era = conclude(
            cands, strict, loose, read["passcode"], read["name_lines"], found_ed[0] if found_ed else None,
            read["clear_under_art"], read["clear_bottom"], ref, check["problems"], reading=vote, foil=shine["full"])
        best_id = answer["best"]["card_id"]
        frame = next((c["_frame"] for c in cands if c["card_id"] == best_id), None)
        if frame is None and best_id is not None:
            frame = (ref.card(best_id) or {}).get("frame")
        if frame:
            shine = foil.measure(upright, frame)
        hints = decide.rarity_hints([p["rarity"] for p in chosen], shine) if code_known else []
        art = self._artwork(best_id, small, flip, search.get("vecs"), ref)
        answer["best"]["image_id"], answer["best"]["art_sure"] = art["image_id"], art["art_sure"]
        for c in answer["candidates"]:
            if c["card_id"] == best_id and art["image_id"] is not None:
                c["image_id"] = art["image_id"]

        if by_text:                                # the text gave the way up; keep the corners inside the photo
            corners = np.asarray(card["quad"], np.float32).copy()
            corners[:, 0] = np.clip(corners[:, 0], 0, image.shape[1] - 1)
            corners[:, 1] = np.clip(corners[:, 1], 0, image.shape[0] - 1)
        else:
            corners = detect.portrait_corners(card["quad"])
            if flip:
                corners = np.roll(corners, -2, axis=0)
        entry = {
            "corners": [[int(round(float(x))), int(round(float(y)))] for x, y in corners],
            "candidates": answer["candidates"],
            "set_code": answer["set_code"],
            "passcode": answer["passcode"],
            "edition": edition,
            "printing_ids": answer["printing_ids"],
            "best": answer["best"],
            "artworks": art["artworks"],
            "rarity_hints": hints,
            "quality": {k: check[k] for k in ("ok", "sharpness", "brightness", "glare", "tips")},
        }
        if debug:
            info = ref.cards_for_images([r["image_id"] for r in embed_rank])
            entry["debug"] = {
                "flip": bool(flip), "flip_gap": round(search["flip_gap"], 4), "method": card["method"],
                "width_px": card["width_px"], "problems": check["problems"],
                "embed_cards": _card_order(embed_rank, info), "recheck_cards": [c["card_id"] for c in cands],
                "recheck": ranked[:5], "raws": raws[:8], "lines": read["lines"], "engine": read["engine"],
                "match_ms": int((t_match - t0) * 1000), "read_ms": int((t_read - t_match) * 1000),
                # everything the decision was made from, so the accuracy tool can replay it with other thresholds
                "ranked": ranked, "strict": strict, "loose": loose, "passcode_read": list(read["passcode"]),
                "name_lines": list(read["name_lines"]), "measures": {k: v for k, v in check.items() if k not in ("tips", "problems", "ok")},
                "edition_read": [found_ed[0][0], found_ed[0][1]] if found_ed else None,
                "clear": [bool(read["clear_under_art"]), bool(read["clear_bottom"])], "era": era,
                "reading": dict(vote) if vote else None, "foil": shine,
                "anchors": pre["anchors"] if pre else None, "frame_found": card.get("pic_quad") is not None,
                "art": art["ranked"],
            }
        return entry


def choose_art(own, ranked, strong: float = ART_STRONG, gap: float = ART_GAP):
    """own: the card's picture ids, its first artwork first. ranked: [{"image_id", "score"}] best first, for
    the pictures that could be compared. Returns (image_id, sure). Sure only when the best score is strong
    AND clearly ahead of the card's next artwork; an artwork that could not be compared counts as 0."""
    if not own:
        return None, False
    if len(own) == 1:
        return own[0], True
    if ranked:
        top = ranked[0]
        second = ranked[1]["score"] if len(ranked) > 1 else 0.0
        if top["score"] >= strong and top["score"] - second >= gap:
            return top["image_id"], True
    return own[0], False


def candidates_from(ranked, ref):
    """[{image_id, score, ...}] -> one candidate per card with its name, best first."""
    info = ref.cards_for_images([r["image_id"] for r in ranked])
    out, seen = [], set()
    for r in ranked:
        card = info.get(r["image_id"])
        if card is None or card["card_id"] in seen:
            continue
        seen.add(card["card_id"])
        out.append({"card_id": card["card_id"], "image_id": r["image_id"], "name": card["name"],
                    "score": round(float(r["score"]), 4), "_frame": card["frame"], "_pend": bool(card["is_pendulum"])})
    return out


def _inside(box, quad, grow: float = 0.06) -> bool:
    """Is the middle of a text line's box inside a card's four corners (grown a little)?"""
    q = np.asarray(quad, np.float32)
    centre = q.mean(axis=0)
    q = centre + (q - centre) * (1 + grow)
    mid = np.asarray(box, np.float32).mean(axis=0)
    return cv2.pointPolygonTest(q.reshape(-1, 1, 2), (float(mid[0]), float(mid[1])), False) >= 0


def _same_place(outline, text_quad) -> bool:
    """Is the outline the finder found the card the text was read on? (They share most of their area.)"""
    if text_quad is None:
        return False
    a = detect.order_corners(np.asarray(outline, np.float32))
    b = detect.order_corners(np.asarray(text_quad, np.float32))
    try:
        inter, _ = cv2.intersectConvexConvex(a, b)
    except cv2.error:
        return False
    smaller = min(cv2.contourArea(a), cv2.contourArea(b))
    return smaller > 0 and inter / smaller >= 0.6 and inter / max(cv2.contourArea(a), cv2.contourArea(b)) >= 0.4


def _stands_on_more(new, old, print_named: bool = False) -> bool:
    """Is the reading route's entry the better answer than the outline route's (None = no outline found)?
    Confident beats named-with-a-set-code beats named beats nothing. On a tie the outline route's entry
    stays (its corners are the card's real edge), unless the two name different cards and the print itself
    named one: then the reading wins."""
    if old is None:
        return True

    def weight(e):
        b = e["best"]
        if b["confident"]:
            return 3
        if b["card_id"] is not None:
            return 2 if e["set_code"]["text"] else 1
        return 0
    w_new, w_old = weight(new), weight(old)
    if w_new != w_old:
        return w_new > w_old
    return w_new > 0 and print_named and new["best"]["card_id"] != old["best"]["card_id"]


def conclude(cands, strict, loose, passcode, name_lines, found_ed, clear_under_art, clear_bottom, ref, problems=(),
             reading=None, foil=0.0):
    """Everything after matching and reading: the decision, the edition block, the printings the read set
    code picked, whether one set code is known, and the card's layout era. found_ed: (words, times) or None.
    problems: the photo-quality problems of this card (quality.problems). reading: the card the printed
    name or text names among all cards (decide.decide). foil: how much the whole face looks like foil."""
    answer = decide.decide([{k: v for k, v in c.items() if not k.startswith("_")} for c in cands],
                           list(strict) + list(loose), tuple(passcode), name_lines, ref, guess_raws=list(strict),
                           problems=problems, reading=reading, foil=foil)
    best_id = answer["best"]["card_id"]
    picked = set(answer["printing_ids"])
    chosen = [p for p in (ref.printings(best_id) if best_id is not None else []) if p["printing_id"] in picked]
    code_known = answer["set_code"]["text"] is not None and bool(chosen) and len({p["set_code"] for p in chosen}) == 1
    era = None
    if code_known:
        dates = [p["tcg_date"] for p in chosen if p["tcg_date"]]
        if dates and len(dates) == len(chosen):
            era = "new" if min(dates) >= lookup.NEW_LAYOUT_FROM else "old" if max(dates) < lookup.NEW_LAYOUT_FROM else None
    edition = decide.edition(found_ed[0] if found_ed else None, found_ed[1] if found_ed else 0,
                             clear_under_art, clear_bottom, era, problems)
    return answer, edition, chosen, code_known, era


def _card_order(ranked, info):
    out = []
    for r in ranked:
        c = info.get(r["image_id"])
        if c and c["card_id"] not in out:
            out.append(c["card_id"])
    return out


def _empty_read():
    return {"raws": Counter(), "strict": set(), "passcode": (None, False), "edition": Counter(), "name_lines": [],
            "edition_word": None,
            "clear_under_art": False, "clear_bottom": False, "useful": False, "lines": {}, "engine": None}


def _glare_share(crop) -> float:
    if crop.size == 0:
        return 1.0
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    blown = ((hsv[..., 2] > 245) & (hsv[..., 1] < 40)).astype(np.uint8)
    k = max(3, crop.shape[0] // 8) | 1
    blown = cv2.morphologyEx(blown, cv2.MORPH_OPEN, np.ones((k, k), np.uint8))
    return float(blown.mean())


def _read_print(large, pool, book, pendulum, use_ollama, quick=False, pre=None, narrow=False):
    """Read the small print of one card. large: the straightened card, or the strips cut by
    textroute.bands() ({"under_art", "bottom", "name", "width"}), or None when only pre is known.
    pool: real set codes of the candidates; book: every real set code. pre: what the whole photo's text
    already said (textroute.read). narrow: the strips come from textroute.bands(), so the second engine reads
    only the half of each strip its line is in. Stops early once a read string is a real code."""
    out = _empty_read()
    if isinstance(large, dict):
        strips, width, large = large, int(large["width"]), None
    elif large is not None:
        strips, width = {b: ocr.crop_band(large, b) for b in ("under_art", "bottom", "name")}, large.shape[1]
    else:
        strips, width = None, 0
    pool_keys = {printcode.key(c) for c in pool}

    def known(raws):
        return any(printcode.key(r) in pool_keys or printcode.key(r) in book.by_key for r in raws)

    seen = {"under_art": False, "bottom": False}     # the strip itself gave the set code / the passcode

    def take(texts, band, strip=False):
        out["lines"].setdefault(band, []).extend(texts)
        if strip and band == "under_art" and known(printcode.extract(texts)):
            seen[band] = True
        if strip and band == "bottom" and printcode.find_passcode(texts)[1]:
            seen[band] = True
        strict = printcode.extract_strict(texts)
        for raw in printcode.extract(texts):
            out["raws"][raw] += 1
        out["strict"].update(strict)
        ed = printcode.find_edition(texts)
        if ed:
            out["edition"][ed] += 2 if printcode.edition_is_clean(texts) else 1
        word = printcode.edition_word(texts)
        if word and out["edition_word"] != "mixed":
            out["edition_word"] = word
        if band == "bottom":
            digits, plain = printcode.find_passcode(texts)
            if digits and (plain or out["passcode"][0] is None):
                if not (out["passcode"][1] and not plain):
                    out["passcode"] = (digits, plain)

    if pre:
        take(pre["code_texts"], "under_art")
        take(pre["bottom_texts"], "bottom")
        out["name_lines"].extend(pre["name_texts"])
    engines = ocr.engines() if strips is not None else []

    def enough(band):
        if band == "under_art":
            return known(out["raws"])
        return bool(out["passcode"][1] and out["edition"] and (not pendulum or known(out["raws"])))

    for n, engine in enumerate(engines):
        for band in ("under_art", "bottom"):
            if narrow and enough(band):
                continue
            strip = strips[band]
            if narrow and engine != "windows":         # the set code is on the right, the passcode on the left
                cut = int(strip.shape[1] * 0.45)
                strip = strip[:, :strip.shape[1] - cut] if (band == "bottom" or pendulum) else strip[:, cut:]
            pics = ocr.variants(strip, width)
            if quick or engine != "windows":
                pics = pics[1:3] if narrow else pics[1:2] if pre else pics[:1]
            for pic in pics:
                lines = ocr.read([pic], engine)[0]
                take([ln["text"] for ln in lines], band, strip=True)
                # stop once this strip is read. What the whole photo's read gave (pre) does not count here on
                # a straightened card: only the strip itself can show that no edition words are on it.
                mine = narrow or pre is None or seen[band]
                if band == "under_art" and known(out["raws"]) and mine:
                    break
                if band == "bottom" and out["passcode"][1] and mine and (not pendulum or known(out["raws"])):
                    break
        out["engine"] = engine
        if quick or (known(out["raws"]) and not (narrow and not enough("bottom"))):
            break
    if not quick and engines and not (pre and pre["name_texts"]):
        pics = ocr.variants(strips["name"], width)
        for lines in ocr.read([pics[0], pics[2]], engines[0]):
            out["name_lines"].extend(ln["text"] for ln in lines)
    out["lines"]["name"] = list(out["name_lines"])
    if use_ollama and not quick and large is not None and not known(out["raws"]):
        texts = [ln["text"] for ln in ocr.ollama_read(large)]
        if texts:
            take(texts, "bottom")
            out["engine"] = "ollama"

    has_code = known(out["raws"])
    if strips is None:
        out["useful"] = bool(has_code or out["passcode"][1] or out["edition"])
        return out
    under, bottom = strips["under_art"], strips["bottom"]
    big_enough = width >= 600
    # 'clear' = this strip was read well enough to see that no edition words are on it: the strip itself gave
    # the code (the passcode), not only the read of the whole photo. And the word 'Edition' read anywhere
    # without its first word means the card is not Unlimited, whatever else was read.
    no_word = out["edition_word"] is None
    out["clear_under_art"] = bool(no_word and big_enough and has_code and seen["under_art"] and _glare_share(under[:, : under.shape[1] // 2]) < 0.03)
    # ... and when the set code could not be read letter for letter, the small print was not read well enough
    # to say that words are missing (a motion-blurred drawn photo gave a wrong 'Unlimited' this way).
    out["clear_bottom"] = bool(no_word and big_enough and has_code and out["passcode"][1] and seen["bottom"]
                               and _glare_share(bottom[:, : int(bottom.shape[1] * 0.6)]) < 0.03)
    out["useful"] = bool(has_code or out["passcode"][1] or out["edition"])
    return out
