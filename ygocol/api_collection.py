"""Routes for the owner's collection (CONTRACT.md section 6, Collection). The rules live in collection.py."""
from __future__ import annotations

from . import collection, paths, settings, tcgphoto
from .server import ApiError, need_object

NO_PHOTO = "This card has no photo of yours to use. Pick one of the pictures instead."
NO_PRINTING_PHOTO = "This printing has no photo from TCGplayer to show. Pick one of the other pictures."
PHOTOS_OFF = ("TCGplayer's photos are switched off in Settings. Switch them on first, or pick one of the other "
              "pictures.")
ONE_PICTURE = "Pick one picture: one of the card's pictures, your own photo, or the photo of this printing."


def _id(ctx, name) -> int:
    text = ctx.params.get(name, "")
    if not text.isascii() or not text.isdigit() or len(text) > 12:
        raise ApiError(404, "Not found")
    return int(text)


def _ask(fn, *args, **kw) -> None:
    """Queue printing photos. Never stops the request it rides on."""
    try:
        fn(*args, **kw)
    except Exception:                                                   # noqa: BLE001
        pass


def items_list(ctx):
    # the first time the collection is opened after the start: the photos of the cards the owner owns
    _ask(tcgphoto.want_owned, ctx.conn)
    return collection.list_items(ctx.conn, ctx.query)


def item_get(ctx):
    view = collection.get_item(ctx.conn, _id(ctx, "item_id"))
    _ask(tcgphoto.want, ctx.conn, [view.get("price_product_id")], front=True)     # the owner is looking at it
    view.update(_asian(ctx, view, fetch=False))
    return view


def _asian(ctx, view, *, fetch) -> dict:
    """The exact Japanese / Asian-English set code for the look-up buttons (sources/yamlyugi.py). Never stops
    the card page: a problem gives state failed."""
    from .sources import yamlyugi
    try:
        return yamlyugi.asian_code(ctx.conn, view, fetch=fetch)
    except Exception:                                                   # noqa: BLE001
        return {"asian_code": None, "asian_code_state": "failed", "asian_code_options": [],
                "asian_code_note": "The set code could not be checked just now, so the buttons use a guess from "
                                   "the English code."}


def item_asian_code(ctx):
    """GET /api/items/{id}/asian-code: the card page asks for it when it opens a Japanese or Asian-English card.
    Asks YAML Yugi once when its file for the card is not saved yet (kept 30 days). {} for other languages."""
    view = collection.get_item(ctx.conn, _id(ctx, "item_id"))
    return _asian(ctx, view, fetch=True)


def _yes_no(data, key):
    value = data.pop(key, None)
    if value not in (None, False, True):
        raise ApiError(400, "%s must be yes or no." % key)
    return bool(value)


def _printing_pick(ctx, printing_id, product_pick) -> None:
    """"Photo of this printing" was chosen: refuse in plain words when there is none to show."""
    if not tcgphoto.switch_on(ctx.conn):
        raise ApiError(400, PHOTOS_OFF)
    product_id = tcgphoto.product_for(ctx.conn, printing_id, product_pick)
    if product_id is None or product_id in tcgphoto.missing(ctx.conn):
        raise ApiError(400, NO_PRINTING_PHOTO)


def _fields(ctx) -> dict:
    """The card details a page sent. The cut-out's file name is the app's own business: a page says
    "use_photo" and never names a file."""
    data = dict(need_object(ctx))
    for key in ("cutout", "picture_pick"):
        if key in data:
            raise ApiError(400, "The app does not know the detail called %s." % key)
    return data


def item_add(ctx):
    data = _fields(ctx)
    if data.pop("use_photo", None):
        raise ApiError(400, NO_PHOTO)
    if _yes_no(data, "use_printing_photo"):
        if data.get("image_id") is not None:
            raise ApiError(400, ONE_PICTURE)
        _printing_pick(ctx, data.get("printing_id"), data.get("tcg_product_id"))
        data["picture_pick"] = "tcg"
    elif data.get("image_id") is not None:
        data["picture_pick"] = "art"
    added = collection.add_item(ctx.conn, data)
    _ask(tcgphoto.want, ctx.conn, [added["item"].get("price_product_id")])
    return added


def item_change(ctx):
    """PATCH. The picture is the owner's own choice, one of three (CONTRACT.md section 12):
    - "image_id": n: one of the card's artworks;
    - "use_photo": true = "None of these: use my photo": the owner's own photo cut to the card (made now
      when it is not on disk any more); the artwork pick is cleared;
    - "use_printing_photo": true = "Photo of this printing": TCGplayer's photo of the exact printing. The
      row's artwork and photo stay as they are, so another choice later loses nothing."""
    item_id = _id(ctx, "item_id")
    data = _fields(ctx)
    use_photo = data.pop("use_photo", None)
    if use_photo not in (None, False, True):
        raise ApiError(400, "use_photo must be yes or no.")
    use_printing = _yes_no(data, "use_printing_photo")
    if use_printing:
        if use_photo or data.get("image_id") is not None:
            raise ApiError(400, ONE_PICTURE)
        row = ctx.conn.execute("SELECT printing_id, tcg_product_id FROM items WHERE item_id = ?",
                               (item_id,)).fetchone()
        if row is None:
            raise ApiError(404, "That card is not in the collection.")
        printing_id = data.get("printing_id", row["printing_id"])
        pick = data["tcg_product_id"] if "tcg_product_id" in data else (
            row["tcg_product_id"] if printing_id == row["printing_id"] else None)
        _printing_pick(ctx, printing_id, pick)
        data["picture_pick"] = "tcg"
    elif not use_photo and "image_id" in data:
        data["picture_pick"] = "art" if data["image_id"] is not None else None
    if use_photo:
        if data.get("image_id") is not None:
            raise ApiError(400, "Pick one of the pictures or your own photo, not both.")
        row = ctx.conn.execute("SELECT photo, cutout FROM items WHERE item_id = ?", (item_id,)).fetchone()
        if row is None:
            raise ApiError(404, "That card is not in the collection.")
        name = None
        if row["photo"] or row["cutout"]:
            from .scan import cutout
            name = cutout.ensure(ctx.conn, paths.photos_dir(), row["photo"], row["cutout"], item_id=item_id)
        if name is None:
            raise ApiError(400, NO_PHOTO)
        data["cutout"] = name
        data["image_id"] = None
        data["picture_pick"] = "photo"
    changed = collection.update_item(ctx.conn, item_id, data)
    _ask(tcgphoto.want, ctx.conn, [changed["item"].get("price_product_id")], front=True)
    return changed


def _whole(text):
    text = str(text or "")
    return int(text) if text.isascii() and text.isdigit() and len(text) <= 12 else None


def printing_photo(ctx):
    """GET /api/printing-photo?item_id=N, or ?printing_id=N[&product_id=N] (Review, before the card is in
    the collection). Answers {"product_id", "state", "url"}: state is ready (url is the kept photo on this
    server), getting (queued: the owner is looking at this card), none or off. A phone asks by printing."""
    item_id, printing_id = _whole(ctx.query.get("item_id")), _whole(ctx.query.get("printing_id"))
    if item_id is not None and ctx.via == "pc":
        product_id = tcgphoto.product_of_item(ctx.conn, item_id)
    elif printing_id is not None:
        given = ctx.query.get("product_id")
        product_id = tcgphoto.product_for(ctx.conn, printing_id, _whole(given) if given not in (None, "") else None)
    else:
        raise ApiError(400, "Say which card: item_id or printing_id.")
    return tcgphoto.info(ctx.conn, product_id)


def printing_photos_status(ctx):
    return tcgphoto.status(ctx.conn)


def item_delete(ctx):
    return collection.delete_item(ctx.conn, _id(ctx, "item_id"))


def item_restore(ctx):
    return collection.restore_item(ctx.conn, _id(ctx, "item_id"))


def item_sell(ctx):
    return collection.sell_item(ctx.conn, _id(ctx, "item_id"), need_object(ctx))


def items_move(ctx):
    data = need_object(ctx)
    if set(data) - {"item_ids", "list_id"} or "item_ids" not in data or "list_id" not in data:
        raise ApiError(400, "Send the cards to move and the list to move them to.")
    return collection.move_items(ctx.conn, data["item_ids"], data["list_id"])


def items_merge(ctx):
    data = need_object(ctx)
    if set(data) != {"item_ids"}:
        raise ApiError(400, "Send the rows to merge.")
    return collection.merge_items(ctx.conn, data["item_ids"])


def items_duplicates(ctx):
    return collection.duplicates(ctx.conn)


def undo(ctx):
    data = need_object(ctx)
    if set(data) - {"change_id"}:
        raise ApiError(400, "Send the change to undo, or nothing for the newest one.")
    return collection.undo(ctx.conn, data.get("change_id"))


def changes(ctx):
    return collection.changes(ctx.conn, ctx.query.get("item_id"), ctx.query.get("page") or 1,
                              ctx.query.get("page_size") or 50)


def lists_get(ctx):
    return collection.lists(ctx.conn)


def list_add(ctx):
    data = need_object(ctx)
    if set(data) != {"name"}:
        raise ApiError(400, "Give the list a name.")
    return collection.add_list(ctx.conn, data["name"])


def list_change(ctx):
    return collection.update_list(ctx.conn, _id(ctx, "list_id"), need_object(ctx))


def list_delete(ctx):
    return collection.delete_list(ctx.conn, _id(ctx, "list_id"))


def manual_add(ctx):
    return collection.add_manual_card(ctx.conn, need_object(ctx))


def manual_list(ctx):
    return collection.manual_cards(ctx.conn)


def manual_link(ctx):
    data = need_object(ctx)
    if set(data) != {"printing_id"}:
        raise ApiError(400, "Send the printing to link this card to.")
    return collection.link_manual_card(ctx.conn, _id(ctx, "manual_id"), data["printing_id"])


def manual_suggestions(ctx):
    return collection.manual_suggestions(ctx.conn)


def settings_get(ctx):
    return settings.get(ctx.conn)


def settings_put(ctx):
    return settings.update(ctx.conn, need_object(ctx))


ROUTES = [
    ("GET", "/api/items", items_list),
    ("POST", "/api/items", item_add),
    ("POST", "/api/items/move", items_move),
    ("POST", "/api/items/merge", items_merge),
    ("GET", "/api/items/duplicates", items_duplicates),
    ("GET", "/api/items/{item_id}", item_get),
    ("GET", "/api/items/{item_id}/asian-code", item_asian_code),
    ("PATCH", "/api/items/{item_id}", item_change),
    ("DELETE", "/api/items/{item_id}", item_delete),
    ("POST", "/api/items/{item_id}/restore", item_restore),
    ("POST", "/api/items/{item_id}/sell", item_sell),
    ("POST", "/api/undo", undo),
    ("GET", "/api/changes", changes),
    ("GET", "/api/lists", lists_get),
    ("POST", "/api/lists", list_add),
    ("PATCH", "/api/lists/{list_id}", list_change),
    ("DELETE", "/api/lists/{list_id}", list_delete),
    ("POST", "/api/manual-cards", manual_add),
    ("GET", "/api/manual-cards", manual_list),
    ("GET", "/api/manual-cards/suggestions", manual_suggestions),
    ("POST", "/api/manual-cards/{manual_id}/link", manual_link),
    ("GET", "/api/printing-photo", printing_photo),
    ("GET", "/api/printing-photos/status", printing_photos_status),
    ("GET", "/api/settings", settings_get),
    ("PUT", "/api/settings", settings_put),
]
