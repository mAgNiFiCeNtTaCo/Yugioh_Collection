"""Build (or top up) the scanner's picture index from the cropped reference pictures.

    .venv\\Scripts\\python.exe tools\\build_index.py                 index every new picture in the data folder
    .venv\\Scripts\\python.exe tools\\build_index.py --data DIR      the same for another data folder
    .venv\\Scripts\\python.exe tools\\build_index.py --data DIR --fetch-dev 400
        development only: download up to 400 cropped pictures and their card rows from YGOPRODeck into DIR
        (never the real data folder), then index them. CONTRACT.md section 9 allows this for the scanner.

The index is incremental: pictures already in it are skipped.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ygocol import db, net, paths  # noqa: E402

API = "https://db.ygoprodeck.com/api/v7/"
DEV_LIMIT = 400
PICTURE_GAP = 0.22          # seconds between picture downloads: under 5 a second


def _get(url: str, timeout: float = 60.0) -> bytes:
    """Every download of this tool goes through the app's one downloader (ygocol/net.py): its list of
    allowed sites, its named User-Agent, its gap per site and its offline switch all apply."""
    return net.default_client().get(url, timeout=timeout).body


def _cards(query: dict) -> list[dict]:
    try:
        return json.loads(_get(API + "cardinfo.php?" + urllib.parse.urlencode(query)).decode("utf-8")).get("data", [])
    except Exception as exc:
        print(f"  could not get {query}: {exc}")
        return []


def _region(code: str) -> str:
    tail = code.partition("-")[2]
    letters = ""
    for ch in tail:
        if ch.isalpha():
            letters += ch
        else:
            break
    return letters[:2]


def _kind(card: dict) -> str:
    t = card.get("type", "")
    for word in ("Spell", "Trap", "Skill", "Token"):
        if word in t:
            return word
    return "Monster"


def fetch_dev(limit: int, names: list[str]) -> None:
    """Download a small, mixed set of cards for development: old sets, Pendulums, a general slice."""
    limit = min(limit, DEV_LIMIT)
    cropped = paths.img_dir("cropped")
    have = {p.stem for p in cropped.glob("*.jpg")}
    room = limit - len(have)
    if room <= 0:
        print(f"{len(have)} pictures are already there (limit {limit}): nothing to download.")
        return
    picked: dict[int, dict] = {}

    def take(cards, most):
        n = 0
        for c in cards:
            if n >= most or len(picked) >= room:
                break
            if c["id"] not in picked and c.get("card_images") and c.get("card_sets"):
                picked[c["id"]] = c
                n += 1

    for name in names:
        take(_cards({"name": name}), 1)
    take(_cards({"cardset": "Legend of Blue Eyes White Dragon"}), 70)
    take(_cards({"type": "Pendulum Effect Monster", "num": 40, "offset": 0}), 40)
    take(_cards({"type": "Link Monster", "num": 25, "offset": 0}), 25)
    take(_cards({"cardset": "25th Anniversary Rarity Collection"}), 60)
    take(_cards({"type": "Spell Card", "num": 40, "offset": 200}), 40)
    take(_cards({"type": "Trap Card", "num": 30, "offset": 200}), 30)
    take(_cards({"num": 400, "offset": 4000}), room)
    print(f"{len(picked)} cards chosen.")

    set_dates = {}
    try:
        for s in json.loads(_get(API + "cardsets.php").decode("utf-8")):
            set_dates[s["set_name"]] = (s.get("set_code"), s.get("tcg_date"), s.get("num_of_cards"))
    except Exception as exc:
        print(f"  set dates not available: {exc}")

    conn = db.connect()
    now = db.now_iso()
    with db.tx(conn):
        for c in picked.values():
            frame = c.get("frameType")
            conn.execute(
                "INSERT OR REPLACE INTO cards (card_id, name, type, kind, frame, is_pendulum, race, attribute, level, "
                "linkval, atk, def, archetype, card_text, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (c["id"], c["name"], c.get("type"), _kind(c), frame, 1 if "pendulum" in (frame or "") else 0,
                 c.get("race"), c.get("attribute"), c.get("level"), c.get("linkval"), c.get("atk"), c.get("def"),
                 c.get("archetype"), c.get("desc"), now))
            conn.execute("INSERT OR IGNORE INTO artworks (image_id, card_id) VALUES (?, ?)", (c["card_images"][0]["id"], c["id"]))
            for s in c.get("card_sets") or []:
                if not s.get("set_code"):
                    continue
                name = s.get("set_name")
                if name in set_dates:
                    conn.execute("INSERT OR IGNORE INTO sets (set_name, set_prefix, tcg_date, num_cards) VALUES (?,?,?,?)",
                                 (name, *set_dates[name]))
                conn.execute(
                    "INSERT OR IGNORE INTO printings (card_id, set_code, set_name, rarity, rarity_raw, region, source) "
                    "VALUES (?,?,?,?,?,?, 'ygoprodeck')",
                    (c["id"], s["set_code"], name, s.get("set_rarity") or "Common", s.get("set_rarity"), _region(s["set_code"])))
    done = 0
    for c in picked.values():
        image = c["card_images"][0]
        target = cropped / f"{image['id']}.jpg"
        if target.exists() or not image.get("image_url_cropped"):
            continue
        try:
            data = _get(image["image_url_cropped"])
            tmp = target.with_suffix(".part")
            tmp.write_bytes(data)
            os.replace(tmp, target)
            conn.execute("UPDATE artworks SET has_cropped = 1 WHERE image_id = ?", (image["id"],))
            done += 1
        except Exception as exc:
            print(f"  picture {image['id']} failed: {exc}")
        time.sleep(PICTURE_GAP)
        if done % 50 == 0 and done:
            print(f"  {done} pictures")
    conn.close()
    print(f"{done} pictures downloaded into {cropped}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Build the scanner's picture index.")
    ap.add_argument("--data", help="data folder (default: the app's own)")
    ap.add_argument("--model", default=None, help="embedding model (default: facebook/dinov2-small)")
    ap.add_argument("--cpu", action="store_true", help="do not use the graphics card")
    ap.add_argument("--fetch-dev", type=int, default=0, metavar="N", help="development: download up to N (max 400) pictures first")
    ap.add_argument("--names", default="", help="with --fetch-dev: card names to include, separated by |")
    args = ap.parse_args()

    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    real = (Path(local) / paths.APP_NAME / "data").resolve()
    if args.data:
        paths.set_data_dir(args.data)
    if args.fetch_dev:
        if not args.data or Path(args.data).resolve() == real:
            print("--fetch-dev needs --data with a development folder: it never writes into the real data folder.")
            return 2
        fetch_dev(args.fetch_dev, [n for n in args.names.split("|") if n.strip()])

    from ygocol.scan import embed
    model = args.model or embed.DEFAULT_MODEL
    t0 = time.time()
    device = "cpu" if args.cpu else None
    if device is None:                       # a graphics card that other programs have filled is no help
        try:
            import torch
            if torch.cuda.is_available() and torch.cuda.mem_get_info()[0] < 1.5 * 2 ** 30:
                device = "cpu"
                print("The graphics card has under 1.5 GB free: using the processor instead (slower, same result).")
        except Exception:
            pass
    embedder = embed.Embedder(model, device)
    index = embed.Index(paths.index_dir(), model)
    before = len(index)
    added = embed.build(embedder, paths.img_dir("cropped"), index,
                        progress=lambda f, m: print(f"  {int(f * 100):3d}%  {m}", end="\r"))
    print(f"\nIndex {embed.slug(model)}: {before} pictures before, {added} added, {len(index)} now "
          f"({embedder.device}, {time.time() - t0:.1f} s). Folder: {paths.index_dir()}")
    size = sum(f.stat().st_size for f in paths.index_dir().glob(embed.slug(model) + ".*") if f.is_file())
    print(f"Index files: {size / 2 ** 20:.1f} MB. Pendulum pictures in it: {int(index.pend.sum())}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
