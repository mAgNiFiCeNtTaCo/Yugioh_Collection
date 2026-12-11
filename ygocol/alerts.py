"""Alerts: a card (or any owned card) moved by N% over D days, up or down; a banlist change hit an owned
card. check(conn) writes alert_events, at most once per alert per card per LOCAL day (the day prices use),
and one line per exact card: several rows of the same printing, edition and condition give one line.
Stdlib only.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from . import db
from . import valuation
from .estimate import CONDITION_NAMES, money

KINDS = ("pct_change", "banlist")


def _names(conn, item_ids) -> dict:
    out = {}
    ids = list(item_ids)
    for start in range(0, len(ids), 500):
        part = ids[start:start + 500]
        for r in conn.execute(
                "SELECT i.item_id, COALESCE(k.name, m.name) AS name,"
                " COALESCE(p.set_code, m.set_code) AS set_code, COALESCE(p.rarity, m.rarity) AS rarity"
                " FROM items i LEFT JOIN printings p ON p.printing_id = i.printing_id"
                " LEFT JOIN cards k ON k.card_id = p.card_id"
                " LEFT JOIN manual_cards m ON m.manual_id = i.manual_id"
                f" WHERE i.item_id IN ({','.join('?' * len(part))})", part):
            extra = ", ".join(x for x in (r["set_code"], r["rarity"]) if x)
            out[r["item_id"]] = (r["name"] or "A card") + (f" ({extra})" if extra else "")
    return out


def _local_day(stamp) -> str:
    """The local calendar day of a UTC time stamp ('2026-12-09T23:30:00Z'). Prices and values go by the
    local day (db.today), so "once a day" has to mean the same day."""
    try:
        when = datetime.strptime(str(stamp)[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return str(stamp)[:10]
    return when.astimezone().strftime("%Y-%m-%d")


def _fired(conn, alert_id, now) -> tuple:
    """(item ids, texts) of the events this alert already wrote on the local day of `now`."""
    day = _local_day(now)
    try:
        since = (datetime.strptime(now[:19], "%Y-%m-%dT%H:%M:%S") - timedelta(days=2)).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        since = ""
    ids, texts = set(), set()
    for r in conn.execute("SELECT item_id, at, text FROM alert_events WHERE alert_id = ? AND at >= ?",
                          (alert_id, since)):
        if _local_day(r["at"]) == day:
            ids.add(r["item_id"])
            texts.add(r["text"])
    return ids, texts


def _details(row) -> str:
    """', 1st Edition, Lightly Played' for an alert line: what makes two rows of one printing differ in
    price. Rows that share all of it give the same line, and the line is written once."""
    words = []
    if row["edition"] and row["edition"] != "Unknown":
        words.append("Limited Edition" if row["edition"] == "Limited" else row["edition"])
    if row["is_graded"]:
        words.append(" ".join(x for x in (row["grader"], row["grade"]) if x) or "graded")
    elif row["condition"] and row["condition"] != "NM":
        words.append(CONDITION_NAMES.get(row["condition"], row["condition"]))
    if row["language"] and row["language"] != "EN":
        words.append(row["language"])
    return (", " + ", ".join(words)) if words else ""


def _banlist_changes(conn):
    """What B2's banlist module says changed in the newest list ({"list_name", "changes": [...]}), or
    nothing when the module is not there."""
    try:
        from . import banlist
        return banlist.last_changes(conn)
    except Exception:
        return []


def _split_changes(answer):
    """(list name or None, [changes]) from B2's answer: a dict with "changes", or a plain list."""
    if isinstance(answer, dict):
        return answer.get("list_name"), list(answer.get("changes") or [])
    return None, list(answer or [])


def _read_change(change):
    """A change from B2 as (card_id, before, after). Takes a dict or a (card_id, before, after) row."""
    if isinstance(change, dict):
        def pick(*keys):
            for key in keys:
                if change.get(key) is not None:
                    return change[key]
        return (pick("card_id", "id"), pick("old", "old_status", "before", "was", "from"),
                pick("new", "new_status", "after", "status", "now", "to"))
    try:
        row = tuple(change)
    except TypeError:
        return None, None, None
    return (row + (None, None, None))[:3]


def check(conn, today=None, now=None, banlist_changes=None) -> int:
    """Look at every enabled alert and write the events that are due. Returns how many were written.
    today: the day prices are compared for. now: the UTC time stamped on the events."""
    today = today or db.today()
    now = now or db.now_iso()
    alerts = conn.execute("SELECT * FROM alerts WHERE enabled = 1 ORDER BY alert_id").fetchall()
    if not alerts:
        return 0
    events = []                                   # (alert_id, item_id, text)
    ban = None
    for alert in alerts:
        done, said = _fired(conn, alert["alert_id"], now)
        if alert["kind"] == "pct_change":
            pct, days = alert["pct"], alert["days"]
            if not pct or not days or pct <= 0 or days <= 0:
                continue
            then, _ = valuation.past_values(conn, today, days)
            if not then:
                continue
            sql = ("SELECT i.item_id, c.est_cents, i.edition, i.condition, i.language, i.is_graded, i.grader,"
                   " i.grade FROM items i JOIN item_current c ON c.item_id = i.item_id"
                   " WHERE i.status = 'owned' AND c.est_cents IS NOT NULL")
            args = []
            if alert["item_id"] is not None:
                sql += " AND i.item_id = ?"
                args.append(alert["item_id"])
            hits = []
            for r in conn.execute(sql, args):
                before = then.get(r["item_id"])
                if not before or before <= 0 or r["item_id"] in done:
                    continue
                move = (r["est_cents"] - before) * 100.0 / before
                if abs(move) >= pct:
                    hits.append((r["item_id"], before, r["est_cents"], move, _details(r)))
            names = _names(conn, [h[0] for h in hits])
            for item_id, before, after, move, details in hits:
                way = "up" if move > 0 else "down"
                day_word = "day" if days == 1 else "days"
                text = (f"{names.get(item_id, 'A card')}{details} is {way} {abs(move):.1f}% in {days} "
                        f"{day_word}: {money(before)} to {money(after)} per copy.")
                if text in said:                  # another row of the same exact card already said it
                    continue
                said.add(text)
                events.append((alert["alert_id"], item_id, text))
        elif alert["kind"] == "banlist":
            if ban is None:
                ban = _split_changes(banlist_changes if banlist_changes is not None
                                     else _banlist_changes(conn))
            list_name, changes = ban
            which = f" ({list_name})" if list_name else ""
            for change in changes:
                card_id, before, after = _read_change(change)
                if card_id is None:
                    continue
                sql = ("SELECT i.item_id FROM items i LEFT JOIN printings p ON p.printing_id = i.printing_id"
                       " LEFT JOIN manual_cards m ON m.manual_id = i.manual_id"
                       " WHERE i.status = 'owned' AND COALESCE(p.card_id, m.card_id) = ?")
                args = [card_id]
                if alert["item_id"] is not None:
                    sql += " AND i.item_id = ?"
                    args.append(alert["item_id"])
                ids = [r["item_id"] for r in conn.execute(sql, args) if r["item_id"] not in done]
                names = _names(conn, ids)
                for item_id in ids:
                    text = (f"Banlist change{which} for a card you own: {names.get(item_id, 'A card')} went "
                            f"from {before or 'not on the list'} to {after or 'not on the list'}.")
                    # the same change stays in B2's answer until the next list: tell the owner once
                    if text in said or conn.execute(
                            "SELECT 1 FROM alert_events WHERE alert_id = ? AND text = ?",
                            (alert["alert_id"], text)).fetchone():
                        continue
                    said.add(text)
                    events.append((alert["alert_id"], item_id, text))
                    done.add(item_id)
    if events:
        with valuation._Tx(conn):
            conn.executemany("INSERT INTO alert_events (alert_id, item_id, at, text, seen)"
                             " VALUES (?,?,?,?,0)", [(a, i, now, t) for a, i, t in events])
        try:
            from . import notify
            notify.soon()                         # pop-up, phone, Discord: only in the running app
        except Exception:                         # noqa: BLE001 - telling must never stop the check
            pass
    return len(events)
