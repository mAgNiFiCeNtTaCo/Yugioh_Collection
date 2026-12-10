"""Build Yu-Gi-Oh! Collection for Windows: an installer and a zip that needs no installing.

    .venv\\Scripts\\python.exe tools\\build_installer.py                build both (version: APP_VERSION)
    .venv\\Scripts\\python.exe tools\\build_installer.py --test         ... then test both (tools\\test_*.py)
    .venv\\Scripts\\python.exe tools\\build_installer.py --zip-only     only the zip
    .venv\\Scripts\\python.exe tools\\build_installer.py --show-scanner-pins
        print the scanner pack's exact versions as this PC has them (to refresh ygocol\\scanner_pins.txt)

Out:  dist\\YugiohCollection-Setup-<version>.exe   (Inno Setup 6, for this Windows user only, no admin)
      dist\\YugiohCollection-<version>-portable.zip (unzip, double-click "Start Yu-Gi-Oh! Collection")
The version is APP_VERSION in ygocol\\__init__.py.

Steps: python.org's embeddable Python (checked against PY_SHA256, kept in build\\cache), the light packages
(the app window and Pillow, pinned, from pypi.org, kept in build\\cache\\wheels) and pip go into
build\\stage\\python; the app (ygocol\\, web\\, assets\\, docs\\img\\, launch.pyw, run.py, README, HOW_TO_USE,
LICENSE, the notices) next to it; tools\\make_installer_art.py draws the installer's pictures into build\\art;
then Inno Setup compiles installer\\YugiohCollection.iss and the zip is written from the same stage.

The scanner (PyTorch and friends, about 1 GB) is NOT in either: the app downloads it when the owner asks
(ygocol\\scanpack.py). Nothing personal goes in: only the app's own file types are copied, the data folder
and .venv are never read, and the build stops if a file looks like data, a key or a card picture.
Downloads only from www.python.org and pypi.org (files.pythonhosted.org).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BUILD = os.path.join(ROOT, "build")
STAGE = os.path.join(BUILD, "stage")
CACHE = os.path.join(BUILD, "cache")
WHEELS = os.path.join(CACHE, "wheels")
ART = os.path.join(BUILD, "art")
DIST = os.path.join(ROOT, "dist")
ISS = os.path.join(ROOT, "installer", "YugiohCollection.iss")

PY_VERSION = "3.14.10"
PY_URL = "https://www.python.org/ftp/python/%s/python-%s-embed-amd64.zip" % (PY_VERSION, PY_VERSION)
# SHA-256 of that zip as python.org lists it (the same file the Shipping project checked on 2026-10-29). A different
# file stops the build; a new PY_VERSION needs its checksum added here first.
PY_SHA256 = {"3.14.10": "90905e64a840557d8c1bc4f5b74db3d7ee85e3ffb217611cac1c7813acea4159"}
PTH = "python314._pth"

# The light packages that go into the installer (the app window and pictures). The versions this app was
# tested with. pip is there so the app can download the scanner pack later.
LIGHT = ["pywebview==6.2.1", "pythonnet==3.2.1", "clr-loader==0.3.1", "cffi==2.1.1", "pycparser==3.11",
         "bottle==0.13.5", "proxy-tools==0.1.0", "typing-extensions==4.16.0", "pillow==13.0.0", "pip==26.2.2"]
FROM_SOURCE = ["proxy-tools==0.1.0"]               # one small pure-Python file; pypi.org has no wheel of it
# The scanner pack's top packages (for --show-scanner-pins); their whole tree is pinned in ygocol\scanner_pins.txt.
SCANNER_TOP = ["torch", "transformers", "numpy", "opencv-python-headless", "pillow-heif", "rapidocr", "onnxruntime",
               "rapidfuzz", "winrt-runtime", "winrt-Windows.Media.Ocr", "winrt-Windows.Globalization",
               "winrt-Windows.Graphics.Imaging", "winrt-Windows.Storage.Streams", "winrt-Windows.Foundation",
               "winrt-Windows.Foundation.Collections"]

APP_DIRS = ["ygocol", "web", "assets", os.path.join("docs", "img")]
APP_FILES = ["launch.pyw", "run.py", "README.md", "HOW_TO_USE.md"]
OK_TYPES = {".py", ".sql", ".txt", ".css", ".html", ".js", ".json", ".png", ".svg", ".ico", ".webmanifest"}
PICTURE_PLACES = ("assets/", "docs/img/", "web/phone/icon-")           # the only pictures that may go in
REFUSE = re.compile(r"(?i)(\.db$|\.db-|\.sqlite|\.env|\.key$|secret(?!store\.py$)|token|session|phone\.json$|"
                    r"\.jpe?g$|\.heic$|\.webp$|\.log$)")

ISCC = [os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Inno Setup 6", "ISCC.exe"),
        r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe", r"C:\Program Files\Inno Setup 6\ISCC.exe"]

NAME = "Yu-Gi-Oh! Collection"
START_BAT = r"""@echo off
rem Yu-Gi-Oh! Collection, the copy that needs no installing: starts it with its own Python and opens its window.
rem Its data (your collection, card pictures, backups) is kept in the "data" folder next to this file.
cd /d "%~dp0"
if not exist "python\pythonw.exe" (
  echo.
  echo   Unzip the whole zip file first: right-click it, choose Extract All, then double-click
  echo   "Start Yu-Gi-Oh! Collection" in the folder that makes.
  echo.
  pause
  exit /b 1
)
start "" "python\pythonw.exe" launch.pyw %*
"""
STOP_BAT = r"""@echo off
rem Stops Yu-Gi-Oh! Collection when it runs from this folder. Everything is saved.
cd /d "%~dp0"
start "" "python\pythonw.exe" launch.pyw --stop --only-this-copy %*
"""
PORTABLE_MARK = """This file tells Yu-Gi-Oh! Collection that it runs from the zip, without installing.
It then keeps all its data (your collection, card pictures, backups) in the "data" folder next to this file.
Delete this file and the app keeps its data in %LOCALAPPDATA%\\Yugioh_Collection\\data instead, like the installed app.
"""
PORTABLE_README = """Yu-Gi-Oh! Collection {version}: the copy that needs no installing

Getting started
1. Before you unzip it: right-click the zip file, choose Properties, tick "Unblock" at the
   bottom and click OK. (Skip this and Windows may warn you the first time. If it does, click
   "More info", then "Run anyway".)
2. Right-click the zip file, choose "Extract All" and pick a place to keep the app, for
   example your Documents folder. Don't start it from inside the zip.
3. Open the folder that makes and double-click "Start Yu-Gi-Oh! Collection". The app opens in
   its own window, with the Getting Started screen: it downloads the card list, prices,
   card pictures and (if you want it) the card scanner.

Your data
- Everything the app keeps (your collection, card pictures, scan photos, backups) goes in the
  "data" folder inside this folder. Keep that folder safe; the app's Backups tab can also
  copy backups to another drive.
- The installer's copy keeps its data somewhere else (%LOCALAPPDATA%\\Yugioh_Collection\\data),
  so the two do not share a collection.

Day to day
- Desktop icon: right-click "Start Yu-Gi-Oh! Collection", choose "Show more options", then
  "Send to" > "Desktop (create shortcut)".
- Closing the window keeps the app running in the background (for the phone page, the daily
  price refresh and the backups). To stop it, double-click "Stop Yu-Gi-Oh! Collection".
- To update: stop the app, unzip the new version, move the "data" folder from this folder into
  the new one, start the new one and delete this folder.
- To remove it: stop the app, then delete this folder (the "data" folder inside it too, if you
  no longer want your collection).
- How to use it: HOW_TO_USE.md, or "How to use" at the top of the app.

Free under the MIT licence (LICENSE.txt). The programs it includes are listed in
THIRD-PARTY-NOTICES.txt. Yu-Gi-Oh! is a trademark of Konami; this app is not made by or
affiliated with Konami, TCGplayer or YGOPRODeck.
"""


def say(msg):
    print(msg, flush=True)


def app_version() -> str:
    text = open(os.path.join(ROOT, "ygocol", "__init__.py"), encoding="utf-8").read()
    return re.search(r'^APP_VERSION = "([0-9]+\.[0-9]+\.[0-9]+)"', text, re.M).group(1)


def sha256(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ------------------------------------------------------------------------------------------------ Python

def python_zip() -> str:
    os.makedirs(CACHE, exist_ok=True)
    path = os.path.join(CACHE, os.path.basename(PY_URL))
    want = PY_SHA256.get(PY_VERSION)
    if not want:
        sys.exit("No checksum on record for Python %s: add python.org's SHA-256 to PY_SHA256 first." % PY_VERSION)
    if not os.path.isfile(path):
        say("Downloading " + PY_URL)
        with urllib.request.urlopen(PY_URL, timeout=120) as r, open(path + ".part", "wb") as f:
            shutil.copyfileobj(r, f)
        os.replace(path + ".part", path)
    got = sha256(path)
    if got != want:
        os.remove(path)
        sys.exit("The Python download does not match its known checksum (%s); not building." % got)
    return path


def pip(*args):
    cmd = [sys.executable, "-m", "pip", "--disable-pip-version-check", "--no-input", *args]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        sys.exit("pip failed: %s\n%s" % (" ".join(args[:3]), (r.stdout + r.stderr)[-2000:]))
    return r.stdout


def light_packages(site):
    """The light packages as ready-made wheels for Windows / Python 3.14 from pypi.org, kept in build\\cache."""
    os.makedirs(WHEELS, exist_ok=True)
    binary = [p for p in LIGHT if p not in FROM_SOURCE]
    pip("download", "--dest", WHEELS, "--only-binary=:all:", "--no-deps", "--platform", "win_amd64",
        "--python-version", "3.14", "--implementation", "cp", "--index-url", "https://pypi.org/simple", *binary)
    if FROM_SOURCE:                                   # pure Python, published as source only: made into a wheel here
        pip("wheel", "--no-deps", "--wheel-dir", WHEELS, "--index-url", "https://pypi.org/simple", *FROM_SOURCE)
    pip("install", "--no-index", "--find-links", WHEELS, "--no-deps", "--target", site, "--no-warn-script-location",
        *LIGHT)
    shutil.rmtree(os.path.join(site, "bin"), ignore_errors=True)
    for name in os.listdir(site):                     # pip --target leaves its own copies of console scripts
        if name.endswith(".exe"):
            os.remove(os.path.join(site, name))


def own_python(dest):
    py = os.path.join(dest, "python")
    with zipfile.ZipFile(python_zip()) as z:
        z.extractall(py)
    # The ._pth decides what Python looks at: its own files and the packages beside it, nothing else. No
    # "import site" line on purpose: with it, Python also reads this Windows user's own packages folder
    # (%APPDATA%\Python\Python314\site-packages), and a PC with PyTorch there would look as if the scanner were
    # installed. pip still installs into Lib\site-packages without it.
    with open(os.path.join(py, PTH), "w", encoding="utf-8", newline="\r\n") as f:
        f.write("python314.zip\n.\nLib\\site-packages\n")
    site = os.path.join(py, "Lib", "site-packages")
    os.makedirs(site, exist_ok=True)
    light_packages(site)
    say("  Python %s (embeddable) with %s" % (PY_VERSION, ", ".join(p.split("==")[0] for p in LIGHT)))


# ------------------------------------------------------------------------------------------------ the app

def app_files():
    """(source, relative path) for every file of the app that goes in. Stops the build on anything odd."""
    out, odd = [], []
    for rel_dir in APP_DIRS:
        base = os.path.join(ROOT, rel_dir)
        for folder, dirs, names in os.walk(base):
            dirs[:] = sorted(d for d in dirs if d != "__pycache__")
            for name in sorted(names):
                full = os.path.join(folder, name)
                rel = os.path.relpath(full, ROOT).replace("\\", "/")
                ext = os.path.splitext(name)[1].lower()
                if REFUSE.search(name) or ext not in OK_TYPES:
                    odd.append(rel)
                elif ext in (".png", ".ico") and not rel.startswith(PICTURE_PLACES):
                    odd.append(rel)
                elif os.path.getsize(full) > 5 * 1024 * 1024:
                    odd.append(rel + " (over 5 MB)")
                else:
                    out.append((full, rel))
    for rel in APP_FILES:
        out.append((os.path.join(ROOT, rel), rel))
    if odd:
        sys.exit("Not building: these files are not part of the app and would go into the public installer "
                 "(move them out of the project folder first):\n  " + "\n  ".join(odd))
    return out


GITHUB_ONLY = re.compile(r"^<!-- github-only.*?^<!-- /github-only -->\n?", re.M | re.S)


def readme_for_app(text):
    """README.md without its github-only block (banner, badges, screenshots: their pictures are not shipped)."""
    return GITHUB_ONLY.sub("", text.replace("\r\n", "\n")).lstrip("\n")


def copy_app_file(src, dest, rel):
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    if rel == "README.md":
        with open(src, encoding="utf-8") as f:
            text = readme_for_app(f.read())
        with open(dest, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        shutil.copystat(src, dest)
    else:
        shutil.copy2(src, dest)


def stage(version):
    say("%s %s" % (NAME, version))
    shutil.rmtree(STAGE, ignore_errors=True)
    os.makedirs(STAGE)
    for src, rel in app_files():
        copy_app_file(src, os.path.join(STAGE, rel), rel)
    shutil.copy2(os.path.join(ROOT, "LICENSE"), os.path.join(STAGE, "LICENSE.txt"))
    shutil.copy2(os.path.join(ROOT, "installer", "THIRD-PARTY-NOTICES.txt"), STAGE)
    own_python(STAGE)
    for bad in ("data", ".venv", "install.json", "portable.txt"):
        assert not os.path.exists(os.path.join(STAGE, bad)), bad
    files = sum(len(n) for _, _, n in os.walk(STAGE))
    size = sum(os.path.getsize(os.path.join(d, n)) for d, _, ns in os.walk(STAGE) for n in ns)
    say("  staged %d files, %.1f MB" % (files, size / 1e6))


def art():
    sys.path.insert(0, HERE)
    import make_installer_art
    made = make_installer_art.make(ART)
    say("  installer pictures: %d sizes" % len(made["large"]))
    return made


def build_installer(version):
    iscc = next((p for p in ISCC if os.path.isfile(p)), None)
    if not iscc:
        sys.exit("Inno Setup 6 is not installed (ISCC.exe not found).")
    made = art()
    os.makedirs(DIST, exist_ok=True)
    exe = os.path.join(DIST, "YugiohCollection-Setup-%s.exe" % version)
    if os.path.exists(exe):
        os.remove(exe)
    subprocess.run([iscc, "/Q", "/DAppVersion=" + version, "/DStage=" + STAGE, "/DOutDir=" + DIST,
                    "/DWizardImages=" + ",".join(made["large"]), "/DWizardSmallImages=" + ",".join(made["small"]),
                    ISS], check=True)
    return exe


def make_zip(version):
    os.makedirs(DIST, exist_ok=True)
    path = os.path.join(DIST, "YugiohCollection-%s-portable.zip" % version)
    extra = {"Start Yu-Gi-Oh! Collection.bat": START_BAT, "Stop Yu-Gi-Oh! Collection.bat": STOP_BAT,
             "READ ME FIRST.txt": PORTABLE_README.format(version=version), "portable.txt": PORTABLE_MARK}
    tmp = path + ".tmp"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name, text in extra.items():               # Windows line endings: .bat files need them
            z.writestr(name, text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8"))
        for folder, dirs, names in os.walk(STAGE):
            dirs.sort()
            for n in sorted(names):
                full = os.path.join(folder, n)
                z.write(full, os.path.relpath(full, STAGE).replace("\\", "/"))
    os.replace(tmp, path)
    return path


def show_scanner_pins():
    """The scanner pack's whole tree with this PC's versions (torch as its processor-only build)."""
    import importlib.metadata as md
    from packaging.markers import default_environment
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name
    skip = {canonicalize_name(p.split("==")[0]) for p in LIGHT}
    env, seen, todo = default_environment(), {}, list(SCANNER_TOP)
    while todo:
        name = canonicalize_name(todo.pop())
        if name in seen or name in skip:
            continue
        dist = md.distribution(name)
        seen[name] = dist.version
        for raw in dist.requires or []:
            req = Requirement(raw)
            if req.marker is None or req.marker.evaluate(dict(env, extra="")):
                todo.append(req.name)
    torch = seen.pop("torch", None)
    if torch:
        print("torch==%s+cpu" % torch.split("+")[0])
    for name in sorted(seen):
        print("%s==%s" % (name, seen[name]))


def main():
    ap = argparse.ArgumentParser(description="Build the installer and the no-install zip.")
    ap.add_argument("--test", action="store_true", help="test both after building (tools\\test_installer.py, "
                                                        "tools\\test_portable.py)")
    ap.add_argument("--zip-only", action="store_true", help="only the no-install zip")
    ap.add_argument("--show-scanner-pins", action="store_true", help="print the scanner pack's versions")
    a = ap.parse_args()
    if a.show_scanner_pins:
        return show_scanner_pins()
    version = app_version()
    stage(version)
    exe = None if a.zip_only else build_installer(version)
    zip_path = make_zip(version)
    record = {"version": version, "python": PY_VERSION}
    for label, path in (("installer", exe), ("zip", zip_path)):
        if path:
            record[label] = {"file": os.path.basename(path), "bytes": os.path.getsize(path), "sha256": sha256(path)}
            say("Built %s  (%.1f MB, SHA-256 %s)" % (path, os.path.getsize(path) / 1e6, record[label]["sha256"]))
    with open(os.path.join(DIST, "build-%s.json" % version), "w", encoding="utf-8") as f:
        json.dump(record, f, indent=1)
    if a.test:
        bad = []
        if exe and subprocess.run([sys.executable, os.path.join(HERE, "test_installer.py"), exe]).returncode:
            bad.append("installer")
        if subprocess.run([sys.executable, os.path.join(HERE, "test_portable.py"), zip_path]).returncode:
            bad.append("zip")
        if bad:
            sys.exit("The %s test failed." % " and ".join(bad))


if __name__ == "__main__":
    main()
