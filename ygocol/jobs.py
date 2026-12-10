"""Background jobs and the daily refresh. Stdlib only.

    job_id = jobs.submit("refresh", jobs.refresh, "all")     fn gets progress(fraction, message) first
    jobs.get(job_id) / jobs.all()                            {job_id, name, state, progress, message, ...}
    jobs.start_scheduler()                                   the daily refresh thread (the server calls this)

One job per name at a time: submitting a name that is queued or running returns the job that is already
there. Job state lives in memory only, so it is gone after a restart. A failed job keeps its message.
Nothing here ever runs inside a page request: requests only start a thread and return its id.
"""
from __future__ import annotations

import logging
import os
import threading
import traceback
import uuid

from . import db, net, paths
from .sources import status

log = logging.getLogger("ygocol.jobs")

_jobs = {}                 # job_id -> dict
_order = []                # job ids, oldest first
_lock = threading.Lock()
KEEP_FINISHED = 60


def _public(job) -> dict:
    return {k: job[k] for k in ("job_id", "name", "state", "progress", "message", "started_at", "finished_at")}


def submit(name, fn, *args, **kw) -> str:
    """Start fn(progress, *args, **kw) on its own thread. Returns the job id at once."""
    with _lock:
        for job_id in reversed(_order):
            job = _jobs[job_id]
            if job["name"] == name and job["state"] in ("queued", "running"):
                return job_id
        job_id = uuid.uuid4().hex[:12]
        job = {"job_id": job_id, "name": name, "state": "queued", "progress": 0.0, "message": "Waiting to start",
               "started_at": None, "finished_at": None}
        _jobs[job_id] = job
        _order.append(job_id)
        finished = [j for j in _order if _jobs[j]["state"] in ("done", "failed")]
        for old in finished[:-KEEP_FINISHED]:
            _order.remove(old)
            _jobs.pop(old, None)

    def progress(fraction, message=None):
        with _lock:
            try:
                job["progress"] = min(1.0, max(0.0, float(fraction)))
            except (TypeError, ValueError):
                pass
            if message:
                job["message"] = str(message)

    def run():
        with _lock:
            job["state"] = "running"
            job["started_at"] = db.now_iso()
            job["message"] = "Started"
        try:
            result = fn(progress, *args, **kw)
        except net.NetError as e:                         # plain words already
            state, message = "failed", str(e)
        except Exception:                                 # a bug: say so plainly, keep the detail in the log
            log.error("job %s failed:\n%s", name, traceback.format_exc())
            state, message = "failed", ("Something went wrong inside the app. Nothing was lost; try again. "
                                        "The details are in the app's log.")
        else:
            state, message = "done", (result if isinstance(result, str) and result else "Done")
        with _lock:
            job["state"] = state
            job["message"] = message
            job["finished_at"] = db.now_iso()
            if state == "done":
                job["progress"] = 1.0

    threading.Thread(target=run, name="job-" + name, daemon=True).start()
    return job_id


def get(job_id):
    with _lock:
        job = _jobs.get(str(job_id))
        return _public(job) if job else None


def all() -> list:           # noqa: A001  (the contract names it jobs.all)
    """Every job this run knows, newest first."""
    with _lock:
        return [_public(_jobs[j]) for j in reversed(_order)]


def wait(job_id, timeout=30.0) -> dict | None:
    """Tests and the command line: block until the job has finished (or the time is up)."""
    import time
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        job = get(job_id)
        if job is None or job["state"] in ("done", "failed"):
            return job
        time.sleep(0.01)
    return get(job_id)


# ------------------------------------------------------------------------------------------ the refresh job

def _after_prices(conn, notes) -> None:
    """Hand over to the value module when it is there: new estimates, today's snapshot, alerts."""
    try:
        from . import valuation
    except Exception:
        return
    try:
        valuation.revalue(conn)
        valuation.snapshot(conn)
    except Exception:
        log.error("revalue failed:\n%s", traceback.format_exc())
        notes.append("Working out the new values failed, so the values shown are the earlier ones. "
                     "The details are in the app's log.")
        return
    try:
        from . import alerts
        alerts.check(conn)
    except Exception:
        pass


def refresh(progress, scope="all", client=None, recheck_after=1200) -> str:
    """The refresh job. scope 'all': card list check, TCGplayer prices (only when TCGCSV has a new update),
    exchange rates, banlist, then new values. scope 'owned': prices and exchange rates only.
    One source failing does not stop the others: its last good data stays and its error is recorded."""
    from . import banlist, catalog, fx, tcgcsv
    from .sources import pricecharting
    conn = db.connect()
    notes, failed, tried = [], 0, 0
    catalog_changed = prices_changed = False
    try:
        steps = []
        if scope == "all":
            steps.append(("card list", 0.00, 0.20, lambda say: catalog.sync(conn, client, say)))
        steps.append(("prices", 0.20, 0.85,
                      lambda say: tcgcsv.sync(conn, client, say, recheck_after=recheck_after)))
        steps.append(("exchange rates", 0.85, 0.88, lambda say: fx.sync(conn, client)))
        if scope == "all":
            steps.append(("banlist", 0.88, 0.90, lambda say: banlist.sync(conn, client)))
        if pricecharting.has_key():
            steps.append(("PriceCharting", 0.90, 0.96, lambda say: pricecharting.refresh_owned(conn, client, say)))
        for label, lo, hi, step in steps:
            tried += 1
            progress(lo, "Checking the %s" % label)
            try:
                result = step(lambda f, m, lo=lo, hi=hi: progress(lo + (hi - lo) * f, m))
            except net.NetError as e:
                failed += 1
                notes.append("%s: %s" % (label.capitalize(), e))
                continue
            except Exception:
                failed += 1
                log.error("refresh step %s failed:\n%s", label, traceback.format_exc())
                notes.append("%s: something went wrong inside the app; the last good data is kept."
                             % label.capitalize())
                continue
            changed = isinstance(result, dict) and result.get("changed")
            if label == "card list":
                catalog_changed = bool(changed)
            if label == "prices":
                prices_changed = bool(changed)
                if changed:
                    notes.append("New TCGplayer prices of %s." % result.get("price_day"))
                elif result.get("message"):
                    notes.append(result["message"])
        if catalog_changed and not prices_changed:
            try:
                tcgcsv.rejoin(conn)               # new printings may match products we already have
            except Exception:
                log.error("rejoin failed:\n%s", traceback.format_exc())
        progress(0.97, "Working out the new values")
        _after_prices(conn, notes)
        with db.tx(conn):
            status.meta_set(conn, "last_refresh_at", db.now_iso())
    finally:
        conn.close()
    if tried and failed == tried:
        raise net.NetError("Nothing could be refreshed; the last good data is kept. " + " ".join(notes))
    return " ".join(notes) or "Everything is up to date."


def catalog_refresh(progress, client=None, pictures=True) -> str:
    """The catalogue job: cards, sets, printings; then the pictures that are missing."""
    from . import catalog, images, tcgcsv
    conn = db.connect()
    try:
        result = catalog.sync(conn, client, lambda f, m: progress(0.3 * f, m))
        if result.get("changed"):
            if conn.execute("SELECT 1 FROM tcg_products LIMIT 1").fetchone():
                tcgcsv.rejoin(conn)
            text = "Card list updated: %d cards, %d printings." % (result.get("cards", 0), result.get("printings", 0))
        else:
            text = result.get("message") or "The card list is already up to date."
    finally:
        conn.close()
    if pictures:
        text += " " + images.job(lambda f, m: progress(0.3 + 0.7 * f, m), client=client)
    return text


# ------------------------------------------------------------------------------------------ the scheduler

_scheduler = None
_scheduler_stop = threading.Event()
FIRST_CHECK_SECONDS = 90
TICK_SECONDS = 60
RETRY_HOURS = 1.0


def _refresh_hours(conn) -> float:
    try:
        from . import settings
        hours = settings.get_value(conn, "price_refresh_hours")
        return float(hours) if hours else 24.0
    except Exception:
        return 24.0


def refresh_due(conn) -> bool:
    last = status.meta_get(conn, "last_refresh_at")
    age = status.hours_since(last)
    return age is None or age >= _refresh_hours(conn)


def _scheduler_loop():
    last_attempt = None
    import time
    if _scheduler_stop.wait(FIRST_CHECK_SECONDS):
        return
    while not _scheduler_stop.is_set():
        try:
            conn = db.connect()
            try:
                due = refresh_due(conn)
            finally:
                conn.close()
            if due and (last_attempt is None or time.monotonic() - last_attempt >= RETRY_HOURS * 3600):
                last_attempt = time.monotonic()
                submit("refresh", refresh, "all")
        except Exception:
            log.error("scheduler tick failed:\n%s", traceback.format_exc())
        _scheduler_stop.wait(TICK_SECONDS)


def start_scheduler() -> bool:
    """Start the daily refresh thread (once). It checks every minute whether a refresh is due
    (settings: price_refresh_hours) and runs it as the 'refresh' job. Never blocks a request."""
    global _scheduler
    with _lock:
        if _scheduler is not None and _scheduler.is_alive():
            return False
        _scheduler_stop.clear()
        _scheduler = threading.Thread(target=_scheduler_loop, name="refresh-scheduler", daemon=True)
        _scheduler.start()
        return True


def stop_scheduler() -> None:
    _scheduler_stop.set()


def ensure_scheduler() -> bool:
    """Start the scheduler only when the app runs on the real data folder (never from a test's temp
    folder, never offline). Safe to call on every request."""
    if net.OFFLINE or os.environ.get("YGOCOL_OFFLINE") or os.environ.get("YGOCOL_DATA"):
        return False
    if getattr(paths, "_override", None) is not None:
        return False
    return start_scheduler()
