"""Japanese, Asian-English and Korean set numbers for one card, on demand, from YAML Yugi. Stdlib only.

    yamlyugi.lookup(conn, card_id)     one file per passcode from GitHub raw, cached 30 days;
                                       adds printings with source 'yamlyugi' and the region of the set number

File layout (checked with one real request on 2026-12-09, sample in tests/fixtures/data_yamlyugi_sample.json):
    {"konami_id": 12950, "password": 14558127, "name": {"en": ...},
     "sets": {"en": [...], "ja": [{"set_number": "RC02-JP009", "set_name": "...", "rarities": ["Secret Rare"]}],
              "ko": [...], "zh-CN": [...], ...}}
Only the card the owner asks about is fetched; nothing is downloaded in bulk.
"""
from __future__ import annotations

from .. import catalog, db, net, rarity
from . import status

URL = "https://raw.githubusercontent.com/DawnbrandBots/yaml-yugi/master/data/cards/%d.json"
CACHE_AGE = 30 * 24 * 3600
REGIONS = ("JP", "AE", "KR")           # what the owner collects besides TCG English (CONTRACT.md section 1)


def read_sets(card_file, regions=REGIONS) -> tuple:
    """-> (rows, skipped). rows: [(set_number, set_name, canonical rarity, raw rarity, region)].
    skipped: [{"set_code", "rarity", "why"}] for rarities the app's list does not have."""
    rows, skipped, seen = [], [], set()
    sets = card_file.get("sets") if isinstance(card_file, dict) else None
    if not isinstance(sets, dict):
        return rows, skipped
    for entries in sets.values():
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, dict):
                continue
            code = catalog.norm_code(entry.get("set_number"))
            region = catalog.parse_region(code)
            if not code or region not in regions:
                continue
            for raw in entry.get("rarities") or []:
                name = rarity.canon(raw, rarity.set_prefix_of(code), "yamlyugi")
                if name is None:
                    skipped.append({"set_code": code, "rarity": str(raw),
                                    "why": "This rarity is not in the app's list yet; add the card by hand."})
                    continue
                if (code, name) not in seen:
                    seen.add((code, name))
                    rows.append((code, catalog.clean_text(entry.get("set_name")) or None, name, str(raw), region))
    return rows, skipped


# ---------------------------------------------------------------------------------------------------------------
# The exact Japanese / Asian-English set code of a row in the collection (brief H2, 2026-12-10).
#
# A Japanese or Asian-English copy is often saved on the English printing (RA05-EN085 with language JP). The
# look-up buttons need the code printed on the owner's copy. YAML Yugi lists each card's Japanese set numbers
# ("ja"); it has no Asian-English list, and Asian-English cards carry the Japanese set's code with -AE
# (MACR-JP036 is MACR-AE036), so an AE row gets the Japanese code with AE in place of JP.
# Matching, first that gives an answer:
#   1. the row's own code is already Japanese / Asian-English: that code (a temporary entry typed that way);
#   2. a Japanese code of the same set (same letters before the dash): the one with the same number, else the
#      only one of that set;
#   3. a Japanese code of a set with the same name (Structure Deck: Soulburner is SDSB-EN019 and SD35-JP019):
#      the one with the same number, else the only one;
#   4. the card has exactly one Japanese code in YAML Yugi: that one (a Japanese copy can only be that print);
#   5. otherwise none is picked: the answer lists the candidates and the buttons search by name.
# ---------------------------------------------------------------------------------------------------------------

ASIAN_LANGS = {"JP": "Japanese", "AE": "Asian-English"}
SHOW_AT_MOST = 6                    # candidates named in a sentence


def _split(code):
    """'RA05-EN085' -> ('RA05', 'EN', '085'); a code without a dash -> (code, '', '')."""
    code = catalog.norm_code(code)
    if "-" not in code:
        return code, "", ""
    head, tail = code.split("-", 1)
    region = catalog.parse_region(code)
    return head, region, tail[len(region):] if region and tail.startswith(region) else tail


def japanese_codes(card_file) -> list:
    """[(set_number, set_name)] of every Japanese code in a YAML Yugi card file, in its own order, once each."""
    out, seen = [], set()
    sets = card_file.get("sets") if isinstance(card_file, dict) else None
    if not isinstance(sets, dict):
        return out
    for entries in sets.values():
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, dict):
                continue
            code = catalog.norm_code(entry.get("set_number"))
            if code and catalog.parse_region(code) == "JP" and code not in seen:
                seen.add(code)
                out.append((code, catalog.clean_text(entry.get("set_name"))))
    return out


def _same_name(a, b) -> bool:
    fold = lambda s: " ".join(str(s or "").replace("’", "'").casefold().split())    # noqa: E731
    return bool(fold(a)) and fold(a) == fold(b)


def _pick(group, number):
    """From candidates of one set: the one with the same number, else the only one. None when unclear."""
    same = [c for c in group if _split(c[0])[2] == number]
    if len(same) == 1:
        return same[0]
    return group[0] if len(group) == 1 else None


def match_code(card_file, set_code, set_name, language) -> dict:
    """The Asian code for a copy in `language` ('JP' or 'AE') saved on the printing `set_code` / `set_name`.
    -> {"asian_code", "asian_code_state", "asian_code_note", "asian_code_options"}; state is found, unclear or
    none. Never picks one of several candidates without a reason (rules at the top of this part)."""
    words = ASIAN_LANGS[language]
    codes = japanese_codes(card_file)
    prefix, _region, number = _split(set_code)
    to_lang = (lambda c: c) if language == "JP" else (lambda c: c.replace("-JP", "-AE", 1))
    via = "" if language == "JP" else (" YAML Yugi lists Japanese codes only; an Asian-English copy carries the "
                                       "Japanese code with AE.")
    options = [to_lang(c) for c, _n in codes]

    def found(hit, why):
        code = to_lang(hit[0])
        return {"asian_code": code, "asian_code_state": "found", "asian_code_options": options,
                "asian_code_note": "%s code %s: %s.%s" % (words, code, why, via)}

    if not codes:
        return {"asian_code": None, "asian_code_state": "none", "asian_code_options": [],
                "asian_code_note": "YAML Yugi lists no Japanese set code for this card, so the buttons search by "
                                   "the card's name."}
    if prefix:
        group = [c for c in codes if _split(c[0])[0] == prefix]
        hit = _pick(group, number) if group else None
        if hit:
            return found(hit, "the same set as %s in YAML Yugi" % catalog.norm_code(set_code))
        if group:
            codes = group                               # several in the same set: only those are candidates
    if set_name and len(codes) > 1:
        group = [c for c in codes if _same_name(c[1], set_name)]
        hit = _pick(group, number) if group else None
        if hit:
            return found(hit, "the %s version of %s in YAML Yugi" % (words, catalog.clean_text(set_name)))
        if group:
            codes = group
    if len(codes) == 1 and len(options) == 1:
        return found(codes[0], "the only Japanese printing of this card in YAML Yugi")
    shown = [to_lang(c) for c, _n in codes]
    listed = ", ".join(shown[:SHOW_AT_MOST]) + (" and %d more" % (len(shown) - SHOW_AT_MOST)
                                                 if len(shown) > SHOW_AT_MOST else "")
    return {"asian_code": None, "asian_code_state": "unclear", "asian_code_options": shown,
            "asian_code_note": "YAML Yugi lists %d %s codes for this card (%s) and none is clearly the same "
                               "printing as %s, so the buttons search by the card's name."
                               % (len(shown), words, listed, catalog.norm_code(set_code) or "this row")}


def asian_code(conn, view, *, fetch=False, client=None) -> dict:
    """The exact Asian set code for one row of the collection (an ItemView). {} for a row that is not
    Japanese or Asian-English. fetch=False reads only a saved copy of the card's file (the card page's own
    answer); fetch=True asks YAML Yugi once when there is none (the card page asks for it on opening; one
    request, kept 30 days). State not_checked: nothing saved yet; failed: the request did not work."""
    language = (view or {}).get("language")
    if language not in ASIAN_LANGS:
        return {}
    words = ASIAN_LANGS[language]
    own = catalog.norm_code(view.get("set_code"))
    if own and catalog.parse_region(own) == language:
        return {"asian_code": own, "asian_code_state": "own", "asian_code_options": [own],
                "asian_code_note": "%s code %s, as saved on this card." % (words, own)}
    nothing = {"asian_code": None, "asian_code_options": []}
    card_id = view.get("card_id")
    if not isinstance(card_id, int) or isinstance(card_id, bool) or card_id <= 0 or card_id > 99999999:
        why = ("This card has no passcode yet" if isinstance(card_id, int) and card_id > 99999999
               else "This temporary entry is not linked to a card yet")
        return dict(nothing, asian_code_state="none",
                    asian_code_note=why + ", so its %s code cannot be looked up. The buttons search by the "
                                          "card's name." % words)
    client = client or net.default_client()
    url = URL % card_id
    reply = client.cached(url, cache_age=CACHE_AGE)
    if reply is None and not fetch:
        return dict(nothing, asian_code_state="not_checked",
                    asian_code_note="The %s code has not been checked yet." % words)
    if reply is None:
        status.tried(conn, "yamlyugi")
        try:
            reply = client.get(url, cache_age=CACHE_AGE, timeout=20)
        except net.NetError as e:
            if e.status == 404:
                return dict(nothing, asian_code_state="none",
                            asian_code_note="YAML Yugi has no file for this card, so the buttons search by the "
                                            "card's name.")
            status.failed(conn, "yamlyugi", e)
            return dict(nothing, asian_code_state="failed",
                        asian_code_note="The %s code could not be checked just now, so the buttons use a guess "
                                        "from the English code. %s" % (words, e))
        status.ok(conn, "yamlyugi", {"last_card": view.get("name")})
    try:
        data = reply.json()
    except (net.NetError, ValueError):
        client.forget(url)
        return dict(nothing, asian_code_state="failed",
                    asian_code_note="YAML Yugi's file for this card could not be read, so the buttons use a "
                                    "guess from the English code.")
    return match_code(data, view.get("set_code"), view.get("set_name"), language)


def lookup(conn, card_id, client=None) -> dict:
    """Fetch one card's file and add its Japanese / Asian-English / Korean printings. Returns
    {"card_id", "added", "printings": [...], "skipped": [...], "from_cache"}."""
    client = client or net.default_client()
    try:
        card_id = int(card_id)
    except (TypeError, ValueError):
        raise net.NetError("Pick a card first.") from None
    card = conn.execute("SELECT card_id, name FROM cards WHERE card_id = ?", (card_id,)).fetchone()
    if card is None:
        raise net.NetError("That card is not in the card list.", status=404)
    if card_id > 99999999:
        raise net.NetError("This card has no passcode yet, so its Japanese sets cannot be looked up.", status=404)
    status.tried(conn, "yamlyugi")
    try:
        reply = client.get(URL % card_id, cache_age=CACHE_AGE)
        data = reply.json()
    except net.NetError as e:
        if e.status == 404:
            raise net.NetError("YAML Yugi has no file for %s." % card["name"], status=404) from None
        status.failed(conn, "yamlyugi", e)
        raise
    rows, skipped = read_sets(data)
    added = 0
    with db.tx(conn):
        for code, set_name, name, raw, region in rows:
            cur = conn.execute(
                "INSERT OR IGNORE INTO printings (card_id, set_code, set_name, rarity, rarity_raw, region, source) "
                "VALUES (?,?,?,?,?,?,'yamlyugi')", (card_id, code, set_name, name, raw, region))
            added += cur.rowcount
        status.ok(conn, "yamlyugi", {"last_card": card["name"]})
    marks = ",".join("?" * len(REGIONS))
    printings = [dict(r) for r in conn.execute(
        "SELECT printing_id, card_id, set_code, set_name, rarity, region, source FROM printings "
        "WHERE card_id = ? AND region IN (%s) ORDER BY set_code, rarity" % marks, (card_id,) + REGIONS)]
    return {"card_id": card_id, "name": card["name"], "added": added, "printings": printings,
            "skipped": skipped, "from_cache": reply.from_cache}
