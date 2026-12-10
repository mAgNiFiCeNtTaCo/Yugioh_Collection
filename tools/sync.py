"""Command line sync: card list, TCGplayer prices, exchange rates, banlist, pictures.

    .venv\\Scripts\\python.exe tools\\sync.py                      everything, pictures last
    .venv\\Scripts\\python.exe tools\\sync.py --no-pictures        data only
    .venv\\Scripts\\python.exe tools\\sync.py --only pictures      carry on with the pictures (resumes)
    .venv\\Scripts\\python.exe tools\\sync.py --only prices        TCGplayer prices only
    .venv\\Scripts\\python.exe tools\\sync.py --backfill-days 30   optional: price history from TCGCSV's
                                                                 daily archives (each archive once, slowly)

Safe to stop (Ctrl+C) and run again: finished parts are skipped, downloads already made are reused, pictures
on disk are never asked for twice. --data DIR points it at another data folder (tests, try-outs).
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ygocol import banlist, catalog, db, fx, images, net, paths, tcgcsv      # noqa: E402

STEPS = ("catalog", "prices", "fx", "banlist", "pictures")


class Printer:
    """Progress lines, at most one every two seconds unless the step changes."""

    def __init__(self, label):
        self.label, self.last, self.last_text = label, 0.0, None

    def __call__(self, fraction, message=None):
        now = time.monotonic()
        if message and message != self.last_text and (now - self.last >= 2.0 or fraction >= 1.0):
            print("  [%s %3d%%] %s" % (self.label, round(100 * min(1.0, max(0.0, fraction))), message), flush=True)
            self.last, self.last_text = now, message


def show(title, result, keys):
    print("%s: %s" % (title, ", ".join("%s %s" % (k.replace("_", " "), result[k]) for k in keys if k in result)),
          flush=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Sync the Yu-Gi-Oh! card list, prices and pictures.")
    ap.add_argument("--data", help="data folder (default: the app's real one)")
    ap.add_argument("--only", help="comma list of: " + ", ".join(STEPS))
    ap.add_argument("--no-pictures", action="store_true")
    ap.add_argument("--pictures", default="small,cropped", help="which pictures: small, cropped or both")
    ap.add_argument("--picture-limit", type=int, help="stop after this many pictures per kind")
    ap.add_argument("--force", action="store_true",
                    help="import and join again even when nothing changed (uses saved downloads)")
    ap.add_argument("--backfill-days", type=int, help="read this many past days from TCGCSV's price archives")
    ap.add_argument("--backfill-from", help="first archive day, YYYY-MM-DD")
    ap.add_argument("--backfill-to", help="last archive day, YYYY-MM-DD")
    args = ap.parse_args(argv)

    if args.data:
        paths.set_data_dir(args.data)
    steps = [s.strip() for s in args.only.split(",")] if args.only else list(STEPS)
    bad = [s for s in steps if s not in STEPS]
    if bad:
        ap.error("unknown step: %s" % ", ".join(bad))
    backfill = args.backfill_days or args.backfill_from
    if backfill and not args.only:
        steps = []
    if args.no_pictures and "pictures" in steps:
        steps.remove("pictures")
    kinds = [k.strip() for k in args.pictures.split(",") if k.strip()]
    if any(k not in ("small", "cropped") for k in kinds):
        ap.error("--pictures takes small, cropped or small,cropped")

    print("Data folder: %s" % paths.data_dir(), flush=True)
    conn = db.connect()
    client = net.default_client()
    failed = []
    try:
        if "catalog" in steps:
            print("Card list (YGOPRODeck)...", flush=True)
            try:
                r = catalog.sync(conn, client, Printer("cards"), force=args.force)
                if r.get("changed"):
                    show("  Card list saved", r, ("version", "cards", "artworks", "sets", "printings",
                                                  "printings_added", "rush_skipped"))
                    dropped = sum(r["junk_rarity_rows_dropped"].values())
                    print("  Junk rarity rows dropped: %d. Unknown rarity names dropped: %s" %
                          (dropped, r["unknown_rarity_rows_dropped"] or "none"), flush=True)
                    if "prices" not in steps and conn.execute("SELECT 1 FROM tcg_products LIMIT 1").fetchone():
                        tcgcsv.rejoin(conn)
                else:
                    print("  " + r["message"], flush=True)
            except net.NetError as e:
                failed.append("card list")
                print("  FAILED: %s" % e, flush=True)
        if "prices" in steps:
            print("TCGplayer prices (TCGCSV)...", flush=True)
            try:
                r = tcgcsv.sync(conn, client, Printer("prices"), force=args.force, recheck_after=0)
                if r.get("changed"):
                    show("  Prices saved", r, ("price_day", "groups", "single_card_products", "joined", "unjoined",
                                               "printings_added", "printings_with_editions", "price_rows_new",
                                               "price_rows_total", "sets_joined_100pct", "sets"))
                    if r["unjoined_reasons"]:
                        print("  Not joined, by reason: %s" % r["unjoined_reasons"], flush=True)
                    if r["unknown_rarity_names"]:
                        print("  Rarity names not known: %s" % r["unknown_rarity_names"], flush=True)
                else:
                    print("  " + r["message"], flush=True)
            except net.NetError as e:
                failed.append("prices")
                print("  FAILED: %s" % e, flush=True)
        if "fx" in steps:
            try:
                r = fx.sync(conn, client)
                print("Exchange rates: %s" % (("rates of %s saved" % r["rate_date"]) if r.get("changed") else r["message"]),
                      flush=True)
            except net.NetError as e:
                failed.append("exchange rates")
                print("Exchange rates FAILED: %s" % e, flush=True)
        if "banlist" in steps:
            try:
                r = banlist.sync(conn, client)
                if "list_name" in r:
                    print("Banlist: %s, %d cards (%d forbidden, %d limited, %d semi-limited), %d changes" %
                          (r["list_name"], r["cards"], r["forbidden"], r["limited"], r["semi_limited"],
                           len(r["changes"])), flush=True)
                else:
                    print("Banlist: %s" % r["message"], flush=True)
            except net.NetError as e:
                failed.append("banlist")
                print("Banlist FAILED: %s" % e, flush=True)
        if backfill:
            end = date.fromisoformat(args.backfill_to) if args.backfill_to else date.today() - timedelta(days=1)
            if args.backfill_from:
                start = date.fromisoformat(args.backfill_from)
            else:
                start = end - timedelta(days=max(1, args.backfill_days) - 1)
            days = [(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)]
            print("Price archives %s to %s (each one is downloaded once, ever)..." % (start, end), flush=True)
            try:
                r = tcgcsv.backfill(conn, days, client, Printer("archive"))
                show("  Archives", r, ("days_read", "days_missing", "days_skipped_already_read", "price_rows_new",
                                       "price_rows_moved"))
            except net.NetError as e:
                failed.append("price archives")
                print("  FAILED: %s" % e, flush=True)
        if "pictures" in steps:
            for kind in kinds:
                print("Pictures (%s)... stop with Ctrl+C, run again to carry on" % kind, flush=True)
                try:
                    r = images.download_missing(conn, kind, client, Printer(kind), limit=args.picture_limit,
                                                 workers=images.WORKERS)
                    show("  Pictures " + kind, r, ("on_disk", "total", "downloaded", "not_found", "failed", "stopped"))
                    if r["stopped"]:
                        failed.append("pictures")
                        break
                except net.NetError as e:
                    failed.append("pictures")
                    print("  STOPPED: %s" % e, flush=True)
                    break
    except KeyboardInterrupt:
        print("\nStopped. Run the same command again to carry on where it left off.", flush=True)
        return 130
    finally:
        conn.close()
    if failed:
        print("Finished, but not everything worked: %s. The last good data is kept." % ", ".join(failed), flush=True)
        return 1
    print("Finished.", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
