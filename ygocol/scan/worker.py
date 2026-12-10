"""The scan queue: one background thread that owns the model and works through queued photos.

Standard library only at import time; the heavy pipeline is imported inside the thread, so a request never
waits for the model and the server starts without it.
"""
from __future__ import annotations

import json
import queue
import threading
import traceback

from .. import db, paths

_STOP = object()
quiet = False            # tests set this to keep their output clean


def _log(message: str) -> None:
    if not quiet:
        print("[scanner] " + message, flush=True)


def _default_factory():
    from .pipeline import Pipeline
    p = Pipeline()
    p.load()
    return p


class ScanWorker:
    """state(): 'off' (cannot load), 'loading' (model not in memory yet) or 'ready'."""

    def __init__(self, factory=None):
        self._factory = factory or _default_factory
        self._queue: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._state = "loading"
        self._error: str | None = None
        self._pipeline = None
        self._recovered = False
        self._pending = 0
        self.idle = threading.Event()
        self.idle.set()

    def _add(self, scan_id) -> None:
        with self._lock:
            self._pending += 1
            self.idle.clear()
        self._queue.put(scan_id)

    def _done(self) -> None:
        with self._lock:
            self._pending = max(0, self._pending - 1)
            if self._pending == 0:
                self.idle.set()

    # ------------------------------------------------------------------ control
    def start(self) -> None:
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                if self._state == "off":
                    return
                self._thread = threading.Thread(target=self._run, name="scan-worker", daemon=True)
                self._thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        with self._lock:
            thread = self._thread
        if thread is not None and thread.is_alive():
            self._queue.put(_STOP)
            thread.join(timeout)

    def state(self, start: bool = False) -> str:
        if start:
            self.start()
        return self._state

    @property
    def error(self) -> str | None:
        return self._error

    def submit(self, scan_id: int) -> None:
        self._add(int(scan_id))
        self.start()

    def wait_idle(self, timeout: float = 30.0) -> bool:
        """Tests: wait until the queue is empty and nothing is being worked on."""
        return self.idle.wait(timeout)

    # ------------------------------------------------------------------ the thread
    def _run(self) -> None:
        try:
            if self._pipeline is None:
                self._pipeline = self._factory()
            self._state = "ready"
        except Exception as exc:
            self._state = "off"
            self._error = ("The scanner could not start on this PC. Adding cards by search still works. "
                           "The details are in the app's log.")
            _log(f"the scanner could not start: {exc.__class__.__name__}: {exc}")
            if not quiet:
                traceback.print_exc()
            self._fail_all()
            return
        self._recover()
        while True:
            job = self._queue.get()
            if job is _STOP:
                return
            try:
                self._process(job)
            finally:
                self._done()

    def _recover(self) -> None:
        """After a restart: photos that were queued or half done go back into the queue (once)."""
        if self._recovered:
            return
        self._recovered = True
        try:
            conn = db.connect()
            try:
                waiting = set(self._queue.queue)
                rows = conn.execute("SELECT scan_id FROM scans WHERE status IN ('queued', 'processing') "
                                    "ORDER BY scan_id").fetchall()
                for r in rows:
                    if r["scan_id"] not in waiting:
                        self._add(r["scan_id"])
            finally:
                conn.close()
        except Exception:
            traceback.print_exc()

    def _fail_all(self) -> None:
        try:
            conn = db.connect()
            try:
                with db.tx(conn):
                    conn.execute("UPDATE scans SET status = 'failed', error = ?, updated_at = ? "
                                 "WHERE status IN ('queued', 'processing')", (self._error, db.now_iso()))
            finally:
                conn.close()
        except Exception:
            traceback.print_exc()
        while True:
            try:
                job = self._queue.get_nowait()
            except queue.Empty:
                break
            if job is not _STOP:
                self._done()
        with self._lock:
            self._pending = 0
            self.idle.set()

    def _process(self, scan_id: int) -> None:
        conn = None
        try:
            conn = db.connect()
            row = conn.execute("SELECT scan_id, photo, status FROM scans WHERE scan_id = ?", (scan_id,)).fetchone()
            if row is None or row["status"] not in ("queued", "processing"):
                return
            with db.tx(conn):
                conn.execute("UPDATE scans SET status = 'processing', updated_at = ? WHERE scan_id = ?",
                             (db.now_iso(), scan_id))
            try:
                result = self._pipeline.scan_file(paths.photos_dir() / row["photo"], conn, photo=row["photo"])
                # each card cut out of the photo and turned upright: the picture shown when the artwork is
                # not sure (scan/cutout.py). A cut-out that cannot be made never fails the scan.
                from . import cutout
                cutout.for_scan(result, paths.photos_dir() / row["photo"], paths.photos_dir())
                status, error = "ready", None
                payload = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
            except Exception as exc:
                _log(f"scan {scan_id} failed: {exc.__class__.__name__}: {exc}")
                message = getattr(exc, "message", None) or "The photo could not be read. Try taking it again."
                status, error, payload = "failed", message, None
            with db.tx(conn):
                conn.execute("UPDATE scans SET status = ?, result_json = ?, error = ?, updated_at = ? "
                             "WHERE scan_id = ? AND status = 'processing'",
                             (status, payload, error, db.now_iso(), scan_id))
        except Exception:
            traceback.print_exc()
        finally:
            if conn is not None:
                conn.close()


_worker: ScanWorker | None = None
_worker_lock = threading.Lock()


def get_worker() -> ScanWorker:
    global _worker
    with _worker_lock:
        if _worker is None:
            _worker = ScanWorker()
        return _worker


def set_worker(worker: ScanWorker | None) -> None:
    """Tests: swap in a worker with a fake pipeline (the old one is stopped), or None for a fresh default."""
    global _worker
    with _worker_lock:
        old, _worker = _worker, worker
    if old is not None and old is not worker:
        old.stop()
