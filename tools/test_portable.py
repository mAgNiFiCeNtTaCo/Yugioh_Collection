"""Check the no-install zip the way the owner would use it:

    .venv\\Scripts\\python.exe tools\\test_portable.py dist\\YugiohCollection-1.0.0-portable.zip

Unzips it into a temp folder whose name has spaces and a "!" in it, checks what is inside (own Python, the Start
and Stop files, READ ME FIRST, portable.txt, nothing personal), starts it with its own "Start Yu-Gi-Oh!
Collection.bat" on port 5689 (YGOCOL_PORT, YGOCOL_NO_DIALOG=1; no YGOCOL_DATA, so the zip picks its own
folder), checks its data lands in the "data" folder next to it and that Getting Started opens, stops it with its
own "Stop Yu-Gi-Oh! Collection.bat", and checks the Desktop, the Start menu and the app on 5680 are as they were.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_installer as ti  # noqa: E402  (the same checks and helpers)


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    path = Path(sys.argv[1]).resolve()
    base = Path(tempfile.mkdtemp(prefix="ygocol-ziptest-"))
    home = base / "My Yu-Gi-Oh! Collection"
    check = ti.check
    before_links, owner_before = ti.shortcuts(), ti.owners_app_answers()
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            check(z.testzip() is None, "the zip reads back whole (%d files)" % len(names))
            z.extractall(home)
        for name in ("Start Yu-Gi-Oh! Collection.bat", "Stop Yu-Gi-Oh! Collection.bat", "READ ME FIRST.txt",
                     "portable.txt", "launch.pyw", "run.py", "python/pythonw.exe", "python/python314._pth",
                     "web/index.html", "web/js/setup.js", "ygocol/scanner_pins.txt", "LICENSE.txt",
                     "THIRD-PARTY-NOTICES.txt", "README.md", "HOW_TO_USE.md"):
            check(name in names, "has " + name)
        check(not any(n.startswith(("data/", "tests/", "tools/", "specs/", ".venv/")) or n == "install.json"
                      or n.endswith((".db", ".jpg")) for n in names), "no data folder, tests, tools, notes, database or card pictures")
        pth = (home / "python" / "python314._pth").read_text(encoding="utf-8")
        check("import site" not in pth, "its Python reads nothing of this Windows user's own Python")
        for bat in ("Start Yu-Gi-Oh! Collection.bat", "Stop Yu-Gi-Oh! Collection.bat"):
            raw = (home / bat).read_bytes()
            check(b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b""), bat + " has Windows line endings")
        readme = (home / "READ ME FIRST.txt").read_text(encoding="utf-8")
        check('"data" folder' in readme and "Unblock" in readme, "READ ME FIRST says where the data goes and how to unblock")
        data = home / "data"
        if ti.start_and_check(home, data, "zip copy", bat=home / "Start Yu-Gi-Oh! Collection.bat") is not None:
            check(ti.call("/api/setup/status")["portable"], "it knows it runs from the zip")
            subprocess.run(["cmd", "/c", str(home / "Stop Yu-Gi-Oh! Collection.bat")], cwd=str(base), env=ti.env_for(),
                           timeout=60, stdin=subprocess.DEVNULL)
            check(ti.wait_down(30), "Stop Yu-Gi-Oh! Collection stops it")
        check((data / "collection.db").is_file(), "its collection is in the data folder next to it")
        check(ti.shortcuts() == before_links, "this PC's Desktop and Start menu shortcuts are unchanged")
        check(ti.owners_app_answers() == owner_before, "the app on port 5680 is as it was")
    finally:
        if not ti.wait_down(1):                                     # a failed check must not leave it running
            subprocess.run([str(home / "python" / "python.exe"), str(home / "launch.pyw"), "--stop", "--quiet"],
                           cwd=str(home), env=ti.env_for(), timeout=60, stdin=subprocess.DEVNULL)
            ti.wait_down(20)
        time.sleep(1)
        shutil.rmtree(base, ignore_errors=True)
    print("RESULT: %s" % ("all good" if not ti.failed else "%d failed" % len(ti.failed)))
    sys.exit(1 if ti.failed else 0)


if __name__ == "__main__":
    main()
