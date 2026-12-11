"""A small stand-in for the app's server, for the web page tests only (station B5).

Serves web/ and answers the contract's routes with made-up cards and numbers held in memory. No real card
data, no real pictures (drawn PNGs), no network, no database, nothing written to disk.

    python tests/web/fake_api.py            (listens on 127.0.0.1:5686; open http://127.0.0.1:5686/)

Test-only routes: POST /__reset, GET /__log, POST /__test {"fail": {"GET /api/items": [500, "words"]},
"missing": ["/api/value/"]} to make a route fail or look not built yet.
"""
from __future__ import annotations

import copy
import json
import re
import struct
import sys
import threading
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

PORT = 5686
WEB = Path(__file__).resolve().parents[2] / "web"
CSP = ("default-src 'self'; img-src 'self' data: blob:; script-src 'self'; style-src 'self'; "
       "connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".js": "text/javascript; charset=utf-8", ".json": "application/json; charset=utf-8",
         ".png": "image/png", ".svg": "image/svg+xml", ".webmanifest": "application/manifest+json"}
TODAY = "2026-12-09"
NOW = "2026-12-09T12:00:00Z"


class Refuse(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


def png(width, height, top, bottom, box=None):
    """A drawn picture: a vertical colour blend, optionally with a lighter rectangle (a pretend card)."""
    rows = []
    for y in range(height):
        t = y / max(1, height - 1)
        base = bytes(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
        row = bytearray(base * width)
        if box and box[1] <= y < box[3]:
            row[box[0] * 3:box[2] * 3] = bytes((225, 205, 160)) * (box[2] - box[0])
        rows.append(b"\x00" + bytes(row))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 6)) + chunk(b"IEND", b""))


CARD_PIC = png(59, 86, (70, 50, 130), (200, 150, 70))
PHOTO = png(600, 800, (40, 44, 60), (20, 22, 30), box=(150, 160, 450, 600))

NAMES = ["Test Dragon of Dawn", "Sample Knight Errant", "Made-Up Magician", "Placeholder Golem", "Mock Turtle Sage",
         "Example Phoenix", "Dummy Spellbook", "Fixture Trap Hole", "Stub Synchron", "Pretend Paladin",
         "Imaginary Link Fox", "Proxy Ritual Beast"]
KINDS = ["Monster", "Monster", "Monster", "Monster", "Monster", "Monster", "Spell", "Trap", "Monster", "Monster",
         "Monster", "Monster"]
FRAMES = ["effect", "normal", "effect", "fusion", "effect", "xyz", "spell", "trap", "synchro", "effect", "link", "ritual"]
SEVEN = ["Super Rare", "Ultra Rare", "Secret Rare", "Platinum Secret Rare", "Quarter Century Secret Rare",
         "Prismatic Ultimate Rare", "Prismatic Collector's Rare"]


# Getting Started (H4): the status the fake server starts with
def fake_setup(show=False, portable=False, chain=False, auto_start=(), states=None):
    states = dict({"cards": "todo", "pictures": "blocked", "scanner": "todo", "index": "blocked"}, **(states or {}))
    steps = []
    for step in ("cards", "pictures", "scanner", "index"):
        st = states[step]
        steps.append({"id": step, "state": st, "progress": 1.0 if st == "done" else 0.0, "job_id": None,
                      "message": "Needs step 1 (the card list) first." if st == "blocked" else "",
                      "can_start": st not in ("blocked", "done", "manual")})
    return {"show": show, "began": True, "finished": False, "version": "1.0.0-test", "bundled": True,
            "portable": portable, "data_dir": "C:\\Users\\me\\AppData\\Local\\Yugioh_Collection\\data",
            "steps": steps, "chain": chain, "resume": False, "auto_start": list(auto_start), "scanner_size": "about 1 GB"}


class State:
    def __init__(self):
        self.lock = threading.RLock()
        self.log = []
        self.reset()

    def reset(self):
        self.fail, self.missing = {}, []
        self.asian, self.asian_checked, self.old_server = {}, set(), False
        self.setup = fake_setup()                               # Getting Started (H4): closed unless a test opens it
        self.log = []
        self.cards, self.printings = {}, {}
        pid = 0
        for i, name in enumerate(NAMES):
            card_id = 1001 + i
            self.cards[card_id] = {"card_id": card_id, "name": name, "kind": KINDS[i], "frame": FRAMES[i],
                                   "attribute": None if KINDS[i] != "Monster" else ["LIGHT", "DARK", "FIRE"][i % 3],
                                   "level": None if KINDS[i] != "Monster" else 4 + i % 5,
                                   "archetype": ["Test", "Sample", None][i % 3], "image_id": card_id}
            sets = [("TST1-EN%03d" % (i + 1), "Test Set One", "2025-03-01", SEVEN if i == 0 else ["Common"] if i % 2 else ["Ultra Rare", "Secret Rare"]),
                    ("TST2-EN%03d" % (i + 1), "Second Test Set", "2026-06-15", ["Super Rare"])]
            for code, set_name, date, rarities in sets:
                for rarity in rarities:
                    pid += 1
                    self.printings[pid] = {"printing_id": pid, "card_id": card_id, "name": name, "set_code": code,
                                           "set_name": set_name, "rarity": rarity, "region": "EN", "source": "ygoprodeck",
                                           "editions": ["1st Edition", "Unlimited"] if set_name == "Test Set One" else [],
                                           "tcg_product_id": 50000 + pid, "tcg_date": date, "image_id": card_id,
                                           "products": []}
                    if code == "TST1-EN001" and rarity == "Secret Rare":      # sold as two TCGplayer products
                        self.printings[pid]["products"] = [
                            {"product_id": 50000 + pid, "name": name, "set_name": "Test Set One (25th Anniversary Edition)",
                             "is_main": True, "prices": [{"edition": "1st Edition", "market_cents": 500,
                                                          "low_cents": 450, "as_of": TODAY}]},
                            {"product_id": 60000 + pid, "name": name, "set_name": "Test Set One (Worldwide English)",
                             "is_main": False, "prices": [{"edition": "1st Edition", "market_cents": 8000,
                                                           "low_cents": None, "as_of": TODAY}]}]
        self.lists = [{"list_id": 1, "name": "Binder", "sort": 0}, {"list_id": 2, "name": "For sale", "sort": 1}]
        self.settings = {"condition_factors": {"NM": 1.0, "LP": 0.85, "MP": 0.7, "HP": 0.5, "DMG": 0.35},
                         "half_life_days": 14, "backup_dir": "", "backup_keep": 14, "whatnot_sales_enabled": False,
                         "default_list_id": None, "default_language": "EN", "default_condition": "NM",
                         "page_size": 60, "currency_display": "USD", "price_refresh_hours": 24,
                         "keep_scan_photos": True, "tcg_photos": True, "notify_pc": True}
        self.notify = {"running": True, "pc": True, "phones": 1, "discord": False, "secrets_readable": True, "last": None}
        self.items, self.next_item = {}, 1
        self.changes, self.next_change = [], 1
        pids = sorted(self.printings)
        for n in range(130):
            p = pids[(n * 7) % len(pids)]
            est = None if n % 11 == 3 else 150 + (n * 137) % 9000
            self._new_item({"printing_id": p, "edition": ["1st Edition", "Unlimited", "Unknown"][n % 3],
                            "condition": ["NM", "NM", "LP", "MP"][n % 4], "quantity": 1 + n % 3,
                            "list_id": [1, 2, None][n % 3], "paid_total_cents": None if n % 5 == 0 else 100 + n * 10,
                            "is_graded": n == 5, "grader": "PSA" if n == 5 else None, "grade": "10" if n == 5 else None,
                            "flagged_fake": n == 6, "language": "JP" if n % 17 == 0 else "EN"}, est)
        self.items[15]["_asking"] = 4200          # no sold-based price, only an asking price
        self.items[2]["_stale"] = True            # priced from old data
        self.items[5]["_projected"] = True        # no sale of its own: projected from similar sales
        self.items[5]["ask_cents"] = 10000000     # the owner's own asking price: shown, never the value
        # two rows that are the same exact card: the Duplicates view offers to merge them
        for q in (1, 2):
            self._new_item({"printing_id": pids[1], "edition": "1st Edition", "condition": "NM", "quantity": q,
                            "list_id": q, "paid_total_cents": 500 * q}, 1234)
        sold = self._new_item({"printing_id": pids[2], "quantity": 1, "paid_total_cents": 1000}, 2000)
        sold.update(status="sold", sold_total_cents=2500, sold_fees_cents=300, sold_on="2026-11-20", sold_platform="Whatnot")
        gone = self._new_item({"printing_id": pids[3], "quantity": 2}, 700)
        gone["status"] = "deleted"
        self.manual = {1: {"manual_id": 1, "name": "Brand New Card", "card_id": None, "set_code": "TST2-EN004",
                           "set_name": "Second Test Set", "rarity": "Super Rare", "note": None,
                           "linked_printing_id": None, "created_at": NOW}}
        m = self._new_item({"manual_id": 1, "quantity": 1}, None)
        m["printing_id"] = None
        self.alerts = [{"alert_id": 1, "kind": "pct_change", "item_id": None, "pct": 20, "days": 7, "enabled": True,
                        "created_at": NOW, "card": None}]
        self.events = [{"event_id": 1, "alert_id": 1, "item_id": 1, "at": NOW, "seen": False,
                        "text": "Test Dragon of Dawn went up 31% in 7 days ($10.00 to $13.10)."}]
        self.jobs, self.next_job = {}, 1
        self.obs = []
        self.backups = [{"name": "backup-2026-12-08-090000.zip", "size": 2400000, "created_at": "2026-12-08T09:00:00Z",
                         "reason": "auto", "can_restore": True}]
        self.scans, self.next_scan = {}, 1
        first, second = self.printings[pids[0]], self.printings[pids[9]]
        self._new_scan("review1", [self._scan_card(first, confident=True)])
        self._new_scan("review1", [self._scan_card(second, confident=False)], tips=["Tilt the card away from the light", "Move closer so the card fills the picture"])
        self._new_scan("review1", [self._scan_card(self.printings[pids[12]], confident=True, corners=[[40, 100], [290, 100], [290, 460], [40, 460]]),
                                  self._scan_card(self.printings[pids[14]], confident=True, corners=[[320, 300], [570, 300], [570, 660], [320, 660]])])

    # ------------------------------------------------------------------ items

    def _new_item(self, fields, est):
        item = {"item_id": self.next_item, "printing_id": None, "manual_id": None, "edition": "Unknown", "language": "EN",
                "condition": "NM", "quantity": 1, "list_id": None, "is_graded": False, "grader": None, "grade": None,
                "cert_number": None, "extended_art": False, "image_id": None, "flagged_fake": False, "notes": None,
                "tcg_product_id": None, "photo": None, "paid_total_cents": None, "grading_fee_cents": None, "grading_ship_cents": None,
                "insurance_cents": None, "ask_cents": None, "acquired_on": TODAY, "status": "owned", "sold_total_cents": None,
                "sold_fees_cents": None, "sold_on": None, "sold_platform": None, "created_at": NOW, "updated_at": NOW,
                "_est": est, "_asking": None, "_stale": False}
        for k, v in fields.items():
            if k in item:
                item[k] = v
        self.items[item["item_id"]] = item
        self.next_item += 1
        return item

    def view(self, item):
        v = {k: x for k, x in item.items() if not k.startswith("_")}
        p = self.printings.get(item["printing_id"])
        if p:
            c = self.cards[p["card_id"]]
            v.update(name=c["name"], card_id=c["card_id"], set_code=p["set_code"], set_name=p["set_name"],
                     rarity=p["rarity"], kind=c["kind"], frame=c["frame"], attribute=c["attribute"], level=c["level"],
                     archetype=c["archetype"], image_id=c["image_id"], is_manual=False)
            sold_as = p.get("products") or []
            mine = next((x for x in sold_as if x["product_id"] == item["tcg_product_id"]), sold_as[0] if sold_as else None)
            v.update(product_count=len(sold_as) or 1, product_pick_open=bool(sold_as) and item["tcg_product_id"] is None,
                     price_product_id=mine["product_id"] if mine else p["tcg_product_id"],
                     product_name=mine["name"] if mine else c["name"],
                     product_set_name=mine["set_name"] if mine else p["set_name"])
        else:
            m = self.manual.get(item["manual_id"], {})
            v.update(name=m.get("name", "Card"), card_id=None, set_code=m.get("set_code"), set_name=m.get("set_name"),
                     rarity=m.get("rarity"), kind=None, frame=None, attribute=None, level=None, archetype=None,
                     image_id=None, is_manual=True)
        lst = next((l for l in self.lists if l["list_id"] == item["list_id"]), None)
        est = item["_est"] if item["status"] == "owned" else None
        asking = item.get("_asking") if est is None and item["status"] == "owned" else None
        known = item["paid_total_cents"] is not None
        cost = sum(item[k] or 0 for k in ("paid_total_cents", "grading_fee_cents", "grading_ship_cents", "insurance_cents"))
        v.update(list_name=lst["name"] if lst else None, est_cents=est,
                 low_cents=None if est is None else int(est * 0.9), high_cents=None if est is None else int(est * 1.1),
                 confidence=None if est is None else ["high", "medium", "low"][item["item_id"] % 3],
                 basis=("no sold-based price; asking price only: $%.2f from 2026-12-08" % (asking / 100) if asking
                        else "no price data") if est is None else "TCGplayer market price", as_of=NOW,
                 total_value_cents=None if est is None else est * item["quantity"], cost_total_cents=cost,
                 cost_known=known, stale=bool(item.get("_stale")) and est is not None,
                 price_on=None if est is None else ("2026-10-01" if item.get("_stale") else "2026-12-08"),
                 asking_cents=asking, asking_on="2026-12-08" if asking else None,
                 asking_label="Lowest TCGplayer asking price" if asking else None,
                 tcg_low_cents=None if est is None else int(est * 0.85), tcg_low_on=None if est is None else "2026-12-08",
                 projected=bool(item.get("_projected")) and est is not None)
        # a cost that was not entered is unknown: no gain, no profit
        if not known:
            v["gain_cents"] = None
        elif item["status"] == "sold":
            v["gain_cents"] = (item["sold_total_cents"] or 0) - (item["sold_fees_cents"] or 0) - cost
        else:
            v["gain_cents"] = None if est is None else est * item["quantity"] - cost
        return v

    def change(self, item, action, summary, undo):
        entry = {"change_id": self.next_change, "at": NOW, "batch_id": None, "item_id": item["item_id"] if item else None,
                 "action": action, "summary": summary, "undone": False, "_undo": undo}
        self.changes.append(entry)
        self.next_change += 1
        return entry["change_id"]

    def check(self, body, item=None):
        if "quantity" in body:
            q = body["quantity"]
            if isinstance(q, bool) or not isinstance(q, int) or q < 1:
                raise Refuse(400, "Quantity must be 1 or more. To remove a card, delete it.")
        if body.get("is_graded") and not body.get("grade"):
            raise Refuse(400, "A graded card needs its grader and grade.")
        if "printing_id" in body and body["printing_id"] is not None and body["printing_id"] not in self.printings:
            raise Refuse(400, "That printing was not found.")
        if body.get("tcg_product_id") is not None:
            printing = self.printings.get(body.get("printing_id", item["printing_id"] if item else None)) or {}
            if body["tcg_product_id"] not in [x["product_id"] for x in printing.get("products") or []]:
                raise Refuse(400, "That version does not belong to this printing. Pick one of the versions listed "
                                  "for it, or leave it open.")

    def add_item(self, body):
        if not isinstance(body, dict) or (body.get("printing_id") is None and body.get("manual_id") is None):
            raise Refuse(400, "Pick the card first.")
        self.check(body)
        keys = ("printing_id", "manual_id", "edition", "language", "condition", "is_graded", "grader", "grade",
                "extended_art", "flagged_fake", "list_id", "tcg_product_id")
        probe = self._new_item(body, None)
        del self.items[probe["item_id"]]
        self.next_item -= 1
        twin = next((i for i in self.items.values() if i["status"] == "owned" and all(i[k] == probe[k] for k in keys)), None)
        if twin is not None and body.get("merge", True):
            before = copy.deepcopy(twin)
            twin["quantity"] += probe["quantity"]
            if probe["paid_total_cents"] is not None:
                twin["paid_total_cents"] = (twin["paid_total_cents"] or 0) + probe["paid_total_cents"]
            cid = self.change(twin, "add", "Added %d more" % probe["quantity"], lambda: twin.update(before))
            return {"item": self.view(twin), "merged": True, "change_id": cid}
        item = self._new_item(body, 999 if body.get("printing_id") else None)
        cid = self.change(item, "add", "Added", lambda: item.update(status="deleted"))
        return {"item": self.view(item), "merged": False, "change_id": cid}

    def item(self, item_id):
        item = self.items.get(int(item_id)) if str(item_id).isdigit() else None
        if item is None:
            raise Refuse(404, "That card was not found in your collection.")
        return item

    # ------------------------------------------------------------------ scans

    def _scan_card(self, printing, confident, corners=None):
        others = [c for c in self.cards.values() if c["card_id"] != printing["card_id"]][:4]
        cands = [{"card_id": printing["card_id"], "image_id": printing["card_id"], "name": printing["name"], "score": 0.93}]
        cands += [{"card_id": c["card_id"], "image_id": c["image_id"], "name": c["name"], "score": 0.5 - i * 0.05} for i, c in enumerate(others)]
        same = [p["printing_id"] for p in self.printings.values() if p["set_code"] == printing["set_code"]]
        if not confident:
            cands = cands[1:] + cands[:1]
            return {"corners": corners or [[150, 160], [450, 160], [450, 600], [150, 600]], "candidates": cands,
                    "set_code": {"text": None, "raw": "T5T?-EN0", "confident": False}, "passcode": None,
                    "edition": {"value": None, "confident": False}, "printing_ids": [],
                    "best": {"card_id": None, "printing_id": None, "confident": False, "why": "no clear match"},
                    "rarity_hints": []}
        return {"corners": corners or [[150, 160], [450, 160], [450, 600], [150, 600]], "candidates": cands,
                "set_code": {"text": printing["set_code"], "raw": printing["set_code"], "confident": True},
                "passcode": None, "edition": {"value": "1st Edition", "confident": True}, "printing_ids": same,
                "best": {"card_id": printing["card_id"], "printing_id": same[0] if len(same) == 1 else None,
                         "confident": True, "why": "picture and set code agree"},
                "rarity_hints": [{"rarity": self.printings[s]["rarity"], "score": 0.5} for s in same]}

    def _new_scan(self, batch, cards, tips=None):
        scan = {"scan_id": self.next_scan, "status": "ready", "photo": "scan%d.png" % self.next_scan, "error": None,
                "batch_id": batch, "source": "upload", "created_at": NOW, "updated_at": NOW,
                "result": {"photo": "scan%d.png" % self.next_scan,
                           "quality": {"ok": not tips, "sharpness": 0.8, "brightness": 0.6, "glare": 0.1, "tips": tips or []},
                           "cards": cards, "message": None, "took_ms": 120}}
        self.scans[scan["scan_id"]] = scan
        self.next_scan += 1
        return scan


S = State()


def list_items(q):
    status = q.get("status") or "owned"
    rows = [S.view(i) for i in S.items.values() if i["status"] == status]
    text = (q.get("q") or "").lower()
    if text:
        rows = [r for r in rows if text in (r["name"] or "").lower() or text in (r["set_code"] or "").lower() or text in (r["set_name"] or "").lower()]
    for key in ("kind", "rarity", "edition", "condition", "language", "attribute", "archetype"):
        if q.get(key):
            rows = [r for r in rows if str(r.get(key)) == q[key]]
    if q.get("frame"):
        rows = [r for r in rows if r.get("frame") == q["frame"]]
    if q.get("set"):
        rows = [r for r in rows if r.get("set_name") == q["set"]]
    if q.get("list_id"):
        rows = [r for r in rows if str(r.get("list_id")) == q["list_id"]]
    if q.get("graded") in ("0", "1"):
        rows = [r for r in rows if bool(r["is_graded"]) == (q["graded"] == "1")]
    if q.get("no_cost") == "1" and not S.old_server:          # an older app ignores this filter
        rows = [r for r in rows if not r["cost_known"]]
    if q.get("flagged") == "1":
        rows = [r for r in rows if r["flagged_fake"]]
    if q.get("min_value"):
        rows = [r for r in rows if r["est_cents"] is not None and r["est_cents"] >= int(q["min_value"])]
    if q.get("max_value"):
        rows = [r for r in rows if r["est_cents"] is not None and r["est_cents"] <= int(q["max_value"])]
    key = {"name": "name", "set_code": "set_code", "rarity": "rarity", "value": "est_cents", "total_value": "total_value_cents",
           "quantity": "quantity", "added": "item_id", "gain": "gain_cents"}.get(q.get("sort") or "name", "name")
    rows.sort(key=lambda r: (r[key] if r[key] is not None else 0, r["item_id"]), reverse=q.get("dir") == "desc")
    rows.sort(key=lambda r: r[key] is None)                     # like the real server: no value last, either way
    size = max(1, min(200, int(q.get("page_size") or 60)))
    page = max(1, int(q.get("page") or 1))
    totals = totals_of(rows, q.get("status") or "owned")
    return {"items": rows[(page - 1) * size:page * size], "total": len(rows), "page": page, "page_size": size, "totals": totals}


def totals_of(rows, status="owned"):
    """The same shapes as ygocol/money.py owned_totals() and sold_totals()."""
    cards = sum(r["quantity"] for r in rows)
    known = [r for r in rows if r["cost_known"]]
    out = {"rows": len(rows), "cards": cards, "status": status,
           "cost_cents": sum(r["cost_total_cents"] for r in known),
           "cost_unknown_cards": cards - sum(r["quantity"] for r in known)}
    if status == "sold":
        both = [r for r in known if r["sold_total_cents"] is not None]
        out.update(sold_cents=sum(r["sold_total_cents"] or 0 for r in rows),
                   fees_cents=sum(r["sold_fees_cents"] or 0 for r in rows),
                   no_amount=sum(1 for r in rows if r["sold_total_cents"] is None),
                   profit_cards=sum(r["quantity"] for r in both),
                   profit_cents=sum(r["gain_cents"] for r in both) if both else None)
        return out
    if status != "owned":
        return {"rows": len(rows), "cards": cards, "status": status}
    priced = [r for r in rows if r["est_cents"] is not None]
    both = [r for r in priced if r["cost_known"]]
    out.update(value_cents=sum(r["total_value_cents"] for r in priced) if priced else None,
               priced=sum(r["quantity"] for r in priced), unpriced=cards - sum(r["quantity"] for r in priced),
               gain_cards=sum(r["quantity"] for r in both),
               gain_value_cents=sum(r["total_value_cents"] for r in both),
               gain_cost_cents=sum(r["cost_total_cents"] for r in both),
               gain_cents=sum(r["gain_cents"] for r in both) if both else None,
               asking_only_cards=sum(r["quantity"] for r in rows if r["est_cents"] is None and r["asking_cents"]),
               stale_cards=sum(r["quantity"] for r in priced if r["stale"]),
               projected_cards=sum(r["quantity"] for r in priced if r["projected"]),
               projected_cents=sum(r["total_value_cents"] for r in priced if r["projected"]),
               price_on=max((r["price_on"] for r in priced), default=None),
               oldest_price_on=min((r["price_on"] for r in priced), default=None), as_of=NOW)
    return out


def estimate(item):
    v = S.view(item)
    est = v["est_cents"]
    sources = [{"source": "manual", "label": o["label"], "kind": o["kind"], "usd_cents": o["amount_cents"],
                "observed_on": o["observed_on"], "used": True, "why_not": "", "stale": False, "original": None}
               for o in S.obs if o.get("printing_id") == item["printing_id"]]
    if est is None and not sources and v["asking_cents"]:
        asking = {"cents": v["asking_cents"], "low_cents": int(v["asking_cents"] * 0.75), "high_cents": int(v["asking_cents"] * 1.25),
                  "count": 1, "source": "tcgcsv", "label": v["asking_label"], "observed_on": v["asking_on"]}
        return {"value_cents": None, "low_cents": None, "high_cents": None, "confidence": None, "basis": v["basis"],
                "stale": False, "price_on": v["asking_on"], "asking": asking, "as_of": NOW,
                "sources": [{"source": "tcgcsv", "label": v["asking_label"], "kind": "asking", "usd_cents": v["asking_cents"],
                             "observed_on": v["asking_on"], "used": True, "why_not": "", "stale": False, "original": None}],
                "assumptions": ["An asking price is what a seller wants, not what a card sold for."]}
    if est is None and not sources:
        return {"value_cents": None, "low_cents": None, "high_cents": None, "confidence": None, "basis": "no price data",
                "stale": False, "price_on": None, "asking": None, "as_of": NOW, "sources": [], "assumptions": []}
    if est is not None:
        sources += [
            {"source": "tcgcsv", "label": "TCGplayer market", "kind": "market", "usd_cents": est, "observed_on": "2026-12-08",
             "used": True, "why_not": "", "stale": False, "original": None},
            {"source": "tcgcsv", "label": "Lowest TCGplayer asking price", "kind": "asking", "usd_cents": int(est * 0.8),
             "observed_on": "2026-12-08", "used": False, "why_not": "asking price, and sold-based prices exist", "stale": False, "original": None},
            {"source": "cardmarket", "label": "Cardmarket trend", "kind": "guide", "usd_cents": int(est * 1.05),
             "observed_on": "2026-11-20", "used": True, "why_not": "", "stale": True,
             "original": {"amount_cents": int(est * 0.9), "currency": "EUR", "fx_rate": 1.1667, "fx_date": "2026-11-20"}}]
    if v.get("projected"):
        p = {"cents": est, "low_cents": int(est * 0.9), "high_cents": int(est * 1.1), "on": "2026-12-08",
             "rarity": "Grand Master Rare", "from_rarity": "Starlight Rare", "edition": "1st Edition", "ratio": 22.0,
             "ratio_words": "22", "pair_count": 2, "dropped_count": 0, "capped": False, "dropped": [],
             "base": {"set_code": v["set_code"], "rarity": "Starlight Rare", "cents": max(1, est // 22), "on": "2026-12-08"},
             "pairs": [{"set_code": "TEST-EN901", "name": "Sample Dragon", "cents": 200000, "base_cents": 9800, "ratio": 20.41,
                        "on": "2026-12-08"},
                       {"set_code": "TEST-EN902", "name": "Made-Up Launcher", "cents": 250000, "base_cents": 10600,
                        "ratio": 23.58, "on": "2026-12-08"}]}
        return {"value_cents": est, "low_cents": p["low_cents"], "high_cents": p["high_cents"], "confidence": "low",
                "basis": "projected from similar sales: 2 Grand Master Rare cards sold for about 22x their Starlight Rare",
                "stale": False, "price_on": "2026-12-08", "asking": None, "as_of": NOW, "sources": [], "projected": p,
                "assumptions": ["No sale of this exact card is known, so the price is projected from similar sales."]}
    value = est if est is not None else sources[0]["usd_cents"]
    return {"value_cents": value, "low_cents": int(value * 0.9), "high_cents": int(value * 1.1),
            "confidence": v["confidence"] or "low", "basis": "TCGplayer market price", "stale": v["stale"],
            "price_on": v["price_on"] or "2026-12-08", "asking": None, "as_of": NOW,
            "sources": sources, "assumptions": ["Condition factor for %s: %d%% of Near Mint." % (item["condition"], 100)]}


def csv_rows(body):
    text = body.decode("utf-8-sig", "replace")
    lines = [l for l in text.splitlines() if l.strip()]
    if len(lines) < 2:
        raise Refuse(400, "The file has no rows under its header.")
    rows = []
    for n, line in enumerate(lines[1:], start=2):
        cells = [c.strip() for c in line.split(",")]
        name, code, qty = (cells + ["", "", ""])[:3]
        row = {"line": n, "status": "ok", "message": "", "parsed": {"name": name, "set_code": code, "quantity": qty}, "will_add": True}
        match = [p for p in S.printings.values() if p["set_code"] == code]
        if not qty.isdigit() or int(qty) < 1:
            row.update(status="error", message="Quantity must be 1 or more.", will_add=False)
        elif not match:
            row.update(status="unknown_card", message="This set code is not in the card data.", will_add=False)
        else:
            row["parsed"].update(quantity=int(qty), rarity=match[0]["rarity"], printing_id=match[0]["printing_id"])
        rows.append(row)
    return rows


# ---------------------------------------------------------------------------------------------- routes

ROUTES = []


def route(method, pattern):
    def wrap(fn):
        regex = re.compile("^" + re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", pattern) + "$")
        ROUTES.append((method, pattern, regex, fn))
        return fn
    return wrap


@route("GET", "/api/items")
def r_items(q, body, p):
    return list_items(q)


@route("POST", "/api/items")
def r_item_add(q, body, p):
    return S.add_item(body)


@route("GET", "/api/items/duplicates")
def r_dupes(q, body, p):
    groups = {}
    for i in S.items.values():
        if i["status"] == "owned" and i["printing_id"]:
            groups.setdefault((i["printing_id"], i["edition"], i["language"], i["condition"], i["is_graded"]), []).append(i)
    out = []
    for rows in groups.values():
        if len(rows) > 1:
            views = [S.view(r) for r in rows]
            out.append({"item_ids": [r["item_id"] for r in rows], "items": views, "quantity": sum(r["quantity"] for r in rows),
                        "name": views[0]["name"], "set_code": views[0]["set_code"], "rarity": views[0]["rarity"]})
    return {"groups": out}


@route("POST", "/api/items/move")
def r_move(q, body, p):
    rows = [S.item(i) for i in body.get("item_ids") or []]
    before = [(r, r["list_id"]) for r in rows]
    for r in rows:
        r["list_id"] = body.get("list_id")
    cid = S.change(rows[0] if rows else None, "move", "Moved %d rows" % len(rows), lambda: [r.update(list_id=old) for r, old in before])
    return {"moved": len(rows), "change_id": cid, "batch_id": "b1"}


@route("POST", "/api/items/merge")
def r_merge(q, body, p):
    rows = [S.item(i) for i in body.get("item_ids") or []]
    if len(rows) < 2:
        raise Refuse(400, "Pick at least two rows to merge.")
    first, rest = rows[0], rows[1:]
    snap = [copy.deepcopy(r) for r in rows]

    def undo():
        for r, old in zip(rows, snap):
            r.update(old)

    for r in rest:
        first["quantity"] += r["quantity"]
        first["paid_total_cents"] = (first["paid_total_cents"] or 0) + (r["paid_total_cents"] or 0)
        r["status"] = "deleted"
    return {"item": S.view(first), "change_id": S.change(first, "merge", "Merged %d rows" % len(rows), undo), "merged": len(rows)}


def asian_view(item, fetch):
    """The exact Japanese / Asian-English code (ygocol/sources/yamlyugi.asian_code), made up: the English code
    with JP or AE, unless a test set an answer in S.asian (item id -> answer). Nothing on an older app."""
    lang = item["language"]
    if S.old_server or lang not in ("JP", "AE"):
        return {}
    key = str(item["item_id"])
    if not fetch and key not in S.asian_checked:
        return {"asian_code": None, "asian_code_state": "not_checked", "asian_code_options": [],
                "asian_code_note": "The code has not been checked yet."}
    S.asian_checked.add(key)
    if key in S.asian:
        return dict(S.asian[key])
    code = (S.view(item).get("set_code") or "").replace("-EN", "-" + lang)
    return {"asian_code": code, "asian_code_state": "found", "asian_code_options": [code],
            "asian_code_note": "Code %s: the same set in YAML Yugi." % code}


@route("GET", "/api/items/{item_id}")
def r_item(q, body, p):
    item = S.item(p["item_id"])
    return dict(S.view(item), **asian_view(item, False))


@route("GET", "/api/items/{item_id}/asian-code")
def r_item_asian(q, body, p):
    if S.old_server:
        raise Refuse(404, "Not found")
    return asian_view(S.item(p["item_id"]), True)


@route("PATCH", "/api/items/{item_id}")
def r_item_patch(q, body, p):
    item = S.item(p["item_id"])
    if item["status"] == "sold":
        allowed = {"sold_total_cents", "sold_fees_cents", "sold_on", "sold_platform", "paid_total_cents", "grading_fee_cents",
                   "grading_ship_cents", "insurance_cents", "acquired_on", "notes"}
        for k in body:
            if k not in allowed and body[k] != item.get(k):
                raise Refuse(400, "This card was sold. Only the sale details, the costs and the notes can be corrected.")
    else:
        S.check(body, item)
    before = copy.deepcopy(item)
    for k, v in body.items():
        if k in item and not k.startswith("_"):
            item[k] = v
    return {"item": S.view(item), "change_id": S.change(item, "edit", "Edited", lambda: item.update(before))}


@route("DELETE", "/api/items/{item_id}")
def r_item_delete(q, body, p):
    item = S.item(p["item_id"])
    item["status"] = "deleted"
    return {"change_id": S.change(item, "delete", "Deleted", lambda: item.update(status="owned"))}


@route("POST", "/api/items/{item_id}/restore")
def r_item_restore(q, body, p):
    item = S.item(p["item_id"])
    item["status"] = "owned"
    return {"item": S.view(item), "change_id": S.change(item, "restore", "Restored", lambda: item.update(status="deleted"))}


@route("POST", "/api/items/{item_id}/sell")
def r_item_sell(q, body, p):
    item = S.item(p["item_id"])
    n = body.get("quantity")
    if not isinstance(n, int) or n < 1 or n > item["quantity"]:
        raise Refuse(400, "You only have %d of this card." % item["quantity"])
    before = copy.deepcopy(item)
    sold = S._new_item({k: v for k, v in item.items() if not k.startswith("_") and k != "item_id"}, item["_est"])
    sold.update(quantity=n, status="sold", sold_total_cents=body.get("sold_total_cents"), sold_fees_cents=body.get("sold_fees_cents"),
                sold_on=body.get("sold_on"), sold_platform=body.get("sold_platform"))
    if n == item["quantity"]:
        item["status"] = "deleted"
        item["_gone"] = True
    else:
        item["quantity"] -= n

    def undo():
        item.update(before)
        del S.items[sold["item_id"]]

    remaining = None if n == before["quantity"] else S.view(item)
    return {"sold_item": S.view(sold), "remaining_item": remaining, "change_id": S.change(item, "sell", "Sold %d" % n, undo)}


@route("POST", "/api/undo")
def r_undo(q, body, p):
    want = body.get("change_id")
    todo = [c for c in S.changes if not c["undone"] and (want is None or c["change_id"] == want)]
    if not todo:
        raise Refuse(400, "There is nothing to undo.")
    entry = todo[-1]
    entry["_undo"]()
    entry["undone"] = True
    return {"undone": {k: v for k, v in entry.items() if not k.startswith("_")}, "changes": 1}


@route("GET", "/api/changes")
def r_changes(q, body, p):
    rows = [{k: v for k, v in c.items() if not k.startswith("_")} for c in reversed(S.changes)
            if not q.get("item_id") or str(c["item_id"]) == q["item_id"]]
    return {"changes": rows, "total": len(rows), "page": 1, "page_size": 50}


def lists_view():
    out = []
    for l in S.lists:
        rows = [S.view(i) for i in S.items.values() if i["status"] == "owned" and i["list_id"] == l["list_id"]]
        priced = [r for r in rows if r["est_cents"] is not None]
        out.append(dict(l, rows=len(rows), cards=sum(r["quantity"] for r in rows),
                        value_cents=sum(r["total_value_cents"] for r in priced) if priced else None,
                        unpriced=sum(r["quantity"] for r in rows if r["est_cents"] is None)))
    return out


@route("GET", "/api/lists")
def r_lists(q, body, p):
    return {"lists": lists_view(), "unlisted": {"rows": 0, "cards": 0, "value_cents": None, "unpriced": 0}}


@route("POST", "/api/lists")
def r_list_add(q, body, p):
    name = (body.get("name") or "").strip()
    if not name:
        raise Refuse(400, "Give the list a name.")
    if any(l["name"].lower() == name.lower() for l in S.lists):
        raise Refuse(400, "There is already a list called %s." % name)
    new = {"list_id": max(l["list_id"] for l in S.lists) + 1, "name": name, "sort": 9}
    S.lists.append(new)
    return new


@route("PATCH", "/api/lists/{list_id}")
def r_list_patch(q, body, p):
    lst = next((l for l in S.lists if str(l["list_id"]) == p["list_id"]), None)
    if lst is None:
        raise Refuse(404, "That list was not found.")
    lst["name"] = (body.get("name") or lst["name"]).strip()
    return lst


@route("DELETE", "/api/lists/{list_id}")
def r_list_delete(q, body, p):
    if any(i["status"] == "owned" and str(i["list_id"]) == p["list_id"] for i in S.items.values()):
        raise Refuse(400, "This list still holds cards. Move them to another list first.")
    S.lists[:] = [l for l in S.lists if str(l["list_id"]) != p["list_id"]]
    return {"deleted": int(p["list_id"])}


@route("POST", "/api/manual-cards")
def r_manual_add(q, body, p):
    if not (body.get("name") or "").strip():
        raise Refuse(400, "Type the card name.")
    mid = max(S.manual) + 1
    S.manual[mid] = {"manual_id": mid, "name": body["name"], "card_id": None, "set_code": body.get("set_code"),
                     "set_name": body.get("set_name"), "rarity": body.get("rarity"), "note": None,
                     "linked_printing_id": None, "created_at": NOW}
    return S.manual[mid]


@route("GET", "/api/manual-cards")
def r_manual_list(q, body, p):
    return {"manual_cards": list(S.manual.values())}


@route("GET", "/api/manual-cards/suggestions")
def r_manual_suggest(q, body, p):
    out = []
    for m in S.manual.values():
        found = [x for x in S.printings.values() if x["set_code"] == m["set_code"]]
        if m["linked_printing_id"] is None and found:
            out.append({"manual": m, "printings": found})
    return {"suggestions": out}


@route("POST", "/api/manual-cards/{manual_id}/link")
def r_manual_link(q, body, p):
    m = S.manual.get(int(p["manual_id"]))
    if m is None or body.get("printing_id") not in S.printings:
        raise Refuse(404, "That card was not found.")
    m["linked_printing_id"] = body["printing_id"]
    linked = [i for i in S.items.values() if i["manual_id"] == m["manual_id"]]
    for i in linked:
        i["printing_id"] = body["printing_id"]
        i["_est"] = 450

    def undo():
        m["linked_printing_id"] = None
        for i in linked:
            i["printing_id"] = None
            i["_est"] = None

    return {"manual": m, "printing": S.printings[body["printing_id"]], "items_linked": len(linked),
            "change_id": S.change(linked[0] if linked else None, "link", "Linked", undo)}


@route("GET", "/api/settings")
def r_settings(q, body, p):
    return S.settings


@route("GET", "/api/printing-photo")
def r_printing_photo(q, body, p):
    return {"product_id": None, "state": "none", "url": None}        # the fake has no printing photos


@route("GET", "/api/printing-photos/status")
def r_printing_photos_status(q, body, p):
    return {"on": bool(S.settings.get("tcg_photos")), "kept": 0, "waiting": 0, "stopped": None,
            "sentence": "0 photos kept on this PC."}


@route("PUT", "/api/settings")
def r_settings_put(q, body, p):
    unknown = sorted(set(body) - set(S.settings))
    if unknown:
        raise Refuse(400, "These settings are not known: %s." % ", ".join(unknown))
    S.settings.update(body)
    return S.settings


def card_view(c):
    return {"card_id": c["card_id"], "name": c["name"], "kind": c["kind"], "frame": c["frame"], "image_id": c["image_id"],
            "printings_count": sum(1 for x in S.printings.values() if x["card_id"] == c["card_id"])}


@route("GET", "/api/ref/search")
def r_search(q, body, p):
    text = (q.get("q") or "").lower()
    cards = [card_view(c) for c in S.cards.values() if text in c["name"].lower()]
    prints = [x for x in S.printings.values() if text.replace("o", "0") in x["set_code"].lower().replace("o", "0") or text in x["set_name"].lower()]
    return {"cards": cards[:30], "printings": prints[:30] if not cards else []}


@route("GET", "/api/ref/card/{card_id}")
def r_card(q, body, p):
    c = S.cards.get(int(p["card_id"])) if p["card_id"].isdigit() else None
    if c is None:
        raise Refuse(404, "That card was not found.")
    sets = {}
    for x in S.printings.values():
        if x["card_id"] == c["card_id"]:
            sets.setdefault(x["set_code"], {"set_code": x["set_code"], "set_name": x["set_name"], "tcg_date": x["tcg_date"], "printings": []})["printings"].append(x)
    return {"card": c, "artworks": [c["image_id"]], "sets": sorted(sets.values(), key=lambda s: s["tcg_date"], reverse=True)}


@route("GET", "/api/ref/by-code")
def r_by_code(q, body, p):
    return {"printings": [x for x in S.printings.values() if x["set_code"] == (q.get("code") or "").upper()]}


@route("GET", "/api/ref/printing/{printing_id}")
def r_printing(q, body, p):
    return S.printings[int(p["printing_id"])]


@route("GET", "/api/ref/filters")
def r_filters(q, body, p):
    return {"archetypes": ["Sample", "Test"], "attributes": ["DARK", "FIRE", "LIGHT"], "levels": [4, 5, 6, 7, 8],
            "sets": ["Second Test Set", "Test Set One"], "years": [2025, 2026],
            "rarities": sorted({x["rarity"] for x in S.printings.values()})}


@route("GET", "/api/status")
def r_status(q, body, p):
    return {"version": "0.1.0-test", "cards": len(S.cards), "printings": len(S.printings), "pictures": 6,
            "scanner": "ready", "data_dir_ok": True, "sources": []}


# ---- Getting Started (H4): four steps; each look moves a running step on, so a test sees it work then finish

def setup_step(step):
    for row in S.setup["steps"]:
        if row["id"] == step:
            return row
    raise Refuse(400, "Say which step: cards, pictures, scanner or index.")


def setup_view():
    for row in S.setup["steps"]:
        if row["state"] == "running":
            row["progress"] = round(min(1.0, row["progress"] + 0.25), 2)
            row["message"] = "Working: %d%%" % int(row["progress"] * 100)
            if row["progress"] >= 1:
                row.update(state="done", message="Finished.", can_start=False)
                if row["id"] == "cards":
                    setup_step("pictures").update(state="todo", can_start=True, message="")
    S.setup["finished"] = all(r["state"] in ("done", "skipped") for r in S.setup["steps"])
    if S.setup["finished"]:
        S.setup["chain"] = False
    return S.setup


@route("GET", "/api/setup/status")
def r_setup_status(q, body, p):
    return setup_view()


@route("POST", "/api/setup/start")
def r_setup_start(q, body, p):
    row = setup_step((body or {}).get("step"))
    if not row["can_start"]:
        raise Refuse(409, row["message"] or "That step cannot start yet.")
    row.update(state="running", progress=0.0, message="Starting", can_start=False, job_id="setup-" + row["id"])
    return {"job_id": row["job_id"]}


@route("POST", "/api/setup/skip")
def r_setup_skip(q, body, p):
    setup_step((body or {}).get("step")).update(state="skipped", can_start=True, message="")
    return setup_view()


@route("POST", "/api/setup/all")
def r_setup_all(q, body, p):
    S.setup["chain"] = True
    setup_step("cards").update(state="running", progress=0.0, message="Starting", can_start=False)
    return {"started": True, "message": "Downloading everything. You can keep using the app meanwhile."}


@route("POST", "/api/setup/close")
def r_setup_close(q, body, p):
    S.setup["show"] = False
    return {"ok": True}


def start_job(name):
    job = {"job_id": "job%d" % S.next_job, "name": name, "state": "running", "progress": 0.0, "message": "Starting",
           "started_at": NOW, "finished_at": None}
    S.jobs[job["job_id"]] = job
    S.next_job += 1
    return {"job_id": job["job_id"]}


@route("POST", "/api/prices/refresh")
def r_refresh(q, body, p):
    return start_job("refresh")


@route("POST", "/api/catalog/refresh")
def r_catalog(q, body, p):
    return start_job("catalog")


@route("GET", "/api/jobs")
def r_jobs(q, body, p):
    return {"jobs": list(S.jobs.values())}


@route("GET", "/api/jobs/{job_id}")
def r_job(q, body, p):
    job = S.jobs.get(p["job_id"])
    if job is None:
        raise Refuse(404, "That job is not known any more.")
    if job["state"] == "running":           # each look moves it on, so a test sees progress then the end
        job["progress"] = round(min(1.0, job["progress"] + 0.5), 2)
        job["message"] = "Prices: step %d of 2" % int(job["progress"] * 2)
        if job["progress"] >= 1:
            job.update(state="done", message="Prices are up to date.", finished_at=NOW)
    return job


@route("GET", "/api/prices/status")
def r_price_status(q, body, p):
    return {"sources": [
        {"source": "tcgcsv", "name": "TCGplayer prices (TCGCSV)", "enabled": True, "last_ok": "2026-12-09T08:00:00Z",
         "last_try": "2026-12-09T08:00:00Z", "last_error": None, "stale": False, "sentence": "TCGplayer prices (TCGCSV): prices of 2026-12-08 (checked 2026-12-09)."},
        {"source": "fx", "name": "Exchange rates", "enabled": True, "last_ok": "2026-12-01T08:00:00Z", "last_try": "2026-12-09T08:00:00Z",
         "last_error": "The rates site did not answer.", "stale": True,
         "sentence": "Exchange rates: last updated 2026-12-01. The last try failed: The rates site did not answer. The data of 2026-12-01 is still in use."},
        {"source": "pricecharting", "name": "PriceCharting", "enabled": False, "last_ok": None, "last_try": None, "last_error": None,
         "stale": False, "sentence": "PriceCharting: off (no key stored)."}], "last_refresh_at": NOW, "refresh_due": False}


@route("GET", "/api/prices/item/{item_id}")
def r_estimate(q, body, p):
    return estimate(S.item(p["item_id"]))


@route("GET", "/api/prices/history")
def r_price_history(q, body, p):
    item = S.item(q.get("item_id") or "0")
    if item["_est"] is None:
        return {"points": []}
    return {"points": [{"day": "2026-11-%02d" % d, "market_cents": int(item["_est"] * (0.8 + d / 150)), "low_cents": int(item["_est"] * (0.6 + d / 150))} for d in range(1, 31)]}


@route("POST", "/api/prices/manual")
def r_price_manual(q, body, p):
    if not isinstance(body.get("amount_cents"), int) or body["amount_cents"] <= 0:
        raise Refuse(400, "Type the price.")
    obs = dict(body, obs_id=len(S.obs) + 1)
    S.obs.append(obs)
    return obs


@route("GET", "/api/value/summary")
def r_summary(q, body, p):
    data = list_items({"page_size": "200", "list_id": q.get("list_id") or ""})
    t = data["totals"]
    out = {k: t[k] for k in ("cost_cents", "gain_cents", "gain_cards", "gain_value_cents", "gain_cost_cents",
                             "cost_unknown_cards", "cards", "priced", "unpriced", "asking_only_cards", "stale_cards",
                             "projected_cards", "projected_cents",
                             "price_on", "oldest_price_on", "as_of")}
    out.update(total_cents=t["value_cents"],
               change={"1d": {"cents": 1234, "pct": 0.4, "since": "2026-12-07", "exact": True, "price_cents": 1000,
                              "price_pct": 0.3, "price_cards": 200, "holdings_cents": 234},
                       "7d": {"cents": -5600, "pct": -1.8, "since": "2026-11-29", "exact": False, "price_cents": -6000,
                              "price_pct": -1.9, "price_cards": 190, "holdings_cents": 400},
                       "30d": None},
               lists=[{"list_id": l["list_id"], "name": l["name"], "total_cents": l["value_cents"], "cards": l["cards"]}
                      for l in lists_view()])
    # the two plain sums beside the value: made-up listed numbers for the ungraded rows that have a price
    raw = [r for r in data["items"] if not r.get("is_graded")]
    market = [r for r in raw if r["est_cents"] is not None]
    asking = [r for r in raw if r["est_cents"] is not None or r["asking_cents"]]
    out["listed"] = {
        "market_total_cents": sum(r["est_cents"] * r["quantity"] for r in market) if market else None,
        "market_cards": sum(r["quantity"] for r in market),
        "asking_total_cents": sum((r["asking_cents"] or int(r["est_cents"] * 0.9)) * r["quantity"] for r in asking) if asking else None,
        "asking_cards": sum(r["quantity"] for r in asking),
        "listed_cards": sum(r["quantity"] for r in raw)}
    return out


@route("GET", "/api/value/history")
def r_history(q, body, p):
    return {"points": [{"day": "2026-11-%02d" % d, "total_cents": 500000 + d * 3100 + (d % 4) * 900, "cost_cents": 150000 + d * 400,
                        "cards": 250, "unpriced": 20} for d in range(1, 31)], "estimated_history": True}


@route("GET", "/api/value/movers")
def r_movers(q, body, p):
    rows = [S.view(i) for i in list(S.items.values())[:40] if i["status"] == "owned" and i["_est"] is not None][:6]
    kind = q.get("kind")
    for n, r in enumerate(rows):
        then = int(r["est_cents"] * (1.3 if kind == "losers" else 0.75))
        r.update(then_cents=then, now_cents=r["est_cents"], change_cents=r["est_cents"] - then,
                 change_pct=round((r["est_cents"] - then) * 100 / then, 1))
    return {"items": rows, "kind": kind, "days": 7, "compared_with": "2026-12-02"}


@route("GET", "/api/value/sold")
def r_sold(q, body, p):
    rows = []
    for i in S.items.values():
        if i["status"] == "sold":
            v = S.view(i)
            v["profit_cents"] = v["gain_cents"]
            rows.append(v)
    size = max(1, min(200, int(q.get("page_size") or 60)))
    page = max(1, int(q.get("page") or 1))
    return {"items": rows[(page - 1) * size:page * size], "total": len(rows), "page": page, "page_size": size,
            "totals": totals_of(rows, "sold"), "by_year": [], "by_platform": []}


@route("GET", "/api/alerts")
def r_alerts(q, body, p):
    return {"alerts": S.alerts}


@route("POST", "/api/alerts")
def r_alert_add(q, body, p):
    new = {"alert_id": max([a["alert_id"] for a in S.alerts] or [0]) + 1, "kind": body.get("kind"), "item_id": body.get("item_id"),
           "pct": body.get("pct"), "days": body.get("days"), "enabled": True, "created_at": NOW,
           "card": S.view(S.item(body["item_id"]))["name"] if body.get("item_id") else None}
    S.alerts.append(new)
    return new


@route("PATCH", "/api/alerts/{alert_id}")
def r_alert_patch(q, body, p):
    a = next(a for a in S.alerts if str(a["alert_id"]) == p["alert_id"])
    a.update(body)
    return a


@route("DELETE", "/api/alerts/{alert_id}")
def r_alert_delete(q, body, p):
    S.alerts[:] = [a for a in S.alerts if str(a["alert_id"]) != p["alert_id"]]
    return {"deleted": int(p["alert_id"])}


@route("GET", "/api/alerts/events")
def r_events(q, body, p):
    return {"events": S.events, "unseen": sum(1 for e in S.events if not e["seen"])}


@route("GET", "/api/notify")
def r_notify(q, body, p):
    return dict(S.notify, pc=S.settings["notify_pc"])


@route("PUT", "/api/notify/discord")
def r_notify_discord(q, body, p):
    if not str((body or {}).get("url", "")).startswith("https://discord.com/api/webhooks/"):
        raise Refuse(400, "Paste the webhook address Discord gave you.")
    S.notify["discord"] = True
    return r_notify(q, body, p)


@route("DELETE", "/api/notify/discord")
def r_notify_discord_off(q, body, p):
    S.notify["discord"] = False
    return r_notify(q, body, p)


@route("DELETE", "/api/notify/phones")
def r_notify_phones_off(q, body, p):
    S.notify["phones"] = 0
    return r_notify(q, body, p)


@route("POST", "/api/notify/test")
def r_notify_test(q, body, p):
    results = {}
    if S.settings["notify_pc"]:
        results["pc"] = "sent"
    if S.notify["phones"]:
        results["phone"] = "sent"
    if S.notify["discord"]:
        results["discord"] = "sent"
    return {"results": results, "status": r_notify(q, body, p)}


@route("POST", "/api/alerts/events/seen")
def r_events_seen(q, body, p):
    for e in S.events:
        e["seen"] = True
    return {"marked": len(S.events)}


@route("POST", "/api/scan")
def r_scan(q, body, p):
    if not body:
        raise Refuse(400, "No picture was sent.")
    pids = sorted(S.printings)
    scan = S._new_scan(p.get("_batch") or "upload1", [S._scan_card(S.printings[pids[(S.next_scan * 3) % len(pids)]], confident=True)])
    scan["status"] = "queued"
    return {"scan_id": scan["scan_id"], "batch_id": scan["batch_id"]}


@route("GET", "/api/scan/pending")
def r_pending(q, body, p):
    return {"scans": [s for s in S.scans.values() if s["status"] == "ready"], "waiting": 0}


@route("GET", "/api/scan/batch/{batch_id}")
def r_batch(q, body, p):
    rows = [s for s in S.scans.values() if s["batch_id"] == p["batch_id"]]
    for s in rows:                           # a queued photo is ready by the first look
        if s["status"] == "queued":
            s["status"] = "ready"
    return {"scans": rows}


@route("GET", "/api/scan/{scan_id}")
def r_scan_get(q, body, p):
    return S.scans[int(p["scan_id"])]


@route("POST", "/api/scan/{scan_id}/confirm")
def r_scan_confirm(q, body, p):
    scan = S.scans.get(int(p["scan_id"]))
    if scan is None or scan["status"] != "ready":
        raise Refuse(409, "This scan was already added.")
    answer = S.add_item(dict(body.get("item") or {}, merge=False))
    cards = scan["result"]["cards"]
    index = body.get("card_index", 0)
    if cards:
        cards[index]["item_id"] = answer["item"]["item_id"]
    if all(c.get("item_id") is not None for c in cards):
        scan["status"] = "confirmed"
    return dict(answer["item"], change_id=answer["change_id"])


@route("POST", "/api/scan/{scan_id}/discard")
def r_scan_discard(q, body, p):
    S.scans[int(p["scan_id"])]["status"] = "discarded"
    return {"scan_id": int(p["scan_id"]), "status": "discarded"}


@route("GET", "/api/export.csv")
def r_export(q, body, p):
    if q.get("preview"):
        fmt = q.get("format") or "full"
        skipped = []
        if fmt in ("insurance", "tcgplayer", "whatnot"):
            skipped = [{"item_id": i["item_id"], "name": S.view(i)["name"], "set_code": S.view(i)["set_code"],
                        "quantity": i["quantity"], "reason": "No price data, so there is no price to suggest."}
                       for i in S.items.values() if i["status"] == "owned" and i["_est"] is None][:3]
        notes = ["1 row is in the file. %d rows of your collection are left out." % len(skipped)] if skipped else []
        return {"format": fmt, "filename": "collection-%s-%s.csv" % (fmt, TODAY), "header": ["name", "set code"],
                "rows": 1, "skipped": skipped, "notes": notes}
    return ("raw", b"\xef\xbb\xbfname,set code\r\nTest Dragon of Dawn,TST1-EN001\r\n", "text/csv; charset=utf-8",
            {"Content-Disposition": 'attachment; filename="collection-%s-%s.csv"' % (q.get("format") or "full", TODAY)})


@route("POST", "/api/import/csv")
def r_import_csv(q, body, p):
    rows = csv_rows(body)
    dry = q.get("dry_run", "1") != "0"
    counts = {"total": len(rows), "ok": 0, "error": 0, "duplicate": 0, "unknown_card": 0}
    for r in rows:
        counts[r["status"]] += 1
    out = {"rows": rows, "counts": counts, "batch_id": None, "dry_run": dry, "notes": []}
    if dry:
        return out
    made = []
    for r in rows:
        if r["will_add"]:
            made.append(S._new_item({"printing_id": r["parsed"]["printing_id"], "quantity": r["parsed"]["quantity"]}, 321))
    out.update(batch_id="imp1", added={"rows": len(made), "cards": sum(m["quantity"] for m in made)},
               change_id=S.change(made[0] if made else None, "import", "Imported %d rows" % len(made), lambda: [m.update(status="deleted") for m in made]),
               message="Added %d rows. One undo takes the whole import out again." % len(made))
    return out


@route("POST", "/api/import/ydk")
def r_import_ydk(q, body, p):
    ids = [int(l) for l in body.decode("utf-8", "replace").split() if l.isdigit()]
    cards = []
    for cid in dict.fromkeys(ids):
        c = S.cards.get(cid)
        cards.append({"card_id": cid, "name": c["name"] if c else None, "main": ids.count(cid), "extra": 0, "side": 0, "count": ids.count(cid),
                      "printings": [x for x in S.printings.values() if x["card_id"] == cid], "picked": None,
                      "status": "not_added" if c else "unknown_card",
                      "message": "No printing picked: not added." if c else "This card number is not in the card data."})
    return {"list_name": q.get("list_name") or "Deck", "list_exists": False, "cards": cards, "counts": {"cards": len(cards)},
            "batch_id": None, "dry_run": True, "notes": ["A deck file names cards only."]}


@route("GET", "/api/backups")
def r_backups(q, body, p):
    return {"backups": S.backups}


@route("POST", "/api/backups")
def r_backup_now(q, body, p):
    new = {"name": "backup-2026-12-09-12000%d.zip" % len(S.backups), "size": 2500000, "created_at": NOW, "reason": "manual", "can_restore": True}
    S.backups.insert(0, new)
    return dict(new, message="Backup written: %s. Card pictures and saved keys are not in a backup." % new["name"])


@route("POST", "/api/backups/restore")
def r_backup_restore(q, body, p):
    if not any(b["name"] == body.get("name") for b in S.backups):
        raise Refuse(404, "That backup was not found.")
    return {"restored": {"name": body["name"]}, "safety_backup": "safety.zip", "message": "Restored %s. A safety copy was taken first." % body["name"]}


@route("GET", "/api/backups/settings")
def r_backup_settings(q, body, p):
    return {"backup_dir": S.settings["backup_dir"], "backup_dir_ok": None, "backup_keep": S.settings["backup_keep"]}


@route("GET", "/api/phone/status")
def r_phone(q, body, p):
    return {"on": True, "port": 5681, "address": "https://my-pc.example-tailnet.ts.net:5681/", "pin_set": True, "locked": False,
            "phones_signed_in": 1, "note": "Ready. Open the address on the iPhone and add it to the home screen."}


@route("POST", "/api/sources/whatnot-sales")
def r_whatnot(q, body, p):
    if not S.settings["whatnot_sales_enabled"]:
        raise Refuse(403, "Reading your Whatnot sales is switched off. Turn on 'Use my Whatnot sales' in the settings first.")
    first = S.printings[1]
    return {"candidates": [{"ext_key": "o1", "title": "Test Dragon of Dawn TST1-EN001 Secret", "unit_price_cents": 1500, "sold_on": "2026-12-01",
                            "suggestion": first, "found_by": "set code", "choices": [first, S.printings[2]]}],
            "skipped": 2, "already_confirmed": 0, "lines_read": 3, "note": "Nothing is stored until you confirm a line."}


@route("POST", "/api/sources/whatnot-sales/confirm")
def r_whatnot_confirm(q, body, p):
    return {"added": len(body.get("rows") or []), "refused": []}


@route("POST", "/api/sources/pricecharting/key")
def r_pc_key(q, body, p):
    return {"enabled": True}


@route("DELETE", "/api/sources/pricecharting/key")
def r_pc_key_delete(q, body, p):
    return {"enabled": False, "purged": 0, "message": "The key is gone."}


# ---------------------------------------------------------------------------------------------- server

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def send(self, status, body, ctype, headers=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, status, obj):
        self.send(status, json.dumps(obj).encode("utf-8"), "application/json; charset=utf-8")

    def handle_any(self):
        host = self.headers.get("Host", "")
        if host not in ("127.0.0.1:%d" % self.server.server_port, "localhost:%d" % self.server.server_port):
            return self.send_json(403, {"error": "This address is not allowed."})
        url = urlsplit(self.path)
        path, query = url.path, dict(parse_qsl(url.query, keep_blank_values=True))
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if 0 < length <= 40 * 1024 * 1024 else b""
        method = self.command
        if path == "/__reset" and method == "POST":
            with S.lock:
                S.reset()
            return self.send_json(200, {"ok": True})
        if path == "/__log":
            with S.lock:
                return self.send_json(200, {"log": list(S.log)})
        if path == "/__test" and method == "POST":
            data = json.loads(raw or b"{}")
            with S.lock:
                S.fail = data.get("fail") or {}
                S.missing = data.get("missing") or []
                S.asian = data.get("asian") or {}               # item id -> the asian-code answer
                S.old_server = bool(data.get("old_server"))     # act like the app before 2026-12-10 (H2)
                if "setup" in data:                             # Getting Started (H4): {"show": true, ...}
                    S.setup = fake_setup(**data["setup"])
            return self.send_json(200, {"ok": True})
        if path.startswith("/api/"):
            return self.api(method, path, query, raw)
        if method != "GET":
            return self.send_json(405, {"error": "Not allowed."})
        m = re.fullmatch(r"/img/(small|cropped)/(\d{1,12})\.jpg", path)
        if m:
            with S.lock:
                S.log.append("GET " + path)
            if int(m.group(2)) % 2 == 0:
                return self.send(200, CARD_PIC, "image/png")
            return self.send_json(404, {"error": "That picture is not downloaded yet."})
        if re.fullmatch(r"/photo/[A-Za-z0-9._-]{1,80}", path):
            return self.send(200, PHOTO, "image/png")
        return self.static(path)

    def api(self, method, path, query, raw):
        with S.lock:
            S.log.append(method + " " + self.path)
            key = method + " " + path
            if key in S.fail:
                status, message = S.fail[key]
                return self.send_json(status, {"error": message})
            if any(path.startswith(prefix) for prefix in S.missing):
                return self.send_json(404, {"error": "Not found"})
            body = raw
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip()
            if ctype == "application/json":
                try:
                    body = json.loads(raw or b"{}")
                except ValueError:
                    return self.send_json(400, {"error": "Send JSON."})
            elif method in ("POST", "PUT", "PATCH") and not raw:
                body = {}
            for m, _pattern, regex, fn in ROUTES:
                found = regex.match(path) if m == method else None
                if found:
                    params = found.groupdict()
                    if path == "/api/scan":
                        params["_batch"] = self.headers.get("X-Batch-Id")
                    try:
                        out = fn(query, body, params)
                    except Refuse as e:
                        return self.send_json(e.status, {"error": e.message})
                    except (KeyError, ValueError, StopIteration, TypeError, AttributeError):
                        return self.send_json(400, {"error": "That request could not be understood."})
                    if isinstance(out, tuple) and out and out[0] == "raw":
                        return self.send(200, out[1], out[2], out[3])
                    return self.send_json(200, out)
        return self.send_json(404, {"error": "Not found"})

    def static(self, path):
        if path == "/":
            path = "/index.html"
        target = (WEB / path.lstrip("/")).resolve()
        if WEB not in target.parents or not target.is_file():
            return self.send_json(404, {"error": "Not found"})
        self.send(200, target.read_bytes(), TYPES.get(target.suffix, "application/octet-stream"))

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = handle_any


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    request_queue_size = 64


def make_server(port=PORT):
    return Server(("127.0.0.1", port), Handler)


def get_log():
    with S.lock:
        return list(S.log)


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else PORT
    print("Fake API with made-up cards on http://127.0.0.1:%d/ (Ctrl+C stops it)" % port)
    make_server(port).serve_forever()
