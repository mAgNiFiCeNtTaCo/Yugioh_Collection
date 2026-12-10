"""source_status: when each source last worked, and what went wrong last. Stdlib only.

A failed run never clears data: it only writes last_try and last_error. last_ok and detail stay from the
last good run, so the app keeps showing the last good numbers and can say how old they are.
"""
from __future__ import annotations

import json

from .. import db

# source -> (plain name, hours after which the last good run counts as stale)
SOURCES = {
    "ygoprodeck": ("Card list (YGOPRODeck)", 72),
    "tcgcsv": ("TCGplayer prices (via TCGCSV)", 72),
    "fx": ("Exchange rates (ECB via Frankfurter)", 120),
    "banlist": ("Banlist (EDOPro list file)", 120),
    "images": ("Card pictures (YGOPRODeck)", None),
    "pricecharting": ("PriceCharting", 72),
    "whatnot_own": ("Your Whatnot sales", None),
    "seller_csv": ("Your TCGplayer seller export", None),
    "yamlyugi": ("Japanese and Asian-English set numbers (YAML Yugi)", None),
}


def tried(conn, source) -> None:
    conn.execute("INSERT INTO source_status (source, last_try) VALUES (?, ?) "
                 "ON CONFLICT(source) DO UPDATE SET last_try = excluded.last_try", (source, db.now_iso()))


def ok(conn, source, detail=None) -> None:
    """A good run: last_ok and last_try move, the error is cleared. detail=None keeps the old detail."""
    now = db.now_iso()
    conn.execute("INSERT INTO source_status (source, last_ok, last_try, last_error, detail) "
                 "VALUES (?, ?, ?, NULL, ?) ON CONFLICT(source) DO UPDATE SET last_ok = excluded.last_ok, "
                 "last_try = excluded.last_try, last_error = NULL, "
                 "detail = COALESCE(excluded.detail, source_status.detail)",
                 (source, now, now, json.dumps(detail) if detail is not None else None))


def failed(conn, source, message) -> None:
    """A failed run: only last_try and last_error change."""
    conn.execute("INSERT INTO source_status (source, last_try, last_error) VALUES (?, ?, ?) "
                 "ON CONFLICT(source) DO UPDATE SET last_try = excluded.last_try, "
                 "last_error = excluded.last_error", (source, db.now_iso(), str(message)[:500]))


def get(conn, source) -> dict | None:
    row = conn.execute("SELECT * FROM source_status WHERE source = ?", (source,)).fetchone()
    if row is None:
        return None
    out = dict(row)
    try:
        out["detail"] = json.loads(out["detail"]) if out["detail"] else None
    except ValueError:
        out["detail"] = None
    return out


def hours_since(iso) -> float | None:
    from datetime import datetime, timezone
    if not iso:
        return None
    try:
        then = datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return (datetime.now(timezone.utc) - then).total_seconds() / 3600.0


def meta_get(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row is not None else default


def meta_set(conn, key, value) -> None:
    conn.execute("INSERT INTO meta (key, value) VALUES (?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, str(value)))
