"""The route that tells the PC page which card art to put in its backgrounds (brief F8). See artback.py.

    GET /api/art/backdrop?count=N  ->  {"on": true|false, "from": "collection"|"catalogue"|"none",
                                        "images": [image_id, ...], "widths": [160, 320]}

PC page only: a phone gets 404 (its data goes over Tailscale and its battery is small). The pictures
themselves come from /img/art/<image_id>-<width>.jpg (server.py).
"""
from __future__ import annotations

from . import artback
from .server import ApiError


def backdrop(ctx):
    if getattr(ctx, "via", "pc") != "pc":
        raise ApiError(404, "Not found")
    out = artback.pick(ctx.conn, ctx.query.get("count"))
    out["widths"] = list(artback.WIDTHS)
    return out


ROUTES = [
    ("GET", "/api/art/backdrop", backdrop),
]
