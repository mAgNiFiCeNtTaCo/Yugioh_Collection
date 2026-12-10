"""Where the app keeps its files. One place, so tests can point everything at a temp folder.

The data folder is, in this order: set_data_dir(path), the YGOCOL_DATA environment variable, the `data`
folder next to the app when it runs from the no-install zip (a `portable.txt` file sits beside launch.pyw),
or %LOCALAPPDATA%\\Yugioh_Collection\\data. Tests must always use a temp folder.
"""
from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "Yugioh_Collection"
PC_PORT = 5680
PHONE_PORT = 5681

ROOT = Path(__file__).resolve().parent.parent      # the project (or installed) folder
WEB_DIR = ROOT / "web"
PORTABLE_MARK = "portable.txt"                      # only the no-install zip has it

_override: Path | None = None


def set_data_dir(path) -> None:
    global _override
    _override = Path(path) if path else None


def portable() -> bool:
    """Runs from the no-install zip: its data lives in a `data` folder next to it."""
    return (ROOT / PORTABLE_MARK).is_file()


def bundled() -> bool:
    """Runs on its own copy of Python (the installer or the zip), not from a project folder with .venv."""
    return (ROOT / "python" / "python.exe").is_file()


def data_dir() -> Path:
    if _override is not None:
        base = _override
    elif os.environ.get("YGOCOL_DATA"):
        base = Path(os.environ["YGOCOL_DATA"])
    elif portable():
        base = ROOT / "data"
    else:
        local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        base = Path(local) / APP_NAME / "data"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _sub(name: str) -> Path:
    p = data_dir() / name
    p.mkdir(parents=True, exist_ok=True)
    return p


def db_path() -> Path:
    return data_dir() / "collection.db"


def img_dir(kind: str) -> Path:
    """kind: 'small' (268x391 whole card) or 'cropped' (artwork only): files are <image_id>.jpg.
    'tcg': TCGplayer's photo of one exact printing, files are <product_id>.jpg (ygocol/tcgphoto.py)."""
    if kind not in ("small", "cropped", "tcg"):
        raise ValueError(kind)
    p = _sub("img") / kind
    p.mkdir(parents=True, exist_ok=True)
    return p


def photos_dir() -> Path:
    return _sub("photos")


def cache_dir() -> Path:
    return _sub("cache")


def backups_dir() -> Path:
    return _sub("backups")


def index_dir() -> Path:
    """The scanner's picture index (embeddings)."""
    return _sub("index")


def secrets_path() -> Path:
    """API keys and the phone PIN. Never committed, never printed, never logged."""
    return data_dir() / "secrets.json"
