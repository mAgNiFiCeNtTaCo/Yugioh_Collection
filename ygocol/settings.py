"""The app's settings: one flat object with defaults and checks. Stdlib only.

    settings.get(conn) -> dict            every key, stored values over the defaults
    settings.get_value(conn, key)         one value
    settings.update(conn, changes) -> dict   checks and saves the given keys, answers the whole object

Stored in the `settings` table, one row per key, the value as JSON. Unknown keys are refused. Settings never
hold secrets (keys, PINs, tokens): those live in secrets.json (paths.secrets_path()).
A new key gets a default and a check here.
"""
from __future__ import annotations

import json

from . import db

CONDITIONS = ("NM", "LP", "MP", "HP", "DMG")
LANGUAGES = ("EN", "JP", "AE", "FR", "DE", "IT", "PT", "SP", "KR")

DEFAULTS = {
    "condition_factors": {"NM": 1.00, "LP": 0.85, "MP": 0.70, "HP": 0.50, "DMG": 0.35},
    "half_life_days": 14,
    "backup_dir": "",                 # "" = the app's own backups folder
    "backup_keep": 14,
    "whatnot_sales_enabled": False,
    "default_list_id": None,
    "default_language": "EN",
    "default_condition": "NM",
    "page_size": 60,
    "currency_display": "USD",
    "price_refresh_hours": 24,
    "keep_scan_photos": True,
    "scan_use_ollama": False,         # last-resort reading of a set code by a local AI model (slow)
    "tcg_photos": True,               # fetch and show TCGplayer's photo of the exact printing (owner's OK 2026-12-09)
    "card_art_background": True,      # card art, blurred and darkened, behind parts of the PC page (ygocol/artback.py)
    "notify_pc": True,                # a Windows pop-up when an alert fires (ygocol/notify.py)
}

LABELS = {
    "condition_factors": "The condition factors",
    "half_life_days": "The price half-life (days)",
    "backup_dir": "The backup folder",
    "backup_keep": "Backups to keep",
    "whatnot_sales_enabled": "Use my Whatnot sales",
    "default_list_id": "The default list",
    "default_language": "The default language",
    "default_condition": "The default condition",
    "page_size": "Cards per page",
    "currency_display": "The currency",
    "price_refresh_hours": "Hours between full refreshes",
    "keep_scan_photos": "Keep scan photos",
    "scan_use_ollama": "Use the local AI model to read hard set codes",
    "tcg_photos": "Show TCGplayer's photo of the exact printing",
    "card_art_background": "Card art in the background",
    "notify_pc": "Pop-ups on this PC for alerts",
}


class SettingsError(ValueError):
    """A setting that cannot be used. The message is plain words for the owner."""
    http_status = 400


def _whole(key, value, lo, hi):
    if isinstance(value, bool) or not isinstance(value, int):
        raise SettingsError("%s must be a whole number." % LABELS[key])
    if value < lo or value > hi:
        raise SettingsError("%s must be between %d and %d." % (LABELS[key], lo, hi))
    return value


def _yes_no(key, value):
    if not isinstance(value, bool):
        raise SettingsError("%s must be on or off." % LABELS[key])
    return value


def _factors(key, value, current):
    if not isinstance(value, dict):
        raise SettingsError("%s must be one number per condition." % LABELS[key])
    out = dict(current)
    for name, number in value.items():
        if name not in CONDITIONS:
            raise SettingsError("%s is not a condition. Use NM, LP, MP, HP or DMG." % str(name)[:20])
        if isinstance(number, bool) or not isinstance(number, (int, float)) or number != number:
            raise SettingsError("The factor for %s must be a number." % name)
        if number <= 0 or number > 2:
            raise SettingsError("The factor for %s must be more than 0 and at most 2." % name)
        out[name] = round(float(number), 4)
    return out


def _check(conn, key, value, current):
    if key == "condition_factors":
        return _factors(key, value, current[key])
    if key == "half_life_days":
        return _whole(key, value, 1, 365)
    if key == "backup_dir":
        if not isinstance(value, str):
            raise SettingsError("%s must be text." % LABELS[key])
        value = value.strip()
        if len(value) > 260 or any(ord(ch) < 32 for ch in value):
            raise SettingsError("%s is too long or has characters a folder name cannot have." % LABELS[key])
        if value and not (len(value) >= 3 and value[1:3] in (":\\", ":/")) and not value.startswith("\\\\"):
            raise SettingsError("%s must be a full path, for example E:\\Backups." % LABELS[key])
        return value
    if key == "backup_keep":
        return _whole(key, value, 1, 365)
    if key in ("whatnot_sales_enabled", "keep_scan_photos", "scan_use_ollama", "tcg_photos",
               "card_art_background", "notify_pc"):
        return _yes_no(key, value)
    if key == "default_list_id":
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            raise SettingsError("%s must be one of your lists." % LABELS[key])
        if conn.execute("SELECT 1 FROM lists WHERE list_id = ?", (value,)).fetchone() is None:
            raise SettingsError("That list does not exist any more. Pick another one.")
        return value
    if key == "default_language":
        if value not in LANGUAGES:
            raise SettingsError("%s must be one of: %s." % (LABELS[key], ", ".join(LANGUAGES)))
        return value
    if key == "default_condition":
        if value not in CONDITIONS:
            raise SettingsError("%s must be one of: %s." % (LABELS[key], ", ".join(CONDITIONS)))
        return value
    if key == "page_size":
        return _whole(key, value, 10, 200)
    if key == "currency_display":
        if value != "USD":
            raise SettingsError("Only US dollars (USD) can be shown for now.")
        return value
    if key == "price_refresh_hours":
        return _whole(key, value, 1, 168)
    raise SettingsError("Unknown setting: %s." % str(key)[:40])


def get(conn) -> dict:
    """Every setting. A stored value that no longer passes its check falls back to the default."""
    out = json.loads(json.dumps(DEFAULTS))
    for row in conn.execute("SELECT key, value FROM settings"):
        key = row["key"]
        if key not in DEFAULTS:
            continue
        try:
            out[key] = _check(conn, key, json.loads(row["value"]), out)
        except (ValueError, TypeError):
            pass
    return out


def get_value(conn, key):
    if key not in DEFAULTS:
        raise KeyError(key)
    return get(conn)[key]


def update(conn, changes) -> dict:
    """Check and save the given keys (others stay as they are). Nothing is saved when one key is refused."""
    if not isinstance(changes, dict):
        raise SettingsError("Send the settings as one object.")
    current = get(conn)
    cleaned = {}
    for key, value in changes.items():
        if not isinstance(key, str) or key not in DEFAULTS:
            raise SettingsError("Unknown setting: %s." % str(key)[:40])
        cleaned[key] = _check(conn, key, value, current)
    if cleaned:
        own_tx = not conn.in_transaction
        if own_tx:
            conn.execute("BEGIN IMMEDIATE")
        try:
            for key, value in cleaned.items():
                conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                             "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, json.dumps(value)))
        except BaseException:
            if own_tx:
                conn.execute("ROLLBACK")
            raise
        if own_tx:
            conn.execute("COMMIT")
    return get(conn)


__all__ = ["DEFAULTS", "SettingsError", "get", "get_value", "update", "db"]
