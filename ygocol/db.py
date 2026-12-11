"""SQLite connection and schema. Stdlib only.

connect() returns a connection with rows as sqlite3.Row, WAL mode and foreign keys on.
Each thread opens its own connection. Use tx(conn) for anything that writes more than one row.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import paths

SCHEMA_VERSION = 5
SCHEMA_FILE = Path(__file__).with_name("schema.sql")
DEFAULT_LISTS = ["Binder", "Deck", "For sale", "Whatnot stock", "Graded"]


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def today() -> str:
    """The local calendar day, used for price and value dates."""
    return datetime.now().strftime("%Y-%m-%d")


def connect(path=None) -> sqlite3.Connection:
    """Open (and create or upgrade) the database. path=None uses paths.db_path()."""
    target = str(path) if path is not None else str(paths.db_path())
    conn = sqlite3.connect(target, timeout=30, isolation_level=None)   # autocommit; tx() opens transactions
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if target != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 30000")
    _migrate(conn)
    return conn


@contextmanager
def tx(conn: sqlite3.Connection):
    """BEGIN IMMEDIATE ... COMMIT, or ROLLBACK on any error. Not re-entrant."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def _migrate(conn: sqlite3.Connection) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version >= SCHEMA_VERSION:
        return
    script = SCHEMA_FILE.read_text(encoding="utf-8")
    conn.execute("BEGIN IMMEDIATE")
    try:
        if version < 1:
            for statement in _statements(script):
                conn.execute(statement)
            for i, name in enumerate(DEFAULT_LISTS):
                conn.execute("INSERT OR IGNORE INTO lists (name, sort) VALUES (?, ?)", (name, i))
        else:
            columns = [row[1] for row in conn.execute("PRAGMA table_info(items)")]
            if version < 2 and "tcg_product_id" not in columns:
                # version 2 (2026-12-09): the owner's pick of a TCGplayer product for a row
                conn.execute("ALTER TABLE items ADD COLUMN tcg_product_id INTEGER")
            if version < 3 and "cutout" not in columns:
                # version 3 (2026-12-09): the owner's own photo, cut to the card, as the row's picture
                conn.execute("ALTER TABLE items ADD COLUMN cutout TEXT")
            if version < 4 and "picture_pick" not in columns:
                # version 4 (2026-12-09): which picture the OWNER chose for a row ('art', 'photo', 'tcg').
                # NULL = no choice of their own, the app's order rule decides. A row whose picture the owner
                # changed on the edit form before this version keeps that choice.
                conn.execute("ALTER TABLE items ADD COLUMN picture_pick TEXT")
                conn.execute(
                    "UPDATE items SET picture_pick = CASE WHEN image_id IS NOT NULL THEN 'art' "
                    "WHEN cutout IS NOT NULL THEN 'photo' END WHERE item_id IN ("
                    "SELECT item_id FROM change_log WHERE action = 'edit' AND undone = 0 AND ("
                    "json_extract(before_json, '$.image_id') IS NOT json_extract(after_json, '$.image_id') OR "
                    "json_extract(before_json, '$.cutout') IS NOT json_extract(after_json, '$.cutout')))")
            if version < 5 and "ask_cents" not in columns:
                # version 5 (2026-12-10): the owner's own asking price for one copy (never the value)
                conn.execute("ALTER TABLE items ADD COLUMN ask_cents INTEGER")
            # later versions: add "if version < 6:" lines here (a new database gets everything from schema.sql)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    except BaseException:
        conn.execute("ROLLBACK")
        conn.close()
        raise
    else:
        conn.execute("COMMIT")


def _statements(script: str):
    """Split schema.sql into statements (it has no semicolons inside strings or comments)."""
    lines = [line.split("--", 1)[0] for line in script.splitlines()]
    for statement in "\n".join(lines).split(";"):
        if statement.strip():
            yield statement


def row_dict(row) -> dict | None:
    return dict(row) if row is not None else None
