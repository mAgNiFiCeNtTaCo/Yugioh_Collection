"""The card scanner. The only package that may import heavy libraries (numpy, cv2, PIL, torch ...).

This file itself is light: importing ygocol.scan never loads them. Use available() to ask whether the
scanner can run on this PC, and status() for the word /api/status shows.
"""
from __future__ import annotations

import importlib.util

NEEDED = ("numpy", "cv2", "PIL")                 # without these nothing works
NEEDED_FOR_MATCHING = ("torch", "transformers")  # without these there is no picture match

_checked: tuple[bool, str] | None = None
_forced_off: str | None = None                   # tests switch the scanner off with this
_forced_on = False                               # tests with a fake pipeline need no heavy packages


def force_off(reason: str | None) -> None:
    """Tests: pretend the heavy packages are missing (reason text), or None to undo."""
    global _forced_off, _checked
    _forced_off = reason
    _checked = None


def force_on(on: bool = True) -> None:
    """Tests: treat the scanner as installed (a fake pipeline does the work)."""
    global _forced_on, _checked
    _forced_on = bool(on)
    _checked = None


def available() -> tuple[bool, str]:
    """(True, "") when the scanner's packages are installed, else (False, plain reason)."""
    global _checked
    if _forced_off:
        return False, _forced_off
    if _forced_on:
        return True, ""
    if _checked is None:
        missing = []
        for name in NEEDED + NEEDED_FOR_MATCHING:
            try:
                if importlib.util.find_spec(name) is None:
                    missing.append(name)
            except (ImportError, ValueError):
                missing.append(name)
        if missing:
            from .. import paths
            if paths.bundled():                  # the installer's or the zip's copy: one button does it
                how = ("To add it, open Backups and Settings, press Getting Started and download the card "
                       "scanner (about 1 GB).")
            else:
                how = ("To install them, open a command window in the project folder and run: "
                       ".venv\\Scripts\\python.exe -m pip install -r requirements.txt.")
            _checked = (False, "The scanner is switched off: this PC is missing program parts it needs ("
                        + ", ".join(missing) + "). " + how + " Until then, add cards by search.")
        else:
            _checked = (True, "")
    return _checked


def recheck() -> None:
    """Look for the scanner's packages again (they were just installed while the app runs)."""
    global _checked
    importlib.invalidate_caches()
    _checked = None


def status() -> str:
    """'ready' | 'loading' | 'off' for /api/status. Starts loading the model in the background."""
    ok, _ = available()
    if not ok:
        return "off"
    from . import worker
    return worker.get_worker().state(start=True)
