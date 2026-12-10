"""Routes for import, export and backups (CONTRACT.md section 6). Stdlib only.

    GET  /api/export.csv?format=full|insurance|tcgplayer|whatnot|store|ledger|sold&list_id=&status=
         (&preview=1 answers JSON instead: how many rows, which were left out and why, and notes)
    POST /api/import/csv?dry_run=1|0&add_duplicates=0|1&manual_unknown=0|1&list_id=   (raw CSV body)
    POST /api/import/ydk?dry_run=1|0&list_name=&picks=card:printing,...&add_duplicates=0|1   (raw .ydk body,
         or JSON {"ydk": text, "list_name", "picks": {card_id: printing_id}, "add_duplicates": bool})
    GET  /api/backups            POST /api/backups {"dest": optional folder}
    POST /api/backups/restore {"name"}        GET /api/backups/settings

A missing dry_run means a dry run: nothing is written unless the request says dry_run=0.
"""
from __future__ import annotations

from . import backup, csvio, ydk

try:
    from .server import ApiError, Raw
except ImportError:                      # keep the handlers usable without the server module
    class ApiError(Exception):
        def __init__(self, status, message):
            super().__init__(message)
            self.status, self.message = status, message

    class Raw:
        def __init__(self, status, body, content_type, headers=None):
            self.status, self.body, self.content_type, self.headers = status, body, content_type, headers or {}


def _flag(query, name, default=False) -> bool:
    value = str((query or {}).get(name, "")).strip().lower()
    if value == "":
        return default
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    raise ApiError(400, "%s must be 1 or 0." % name)


def _whole(query, name):
    value = str((query or {}).get(name, "")).strip()
    if not value:
        return None
    if not (value.isascii() and value.isdigit() and len(value) <= 12):
        raise ApiError(400, "%s must be a number." % name)
    return int(value)


def _refuse(exc):
    return ApiError(getattr(exc, "status", 400), str(exc))


def export_csv(ctx):
    backup.start_auto_backup()
    query = ctx.query or {}
    try:
        result = csvio.export(ctx.conn, query.get("format") or "full", query.get("list_id"),
                              query.get("status"))
    except csvio.ImportRefused as exc:
        raise _refuse(exc) from None
    if _flag(query, "preview"):
        return {"format": result["format"], "filename": result["filename"], "header": result["header"],
                "rows": len(result["rows"]), "skipped": result["skipped"], "notes": result["notes"]}
    headers = {"Content-Disposition": 'attachment; filename="%s"' % result["filename"],
               "Cache-Control": "no-store", "X-Export-Rows": str(len(result["rows"])),
               "X-Export-Skipped": str(len(result["skipped"]))}
    return Raw(200, result["bytes"], "text/csv; charset=utf-8", headers)


def import_csv(ctx):
    query = ctx.query or {}
    try:
        return csvio.import_csv(ctx.conn, ctx.body or b"", dry_run=_flag(query, "dry_run", True),
                                add_duplicates=_flag(query, "add_duplicates"),
                                manual_unknown=_flag(query, "manual_unknown"),
                                list_id=_whole(query, "list_id"))
    except csvio.ImportRefused as exc:
        raise _refuse(exc) from None


def import_ydk(ctx):
    query = ctx.query or {}
    body = ctx.json if isinstance(getattr(ctx, "json", None), dict) else None
    if body is not None:
        text = body.get("ydk")
        if not isinstance(text, str):
            raise ApiError(400, "Send the deck file's text as ydk.")
        data, picks = text.encode("utf-8"), body.get("picks")
        list_name = body.get("list_name") or query.get("list_name")
    else:
        data, picks = ctx.body or b"", ydk.parse_picks_text(query.get("picks"))
        list_name = query.get("list_name")
    again = _flag(query, "add_duplicates")
    if body is not None and body.get("add_duplicates") is True:
        again = True
    if list_name is not None and not isinstance(list_name, str):
        raise ApiError(400, "The list name must be text.")
    try:
        return ydk.import_ydk(ctx.conn, data, dry_run=_flag(query, "dry_run", True), list_name=list_name,
                              picks=picks, add_duplicates=again)
    except csvio.ImportRefused as exc:
        raise _refuse(exc) from None


def backups_list(ctx):
    backup.start_auto_backup()
    # "folder" says whether the owner's second backup folder is there right now (ok: true / false / None = not set)
    return {"backups": backup.list_backups(), "folder": backup.folder_status(), "kept": backup.keep_rule()["text"]}


def backups_create(ctx):
    body = ctx.json if isinstance(getattr(ctx, "json", None), dict) else {}
    dest = body.get("dest")
    if dest is not None and not isinstance(dest, str):
        raise ApiError(400, "The folder must be text.")
    try:
        return backup.create("manual", dest=dest.strip() if dest else None)
    except backup.BackupError as exc:
        raise _refuse(exc) from None
    except OSError as exc:
        raise ApiError(500, "The backup could not be written (%s)." % (exc.strerror or "disk problem")) from None


def backups_restore(ctx):
    body = ctx.json if isinstance(getattr(ctx, "json", None), dict) else {}
    try:
        return backup.restore(body.get("name"))
    except backup.BackupError as exc:
        raise _refuse(exc) from None
    except OSError as exc:
        raise ApiError(500, "The restore could not finish (%s). The copy taken just before it is in the "
                            "backups list." % (exc.strerror or "disk problem")) from None


def backups_settings(ctx):
    backup.start_auto_backup()
    return backup.status()


ROUTES = [
    ("GET", "/api/export.csv", export_csv),
    ("POST", "/api/import/csv", import_csv),
    ("POST", "/api/import/ydk", import_ydk),
    ("GET", "/api/backups", backups_list),
    ("POST", "/api/backups", backups_create),
    ("POST", "/api/backups/restore", backups_restore),
    ("GET", "/api/backups/settings", backups_settings),
]
