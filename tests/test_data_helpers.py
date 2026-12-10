"""Shared pieces for the B2 data tests: a temp data folder, a fake web, a fake clock, made-up cards.

No test here. Nothing in the data tests touches the network (net.OFFLINE) or the real data folder.
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ygocol import db, net, paths      # noqa: E402

net.OFFLINE = True

SAMPLES = ROOT / "research" / "samples"
FIXTURES = ROOT / "tests" / "fixtures"


def sample(name):
    return json.loads((SAMPLES / name).read_text(encoding="utf-8"))


class FakeClock:
    """A clock that only moves when someone sleeps."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps = []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class FakeWeb:
    """Stands in for the network. routes: url -> bytes | str | dict/list (sent as JSON) | (status, body) |
    Exception (raised) | callable(url) -> any of those. A key ending in '*' matches by prefix."""

    def __init__(self, routes=None):
        self.routes = dict(routes or {})
        self.calls = []
        self.headers_seen = []
        self.times = []
        self.clock = None

    def __call__(self, url, headers, timeout):
        self.calls.append(url)
        self.headers_seen.append(dict(headers))
        if self.clock is not None:
            self.times.append(self.clock.now)
        reply = self.routes.get(url)
        if reply is None:
            for key in sorted(self.routes, key=len, reverse=True):
                if key.endswith("*") and url.startswith(key[:-1]):
                    reply = self.routes[key]
                    break
        if callable(reply):
            reply = reply(url)
        if isinstance(reply, Exception):
            raise reply
        if reply is None:
            return 404, {}, b""
        status = 200
        if isinstance(reply, tuple):
            status, reply = reply
        if isinstance(reply, (dict, list)):
            reply = json.dumps(reply)
        if isinstance(reply, str):
            reply = reply.encode("utf-8")
        return status, {"content-type": "application/octet-stream"}, reply

    def count(self, part):
        return sum(1 for url in self.calls if part in url)


class DataCase(unittest.TestCase):
    """A fresh temp data folder and database per test."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ygocol-test-"))
        paths.set_data_dir(self.tmp)
        self.conn = db.connect()
        self.clock = FakeClock()
        self.web = FakeWeb()
        self.web.clock = self.clock
        self.client = net.Client(transport=self.web, clock=self.clock.clock, sleep=self.clock.sleep,
                                 cache_dir=self.tmp / "netcache")
        net.set_default_client(self.client)

    def tearDown(self):
        net.set_default_client(None)
        self.conn.close()
        paths.set_data_dir(None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def one(self, sql, args=()):
        row = self.conn.execute(sql, args).fetchone()
        return row[0] if row is not None else None

    def add_item(self, printing_id, quantity=1):
        now = db.now_iso()
        cur = self.conn.execute(
            "INSERT INTO items (printing_id, quantity, created_at, updated_at) VALUES (?,?,?,?)",
            (printing_id, quantity, now, now))
        return cur.lastrowid


def card(card_id, name, sets=(), *, type="Effect Monster", frame="effect", images=None, formats=("TCG", "OCG"),
         **extra):
    """A hand-typed card record in YGOPRODeck's shape. sets: [(set_code, set_name, rarity as the source spells it)]."""
    record = {
        "id": card_id, "name": name, "type": type, "frameType": frame, "desc": "Test text.", "race": "Warrior",
        "card_images": [{"id": i} for i in (images if images is not None else [card_id])],
        "misc_info": [{"tcg_date": "2020-01-02", "ocg_date": "2019-01-02", "konami_id": card_id % 100000,
                       "formats": list(formats)}],
    }
    if sets:
        record["card_sets"] = [{"set_name": s[1], "set_code": s[0], "set_rarity": s[2], "set_rarity_code": "",
                                "set_price": "0"} for s in sets]
    record.update(extra)
    return record


RA01 = "25th Anniversary Rarity Collection"
LOB = "Legend of Blue Eyes White Dragon"


def test_cards():
    """Made-up and hand-typed records that cover the awkward cases."""
    return [
        card(14558127, "Ash Blossom & Joyous Spring", [
            ("RA01-EN008", RA01, "Collector's Rare"), ("RA01-EN008", RA01, "Platinum Secret Rare"),
            ("RA01-EN008", RA01, "Quarter Century Secret Rare"), ("RA01-EN008", RA01, "Secret Rare"),
            ("RA01-EN008", RA01, "Super Rare"), ("RA01-EN008", RA01, "Ultimate Rare"),
            ("RA01-EN008", RA01, "Ultra Rare"), ("MACR-EN036", "Maximum Crisis", "Secret Rare"),
            ("L5DD-ENC09", "Legendary 5D&apos;s Decks", "2"),
        ], images=[14558127, 14558128], level=3, atk=0, attribute="FIRE", archetype="Yo-kai Girl",
             **{"def": 1800}),
        card(89631139, "Blue-Eyes White Dragon", [
            ("LOB-001", LOB, "Ultra Rare"), ("LOB-E001", LOB, "Ultra Rare"), ("LOB-EN001", LOB, "Ultra Rare"),
        ], type="Normal Monster", frame="normal", images=[89631139, 89631140],
             banlist_info={"ban_tcg": "Limited"}),
        card(46986420, "Dark Magician", [("LOB-005", LOB, "Ultra Rare")], type="Normal Monster", frame="normal",
             images=[46986420, 36996508]),
        card(55144522, "Pot of Greed", [("LOB-119", LOB, "Rare")], type="Spell Card", frame="spell"),
        card(900001, "Test Twin Alpha", [("BLCR-EN012", "Battles of Legend: Crystal Revenge", "Secret Rare")]),
        card(900002, "Test Twin Beta", [("BLCR-EN012", "Battles of Legend: Crystal Revenge", "Secret Rare")]),
        card(900003, "Test Short Printed", [("TST-001", "Test Set", "Short Print")]),
        card(900004, "Test Rush Card", [("RD/KP01-JP001", "Rush Set", "Rare")], formats=("Rush Duel",)),
        card(300000001, "Test Skill", [("SGX3-ENS01", "Speed Duel GX", "Common")], type="Skill Card",
             frame="skill"),
        card(900005, "Test Token", type="Token", frame="token"),
        card(900006, "Test Platinum", [
            ("RA05-EN010", "Rarity Collection 5", "PLatinum Secret Rare"),
            ("RA05-EN010", "Rarity Collection 5", "force-SMW"),
            ("RA05-EN010", "Rarity Collection 5", "Collector's Rare"),
            ("SP18-EN001", "Star Pack VRAINS", "Starfoil"),
        ]),
        card(900007, "Test Unlisted Card"),
        card(900008, "Test Pendulum", [("TST-002", "Test Set", "Common")], type="Pendulum Effect Monster",
             frame="effect_pendulum"),
    ]


TEST_SETS = [
    {"set_name": RA01, "set_code": "RA01", "num_of_cards": 79, "tcg_date": "2023-11-02"},
    {"set_name": LOB, "set_code": "LOB", "num_of_cards": 126, "tcg_date": "2002-03-08"},
    {"set_name": "Legendary 5D&apos;s Decks", "set_code": "L5DD", "num_of_cards": 5, "tcg_date": "2024-10-17"},
]


def tcg_product(product_id, name, number=None, rarity=None, group_id=1):
    ext = []
    if number:
        ext.append({"name": "Number", "displayName": "Number", "value": number})
    if rarity:
        ext.append({"name": "Rarity", "displayName": "Rarity", "value": rarity})
    return {"productId": product_id, "name": name, "groupId": group_id, "extendedData": ext,
            "url": "https://www.tcgplayer.com/product/%d/x" % product_id}


def tcg_price(product_id, edition, market=None, low=None, mid=None, high=None, direct=None):
    return {"productId": product_id, "lowPrice": low, "midPrice": mid, "highPrice": high, "marketPrice": market,
            "directLowPrice": direct, "subTypeName": edition}
