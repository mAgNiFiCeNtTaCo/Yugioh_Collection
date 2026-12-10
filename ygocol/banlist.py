"""The TCG banlist from EDOPro's list file, once a day. Stdlib only.

    banlist.sync(conn)             fetch, store in `banlist`, set cards.ban_tcg
    banlist.last_changes(conn)     what changed when the list last changed (B3's banlist alert reads this)

The file is plain text: a header line such as '!2026.10 TCG', then one line per card:
'21044178 0 --Abyss Dweller' (passcode, copies allowed: 0 Forbidden, 1 Limited, 2 Semi-Limited, name).
Alternate-art passcodes are folded onto the card through the artworks table.
"""
from __future__ import annotations

import json
import re

from . import db, net
from .sources import status

URL = "https://raw.githubusercontent.com/ProjectIgnis/LFLists/master/0TCG.lflist.conf"
STATUS = {0: "Forbidden", 1: "Limited", 2: "Semi-Limited"}
ORDER = {"Forbidden": 0, "Limited": 1, "Semi-Limited": 2}
MIN_HOURS = 20
_LINE = re.compile(r"^\s*(\d{1,10})\s+(-?\d+)\b")


def parse(text: str) -> tuple:
    """-> (list name such as '2026.10 TCG', {passcode: status}). Lines that allow 3 copies are not listed."""
    name, entries = None, {}
    for line in str(text).splitlines():
        line = line.strip()
        if line.startswith("!") and name is None:
            name = line[1:].strip() or None
            continue
        m = _LINE.match(line)
        if m and int(m.group(2)) in STATUS:
            entries[int(m.group(1))] = STATUS[int(m.group(2))]
    return name, entries


def sync(conn, client=None, force=False) -> dict:
    client = client or net.default_client()
    row = status.get(conn, "banlist")
    age = status.hours_since(row["last_ok"]) if row else None
    if not force and age is not None and age < MIN_HOURS:
        return {"changed": False, "message": "The banlist was already checked today."}
    status.tried(conn, "banlist")
    try:
        text = client.get_text(URL)
        name, entries = parse(text)
        if len(entries) < 20:
            raise net.NetError("The banlist file looked empty or broken. The old list is kept.")
    except net.NetError as e:
        status.failed(conn, "banlist", e)
        raise
    result = apply(conn, name, entries)
    status.ok(conn, "banlist", {"list_name": name, "cards": result["cards"], "changes": len(result["changes"]),
                                "forbidden": result["forbidden"], "limited": result["limited"],
                                "semi_limited": result["semi_limited"]})
    return result


def apply(conn, list_name, entries) -> dict:
    """Store a parsed list. Works out what changed against the list stored before."""
    art = {r[0]: r[1] for r in conn.execute("SELECT image_id, card_id FROM artworks")}
    new = {}
    for passcode, state in entries.items():
        card_id = art.get(passcode, passcode)
        if card_id not in new or ORDER[state] < ORDER[new[card_id]]:       # two artworks: the stricter wins
            new[card_id] = state
    old = {r[0]: r[1] for r in conn.execute("SELECT card_id, status FROM banlist")}
    old_name = status.meta_get(conn, "banlist_list_name")
    names = {r[0]: r[1] for r in conn.execute("SELECT card_id, name FROM cards")}
    changes = []
    if old:                                   # the very first list is not "news"
        for card_id in sorted(set(old) | set(new)):
            before, after = old.get(card_id), new.get(card_id)
            if before != after:
                changes.append({"card_id": card_id, "name": names.get(card_id), "old": before, "new": after})
    with db.tx(conn):
        conn.execute("DELETE FROM banlist")
        conn.executemany("INSERT INTO banlist (card_id, status, list_name) VALUES (?,?,?)",
                         [(card_id, state, list_name) for card_id, state in new.items()])
        conn.execute("UPDATE cards SET ban_tcg = (SELECT status FROM banlist b WHERE b.card_id = cards.card_id)")
        status.meta_set(conn, "banlist_list_name", list_name or "")
        if changes:
            status.meta_set(conn, "banlist_last_changes", json.dumps({
                "list_name": list_name, "previous_list": old_name, "at": db.now_iso(), "changes": changes}))
    tally = {"Forbidden": 0, "Limited": 0, "Semi-Limited": 0}
    for state in new.values():
        tally[state] += 1
    return {"changed": bool(changes) or not old, "list_name": list_name, "cards": len(new), "changes": changes,
            "forbidden": tally["Forbidden"], "limited": tally["Limited"], "semi_limited": tally["Semi-Limited"]}


def last_changes(conn) -> dict:
    """The newest change of the banlist: {"list_name", "previous_list", "at", "changes": [{"card_id",
    "name", "old", "new"}]}. old / new are 'Forbidden', 'Limited', 'Semi-Limited' or None (= 3 copies).
    Before any change was seen: {"list_name": current or None, "previous_list": None, "at": None,
    "changes": []}."""
    raw = status.meta_get(conn, "banlist_last_changes")
    if raw:
        try:
            data = json.loads(raw)
            if isinstance(data, dict) and isinstance(data.get("changes"), list):
                return data
        except ValueError:
            pass
    return {"list_name": status.meta_get(conn, "banlist_list_name") or None, "previous_list": None,
            "at": None, "changes": []}
