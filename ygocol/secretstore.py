"""The one door to secrets.json (the phone PIN, the PriceCharting key). Stdlib only.

    secretstore.read() -> dict                  {} when there is no file yet
    secretstore.update(fn) -> what fn returned  fn(data) changes the dict in place; it is then written back

Every reader and writer goes through one lock, so two parts of the app that each change their own entry
cannot write over each other's change. A file that is there but cannot be read as one JSON object raises
Damaged: it is never treated as empty and never overwritten blind (that would lose the other entries).
Nothing here logs or prints a value.
"""
from __future__ import annotations

import json
import os
import secrets
import threading
from pathlib import Path

from . import paths

_LOCK = threading.RLock()


class Damaged(ValueError):
    """secrets.json exists but is not one JSON object. The message never holds file content."""


def _path(path=None) -> Path:
    return Path(path) if path is not None else paths.secrets_path()


def _load(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, RecursionError):
        raise Damaged("The secrets file in the data folder is damaged.") from None
    if not isinstance(data, dict):
        raise Damaged("The secrets file in the data folder is damaged.")
    return data


def read(path=None) -> dict:
    """Every entry. Raises Damaged (a ValueError) or OSError when the file cannot be read."""
    with _LOCK:
        return _load(_path(path))


def update(fn, path=None):
    """Read, let fn(data) change the entries, write back: all under the one lock. Nothing is written when
    the file is damaged or fn raises."""
    path = _path(path)
    with _LOCK:
        data = _load(path)
        result = fn(data)
        tmp = path.with_name("%s.%s.tmp" % (path.name, secrets.token_hex(4)))
        try:
            tmp.write_bytes(json.dumps(data, indent=1).encode("utf-8"))
            os.replace(tmp, path)
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass
        return result
