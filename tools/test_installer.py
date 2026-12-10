"""Check a built installer end to end, without touching this PC's own Yu-Gi-Oh! Collection.

    .venv\\Scripts\\python.exe tools\\test_installer.py dist\\YugiohCollection-Setup-1.0.0.exe

Silent install into a temp folder (no Start menu entry, no desktop icon, no scanner download), checks what went in
and what Apps & features shows, starts the installed copy on port 5689 with a temp data folder (YGOCOL_PORT,
YGOCOL_DATA, YGOCOL_NO_DIALOG=1), checks the page, /api/status and that Getting Started opens (headless Edge),
stops it with its own launch.pyw --stop, uninstalls silently and checks the data folder is left. Before and after:
the Desktop and the Start menu hold the same shortcuts, and the app on 5680 is as it was (only a connect, no
request). Prints one line per check; exits 1 when one fails. Screenshots go to YGOCOL_WEB_SHOTS (default: temp).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PORT = 5689                                        # this station's test port; never 5680 / 5681
APP_ID = "{D746F669-0506-4713-BA87-E7FB1654AD17}"
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\%s_is1" % APP_ID
SHOTS = Path(os.environ.get("YGOCOL_WEB_SHOTS") or Path(tempfile.gettempdir()) / "ygocol-install-shots")
failed = []


def check(ok, what):
    print(("ok   " if ok else "FAIL ") + what, flush=True)
    if not ok:
        failed.append(what)
    return ok


def same(a, b) -> bool:
    """The same folder (one may be written in the short 8.3 form Windows gives temp folders)."""
    try:
        return os.path.samefile(str(a), str(b))
    except OSError:
        return os.path.normcase(os.path.realpath(str(a))) == os.path.normcase(os.path.realpath(str(b)))


def app_version():
    text = (ROOT / "ygocol" / "__init__.py").read_text(encoding="utf-8")
    return text.split('APP_VERSION = "', 1)[1].split('"', 1)[0]


def known_folder(guid):
    import ctypes
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD), ("d", ctypes.c_ubyte * 8)]
    import uuid
    u = uuid.UUID(guid)
    g = GUID(u.fields[0], u.fields[1], u.fields[2], (ctypes.c_ubyte * 8)(*u.bytes[8:]))
    out = ctypes.c_wchar_p()
    ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(out))
    path = out.value
    ctypes.windll.ole32.CoTaskMemFree(out)
    return Path(path)


def shortcuts():
    """Every shortcut on this user's Desktop and in their Start menu (they must be the same before and after)."""
    found = set()
    for guid in ("{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}", "{A77F5D77-2E2B-44C3-A6A2-ABA601054A51}"):
        base = known_folder(guid)
        for p in base.rglob("*.lnk"):
            try:
                found.add((str(p), p.stat().st_mtime_ns))
            except OSError:
                pass
    return found


def owners_app_answers():
    """Is something listening on the owner's port 5680? Only a connect: no request is sent to it."""
    try:
        with socket.create_connection(("127.0.0.1", 5680), timeout=1):
            return True
    except OSError:
        return False


def registered():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as k:
            return {name: winreg.QueryValueEx(k, name)[0] for name in
                    ("DisplayName", "DisplayVersion", "Publisher", "DisplayIcon", "InstallLocation")}
    except OSError:
        return None


def call(path, port=PORT):
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path))
    with urllib.request.urlopen(req, timeout=10) as r:
        body = r.read()
    return json.loads(body) if path.startswith("/api/") else body


def wait_up(seconds=60):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            return call("/api/status")
        except (OSError, urllib.error.URLError):
            time.sleep(0.5)
    return None


def wait_down(seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            with socket.create_connection(("127.0.0.1", PORT), timeout=0.5):
                time.sleep(0.3)
        except OSError:
            return True
    return False


def env_for(data=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("YGOCOL_", "PYTHON"))}
    env.update(YGOCOL_PORT=str(PORT), YGOCOL_NO_DIALOG="1")
    if data:
        env["YGOCOL_DATA"] = str(data)
    return env


def getting_started_shows(name):
    """Open the page in headless Edge and wait for the Getting Started screen. A screenshot goes to SHOTS."""
    sys.path.insert(0, str(ROOT / "tests"))
    from web import cdp
    if not cdp.find_edge():
        print("     (Microsoft Edge not found: the screen check is skipped)")
        return True
    browser = cdp.Browser(1400, 900)
    try:
        browser.goto("http://127.0.0.1:%d/" % PORT)
        browser.wait("document.documentElement.dataset.ready === '1'", what="the page to start", timeout=30)
        browser.wait("!!document.getElementById('getting-started')", what="Getting Started", timeout=15)
        steps = browser.js("document.querySelectorAll('.gs-step').length")
        browser.pump(0.5)
        SHOTS.mkdir(parents=True, exist_ok=True)
        browser.screenshot(SHOTS / (name + ".png"))
        return steps == 4
    except Exception as exc:                                       # noqa: BLE001
        print("     " + str(exc))
        return False
    finally:
        browser.close()


def start_and_check(app: Path, data: Path, label: str, bat=None):
    """Start the copy in `app` (its launch.pyw, or the zip's Start file), check it, stop it. Returns the status."""
    if bat:
        subprocess.run(["cmd", "/c", str(bat), "--quiet"], cwd=str(app.parent), env=env_for(), timeout=60,
                       stdin=subprocess.DEVNULL)
    else:
        subprocess.run([str(app / "python" / "python.exe"), str(app / "launch.pyw"), "--quiet"], cwd=str(app),
                       env=env_for(data), timeout=90, stdin=subprocess.DEVNULL)
    status = wait_up()
    if not check(status is not None, "%s starts on port %d" % (label, PORT)):
        log = data / "server.log"
        if log.is_file():
            print(log.read_text(encoding="utf-8", errors="replace")[-2000:])
        return None
    check(status.get("version") == app_version(), "it says version %s" % status.get("version"))
    check(b"<title>Yu-Gi-Oh! Collection</title>" in call("/"), "its page opens")
    check(status.get("scanner") == "off", "the scanner is off until it is downloaded (not taken from this PC's own Python)")
    where = call("/api/setup/where")
    check(same(where["app_folder"], app), "it runs from %s" % app)
    setup = call("/api/setup/status")
    check(setup["show"] and setup["began"], "Getting Started opens for its empty data folder")
    check(same(setup["data_dir"], data), "its data folder is %s" % setup["data_dir"])
    scanner = [r for r in setup["steps"] if r["id"] == "scanner"][0]
    check(scanner["state"] == "todo" and scanner["can_start"], "the scanner step can be started from the screen")
    check(setup["auto_start"] == [], "the scanner is not downloaded by itself (its box was not ticked)")
    check(getting_started_shows(label.replace(" ", "-")), "the Getting Started screen shows in the page")
    check((data / "collection.db").is_file(), "the collection database is in the data folder")
    return setup


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("installer")
    a = ap.parse_args()
    exe = Path(a.installer).resolve()
    if registered():
        sys.exit("Yu-Gi-Oh! Collection is installed on this PC with its installer. This test installs and removes a copy "
                 "under the same name, which would take the real one's entry in Apps & features with it: not run here.")
    base = Path(tempfile.mkdtemp(prefix="ygocol-insttest-"))
    app, data = base / "Yu-Gi-Oh Collection test", base / "data"
    before_links, owner_before = shortcuts(), owners_app_answers()
    try:
        code = subprocess.run([str(exe), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/NOICONS",
                               "/MERGETASKS=!desktopicon,!scanner", "/DIR=%s" % app, "/LOG=%s" % (base / "setup.log")],
                              timeout=600).returncode
        check(code == 0, "installs silently into %s" % app)
        check((app / "python" / "pythonw.exe").is_file() and (app / "launch.pyw").is_file(), "own Python and the app are there")
        for name in ("ygocol/scanner_pins.txt", "web/js/setup.js", "assets/app.ico", "docs/img", "README.md",
                     "HOW_TO_USE.md", "LICENSE.txt", "THIRD-PARTY-NOTICES.txt", "python/Lib/site-packages/webview",
                     "python/Lib/site-packages/PIL", "python/Lib/site-packages/pip"):
            check((app / name).exists(), "has " + name)
        check(not any((app / n).exists() for n in ("tests", "tools", "specs", "data", ".venv", "portable.txt",
                                                    "python/Lib/site-packages/torch", "python/Lib/site-packages/numpy")),
              "no tests, tools, notes, data, .venv or scanner packages")
        check(not list(app.rglob("*.jpg")) and not list(app.rglob("*.db")), "no card pictures and no database")
        info = json.loads((app / "install.json").read_text(encoding="utf-8"))
        check(info == {"version": app_version(), "scanner": False}, "install.json records the scanner choice: %s" % info)
        reg = registered() or {}
        check(reg.get("DisplayName") == "Yu-Gi-Oh! Collection" and reg.get("DisplayVersion") == app_version()
              and reg.get("Publisher") == "mAgNiFiCeNtTaCo" and str(reg.get("DisplayIcon", "")).endswith("assets\\app.ico"),
              "Apps & features shows name, version, publisher and icon: %s" % reg)
        check(shortcuts() == before_links, "no Start menu entry or desktop icon was made (/NOICONS, desktop icon off)")
        if start_and_check(app, data, "installed copy") is not None:
            out = subprocess.run([str(app / "python" / "python.exe"), str(app / "launch.pyw"), "--stop", "--only-this-copy"],
                                 capture_output=True, text=True, timeout=60, env=env_for(data), stdin=subprocess.DEVNULL).stdout
            check("Stopped" in out and wait_down(), "its launch.pyw --stop --only-this-copy (what the uninstaller runs) stops it (%s)" % out.strip())
        unins = app / "unins000.exe"
        code = subprocess.run([str(unins), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], timeout=300).returncode
        check(code == 0, "uninstalls silently")
        end = time.monotonic() + 60
        while unins.exists() and time.monotonic() < end:
            time.sleep(0.5)
        time.sleep(1)
        check(not (app / "launch.pyw").exists() and not (app / "python").exists(), "the program files are gone")
        check((data / "collection.db").is_file(), "the data folder is left as it was")
        check(registered() is None, "Apps & features no longer lists it")
        check(shortcuts() == before_links, "this PC's Desktop and Start menu shortcuts are unchanged")
        check(owners_app_answers() == owner_before, "the app on port 5680 is as it was (%s)" % ("running" if owner_before else "not running"))
    finally:
        if registered():                                            # a failed run must not leave the entry behind
            unins = app / "unins000.exe"
            if unins.exists():
                subprocess.run([str(unins), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], timeout=300)
                time.sleep(3)
        shutil.rmtree(base, ignore_errors=True)
    print("RESULT: %s" % ("all good" if not failed else "%d failed" % len(failed)))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
