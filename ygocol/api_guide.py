"""The "How to use" page (guidepage.py), PC page only.

    GET /api/guide/page         ->  the guide as a web page
    GET /api/guide/img/<name>   ->  the owner's own screenshot of that name, else the made-up one
"""
from __future__ import annotations

from . import guidepage
from .server import ApiError, Raw


def _pc_only(ctx):
    if getattr(ctx, "via", "pc") != "pc":
        raise ApiError(404, "Not found")


def page(ctx):
    _pc_only(ctx)
    return Raw(200, guidepage.page().encode("utf-8"), "text/html; charset=utf-8", {"Cache-Control": "no-cache"})


def picture(ctx):
    _pc_only(ctx)
    full = guidepage.picture_file(ctx.params.get("name"))
    if full is None:
        raise ApiError(404, "That picture is not there.")
    return Raw(200, full.read_bytes(), "image/png", {"Cache-Control": "no-cache"})


ROUTES = [
    ("GET", "/api/guide/page", page),
    ("GET", "/api/guide/img/{name}", picture),
]
