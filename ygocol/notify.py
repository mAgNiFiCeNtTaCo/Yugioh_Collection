"""Tells the owner about new alerts (ygocol/alerts.py) in up to three places:

- a Windows pop-up on this PC (setting notify_pc, on unless switched off),
- a notification on the iPhone: the phone page signs up through Web Push (ygocol/webpush.py), and the
  message goes through Apple's push service, encrypted so only that phone can read it,
- a message in a Discord channel of the owner's, through a webhook address they made and pasted in.

Only the running app sends: server.main calls start() on the real port. Tests, copies on test ports and the
installer's checks never send anything. What is sent is the alert lines (card, set code, rarity, the move and
the value per copy); never costs, gains, the PIN or keys. The Discord address and the phone sign-ups are
secrets: they live in secrets.json through secretstore.py and are never shown back on any page.

Each new alert is announced once: notify_state.json in the data folder remembers the last one sent.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import subprocess
import threading
from xml.sax.saxutils import escape

from . import db, net, paths, secretstore, settings, webpush

log = logging.getLogger("ygocol.notify")

ENABLED = False
APP_ID = "YugiohCollection.App"     # the same Windows app id as ygocol/desktop.py and the shortcuts
APP_NAME = "Yu-Gi-Oh! Collection"
PHONE_LIMIT = 10                    # phone sign-ups kept; the oldest goes first
PER_MESSAGE = 4                     # alert lines in one message; the rest are counted
_LOCK = threading.Lock()

# A Windows pop-up from PowerShell's built-in Windows notification classes. The text comes in through
# environment variables, never through the command line, so no card name can change the command.
_POPUP_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml($env:YGOCOL_POPUP_XML)
$toast = New-Object Windows.UI.Notifications.ToastNotification $xml
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:YGOCOL_POPUP_APP).Show($toast)
"""


class NotifyError(ValueError):
    """Something the owner typed or the phone sent that cannot be used. Plain words."""
    http_status = 400


# ---------------------------------------------------------------------------------------------- state
def _state_path():
    return paths.data_dir() / "notify_state.json"


def _read_state() -> dict:
    try:
        data = json.loads(_state_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(state: dict) -> None:
    path = _state_path()
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _newest_event(conn) -> int:
    return conn.execute("SELECT COALESCE(MAX(event_id), 0) FROM alert_events").fetchone()[0]


def start() -> None:
    """Called once by the running app. From now on new alerts are sent; older ones never are."""
    global ENABLED
    conn = db.connect()
    try:
        with _LOCK:
            state = _read_state()
            if not isinstance(state.get("last_event_id"), int):
                state["last_event_id"] = _newest_event(conn)
                _write_state(state)
    finally:
        conn.close()
    ENABLED = True


def soon() -> None:
    """Send what is new, in the background (alerts.check calls this after writing events)."""
    if ENABLED:
        threading.Thread(target=_send_quietly, name="ygocol-notify", daemon=True).start()


def _send_quietly() -> None:
    try:
        send_new()
    except Exception:                                                   # noqa: BLE001
        log.exception("sending the alert notifications failed")


# ---------------------------------------------------------------------------------------------- messages
def message(texts: list) -> tuple:
    """(title, body) for one or more alert lines."""
    banlist = all(t.startswith("Banlist change") for t in texts)
    if len(texts) == 1:
        title = "Banlist alert" if banlist else "Price alert"
    else:
        title = "%d alerts" % len(texts) if not banlist else "%d banlist alerts" % len(texts)
    lines = list(texts[:PER_MESSAGE])
    if len(texts) > PER_MESSAGE:
        lines.append("And %d more on the Value tab." % (len(texts) - PER_MESSAGE))
    return title, "\n".join(lines)


def send_new(conn=None, *, client=None, popup=None) -> dict:
    """Send every alert event newer than the last one sent and not yet seen on the page.
    Returns {"sent": how many alert lines, "results": {place: "sent" | what went wrong}}."""
    own = conn is None
    conn = conn or db.connect()
    try:
        with _LOCK:
            state = _read_state()
            last = state.get("last_event_id") if isinstance(state.get("last_event_id"), int) else 0
            rows = conn.execute("SELECT event_id, text FROM alert_events WHERE event_id > ? AND seen = 0"
                                " ORDER BY event_id", (last,)).fetchall()
            newest = _newest_event(conn)
            if not rows:
                if newest != last:
                    state["last_event_id"] = newest
                    _write_state(state)
                return {"sent": 0, "results": {}}
            title, body = message([r["text"] for r in rows])
            results = deliver(conn, title, body, client=client, popup=popup)
            state["last_event_id"] = newest
            state["last"] = {"at": db.now_iso(), "alerts": len(rows), "results": results}
            _write_state(state)
            return {"sent": len(rows), "results": results}
    finally:
        if own:
            conn.close()


def send_test(conn, *, client=None, popup=None) -> dict:
    """A test message to every place that is set up."""
    return deliver(conn, "Test from %s" % APP_NAME,
                   "Price alerts will show up like this. Set the percent on the Value tab, under Alerts.",
                   client=client, popup=popup)


def deliver(conn, title: str, body: str, *, client=None, popup=None) -> dict:
    """Send one message everywhere that is on. {place: "sent" | plain words of what went wrong}.
    One place failing never stops the others."""
    client = client or net.default_client()
    results = {}
    if settings.get_value(conn, "notify_pc"):
        try:
            (popup or show_popup)(title, body)
            results["pc"] = "sent"
        except Exception as exc:                                        # noqa: BLE001
            results["pc"] = _words(exc, "Windows did not show the pop-up.")
    try:
        secret = secretstore.read()
    except (OSError, ValueError):
        secret = {}
        results["setup"] = "The secrets file in the data folder cannot be read."
    phones = [p for p in (secret.get("push_phones") or []) if isinstance(p, dict)]
    if phones:
        results["phone"] = _push(phones, title, body, client)
    hook = secret.get("discord_webhook")
    if isinstance(hook, str) and hook:
        try:
            _discord(hook, title, body, client)
            results["discord"] = "sent"
        except net.NetError as exc:
            if exc.status == 404:
                results["discord"] = "Discord says that webhook no longer exists. Make a new one and paste it in."
            else:
                results["discord"] = _words(exc, "Discord did not take the message.")
    for place, outcome in results.items():
        if outcome != "sent":
            log.warning("notification to %s: %s", place, outcome)
    return results


def _words(exc, fallback: str) -> str:
    text = str(exc).strip()
    return text[:300] if text else fallback


# ---------------------------------------------------------------------------------------------- the PC
def show_popup(title: str, body: str) -> None:
    """A Windows notification in the corner of the screen, under the app's own name."""
    if os.name != "nt":
        raise RuntimeError("Pop-ups work on Windows only.")
    xml = ('<toast><visual><binding template="ToastGeneric"><text>%s</text><text>%s</text></binding></visual>'
           '</toast>' % (escape(title[:120]), escape(body[:900])))
    env = dict(os.environ, YGOCOL_POPUP_XML=xml, YGOCOL_POPUP_APP=APP_ID)
    script = base64.b64encode(_POPUP_SCRIPT.encode("utf-16-le")).decode("ascii")
    done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                           "-EncodedCommand", script], env=env, capture_output=True, timeout=60,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if done.returncode != 0:
        raise RuntimeError("Windows did not show the pop-up (check that notifications are on for the app "
                           "in Windows Settings, System, Notifications).")


# ---------------------------------------------------------------------------------------------- the phone
def public_key() -> str:
    """The key the phone page signs up with. Made once and kept in secrets.json."""
    def ensure(data):
        if not isinstance(data.get("push_vapid"), str):
            data["push_vapid"] = webpush.new_private_key()
        return data["push_vapid"]
    return webpush.public_key_b64(secretstore.update(ensure))


def add_phone(endpoint, p256dh, auth) -> int:
    """Keep one phone's sign-up. Returns how many phones are signed up."""
    if not all(isinstance(x, str) and 0 < len(x) <= 600 for x in (endpoint, p256dh, auth)):
        raise NotifyError("That is not a working notification sign-up.")
    try:
        host = net.check_send_url(endpoint)
    except net.Refused:
        host = None
    if host != "web.push.apple.com":
        raise NotifyError("Notifications work on an iPhone (iOS 16.4 or newer), with the app opened from its "
                          "home screen icon.")
    try:
        webpush.check_subscription(p256dh, auth)
    except ValueError as exc:
        raise NotifyError(str(exc)) from None

    def keep(data):
        phones = [p for p in (data.get("push_phones") or []) if isinstance(p, dict) and p.get("endpoint") != endpoint]
        phones.append({"endpoint": endpoint, "p256dh": p256dh, "auth": auth, "added": db.now_iso()})
        data["push_phones"] = phones[-PHONE_LIMIT:]
        return len(data["push_phones"])
    return secretstore.update(keep)


def drop_phone(endpoint) -> int:
    def drop(data):
        data["push_phones"] = [p for p in (data.get("push_phones") or [])
                               if isinstance(p, dict) and p.get("endpoint") != endpoint]
        return len(data["push_phones"])
    return secretstore.update(drop)


def drop_phones() -> None:
    """Every phone stops getting notifications (also done when a new PIN is made)."""
    def drop(data):
        data.pop("push_phones", None)
    try:
        secretstore.update(drop)
    except (OSError, ValueError):
        log.warning("the phone notification sign-ups could not be removed")


def phone_known(endpoint) -> bool:
    try:
        return any(isinstance(p, dict) and p.get("endpoint") == endpoint
                   for p in (secretstore.read().get("push_phones") or []))
    except (OSError, ValueError):
        return False


def _push(phones, title, body, client) -> str:
    try:
        private = secretstore.read().get("push_vapid")
    except (OSError, ValueError):
        private = None
    if not isinstance(private, str):
        return "The phone's notification key is missing. Turn notifications on again on the phone."
    payload = json.dumps({"title": title, "body": body}).encode("utf-8")
    sent, gone, trouble = 0, [], []
    for phone in phones:
        endpoint = phone.get("endpoint", "")
        try:
            data = webpush.encrypt(payload, phone.get("p256dh", ""), phone.get("auth", ""))
            client.post(endpoint, data, headers=webpush.headers(endpoint, private))
            sent += 1
        except net.Refused:
            gone.append(endpoint)
        except net.NetError as exc:
            if exc.status in (404, 410):            # the phone signed out of notifications or was reset
                gone.append(endpoint)
            else:
                trouble.append(_words(exc, "Apple's push service did not take the message."))
        except ValueError:
            gone.append(endpoint)
    for endpoint in gone:
        drop_phone(endpoint)
    if trouble:
        return trouble[0]
    if not sent:
        return "No phone takes notifications any more. Turn them on again on the phone."
    return "sent"


# ---------------------------------------------------------------------------------------------- Discord
_DISCORD = re.compile(r"https://(?:(?:canary|ptb)\.)?discord(?:app)?\.com(/api/webhooks/[0-9]+/[A-Za-z0-9_\-]+)/?")


def set_discord(url) -> None:
    """Keep the owner's Discord webhook address (checked, never shown back)."""
    found = _DISCORD.fullmatch(url.strip()) if isinstance(url, str) else None
    if not found:
        raise NotifyError("Paste the webhook address Discord gave you. It starts with "
                          "https://discord.com/api/webhooks/")
    address = "https://discord.com" + found.group(1)
    try:
        net.check_send_url(address)
    except net.Refused as exc:
        raise NotifyError(str(exc)) from None

    def keep(data):
        data["discord_webhook"] = address
    secretstore.update(keep)


def drop_discord() -> None:
    def drop(data):
        data.pop("discord_webhook", None)
    secretstore.update(drop)


def _discord(address, title, body, client) -> None:
    def plain(text):            # card names are text, not Discord formatting
        return re.sub(r"([\\*_~`|>\[\]])", r"\\\1", text)
    content = ("**%s**\n%s" % (plain(title), plain(body)))[:1900]
    data = json.dumps({"username": APP_NAME, "content": content, "allowed_mentions": {"parse": []}}).encode("utf-8")
    client.post(address, data, headers={"Content-Type": "application/json"})


# ---------------------------------------------------------------------------------------------- the page
def status(conn) -> dict:
    """What the Settings page shows. Never the Discord address or a phone's sign-up."""
    try:
        secret = secretstore.read()
        readable = True
    except (OSError, ValueError):
        secret, readable = {}, False
    last = _read_state().get("last")
    return {"running": ENABLED, "pc": bool(settings.get_value(conn, "notify_pc")),
            "phones": len([p for p in (secret.get("push_phones") or []) if isinstance(p, dict)]),
            "discord": bool(secret.get("discord_webhook")), "secrets_readable": readable,
            "last": last if isinstance(last, dict) else None}
