"""Getting Started: the four first-run steps of a new data folder, each a background job.

    1. cards     the card list and prices          jobs.refresh("all")           job name "refresh"
    2. pictures  the card pictures (about 3 GB)     jobs.catalog_refresh          job name "catalog"
    3. scanner   the card scanner (about 1 GB)      scanpack.install              job name "scanner"
    4. index     the scanner's picture index        index_job (tools/build_index) job name "index"

Where each step stands is worked out from the data itself (cards in the database, pictures on disk, the
scanner's packages, the index file), never from a flag alone, so a step carries on where it stopped after
the app was closed, and a data folder that already holds cards or a collection never gets the screen by
itself. The few things that are only remembered (steps the owner skipped, that the screen was closed, that
"Do all the steps" was running) live in the database's meta table under STATE_KEY.

The screen opens by itself only for a data folder that was empty when this app first saw it, and only
until every step is done or skipped, or the owner closes it. Backups and Settings can always reopen it.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import traceback

from . import APP_VERSION, db, jobs, net, paths, scanpack
from .sources import status

log = logging.getLogger("ygocol.getstarted")

STATE_KEY = "getting_started"
STEPS = ("cards", "pictures", "scanner", "index")
JOB_NAMES = {"cards": "refresh", "pictures": "catalog", "scanner": "scanner", "index": "index"}
INDEX_SLUG = "dinov2-small"            # embed.slug(embed.DEFAULT_MODEL); a test keeps the two the same
INDEX_DONE_KEY = "index_done_for"      # meta: how many cropped pictures there were when the index last finished

_lock = threading.Lock()
_chain = None                          # the "Do all the steps" thread
_stops = {name: threading.Event() for name in ("scanner", "index")}


# --------------------------------------------------------------------------------------------- remembered

def load_state(conn) -> dict | None:
    raw = status.meta_get(conn, STATE_KEY)
    if not raw:
        return None
    try:
        state = json.loads(raw)
    except ValueError:
        return None
    return state if isinstance(state, dict) else None


def save_state(conn, state: dict) -> None:
    with db.tx(conn):
        status.meta_set(conn, STATE_KEY, json.dumps(state, sort_keys=True))


def _change(conn, fn) -> dict:
    with _lock:
        state = load_state(conn) or {}
        fn(state)
        save_state(conn, state)
        return state


# ------------------------------------------------------------------------------------------------ facts

def index_count() -> int:
    """How many pictures the scanner's index holds (read from its small description file, no NumPy)."""
    try:
        meta = json.loads((paths.index_dir() / (INDEX_SLUG + ".json")).read_text(encoding="utf-8"))
        return max(0, int(meta.get("count") or 0))
    except (OSError, ValueError, TypeError, AttributeError):
        return 0


def facts(conn) -> dict:
    one = lambda sql: conn.execute(sql).fetchone()[0] or 0                       # noqa: E731
    art = conn.execute("SELECT COUNT(*), COALESCE(SUM(has_small), 0), COALESCE(SUM(has_cropped), 0) "
                       "FROM artworks").fetchone()
    try:
        missing = json.loads(status.meta_get(conn, "images_not_found") or "{}")
    except ValueError:
        missing = {}
    return {"cards": one("SELECT COUNT(*) FROM cards"), "printings": one("SELECT COUNT(*) FROM printings"),
            "items": one("SELECT COUNT(*) FROM items"), "manual": one("SELECT COUNT(*) FROM manual_cards"),
            "artworks": art[0], "small": art[1], "cropped": art[2],
            "small_missing": len(missing.get("small") or []), "cropped_missing": len(missing.get("cropped") or []),
            "last_refresh_at": status.meta_get(conn, "last_refresh_at"),
            "index": index_count(), "index_done_for": int(status.meta_get(conn, INDEX_DONE_KEY) or 0)}


def is_empty(f: dict) -> bool:
    """Nothing in this data folder yet: no cards, no collection, no pictures, no index."""
    return not (f["cards"] or f["items"] or f["manual"] or f["small"] or f["cropped"] or f["index"])


def scanner_ready() -> bool:
    from . import scan
    return scan.available()[0]


def installer_wants_scanner() -> bool:
    """The installer's tick box "Download the card scanner too" (written to install.json in the app folder)."""
    try:
        with open(paths.ROOT / "install.json", encoding="utf-8") as f:
            return bool(json.load(f).get("scanner"))
    except (OSError, ValueError, AttributeError):
        return False


# ------------------------------------------------------------------------------------------------ steps

def _latest_jobs() -> dict:
    out = {}
    for job in jobs.all():                     # newest first
        out.setdefault(job["name"], job)
    return out


def step_rows(conn, f=None, state=None) -> list:
    f = f or facts(conn)
    state = state if state is not None else (load_state(conn) or {})
    skipped = set(state.get("skipped") or [])
    latest = _latest_jobs()
    ready = scanner_ready()
    can_pip, pip_why = scanpack.can_install()
    pictures_total = f["artworks"]
    small_left = max(0, pictures_total - f["small_missing"] - f["small"])
    cropped_left = max(0, pictures_total - f["cropped_missing"] - f["cropped"])
    rows = []
    for step in STEPS:
        job = latest.get(JOB_NAMES[step])
        busy = bool(job and job["state"] in ("queued", "running"))
        row = {"id": step, "state": "todo", "progress": 0.0, "message": "", "job_id": job["job_id"] if busy else None,
               "can_start": True}
        if step == "cards":
            done = bool(f["cards"] and f["last_refresh_at"])
            if done:
                row["message"] = "%s cards and %s printings, with prices." % (format(f["cards"], ","),
                                                                              format(f["printings"], ","))
            elif f["cards"]:
                row["message"] = "The card list is here; the prices are not yet."
                row["progress"] = 0.3
        elif step == "pictures":
            done = bool(pictures_total) and small_left == 0 and cropped_left == 0
            have = f["small"] + f["cropped"]
            if pictures_total:
                row["progress"] = have / (2.0 * pictures_total)
                row["message"] = "%s of %s pictures on this PC." % (format(have, ","), format(2 * pictures_total, ","))
            if not f["cards"]:
                row.update(state="blocked", can_start=False, message="Needs step 1 (the card list) first.")
        elif step == "scanner":
            done = ready
            if done:
                row["message"] = "The scanner is installed."
            elif not can_pip:
                row.update(state="manual", can_start=False, message=pip_why)
        else:
            done = bool(f["index"]) and f["cropped"] > 0 and max(f["index_done_for"], f["index"]) >= f["cropped"]
            if f["cropped"]:
                row["progress"] = min(1.0, f["index"] / float(f["cropped"]))
                if f["index"]:
                    row["message"] = "%s of %s pictures in the index." % (format(min(f["index"], f["cropped"]), ","),
                                                                          format(f["cropped"], ","))
            if not ready:
                row.update(state="blocked", can_start=False, message="Needs step 3 (the card scanner) first.")
            elif not f["cropped"]:
                row.update(state="blocked", can_start=False, message="Needs step 2 (the card pictures) first.")
        if done:
            row.update(state="done", progress=1.0, can_start=False)
        elif busy:
            row.update(state="running", progress=float(job["progress"] or 0.0), message=job["message"] or "Working...",
                       can_start=False)
        elif step in skipped and row["state"] != "manual":
            row["state"] = "skipped"
        elif job and job["state"] == "failed" and row["state"] == "todo":
            row.update(state="failed", message=job["message"] or "It stopped with a problem.")
        elif row["state"] == "todo" and row["progress"] > 0:
            row["state"] = "partly"
        rows.append(row)
    return rows


def finished(rows) -> bool:
    return all(r["state"] in ("done", "skipped") for r in rows)


def chain_running() -> bool:
    return _chain is not None and _chain.is_alive()


def status_view(conn) -> dict:
    """What GET /api/setup/status answers. Opens the screen's record for a new, empty data folder."""
    f = facts(conn)
    with _lock:
        state = load_state(conn)
        fresh = state is None and is_empty(f)
        if fresh:
            state = {"began": db.now_iso(), "skipped": []}
            save_state(conn, state)
    state = state or {}
    rows = step_rows(conn, f, state)
    done = finished(rows)
    began = bool(state.get("began"))
    auto = []
    if (began and not done and installer_wants_scanner() and not state.get("scanner_auto")
            and rows[2]["state"] in ("todo", "failed", "partly")):
        auto.append("scanner")
    return {"show": began and not done and not state.get("closed"), "began": began, "finished": done,
            "version": APP_VERSION, "bundled": paths.bundled(), "portable": paths.portable(),
            "data_dir": str(paths.data_dir()), "steps": rows, "chain": chain_running(),
            "resume": bool(state.get("chain")) and not chain_running() and not done, "auto_start": auto,
            "scanner_size": scanpack.SIZE_TEXT}


# ------------------------------------------------------------------------------------------------ actions

class StepError(Exception):
    http_status = 409


def _runner(step):
    if step == "cards":
        return jobs.refresh, ("all",)
    if step == "pictures":
        return jobs.catalog_refresh, ()
    if step == "scanner":
        return (lambda progress: scanpack.install(progress, _stops["scanner"])), ()
    return (lambda progress: index_job(progress, _stops["index"])), ()


def start(conn, step) -> str:
    """Start one step's job (or return the one already running). Starting a skipped step un-skips it."""
    if step not in STEPS:
        raise StepError("There is no such step.")
    row = next(r for r in step_rows(conn) if r["id"] == step)
    if row["state"] == "running" and row["job_id"]:
        return row["job_id"]
    if row["state"] == "done":
        raise StepError("That step is already done.")
    if not row["can_start"]:
        raise StepError(row["message"] or "That step cannot start yet.")

    def mark(state):
        state["skipped"] = [s for s in (state.get("skipped") or []) if s != step]
        if step == "scanner":
            state["scanner_auto"] = True
    _change(conn, mark)
    if step in _stops:
        _stops[step].clear()
    fn, args = _runner(step)
    return jobs.submit(JOB_NAMES[step], fn, *args)


def skip(conn, step) -> dict:
    """Skip a step; one that is running is asked to stop (the pictures, the scanner download and the index can
    stop half way and carry on later; the card list finishes by itself)."""
    if step not in STEPS:
        raise StepError("There is no such step.")
    if step == "pictures":
        from . import images
        images.request_stop()
    elif step in _stops:
        _stops[step].set()
    return _change(conn, lambda state: state.__setitem__("skipped", sorted(set(state.get("skipped") or []) | {step})))


def close(conn) -> dict:
    return _change(conn, lambda state: state.__setitem__("closed", True))


def run_all(conn) -> bool:
    """Start "Download everything": the scanner download side by side with the card list and the pictures,
    then the index. Steps the owner skipped stay skipped. False when it is running already."""
    global _chain

    def mark(state):
        state["chain"] = True
        state.pop("closed", None)
    with _lock:
        if chain_running():
            return False
    _change(conn, mark)
    with _lock:
        _chain = threading.Thread(target=_chain_loop, name="getting-started", daemon=True)
        _chain.start()
    return True


def _wait(job_id, stop_at=None):
    while True:
        job = jobs.get(job_id)
        if job is None or job["state"] in ("done", "failed"):
            return job
        if stop_at is not None and time.monotonic() > stop_at:
            return job
        time.sleep(0.5)


def _chain_loop():
    conn = db.connect()
    try:
        def row(step):
            return next(r for r in step_rows(conn) if r["id"] == step)

        def go(step):
            r = row(step)
            if r["state"] in ("done", "skipped", "manual", "blocked"):
                return None
            return r["job_id"] or start(conn, step)

        scanner_job = go("scanner")                       # side by side: a different site, a different job
        for step in ("cards", "pictures"):
            job_id = go(step)
            if job_id:
                job = _wait(job_id)
                if job and job["state"] == "failed":
                    return
        if scanner_job:
            job = _wait(scanner_job)
            if job and job["state"] == "failed":
                return
        job_id = go("index")
        if job_id:
            _wait(job_id)
    except Exception:                                     # noqa: BLE001  never let the thread die loudly
        log.error("Getting Started stopped:\n%s", traceback.format_exc())
    finally:
        try:
            _change(conn, lambda state: state.__setitem__("chain", False))
        except Exception:                                 # noqa: BLE001
            pass
        conn.close()


# ------------------------------------------------------------------------------------------- the index

class _Stop(Exception):
    pass


def index_job(progress, stop=None, make_embedder=None) -> str:
    """tools/build_index.py as a background job: add every cropped picture the index does not hold yet.
    Stopping keeps what is done; the next run carries on from there."""
    from . import scan
    ready, why = scan.available()
    if not ready:
        raise net.NetError(why)
    from .scan import embed
    progress(0.01, "Loading the picture model (the first time, it downloads about 90 MB)")
    if make_embedder is None:
        device = "cpu"
        try:
            import torch
            if torch.cuda.is_available() and torch.cuda.mem_get_info()[0] >= 1.5 * 2 ** 30:
                device = None                             # a graphics card with room: much faster
        except Exception:                                 # noqa: BLE001
            device = "cpu"
        embedder = embed.Embedder(embed.DEFAULT_MODEL, device)
    else:
        embedder = make_embedder()
    index = embed.Index(paths.index_dir(), embed.DEFAULT_MODEL)
    cropped = paths.img_dir("cropped")
    total = sum(1 for e in cropped.iterdir() if e.suffix == ".jpg" and e.stem.isdigit())
    before = len(index)

    def say(fraction, _message):
        if stop is not None and stop.is_set():
            raise _Stop()
        done = min(total, len(index))
        progress(0.03 + 0.96 * fraction, "Pictures in the index: %s of %s" % (format(done, ","), format(total, ",")))

    try:
        embed.build(embedder, cropped, index, progress=say)
    except _Stop:
        index.save()
        return "Stopped. %s pictures are in the index; press Continue to carry on." % format(len(index), ",")
    conn = db.connect()
    try:
        with db.tx(conn):
            status.meta_set(conn, INDEX_DONE_KEY, str(total))
    finally:
        conn.close()
    return "The picture index is ready: %s pictures (%s new)." % (format(len(index), ","),
                                                                  format(len(index) - before, ","))
