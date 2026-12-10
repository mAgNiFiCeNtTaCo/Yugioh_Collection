"""Routes for prices, jobs and the extra sources (CONTRACT.md section 6, "Prices and jobs"). Stdlib only.

Every route that needs the web only starts a background job and answers with its id: no download ever runs
inside a page request.
"""
from __future__ import annotations

import json

from . import db, jobs, net
from .sources import pricecharting, seller_csv, status, whatnot_sales, yamlyugi


class _LocalApiError(Exception):
    """Used only when the server module is not there (tests of this file alone)."""

    def __init__(self, status_code, message):
        super().__init__(message)
        self.status = status_code
        self.message = message


def _error(status_code, message):
    try:
        from .server import ApiError
    except Exception:
        ApiError = _LocalApiError
    return ApiError(status_code, message)


def _flag(ctx, name, default):
    value = str((ctx.query or {}).get(name, "")).strip().lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    return default


def _body(ctx) -> dict:
    return ctx.json if isinstance(ctx.json, dict) else {}


# ---------------------------------------------------------------------------------------------- jobs

def post_prices_refresh(ctx):
    scope = _body(ctx).get("scope", "all")
    if scope not in ("all", "owned"):
        raise _error(400, "Say which prices to refresh: all of them (all) or only the cards you own (owned).")
    jobs.ensure_scheduler()
    return {"job_id": jobs.submit("refresh", jobs.refresh, scope)}


def post_catalog_refresh(ctx):
    jobs.ensure_scheduler()
    return {"job_id": jobs.submit("catalog", jobs.catalog_refresh)}


def get_jobs(ctx):
    jobs.ensure_scheduler()
    return {"jobs": jobs.all()}


def get_job(ctx):
    job = jobs.get(ctx.params.get("job_id"))
    if job is None:
        raise _error(404, "That job is not known any more (jobs are forgotten when the app restarts).")
    return job


# ---------------------------------------------------------------------------------------------- status

def _sentence(source, row, stale) -> str:
    name = status.SOURCES.get(source, (source, None))[0]
    if row is None or (not row["last_ok"] and not row["last_error"]):
        return "%s: not fetched yet." % name
    good = (row["last_ok"] or "")[:10]
    detail = row.get("detail") or {}
    if source == "tcgcsv" and detail.get("price_day"):
        text = "%s: prices of %s" % (name, detail["price_day"])
        text += " (checked %s)." % good if good else "."
    elif good:
        text = "%s: last updated %s." % (name, good)
    else:
        text = "%s: never fetched." % name
    if row["last_error"]:
        text += " The last try failed: %s" % row["last_error"]
        if good:
            text += " The data of %s is still in use." % good
    elif stale:
        text += " That is older than it should be."
    return text


def source_rows(conn) -> list:
    out = []
    for source, (name, stale_hours) in status.SOURCES.items():
        row = status.get(conn, source)
        if source == "pricecharting" and not pricecharting.has_key():
            out.append({"source": source, "name": name, "enabled": False, "last_ok": None, "last_try": None,
                        "last_error": None, "stale": False,
                        "sentence": "%s: off (no key stored)." % name, "detail": None})
            continue
        age = status.hours_since(row["last_ok"]) if row else None
        stale = bool(stale_hours is not None and row is not None
                     and (age is None or age > stale_hours or bool(row["last_error"]) and age > 24))
        out.append({"source": source, "name": name, "enabled": True,
                    "last_ok": row["last_ok"] if row else None, "last_try": row["last_try"] if row else None,
                    "last_error": row["last_error"] if row else None, "stale": stale,
                    "sentence": _sentence(source, row, stale),
                    "detail": _short_detail(source, row["detail"] if row else None)})
    return out


def _short_detail(source, detail):
    """The numbers worth showing; the long per-set table stays in the database."""
    if not isinstance(detail, dict):
        return None
    if source == "tcgcsv":
        keep = ("last_updated", "price_day", "groups", "single_card_products", "joined", "unjoined",
                "printings_added", "printings_with_editions", "price_rows_total", "sets", "sets_joined_100pct")
        return {k: detail.get(k) for k in keep if k in detail}
    if source == "ygoprodeck":
        keep = ("version", "last_update", "cards", "artworks", "sets", "printings")
        return {k: detail.get(k) for k in keep if k in detail}
    return detail


def get_prices_status(ctx):
    jobs.ensure_scheduler()
    return {"sources": source_rows(ctx.conn),
            "last_refresh_at": status.meta_get(ctx.conn, "last_refresh_at"),
            "refresh_due": jobs.refresh_due(ctx.conn)}


# ---------------------------------------------------------------------------------------------- sources

def post_seller_csv(ctx):
    body = ctx.body or b""
    if not body.strip():
        raise _error(400, "Choose the CSV file you exported from your TCGplayer seller page.")
    if len(body) > 30 * 1024 * 1024:
        raise _error(413, "That file is too big to be a pricing export.")
    result = seller_csv.run(ctx.conn, body, dry_run=_flag(ctx, "dry_run", True))
    if not result["ok"]:
        raise _error(400, result["message"] + (
            " Columns not recognised: %s." % ", ".join(result["unknown_headers"][:12])
            if result["unknown_headers"] else ""))
    return result


def _whatnot_on(ctx) -> None:
    on = False
    try:
        from . import settings
        on = bool(settings.get_value(ctx.conn, "whatnot_sales_enabled"))
    except Exception:
        row = ctx.conn.execute("SELECT value FROM settings WHERE key = 'whatnot_sales_enabled'").fetchone()
        try:
            on = bool(json.loads(row[0])) if row else False
        except ValueError:
            on = False
    if not on:
        raise _error(403, "Reading your Whatnot sales is switched off. Turn on 'Use my Whatnot sales' in "
                          "the settings first.")


def post_whatnot_sales(ctx):
    _whatnot_on(ctx)
    try:
        return whatnot_sales.candidates(ctx.conn)         # always a preview: storing needs /confirm
    except whatnot_sales.SourceError as e:
        raise _error(409, str(e))


def post_whatnot_confirm(ctx):
    _whatnot_on(ctx)
    try:
        return whatnot_sales.confirm(ctx.conn, _body(ctx).get("rows"))
    except whatnot_sales.SourceError as e:
        raise _error(400, str(e))


def get_pricecharting(ctx):
    return {"enabled": pricecharting.has_key()}


def post_pricecharting_key(ctx):
    key = _body(ctx).get("key")
    if key in (None, ""):
        return delete_pricecharting_key(ctx)
    try:
        pricecharting.set_key(key)
    except ValueError as e:
        raise _error(400, str(e))
    return {"enabled": True}                              # the key is never sent back


def delete_pricecharting_key(ctx):
    purged = pricecharting.remove_key(ctx.conn)
    return {"enabled": False, "purged": purged,
            "message": "The key is gone and every PriceCharting price was deleted (%d)." % purged}


def post_ocg_lookup(ctx):
    card_id = _body(ctx).get("card_id")
    if isinstance(card_id, bool) or not isinstance(card_id, (int, str)) or not str(card_id).strip().isdigit():
        raise _error(400, "Pick a card first.")
    try:
        return yamlyugi.lookup(ctx.conn, int(card_id))
    except net.Blocked as e:
        raise _error(503, str(e))
    except net.NetError as e:
        raise _error(404 if e.status == 404 else 502, str(e))


ROUTES = [
    ("POST", "/api/prices/refresh", post_prices_refresh),
    ("GET", "/api/prices/status", get_prices_status),
    ("GET", "/api/jobs", get_jobs),
    ("GET", "/api/jobs/{job_id}", get_job),
    ("POST", "/api/catalog/refresh", post_catalog_refresh),
    ("POST", "/api/catalog/ocg-lookup", post_ocg_lookup),
    ("POST", "/api/sources/seller-csv", post_seller_csv),
    ("POST", "/api/sources/whatnot-sales", post_whatnot_sales),
    ("POST", "/api/sources/whatnot-sales/confirm", post_whatnot_confirm),
    ("GET", "/api/sources/pricecharting", get_pricecharting),
    ("POST", "/api/sources/pricecharting/key", post_pricecharting_key),
    ("DELETE", "/api/sources/pricecharting/key", delete_pricecharting_key),
]
