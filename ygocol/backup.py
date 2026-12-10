"""Backups of the owner's data: the database and the scan photos, in one zip. Stdlib only.

    create(reason="manual", dest=None) -> dict     make a backup now (also copies it to the owner's folder)
    auto_if_due() -> dict | None                   a backup when the newest daily or manual one is older than a day
    start_auto_backup()                            that check at start-up and then once an hour
    list_backups() -> [dict]                       newest first
    restore(name) -> dict                          checks the zip, takes a safety backup, puts the data back
    prune(keep=None) -> [names deleted]
    validate(path) -> manifest                     raises BackupError with plain words

The database copy is made with SQLite's own backup call, never by copying the live file (it runs in WAL
mode, so the file alone can be missing recent changes). A restore goes the same way in the other direction:
the saved database is written over the live one through SQLite, in one step, so other open connections
keep working and nothing is half-swapped.

What is NOT in a backup: secrets.json (keys and the phone PIN), the reference pictures (data/img) and the
scanner's index. The pictures and the index can be downloaded or built again.

What a restore checks BEFORE it replaces anything (and before it takes its safety copy):
- the zip: member names, no doubles, the manifest, the sizes the zip states (LIMITS below), enough free
  disk space for everything it will unpack;
- the database inside: it matches the zip's checksum, it is an SQLite file, SQLite's integrity check
  passes, it has every table and column of this app's schema.sql, and it holds no table, trigger or view
  that schema.sql does not make (schema.sql has no trigger and no view, so any is refused);
- the photos: only names the app itself gives a photo. They are unpacked into a work folder first, counted
  byte by byte against the size the zip stated, and moved into place only after the database was swapped.
Settings are not taken blindly: the second backup folder and the Whatnot switch stay as they are on this
PC, and a restored setting that does not pass the settings check is dropped (the default applies).

Pruning (the exact rule, per folder, by the kind in the file name):
- daily (auto) and manual backups together: the newest `backup_keep` stay (setting, default 14, never
  fewer than one);
- copies made before an import: the newest KEEP_BEFORE_IMPORT (5) stay, on their own count;
- copies made before a restore: the newest KEEP_BEFORE_RESTORE (5) stay, on their own count.
The same rule runs in the owner's own backup folder, and only on files with this app's backup file name.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import stat
import threading
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import db, paths

FORMAT = 1
DB_MEMBER = "collection.db"
MANIFEST = "manifest.json"
PHOTO_PREFIX = "photos/"
REASONS = ("auto", "manual", "before-import", "before-restore")
NAME_RE = re.compile(r"^ygocol-backup-(\d{8}-\d{6})(?:-(\d+))?-(auto|manual|before-import|before-restore)\.zip$")
# The names the app gives a photo (collection.PHOTO_NAME). Nothing else goes into or comes out of a backup.
PHOTO_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}\.(?:jpg|jpeg|png|heic|heif|webp)$")
_WINDOWS_NAMES = re.compile(r"^(?:con|prn|aux|nul|com[0-9]|lpt[0-9])$", re.I)
DEFAULT_KEEP = 14
KEEP_BEFORE_IMPORT = 5
KEEP_BEFORE_RESTORE = 5
AUTO_AGE = timedelta(days=1)
AUTO_CHECK_SECONDS = 3600                 # the app may stay open for days: look once an hour
MB = 1024 * 1024
LIMITS = {
    "manifest": 1 * MB,                   # the zip's own description
    "database": 4096 * MB,                # the database, unpacked
    "photo": 60 * MB,                     # one photo, unpacked (the app takes photos of at most 40 MB)
    "members": 200_000,                   # files in the zip
    "free_margin": 200 * MB,              # disk space that must stay free after unpacking
}
# Settings that describe this PC, not the collection: a restore leaves them as they are here.
KEEP_ON_RESTORE = ("backup_dir", "whatnot_sales_enabled")
# Columns that came with a later data version: a backup from before it may lack them (db.connect adds them).
ADDED_IN = {2: {("items", "tcg_product_id")}}
NOT_INCLUDED = ("Keys and the phone PIN (secrets.json) are not in a backup. Reference pictures and the "
                "scanner's index are not in it either: they can be downloaded or built again.")

_LOCK = threading.RLock()


class BackupError(Exception):
    """A backup or restore that cannot go ahead. The message is plain words for the owner."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


# ------------------------------------------------------------------------------------------------ settings

def _stored(key, default):
    """Read one setting straight from the table (not through the settings module). A database
    that cannot be read gives the default: backups must keep working when the data is in a bad state."""
    try:
        conn = db.connect()
    except sqlite3.Error:
        return default
    try:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        if row is not None:
            return json.loads(row[0])
        try:
            from . import settings
            return settings.DEFAULTS.get(key, default)
        except ImportError:
            return default
    except (ValueError, sqlite3.Error):
        return default
    finally:
        conn.close()


def keep_count() -> int:
    value = _stored("backup_keep", DEFAULT_KEEP)
    if isinstance(value, bool) or not isinstance(value, int):
        return DEFAULT_KEEP
    return max(1, value)


def owner_folder() -> str:
    value = _stored("backup_dir", "")
    return value.strip() if isinstance(value, str) else ""


def _folder_state(folder: str):
    """-> (Path or None, what is wrong or None). A missing or unplugged folder is said, never a crash."""
    if not folder:
        return None, None
    try:
        path = Path(folder)
        if not path.is_absolute():
            return None, "The backup folder must be a full path, for example E:\\Backups."
        if not path.is_dir():
            return None, "The second backup folder %s is not there (is the drive plugged in?)." % folder
        return path, None
    except OSError:
        return None, "The second backup folder %s cannot be reached right now." % folder


def _check_folder(folder: str):
    """The same, worded for the moment a backup was just made."""
    path, problem = _folder_state(folder)
    if problem and "full path" not in problem:
        problem += " This backup was saved only in the app's own backups folder: there is no second copy."
    return path, problem


def folder_status() -> dict:
    """The owner's second backup folder as it is right now (for the page and the backups list)."""
    folder = owner_folder()
    path, problem = _folder_state(folder)
    if problem and "full path" not in problem:
        problem += " Until it is back, backups are saved only in the app's own backups folder."
    return {"backup_dir": folder, "ok": (path is not None) if folder else None, "message": problem}


# ------------------------------------------------------------------------------------------- small helpers

def _sha256(path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(MB), b""):
            digest.update(block)
    return digest.hexdigest()


def _size_words(size: int) -> str:
    return "%d MB" % (size // MB) if size < 1024 * MB else "%.1f GB" % (size / (1024 * MB))


def _work_dir() -> Path:
    path = paths.backups_dir() / (".work-" + secrets.token_hex(6))
    path.mkdir()
    return path


def _counts(conn) -> dict:
    """Row counts for the manifest. A database with a table missing still gets backed up: the counts it
    cannot give are None."""
    def one(sql):
        try:
            return conn.execute(sql).fetchone()[0]
        except sqlite3.Error:
            return None

    return {"rows": one("SELECT COUNT(*) FROM items WHERE status = 'owned'"),
            "cards": one("SELECT COALESCE(SUM(quantity), 0) FROM items WHERE status = 'owned'"),
            "sold_rows": one("SELECT COUNT(*) FROM items WHERE status = 'sold'"),
            "lists": one("SELECT COUNT(*) FROM lists"),
            "changes": one("SELECT COUNT(*) FROM change_log")}


def photo_name_ok(name) -> bool:
    return (isinstance(name, str) and PHOTO_NAME_RE.match(name) is not None
            and not _WINDOWS_NAMES.match(name.rsplit(".", 1)[0]))


def _photo_files() -> list[Path]:
    out = []
    for entry in sorted(paths.photos_dir().iterdir()):
        if entry.is_file() and photo_name_ok(entry.name):
            out.append(entry)
    return out


def _order(name: str):
    """Sort key of a backup file name: its time, then its number within that second."""
    match = NAME_RE.match(name)
    return (match.group(1), int(match.group(2) or 1)) if match else ("", 0)


def _kind(name: str) -> str:
    match = NAME_RE.match(name)
    return match.group(3) if match else ""


def _our_backups(folder: Path) -> list[Path]:
    """This app's backup files in a folder, newest first (the name starts with the time)."""
    found = []
    try:
        for entry in folder.iterdir():
            if NAME_RE.match(entry.name) and entry.is_file():
                found.append(entry)
    except OSError:
        return []
    found.sort(key=lambda entry: _order(entry.name), reverse=True)
    return found


def _new_name(reason: str, when: datetime) -> str:
    """A name no other backup has. Two backups in the same second get a running number, whatever their
    reason, so sorting by name is always sorting by age."""
    stamp = when.strftime("%Y%m%d-%H%M%S")
    taken = [_order(p.name)[1] for p in paths.backups_dir().glob("ygocol-backup-%s-*" % stamp)
             if NAME_RE.match(p.name)]
    if not taken:
        return "ygocol-backup-%s-%s.zip" % (stamp, reason)
    return "ygocol-backup-%s-%d-%s.zip" % (stamp, max(taken) + 1, reason)


# -------------------------------------------------------------------------------------------------- create

def create(reason="manual", dest=None) -> dict:
    """Make a backup now. dest: a folder for this one time; None = the owner's saved folder (if any)."""
    if reason not in REASONS:
        raise ValueError(reason)
    with _LOCK:
        folder = paths.backups_dir()
        work = _work_dir()
        try:
            copy_path = work / DB_MEMBER
            source = db.connect()                               # also makes the database on a first run
            try:
                target = sqlite3.connect(str(copy_path))
                try:
                    source.backup(target)                       # a consistent copy, safe on a live WAL database
                    target.execute("PRAGMA journal_mode = DELETE")   # one plain file, no -wal beside it
                    counts = _counts(target)
                    schema_version = target.execute("PRAGMA user_version").fetchone()[0]
                finally:
                    target.close()
            finally:
                source.close()
            photos = _photo_files()
            counts["photos"] = len(photos)
            manifest = {"app": paths.APP_NAME, "format": FORMAT, "schema_version": schema_version,
                        "created_at": db.now_iso(), "reason": reason, "counts": counts,
                        "db_sha256": _sha256(copy_path), "db_size": copy_path.stat().st_size,
                        "not_included": ["secrets.json", "img", "index", "cache"]}
            name = _new_name(reason, datetime.now())
            part = folder / (name + ".part")
            saved = 0
            with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.write(copy_path, DB_MEMBER)
                for photo in photos:
                    try:
                        archive.write(photo, PHOTO_PREFIX + photo.name, zipfile.ZIP_STORED)
                        saved += 1
                    except OSError:
                        pass                                    # a photo that went away while we were zipping
                manifest["counts"]["photos"] = saved            # written last, so it says what really went in
                archive.writestr(MANIFEST, json.dumps(manifest, indent=1))
            final = folder / name
            os.replace(part, final)
        finally:
            shutil.rmtree(work, ignore_errors=True)

        warnings, copied_to = [], None
        target_folder, warning = _check_folder(dest if dest is not None else owner_folder())
        if warning:
            warnings.append(warning)
        if target_folder is not None and target_folder.resolve() != folder.resolve():
            try:
                tmp = target_folder / (name + ".part")
                shutil.copyfile(final, tmp)
                os.replace(tmp, target_folder / name)
                copied_to = str(target_folder / name)
            except OSError as exc:
                warnings.append("The copy to %s failed (%s). This backup is only in the app's own backups "
                                "folder: there is no second copy."
                                % (target_folder, exc.strerror or "it could not be written"))
        keep = keep_count()
        pruned = prune(keep)
        if copied_to:
            _prune_folder(target_folder, keep)
        if counts["cards"] is None or counts["rows"] is None:
            message = "Backup saved: %s (the cards in it could not be counted, %d photos)." % (name, saved)
        else:
            message = "Backup saved: %s (%d cards in %d rows, %d photos)." % (
                name, counts["cards"], counts["rows"], counts["photos"])
        if copied_to:
            message += " A copy is in %s." % target_folder
        for warning in warnings:                                # said in the answer itself, not only beside it
            message += " " + warning
        message += " " + NOT_INCLUDED
        return {"name": name, "path": str(final), "size": final.stat().st_size,
                "created_at": manifest["created_at"], "reason": reason, "counts": counts,
                "schema_version": schema_version, "copied_to": copied_to, "warnings": warnings,
                "pruned": pruned, "message": message}


# --------------------------------------------------------------------------------------------------- prune

def _prune_folder(folder: Path, keep: int) -> list[str]:
    keep = max(1, int(keep))
    kinds = {"regular": [], "before-import": [], "before-restore": []}
    for path in _our_backups(folder):                           # newest first
        kind = _kind(path.name)
        kinds[kind if kind in kinds else "regular"].append(path)
    deleted = []
    for old in (kinds["regular"][keep:] + kinds["before-import"][KEEP_BEFORE_IMPORT:]
                + kinds["before-restore"][KEEP_BEFORE_RESTORE:]):
        try:
            old.unlink()
            deleted.append(old.name)
        except OSError:
            pass
    return deleted


def prune(keep=None) -> list[str]:
    """Delete the oldest backups beyond what is kept (the rule is at the top of this file). `keep` is the
    count for daily and manual backups together; at least one of those always stays."""
    with _LOCK:
        return _prune_folder(paths.backups_dir(), keep_count() if keep is None else keep)


def keep_rule() -> dict:
    keep = keep_count()
    return {"daily_and_manual": keep, "before_import": KEEP_BEFORE_IMPORT, "before_restore": KEEP_BEFORE_RESTORE,
            "text": "Kept: the newest %d daily and manual backups together, the newest %d copies made before "
                    "an import, and the newest %d copies made before a restore. Older ones are deleted. Each "
                    "kind is counted on its own, so imports never push out the daily backups."
                    % (keep, KEEP_BEFORE_IMPORT, KEEP_BEFORE_RESTORE)}


# ---------------------------------------------------------------------------------------------------- list

def _read_manifest(path: Path):
    try:
        with zipfile.ZipFile(path) as archive:
            if archive.getinfo(MANIFEST).file_size > LIMITS["manifest"]:
                return None
            data = json.loads(archive.read(MANIFEST).decode("utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, KeyError, ValueError, RecursionError, zipfile.BadZipFile):
        return None


def _describe(path: Path, where: str) -> dict | None:
    manifest = _read_manifest(path)
    if not manifest or manifest.get("app") != paths.APP_NAME:
        return None
    counts = manifest.get("counts") if isinstance(manifest.get("counts"), dict) else {}
    version = manifest.get("schema_version")
    return {"name": path.name, "size": path.stat().st_size, "created_at": manifest.get("created_at"),
            "reason": manifest.get("reason"), "counts": counts, "schema_version": version, "where": where,
            "can_restore": isinstance(version, int) and not isinstance(version, bool)
            and version <= db.SCHEMA_VERSION}


def list_backups() -> list[dict]:
    out, names = [], set()
    for path in _our_backups(paths.backups_dir()):
        info = _describe(path, "app")
        if info:
            out.append(info)
            names.add(path.name)
    extra, _ = _folder_state(owner_folder())
    if extra is not None and extra.resolve() != paths.backups_dir().resolve():
        for path in _our_backups(extra):
            if path.name not in names:
                info = _describe(path, "folder")
                if info:
                    out.append(info)
    out.sort(key=lambda info: _order(info["name"]), reverse=True)
    return out


def newest_time(kinds=None) -> datetime | None:
    """When the newest backup in the app's folder was made. kinds: only these kinds count."""
    for path in _our_backups(paths.backups_dir()):
        if kinds is not None and _kind(path.name) not in kinds:
            continue
        manifest = _read_manifest(path)
        try:
            return datetime.strptime(manifest["created_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except (TypeError, KeyError, ValueError):
            continue
    return None


def auto_if_due(now=None) -> dict | None:
    """Make the daily backup when the newest daily or manual one is older than a day (or there is none)."""
    with _LOCK:
        newest = newest_time(("auto", "manual"))
        now = now or datetime.now(timezone.utc)
        if newest is not None and now - newest < AUTO_AGE:
            return None
        return create("auto")


_started = False
_auto_stop = threading.Event()


def auto_loop(stop=None, every=AUTO_CHECK_SECONDS) -> None:
    """The daily backup while the app stays open: check now, then once an hour, until `stop` is set."""
    stop = _auto_stop if stop is None else stop
    while True:
        try:
            auto_if_due()
        except Exception:                                     # a failed automatic backup must not stop the app
            pass
        if stop.wait(every):
            return


def start_auto_backup() -> bool:
    """Start auto_loop() once per program run, on a background thread. Safe to call many times.
    Switched off when the environment says YGOCOL_NO_AUTO_BACKUP=1 (tests)."""
    global _started
    if _started or os.environ.get("YGOCOL_NO_AUTO_BACKUP") == "1":
        return False
    _started = True
    _auto_stop.clear()
    threading.Thread(target=auto_loop, name="auto-backup", daemon=True).start()
    return True


# ------------------------------------------------------------------------------------------------ validate

def _bad_member(name: str) -> bool:
    return (name.startswith(("/", "\\")) or "\\" in name or ":" in name or "\x00" in name
            or any(part in ("..", ".", "") for part in name.split("/")))


def _read_counted(archive, info, limit, sink) -> int:
    """Read one member block by block into sink(block). Stops with BackupError the moment more bytes come
    out than the zip stated for it, or than the limit allows."""
    done = 0
    try:
        with archive.open(info) as handle:
            while True:
                block = handle.read(MB)
                if not block:
                    break
                done += len(block)
                if done > info.file_size or done > limit:
                    raise BackupError("The backup file unpacks to more than it says. It was not restored.")
                sink(block)
    except (zipfile.BadZipFile, OSError, EOFError, RuntimeError, NotImplementedError):
        raise BackupError("The backup file is damaged. It was not restored.") from None
    if done != info.file_size:
        raise BackupError("The backup file is damaged. It was not restored.")
    return done


def validate(path) -> dict:
    """Check that a zip is one of this app's backups and safe to unpack. -> its manifest.
    Looks at names and stated sizes first, and reads the database only when those are in order."""
    path = Path(path)
    try:
        archive = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile):
        raise BackupError("This file is not a backup made by this app.") from None
    with archive:
        infos = archive.infolist()
        if len(infos) > LIMITS["members"]:
            raise BackupError("This zip holds more files than a backup of this app ever does. "
                              "It was not restored.")
        seen = {}
        for info in infos:
            name = info.filename
            # zipfile turns a backslash into a slash on Windows; orig_filename is what the zip really says
            raw = getattr(info, "orig_filename", name)
            if _bad_member(name) or _bad_member(raw) or info.is_dir() or stat.S_ISLNK(info.external_attr >> 16):
                raise BackupError("This zip has file names that point outside the backup. "
                                  "It was not restored.")
            if name in seen:
                raise BackupError("This zip holds the same file twice. It was not restored.")
            seen[name] = info
            if name in (MANIFEST, DB_MEMBER):
                continue
            photo = name[len(PHOTO_PREFIX):]
            if not (name.startswith(PHOTO_PREFIX) and photo_name_ok(photo)):
                raise BackupError("This file is not a backup made by this app (it holds %s)." % name[:60])
        if MANIFEST not in seen or DB_MEMBER not in seen:
            raise BackupError("This file is not a backup made by this app.")
        if seen[MANIFEST].file_size > LIMITS["manifest"]:
            raise BackupError("This file is not a backup made by this app.")
        if seen[DB_MEMBER].file_size > LIMITS["database"]:
            raise BackupError("The database in this zip is said to be %s. The most a restore takes is %s. "
                              "It was not restored." % (_size_words(seen[DB_MEMBER].file_size),
                                                        _size_words(LIMITS["database"])))
        for name, info in seen.items():
            if name.startswith(PHOTO_PREFIX) and info.file_size > LIMITS["photo"]:
                raise BackupError("A photo in this zip is said to be %s. The most a restore takes per photo "
                                  "is %s. It was not restored." % (_size_words(info.file_size),
                                                                   _size_words(LIMITS["photo"])))
        try:
            manifest = json.loads(archive.read(MANIFEST).decode("utf-8"))
        except (ValueError, RecursionError, zipfile.BadZipFile, OSError):
            raise BackupError("This file is not a backup made by this app.") from None
        if not isinstance(manifest, dict) or manifest.get("app") != paths.APP_NAME \
                or not isinstance(manifest.get("counts"), dict):
            raise BackupError("This file is not a backup made by this app.")
        version = manifest.get("schema_version")
        if isinstance(version, bool) or not isinstance(version, int) or manifest.get("format") != FORMAT:
            raise BackupError("This backup is in a form this version of the app does not know.")
        if version > db.SCHEMA_VERSION:
            raise BackupError("This backup was made by a newer version of the app (data version %d; this "
                              "app reads up to %d). Update the app first, then restore it."
                              % (version, db.SCHEMA_VERSION))
        digest = hashlib.sha256()
        _read_counted(archive, seen[DB_MEMBER], LIMITS["database"], digest.update)
        if digest.hexdigest() != manifest.get("db_sha256"):
            raise BackupError("The backup file is damaged (its database does not match its own "
                              "checksum). It was not restored.")
    return manifest


def find(name: str) -> Path:
    """A backup by its bare file name, in the app's folder or the owner's folder. Never a path."""
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise BackupError("That is not the name of a backup.")
    path = paths.backups_dir() / name
    if path.is_file():
        return path
    extra, _ = _folder_state(owner_folder())
    if extra is not None and (extra / name).is_file():
        return extra / name
    raise BackupError("That backup is not there any more.", 404)


# ------------------------------------------------------------------------------- the database in a backup

_shape = None


def schema_shape() -> dict:
    """What schema.sql makes: {"tables": {name: {columns}}, "triggers": {names}, "views": {names}}."""
    global _shape
    if _shape is None:
        conn = sqlite3.connect(":memory:")
        try:
            for statement in db._statements(db.SCHEMA_FILE.read_text(encoding="utf-8")):
                conn.execute(statement)
            rows = conn.execute("SELECT type, name FROM sqlite_master").fetchall()
            tables = {name: {r[1] for r in conn.execute("PRAGMA table_info(%s)" % _quote(name))}
                      for kind, name in rows if kind == "table" and not name.startswith("sqlite_")}
            _shape = {"tables": tables, "triggers": {name for kind, name in rows if kind == "trigger"},
                      "views": {name for kind, name in rows if kind == "view"}}
        finally:
            conn.close()
    return _shape


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def check_database(path) -> int:
    """Refuse (BackupError) a database file that is not this app's: not SQLite, damaged, a table or column
    of schema.sql missing, or a table, trigger or view schema.sql does not make. -> its data version.
    The file is opened read-only and nothing in it is run."""
    not_ours = "The database inside the backup is not this app's (%s). Nothing was changed."
    path = Path(path)
    try:
        with open(path, "rb") as handle:
            head = handle.read(16)
    except OSError:
        head = b""
    if head != b"SQLite format 3\x00":
        raise BackupError(not_ours % "it is not a database file")
    try:
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    except sqlite3.Error:
        raise BackupError("The database inside the backup is damaged. Nothing was changed.") from None
    try:
        try:
            conn.execute("PRAGMA trusted_schema = OFF")
            ok = conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            master = conn.execute("SELECT type, name FROM sqlite_master").fetchall()
        except sqlite3.Error:
            ok, version, master = False, 0, []
        if not ok:
            raise BackupError("The database inside the backup is damaged. Nothing was changed.")
        if version > db.SCHEMA_VERSION:
            raise BackupError("This backup was made by a newer version of the app. Nothing was changed.")
        if version < 1:
            raise BackupError(not_ours % "it has no data version")
        shape = schema_shape()
        found = {}
        for kind, name in master:
            if kind in ("trigger", "view"):
                if name not in shape[kind + "s"]:
                    raise BackupError(not_ours % ("it holds a hidden step, the %s %s, that this app never makes"
                                                  % (kind, str(name)[:40])))
            elif kind == "table" and not name.startswith("sqlite_"):
                if name not in shape["tables"]:
                    raise BackupError(not_ours % ("it holds a table this app never makes: %s" % str(name)[:40]))
                found[name] = True
        may_lack = set()
        for added, columns in ADDED_IN.items():
            if version < added:
                may_lack |= columns
        for table, columns in sorted(shape["tables"].items()):
            if table not in found:
                raise BackupError(not_ours % ("the table %s is missing" % table))
            try:
                have = {r[1] for r in conn.execute("PRAGMA table_info(%s)" % _quote(table))}
            except sqlite3.Error:
                raise BackupError("The database inside the backup is damaged. Nothing was changed.") from None
            missing = sorted(c for c in columns - have if (table, c) not in may_lack)
            if missing:
                raise BackupError(not_ours % ("the table %s lacks %s" % (table, ", ".join(missing)[:80])))
        return version
    finally:
        conn.close()


def _live_settings(keys) -> dict:
    """The stored rows of these settings in the live database ({} for a key with no row or when the live
    database cannot be read)."""
    out = {}
    try:
        conn = sqlite3.connect(str(paths.db_path()), timeout=30)
    except sqlite3.Error:
        return out
    try:
        for key in keys:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            if row is not None:
                out[key] = row[0]
    except sqlite3.Error:
        return {}
    finally:
        conn.close()
    return out


def carry_settings(saved_db) -> list[str]:
    """Make the settings in an unpacked backup safe to take over: the KEEP_ON_RESTORE settings get this
    PC's current values, and any other setting that does not pass the settings check is dropped.
    -> the names of the settings that were dropped."""
    current = _live_settings(KEEP_ON_RESTORE)
    dropped = []
    conn = sqlite3.connect(str(saved_db), isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        for key in KEEP_ON_RESTORE:
            conn.execute("DELETE FROM settings WHERE key = ?", (key,))
            if key in current:
                conn.execute("INSERT INTO settings (key, value) VALUES (?, ?)", (key, current[key]))
        try:
            from . import settings
        except ImportError:
            settings = None
        if settings is not None:
            defaults = json.loads(json.dumps(settings.DEFAULTS))
            for key, value in conn.execute("SELECT key, value FROM settings").fetchall():
                if key not in settings.DEFAULTS or key in KEEP_ON_RESTORE:
                    continue
                try:
                    settings._check(conn, key, json.loads(value), defaults)
                except (ValueError, TypeError, RecursionError):
                    conn.execute("DELETE FROM settings WHERE key = ?", (key,))
                    dropped.append(key)
        conn.execute("COMMIT")
        conn.execute("PRAGMA journal_mode = DELETE")
    finally:
        conn.close()
    return dropped


# ------------------------------------------------------------------------------------------------- restore

def restore(name: str) -> dict:
    with _LOCK:
        path = find(name)
        manifest = validate(path)                               # names, stated sizes, manifest, checksum
        work = _work_dir()
        try:
            saved_db = work / DB_MEMBER
            photo_work = work / "photos"
            photo_work.mkdir()
            with zipfile.ZipFile(path) as archive:
                infos = {info.filename: info for info in archive.infolist()}
                photo_infos = [info for name_, info in infos.items() if name_.startswith(PHOTO_PREFIX)]
                # the database is on disk twice for a moment (the work copy and the live one), photos once
                need = 2 * infos[DB_MEMBER].file_size + sum(info.file_size for info in photo_infos)
                free = shutil.disk_usage(str(paths.data_dir())).free
                if need + LIMITS["free_margin"] > free:
                    raise BackupError("There is not enough free disk space to restore this backup: it needs "
                                      "about %s and %s must stay free, but the drive has %s free. Nothing "
                                      "was changed." % (_size_words(need), _size_words(LIMITS["free_margin"]),
                                                        _size_words(free)))
                with open(saved_db, "wb") as out:
                    _read_counted(archive, infos[DB_MEMBER], LIMITS["database"], out.write)
                check_database(saved_db)                        # this app's schema, nothing hidden, not damaged
                for info in photo_infos:                        # all photos unpacked before anything is replaced
                    with open(photo_work / info.filename[len(PHOTO_PREFIX):], "wb") as out:
                        _read_counted(archive, info, LIMITS["photo"], out.write)
            dropped = carry_settings(saved_db)
            safety = create("before-restore", dest="")          # how things are now, kept in the app's folder
            source = sqlite3.connect(str(saved_db))
            try:
                live = sqlite3.connect(str(paths.db_path()), timeout=30)
                try:
                    live.execute("PRAGMA busy_timeout = 30000")
                    source.backup(live)                         # all or nothing, through SQLite itself
                except sqlite3.OperationalError:
                    raise BackupError("The database is busy (a refresh or a scan may be running). "
                                      "Nothing was changed: try again in a moment.", 409) from None
                finally:
                    live.close()
            finally:
                source.close()
            db.connect().close()                                # WAL back on; an older backup is upgraded here
            photos_dir, photos, photo_problems = paths.photos_dir(), 0, 0
            for entry in sorted(photo_work.iterdir()):
                try:
                    os.replace(entry, photos_dir / entry.name)
                    photos += 1
                except OSError:
                    photo_problems += 1                         # a photo that is open in another program
        finally:
            shutil.rmtree(work, ignore_errors=True)
        counts = manifest["counts"]
        message = ("Restored the backup from %s: %s cards in %s rows and %d photos are back. How things "
                   "were just before was saved as %s. Photos taken after that backup were left where they "
                   "are." % ((manifest.get("created_at") or "")[:10], _shown(counts.get("cards")),
                             _shown(counts.get("rows")), photos, safety["name"]))
        if photo_problems:
            message += (" %d photos could not be put back (they may be open in another program): restore "
                        "again to get them." % photo_problems)
        message += " The second backup folder and the Whatnot switch stay as they are on this PC."
        if dropped:
            message += " Settings in the backup that this app cannot use were left at their usual values."
        message += " " + NOT_INCLUDED
        return {"restored": {"name": name, "created_at": manifest.get("created_at"), "counts": counts,
                             "schema_version": manifest["schema_version"], "photos": photos},
                "safety_backup": safety["name"], "settings_dropped": dropped,
                "photos_not_restored": photo_problems, "message": message}


def _shown(value) -> str:
    return "?" if value is None else str(value)


def status() -> dict:
    """For the settings screen."""
    state = folder_status()
    backups = list_backups()
    rule = keep_rule()
    return {"backup_dir": state["backup_dir"], "backup_dir_ok": state["ok"],
            "backup_dir_message": state["message"], "backup_keep": keep_count(),
            "app_folder": str(paths.backups_dir()), "newest": backups[0] if backups else None,
            "count": len(backups),
            "when": "A backup is made by itself once a day while the app is open (it looks when the app "
                    "starts and then every hour), before every import and before every restore. You can "
                    "also make one any time.",
            "kept": rule["text"], "keep_rule": rule,
            "not_included": NOT_INCLUDED}
