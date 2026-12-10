"""Take the guide's pictures of the owner's own running app, for the "How to use" page. They stay on this PC.

    .venv\\Scripts\\python.exe tools\\private_guide.py            take them again
    .venv\\Scripts\\python.exe tools\\private_guide.py --clear    remove them (the page shows the made-up ones)

The project's guide (HOW_TO_USE.md, docs/img/) shows made-up cards: the project is meant to go public and the card
art is Konami's. These pictures show the owner's real cards, so they are kept in the data folder's guide\\img\\
and are never copied into the project.

Only looks: it opens screens and the card page, types a card name in Add's search and opens the form. It never
presses a button that saves, changes or deletes anything, and every request it makes is a GET. It checks that
afterwards and says so.
"""
from __future__ import annotations

import argparse
import shutil
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from ygocol import paths  # noqa: E402

BASE = "http://127.0.0.1:%d" % paths.PC_PORT


def running() -> bool:
    try:
        with urllib.request.urlopen(BASE + "/api/status", timeout=5) as r:
            return r.status == 200
    except OSError:
        return False


def take(out: Path) -> list:
    from web import cdp
    made, skipped = [], []
    b = cdp.Browser(1400, 900)
    try:
        def shot(name):
            b.pump(0.6)
            b.screenshot(str(out / (name + ".png")))
            made.append(name)

        def tab(name):
            b.goto(BASE + "/#" + name)
            b.wait("document.documentElement.dataset.ready === '1'", timeout=30, what="the app")

        tab("collection")
        b.wait("document.querySelectorAll('#col-results .tile').length > 0", timeout=30, what="your cards")
        b.wait("Array.from(document.querySelectorAll('#col-results img')).every(i => i.complete)", timeout=30)
        shot("collection-grid")

        b.js("document.querySelector('#col-results .tile').click()")
        b.wait("!document.querySelector('#card-panel').hidden", timeout=20, what="the card page")
        b.wait("Array.from(document.querySelectorAll('#card-panel img')).every(i => i.complete)", timeout=20)
        shot("card-printing-photo")
        if b.js("!!document.querySelector('#est-sentence')"):
            b.js("document.querySelector('#est-sentence').scrollIntoView({block: 'start'})")
            shot("card-estimate")
        else:
            skipped.append("card-estimate")
        b.key("Escape")

        tab("value")
        b.wait("document.querySelector('#value-summary') && document.querySelector('#value-summary').textContent.length > 20", timeout=30)
        shot("value")

        tab("settings")
        b.wait("document.querySelector('#tab-settings').textContent.length > 50", timeout=30)
        shot("settings")

        tab("review")
        b.pump(2)
        if b.js("document.querySelectorAll('#tab-review img').length > 0") and \
                not b.js("document.querySelector('#tab-review').innerText.includes('Nothing to review')"):
            shot("review")
        else:
            skipped.append("review (nothing waiting in Review)")

        tab("add")
        b.wait("document.querySelector('#tab-add .search-input')", timeout=20)
        b.js("document.querySelector('#tab-add .search-input').focus()")
        b.type("Blue-Eyes White Dragon")
        b.wait("document.querySelectorAll('#tab-add .card-pick').length > 0", timeout=20, what="search results")
        b.js("(Array.from(document.querySelectorAll('#tab-add .card-pick')).find(p => p.textContent.includes('Blue-Eyes White Dragon')) || document.querySelector('#tab-add .card-pick')).click()")
        b.wait("document.querySelectorAll('#tab-add .pick-row').length > 0", timeout=20, what="the set codes")
        b.pump(1)
        shot("add-which-version")
        b.js("document.querySelector('#tab-add .pick-row').click()")
        b.wait("document.querySelector('#confirm') && !document.querySelector('#confirm').hidden", timeout=20, what="the form")
        shot("add-confirm")

        b.pump(0.3)
        changed = [e["params"]["request"]["method"] + " " + e["params"]["request"]["url"] for e in b.events
                   if e.get("method") == "Network.requestWillBeSent"
                   and e["params"]["request"].get("method") not in ("GET", "HEAD", "OPTIONS")]
    finally:
        b.close()
    return made, skipped, changed


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Take the guide's pictures of your own app (kept on this PC).")
    parser.add_argument("--clear", action="store_true", help="remove them")
    args = parser.parse_args(argv)
    out = paths.data_dir() / "guide" / "img"
    if args.clear:
        shutil.rmtree(out, ignore_errors=True)
        print("Removed the pictures of your app. The How to use page shows the made-up ones again.")
        return 0
    if not running():
        print("Yu-Gi-Oh! Collection is not running. Open it first, then run this again.")
        return 1
    out.mkdir(parents=True, exist_ok=True)
    made, skipped, changed = take(out)
    print("Took %d pictures of your app in %s: %s" % (len(made), out, ", ".join(made)))
    if skipped:
        print("Not taken: %s" % "; ".join(skipped))
    if changed:
        print("WARNING: the page sent requests that are not plain looks: %s" % changed)
        return 2
    print("Nothing was changed: every request was a look (GET).")
    print("Open How to use at the top of the app to see them.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
