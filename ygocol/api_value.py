"""The Value routes (CONTRACT.md section 6, "Value"): one item's estimate, typed-in prices, collection
value, movers, sold history and alerts. Stdlib only; works with or without the other modules.
"""
from __future__ import annotations

import re
import secrets
import sys
from datetime import date

from . import alerts, db, fx, valuation
from . import estimate as est

EDITIONS = ("1st Edition", "Unlimited", "Limited")
LANGUAGES = ("EN", "JP", "AE", "FR", "DE", "IT", "PT", "SP", "KR")
CONDITIONS = ("NM", "LP", "MP", "HP", "DMG")
GRADERS = ("PSA", "BGS", "CGC", "SGC", "Other")


class _LocalApiError(Exception):
    """Stands in for server.ApiError when the server module is not loaded (tests, B1 not there yet)."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def _refuse(status, message):
    server = sys.modules.get("ygocol.server")
    raise getattr(server, "ApiError", _LocalApiError)(status, message)


def _id(text, what):
    try:
        number = int(text)
    except (TypeError, ValueError):
        _refuse(404, f"That {what} was not found.")
    return number


def _whole(body, key, what, low, high, default=None):
    value = body.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        _refuse(400, f"{what} must be a whole number from {low} to {high}.")
    return value


def _choice(body, key, allowed, what):
    value = body.get(key)
    if value is None or value == "":
        return None
    for option in allowed:
        if str(value).strip().lower() == option.lower():
            return option
    _refuse(400, f"{what} must be one of: {', '.join(allowed)}.")


def _body(ctx):
    if not isinstance(ctx.json, dict):
        _refuse(400, "The request was not understood. Reload the page and try again.")
    return ctx.json


# ------------------------------------------------------------------------------------------------ prices

def get_item_estimate(ctx):
    result = valuation.estimate_item(ctx.conn, _id(ctx.params.get("item_id"), "card"))
    if result is None:
        _refuse(404, "That card was not found.")
    return result


def get_price_history(ctx):
    """GET /api/prices/history?item_id=&days=365: the TCGplayer price line of one item's product and edition."""
    raw_days = ctx.query.get("days") or "365"
    raw_days = str(raw_days)
    if not (raw_days.isascii() and raw_days.isdigit() and len(raw_days) <= 12):
        _refuse(400, "days must be a whole number, for example 365.")
    result = valuation.price_history(ctx.conn, _id(ctx.query.get("item_id"), "card"), int(raw_days))
    if result is None:
        _refuse(404, "That card was not found.")
    return result


def usd_rate(conn, currency, day):
    """(USD per 1 unit of the currency, the rate's own date) from fx_rates, newest rate on or before the
    day (else the oldest one after it). None when no rate is stored."""
    def find(base, quote):
        row = conn.execute("SELECT rate, day FROM fx_rates WHERE base = ? AND quote = ? AND day <= ?"
                           " ORDER BY day DESC LIMIT 1", (base, quote, day)).fetchone()
        return row or conn.execute("SELECT rate, day FROM fx_rates WHERE base = ? AND quote = ?"
                                   " ORDER BY day LIMIT 1", (base, quote)).fetchone()
    row = find(currency, "USD")
    if row and row["rate"] > 0:
        return row["rate"], row["day"]
    row = find("USD", currency)
    if row and row["rate"] > 0:
        return 1.0 / row["rate"], row["day"]
    if currency != "EUR":                         # both quoted against the euro (ECB style)
        usd, other = find("EUR", "USD"), find("EUR", currency)
        if usd and other and other["rate"] > 0:
            return usd["rate"] / other["rate"], min(usd["day"], other["day"])
    return None


def _affected(conn, printing_id, manual_id):
    if printing_id is not None:
        rows = conn.execute("SELECT item_id FROM items WHERE printing_id = ? AND status = 'owned'",
                            (printing_id,))
    else:
        rows = conn.execute("SELECT item_id FROM items WHERE manual_id = ? AND status = 'owned'",
                            (manual_id,))
    return [r["item_id"] for r in rows]


def post_manual_price(ctx):
    body = _body(ctx)
    conn = ctx.conn
    printing_id, manual_id = body.get("printing_id"), body.get("manual_id")
    if (printing_id is None) == (manual_id is None):
        _refuse(400, "Say which card the price is for: one printing or one manual card.")
    if printing_id is not None:
        if isinstance(printing_id, bool) or not isinstance(printing_id, int) or not conn.execute(
                "SELECT 1 FROM printings WHERE printing_id = ?", (printing_id,)).fetchone():
            _refuse(404, "That printing was not found.")
    elif isinstance(manual_id, bool) or not isinstance(manual_id, int) or not conn.execute(
            "SELECT 1 FROM manual_cards WHERE manual_id = ?", (manual_id,)).fetchone():
        _refuse(404, "That manual card was not found.")
    amount = body.get("amount_cents")
    if isinstance(amount, bool) or not isinstance(amount, int) or not 1 <= amount <= 10 ** 11:
        _refuse(400, "The price must be more than 0, in whole cents.")
    kind = body.get("kind") or "sold"
    if kind not in ("sold", "asking"):
        _refuse(400, "The price must be marked as sold or asking.")
    today = db.today()
    observed_on = body.get("observed_on") or today
    try:
        observed_on = date.fromisoformat(str(observed_on)).isoformat()
    except ValueError:
        _refuse(400, "The date must look like 2026-12-08.")
    if observed_on > today:
        _refuse(400, "The date cannot be in the future.")
    currency = str(body.get("currency") or "USD").strip().upper()
    if not re.fullmatch(r"[A-Z]{3}", currency):
        _refuse(400, "The currency must be a three-letter code such as USD or EUR.")
    edition = _choice(body, "edition", EDITIONS + ("Unknown",), "Edition")
    if edition == "Unknown":
        edition = None
    language = _choice(body, "language", LANGUAGES, "Language")
    condition = _choice(body, "condition", CONDITIONS, "Condition")
    grader = _choice(body, "grader", GRADERS, "Grader")
    grade = str(body.get("grade")).strip() if body.get("grade") not in (None, "") else None
    if grade and not grader:
        _refuse(400, "A grade needs a grader (PSA, BGS, CGC, SGC or Other).")
    if grader and not grade:
        _refuse(400, "A graded price needs the grade, for example 10 or 9.5.")
    if grade and len(grade) > 12:
        _refuse(400, "That grade is too long.")
    usd, rate, rate_day = amount, None, None
    if currency != "USD":
        found = usd_rate(conn, currency, observed_on)
        if found is None:
            _refuse(400, f"No exchange rate for {currency} is stored yet. Refresh prices first, or type "
                         "the amount in US dollars.")
        rate, rate_day = found
        usd = max(1, fx.convert_cents(amount, rate))          # decimal sum, no floating point
    # which version of the printing the price is for, when the owner picked one for the card it was typed on
    product_id, ext_key = body.get("tcg_product_id"), None
    if product_id is not None:
        if printing_id is None or isinstance(product_id, bool) or not isinstance(product_id, int) or not conn.execute(
                "SELECT 1 FROM tcg_products WHERE product_id = ? AND printing_id = ?",
                (product_id, printing_id)).fetchone():
            _refuse(400, "That version does not belong to this printing.")
        ext_key = "p%d|%s" % (product_id, secrets.token_hex(6))
    label = str(body.get("label") or "").strip()[:200] or None
    note = str(body.get("note") or "").strip()[:1000] or None
    if not label:
        label = est.default_label({"source": "manual", "kind": kind, "observed_on": observed_on})
    with valuation._Tx(conn):
        cur = conn.execute(
            "INSERT INTO price_obs (printing_id, manual_id, edition, language, condition, grader, grade,"
            " source, kind, amount_cents, currency, usd_cents, fx_rate, fx_date, observed_on, fetched_at,"
            " label, note, ext_key) VALUES (?,?,?,?,?,?,?,'manual',?,?,?,?,?,?,?,?,?,?,?)",
            (printing_id, manual_id, edition, language, condition, grader, grade, kind, amount, currency,
             usd, rate, rate_day, observed_on, db.now_iso(), label, note, ext_key))
        obs_id = cur.lastrowid
    revalued = valuation.revalue(conn, _affected(conn, printing_id, manual_id))
    out = dict(conn.execute("SELECT * FROM price_obs WHERE obs_id = ?", (obs_id,)).fetchone())
    out["revalued"] = revalued
    return out


def delete_manual_price(ctx):
    conn = ctx.conn
    obs_id = _id(ctx.params.get("obs_id"), "price")
    row = conn.execute("SELECT * FROM price_obs WHERE obs_id = ?", (obs_id,)).fetchone()
    if row is None:
        _refuse(404, "That price was not found.")
    if row["source"] != "manual":
        _refuse(400, "Only a price you typed in can be removed here.")
    with valuation._Tx(conn):
        conn.execute("DELETE FROM price_obs WHERE obs_id = ?", (obs_id,))
    revalued = valuation.revalue(conn, _affected(conn, row["printing_id"], row["manual_id"]))
    return {"deleted": obs_id, "revalued": revalued}


# ------------------------------------------------------------------------------------------------- value

def _list_id(ctx):
    text = ctx.query.get("list_id")
    if text in (None, ""):
        return None
    try:
        return int(text)
    except ValueError:
        _refuse(400, "That list was not found.")


def _number(ctx, key, default, low, high):
    text = ctx.query.get(key)
    if text in (None, ""):
        return default
    try:
        number = int(text)
    except ValueError:
        _refuse(400, f"{key} must be a whole number.")
    return max(low, min(high, number))


def get_summary(ctx):
    return valuation.summary(ctx.conn, _list_id(ctx))


def get_history(ctx):
    return valuation.history(ctx.conn, _list_id(ctx), _number(ctx, "days", 90, 1, 3650))


def get_movers(ctx):
    kind = ctx.query.get("kind") or "gainers"
    if kind not in ("gainers", "losers", "top"):
        _refuse(400, "kind must be gainers, losers or top.")
    by = ctx.query.get("by") or "pct"
    if by not in ("pct", "cents"):
        _refuse(400, "by must be pct or cents.")
    return valuation.movers(ctx.conn, kind, _number(ctx, "days", 7, 1, 3650),
                            _number(ctx, "limit", 10, 1, 200), _list_id(ctx), by)


def get_sold(ctx):
    year = ctx.query.get("year")
    if year not in (None, "") and not re.fullmatch(r"\d{4}", year):
        _refuse(400, "The year must look like 2026.")
    return valuation.sold(ctx.conn, year, _number(ctx, "page", 1, 1, 10 ** 6),
                          _number(ctx, "page_size", 60, 1, 200))


# ------------------------------------------------------------------------------------------------ alerts

def _alert_view(conn, row):
    view = dict(row)
    view["enabled"] = bool(view["enabled"])
    view["card"] = alerts._names(conn, [row["item_id"]]).get(row["item_id"]) if row["item_id"] else None
    return view


def _check_item(conn, item_id):
    if item_id is None:
        return None
    if isinstance(item_id, bool) or not isinstance(item_id, int) or not conn.execute(
            "SELECT 1 FROM items WHERE item_id = ? AND status = 'owned'", (item_id,)).fetchone():
        _refuse(404, "That card was not found in your collection.")
    return item_id


def get_alerts(ctx):
    rows = ctx.conn.execute("SELECT * FROM alerts ORDER BY alert_id").fetchall()
    return {"alerts": [_alert_view(ctx.conn, r) for r in rows]}


def post_alert(ctx):
    body = _body(ctx)
    conn = ctx.conn
    kind = body.get("kind")
    if kind not in alerts.KINDS:
        _refuse(400, "An alert is either a price change (pct_change) or a banlist change (banlist).")
    item_id = _check_item(conn, body.get("item_id"))
    pct = days = None
    if kind == "pct_change":
        pct = _whole(body, "pct", "The percent", 1, 1000)
        days = _whole(body, "days", "The number of days", 1, 365)
    enabled = 0 if body.get("enabled") is False else 1
    with valuation._Tx(conn):
        cur = conn.execute("INSERT INTO alerts (kind, item_id, pct, days, enabled, created_at)"
                           " VALUES (?,?,?,?,?,?)", (kind, item_id, pct, days, enabled, db.now_iso()))
    row = conn.execute("SELECT * FROM alerts WHERE alert_id = ?", (cur.lastrowid,)).fetchone()
    return _alert_view(conn, row)


def patch_alert(ctx):
    body = _body(ctx)
    conn = ctx.conn
    alert_id = _id(ctx.params.get("alert_id"), "alert")
    row = conn.execute("SELECT * FROM alerts WHERE alert_id = ?", (alert_id,)).fetchone()
    if row is None:
        _refuse(404, "That alert was not found.")
    unknown = sorted(set(body) - {"pct", "days", "enabled", "item_id"})
    if unknown:
        _refuse(400, f"These cannot be changed on an alert: {', '.join(unknown)}.")
    sets, args = [], []
    if "pct" in body and row["kind"] == "pct_change":
        sets.append("pct = ?")
        args.append(_whole(body, "pct", "The percent", 1, 1000))
    if "days" in body and row["kind"] == "pct_change":
        sets.append("days = ?")
        args.append(_whole(body, "days", "The number of days", 1, 365))
    if "enabled" in body:
        if not isinstance(body["enabled"], bool):
            _refuse(400, "enabled must be true or false.")
        sets.append("enabled = ?")
        args.append(1 if body["enabled"] else 0)
    if "item_id" in body:
        sets.append("item_id = ?")
        args.append(_check_item(conn, body["item_id"]))
    if sets:
        with valuation._Tx(conn):
            conn.execute(f"UPDATE alerts SET {', '.join(sets)} WHERE alert_id = ?", args + [alert_id])
    return _alert_view(conn, conn.execute("SELECT * FROM alerts WHERE alert_id = ?", (alert_id,)).fetchone())


def delete_alert(ctx):
    conn = ctx.conn
    alert_id = _id(ctx.params.get("alert_id"), "alert")
    if not conn.execute("SELECT 1 FROM alerts WHERE alert_id = ?", (alert_id,)).fetchone():
        _refuse(404, "That alert was not found.")
    with valuation._Tx(conn):
        conn.execute("DELETE FROM alerts WHERE alert_id = ?", (alert_id,))
    return {"deleted": alert_id}


def get_events(ctx):
    conn = ctx.conn
    unseen_only = ctx.query.get("unseen") in ("1", "true")
    limit = _number(ctx, "limit", 100, 1, 500)
    sql = "SELECT * FROM alert_events"
    if unseen_only:
        sql += " WHERE seen = 0"
    rows = conn.execute(sql + " ORDER BY event_id DESC LIMIT ?", (limit,)).fetchall()
    events = []
    for r in rows:
        event = dict(r)
        event["seen"] = bool(event["seen"])
        events.append(event)
    unseen = conn.execute("SELECT COUNT(*) FROM alert_events WHERE seen = 0").fetchone()[0]
    return {"events": events, "unseen": unseen}


def post_events_seen(ctx):
    conn = ctx.conn
    body = ctx.json if isinstance(ctx.json, dict) else {}
    ids = body.get("event_ids")
    with valuation._Tx(conn):
        if ids is None:
            cur = conn.execute("UPDATE alert_events SET seen = 1 WHERE seen = 0")
            marked = cur.rowcount
        else:
            if not isinstance(ids, list) or any(isinstance(i, bool) or not isinstance(i, int) for i in ids):
                _refuse(400, "event_ids must be a list of event numbers.")
            marked = 0
            for start in range(0, len(ids), 500):
                part = ids[start:start + 500]
                cur = conn.execute("UPDATE alert_events SET seen = 1 WHERE seen = 0 AND event_id IN"
                                   f" ({','.join('?' * len(part))})", part)
                marked += cur.rowcount
    return {"marked": marked}


# ---- where alerts are sent (ygocol/notify.py). The Discord address and phone sign-ups are never sent back.
def _secrets_trouble():
    _refuse(500, "The secrets file in the data folder cannot be read or written.")


def get_notify(ctx):
    from . import notify
    return notify.status(ctx.conn)


def put_notify_discord(ctx):
    from . import notify
    body = ctx.json if isinstance(ctx.json, dict) else {}
    try:
        notify.set_discord(body.get("url"))
    except notify.NotifyError as exc:
        _refuse(400, str(exc))
    except (OSError, ValueError):
        _secrets_trouble()
    return notify.status(ctx.conn)


def delete_notify_discord(ctx):
    from . import notify
    try:
        notify.drop_discord()
    except (OSError, ValueError):
        _secrets_trouble()
    return notify.status(ctx.conn)


def delete_notify_phones(ctx):
    from . import notify
    notify.drop_phones()
    return notify.status(ctx.conn)


def post_notify_test(ctx):
    from . import notify
    results = notify.send_test(ctx.conn)
    return {"results": results, "status": notify.status(ctx.conn)}


ROUTES = [
    ("GET", "/api/notify", get_notify),
    ("PUT", "/api/notify/discord", put_notify_discord),
    ("DELETE", "/api/notify/discord", delete_notify_discord),
    ("DELETE", "/api/notify/phones", delete_notify_phones),
    ("POST", "/api/notify/test", post_notify_test),
    ("GET", "/api/prices/item/{item_id}", get_item_estimate),
    ("GET", "/api/prices/history", get_price_history),
    ("POST", "/api/prices/manual", post_manual_price),
    ("DELETE", "/api/prices/manual/{obs_id}", delete_manual_price),
    ("GET", "/api/value/summary", get_summary),
    ("GET", "/api/value/history", get_history),
    ("GET", "/api/value/movers", get_movers),
    ("GET", "/api/value/sold", get_sold),
    ("GET", "/api/alerts/events", get_events),
    ("POST", "/api/alerts/events/seen", post_events_seen),
    ("GET", "/api/alerts", get_alerts),
    ("POST", "/api/alerts", post_alert),
    ("PATCH", "/api/alerts/{alert_id}", patch_alert),
    ("DELETE", "/api/alerts/{alert_id}", delete_alert),
]
