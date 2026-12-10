"""Routes for the reference look-ups (CONTRACT.md section 6, Reference). The queries live in refdata.py."""
from __future__ import annotations

from . import refdata
from .server import ApiError


def _id(ctx, name) -> int:
    text = ctx.params.get(name, "")
    if not text.isascii() or not text.isdigit() or len(text) > 12:
        raise ApiError(404, "Not found")
    return int(text)


def search(ctx):
    return refdata.search(ctx.conn, ctx.query.get("q", ""), ctx.query.get("limit") or 20)


def card(ctx):
    found = refdata.card_detail(ctx.conn, _id(ctx, "card_id"))
    if found is None:
        raise ApiError(404, "That card is not in the card data.")
    return found


def printing(ctx):
    found = refdata.printing_view(ctx.conn, _id(ctx, "printing_id"))
    if found is None:
        raise ApiError(404, "That printing is not in the card data.")
    return found


def by_code(ctx):
    code = ctx.query.get("code", "").strip()
    if not code:
        raise ApiError(400, "Type a set code, for example RA01-EN008.")
    return {"code": code.upper(), "printings": refdata.by_code(ctx.conn, code)}


def sets_search(ctx):
    return refdata.sets_search(ctx.conn, ctx.query.get("q", ""), ctx.query.get("limit") or 8)


def set_printings(ctx):
    name = ctx.query.get("name", "").strip()
    if not name:
        raise ApiError(400, "Say which set, by its name.")
    return refdata.set_printings(ctx.conn, name)


def rarities(ctx):
    return {"rarities": refdata.rarities()}


def filters(ctx):
    return refdata.owned_filters(ctx.conn)


def status(ctx):
    return refdata.status(ctx.conn)


ROUTES = [
    ("GET", "/api/ref/search", search),
    ("GET", "/api/ref/card/{card_id}", card),
    ("GET", "/api/ref/printing/{printing_id}", printing),
    ("GET", "/api/ref/by-code", by_code),
    ("GET", "/api/ref/sets", sets_search),
    ("GET", "/api/ref/set", set_printings),
    ("GET", "/api/ref/rarities", rarities),
    ("GET", "/api/ref/filters", filters),
    ("GET", "/api/status", status),
]
