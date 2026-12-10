"""Routes for the Getting Started screen (ygocol/getstarted.py). Stdlib only.

    GET  /api/setup/status      where each step stands; "show" says whether the screen opens by itself
    POST /api/setup/start       {"step": "cards" | "pictures" | "scanner" | "index"} -> {"job_id"}
    POST /api/setup/skip        {"step": ...}  (a running step is asked to stop; it can be started again later)
    POST /api/setup/all         "Download everything": every step that is not done or skipped, in order
    POST /api/setup/close       the screen no longer opens by itself (Backups and Settings still opens it)
    GET  /api/setup/where       which copy of the app this is (its folder), for launch.pyw --only-this-copy

Every step runs as a background job; a request only starts it and answers at once.
"""
from __future__ import annotations

from . import getstarted, jobs


class _LocalApiError(Exception):
    def __init__(self, status_code, message):
        super().__init__(message)
        self.status = self.http_status = status_code
        self.message = message


def _error(status_code, message):
    try:
        from .server import ApiError
    except Exception:                                        # noqa: BLE001  tests of this file alone
        ApiError = _LocalApiError
    return ApiError(status_code, message)


def _step(ctx) -> str:
    body = ctx.json if isinstance(ctx.json, dict) else {}
    step = body.get("step")
    if not isinstance(step, str) or step not in getstarted.STEPS:
        raise _error(400, "Say which step: cards, pictures, scanner or index.")
    return step


def get_status(ctx):
    return getstarted.status_view(ctx.conn)


def post_start(ctx):
    step = _step(ctx)
    jobs.ensure_scheduler()
    try:
        return {"job_id": getstarted.start(ctx.conn, step)}
    except getstarted.StepError as e:
        raise _error(409, str(e))


def post_skip(ctx):
    getstarted.skip(ctx.conn, _step(ctx))
    return getstarted.status_view(ctx.conn)


def post_all(ctx):
    jobs.ensure_scheduler()
    started = getstarted.run_all(ctx.conn)
    return {"started": started, "message": "Downloading everything. You can keep using the app meanwhile."
            if started else "It is already running."}


def get_where(ctx):
    """Which copy of the app this is (launch.pyw --only-this-copy asks before stopping it)."""
    from . import paths
    return {"app_folder": str(paths.ROOT), "portable": paths.portable(), "bundled": paths.bundled()}


def post_close(ctx):
    getstarted.close(ctx.conn)
    return {"ok": True}


ROUTES = [
    ("GET", "/api/setup/status", get_status),
    ("GET", "/api/setup/where", get_where),
    ("POST", "/api/setup/start", post_start),
    ("POST", "/api/setup/skip", post_skip),
    ("POST", "/api/setup/all", post_all),
    ("POST", "/api/setup/close", post_close),
]
