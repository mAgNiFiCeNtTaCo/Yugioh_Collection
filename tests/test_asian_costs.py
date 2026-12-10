"""Brief H2 (2026-12-10), server side: the exact Japanese / Asian-English set code for the look-up buttons, and the
"only cards with no cost" filter plus quick cost edits. Temp data folder, YAML Yugi faked, no network, no port.

Run:  .venv\\Scripts\\python.exe -m unittest tests.test_asian_costs
"""
from __future__ import annotations

import json
import sys
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_data_helpers import FIXTURES, TEST_SETS, DataCase, test_cards  # noqa: E402

from ygocol import api_collection, catalog, collection, net  # noqa: E402
from ygocol.sources import yamlyugi  # noqa: E402

ASH = 14558127
SAMPLE = json.loads((FIXTURES / "data_yamlyugi_sample.json").read_text(encoding="utf-8"))
FIELDS = {"asian_code", "asian_code_state", "asian_code_note", "asian_code_options"}


def ctx(conn, item_id=None, body=None, query=None):
    return types.SimpleNamespace(conn=conn, params={"item_id": str(item_id)} if item_id is not None else {},
                                 query=query or {}, json=body, body=b"", headers={}, via="pc")


def card_file(ja=(), en=()):
    return {"password": 1, "sets": {"en": [{"set_number": c, "set_name": n, "rarities": ["Common"]} for c, n in en],
                                    "ja": [{"set_number": c, "set_name": n, "rarities": ["Common"]} for c, n in ja]}}


class MatchTests(unittest.TestCase):
    """yamlyugi.match_code on YAML Yugi's real layout (the Ash Blossom sample read on 2026-12-09)."""

    def test_same_set_and_number(self):
        got = yamlyugi.match_code(SAMPLE, "MACR-EN036", "Maximum Crisis", "JP")
        self.assertEqual((got["asian_code"], got["asian_code_state"]), ("MACR-JP036", "found"))
        self.assertIn("same set as MACR-EN036", got["asian_code_note"])

    def test_asian_english_is_the_japanese_code_with_ae(self):
        got = yamlyugi.match_code(SAMPLE, "MACR-EN036", "Maximum Crisis", "AE")
        self.assertEqual((got["asian_code"], got["asian_code_state"]), ("MACR-AE036", "found"))
        self.assertIn("Japanese codes only", got["asian_code_note"])
        self.assertTrue(all("-AE" in c for c in got["asian_code_options"]))

    def test_a_set_with_another_code_but_the_same_name(self):
        file = dict(SAMPLE, sets=dict(SAMPLE["sets"]))
        got = yamlyugi.match_code(file, "SDSB-EN019", "Structure Deck: Soulburner", "JP")
        self.assertEqual(got["asian_code"], "SD35-JP019")
        self.assertIn("Japanese version of Structure Deck: Soulburner", got["asian_code_note"])

    def test_no_set_match_lists_every_candidate_and_picks_none(self):
        got = yamlyugi.match_code(SAMPLE, "RA01-EN008", "25th Anniversary Rarity Collection", "JP")
        self.assertIsNone(got["asian_code"])
        self.assertEqual(got["asian_code_state"], "unclear")
        self.assertEqual(got["asian_code_options"], ["MACR-JP036", "RC02-JP009", "SD35-JP019", "20TH-JPC85"])
        self.assertIn("4 Japanese codes", got["asian_code_note"])
        self.assertIn("search by the card's name", got["asian_code_note"])

    def test_the_only_japanese_print_is_taken(self):
        file = card_file(ja=[("LOCR-JP014", "Limit Over Collection: The Rivals")])
        got = yamlyugi.match_code(file, "MAMS-EN014", "Magnificent Maestros", "JP")
        self.assertEqual((got["asian_code"], got["asian_code_state"]), ("LOCR-JP014", "found"))
        self.assertIn("only Japanese printing", got["asian_code_note"])

    def test_two_in_the_same_set(self):
        file = card_file(ja=[("TEST-JP001", "Test"), ("TEST-JP002", "Test"), ("OTHR-JP009", "Other")])
        self.assertEqual(yamlyugi.match_code(file, "TEST-EN002", "Test", "JP")["asian_code"], "TEST-JP002")
        unclear = yamlyugi.match_code(file, "TEST-EN003", "Test", "JP")
        self.assertEqual(unclear["asian_code_state"], "unclear")
        self.assertEqual(unclear["asian_code_options"], ["TEST-JP001", "TEST-JP002"])   # only the same set's

    def test_no_japanese_code_at_all(self):
        got = yamlyugi.match_code(card_file(en=[("TEST-EN001", "Test")]), "TEST-EN001", "Test", "JP")
        self.assertEqual((got["asian_code"], got["asian_code_state"]), (None, "none"))

    def test_many_candidates_are_shortened_in_the_sentence(self):
        file = card_file(ja=[("S%03d-JP001" % n, "Set %d" % n) for n in range(10)])
        got = yamlyugi.match_code(file, "ZZZZ-EN050", "Nothing", "JP")
        self.assertIn("and 4 more", got["asian_code_note"])
        self.assertEqual(len(got["asian_code_options"]), 10)

    def test_odd_files_do_not_break_it(self):
        for bad in (None, [], {"sets": None}, {"sets": {"ja": "x"}}, {"sets": {"ja": [None, 3, {"set_number": None}]}}):
            self.assertEqual(yamlyugi.match_code(bad, "MACR-EN036", "x", "JP")["asian_code_state"], "none")


class AsianCodeRouteTests(DataCase):
    def setUp(self):
        super().setUp()
        catalog.import_cards(self.conn, test_cards(), TEST_SETS)
        self.web.routes[yamlyugi.URL % ASH] = SAMPLE

    def printing(self, code, rarity=None):
        sql = "SELECT printing_id FROM printings WHERE set_code = ?" + (" AND rarity = ?" if rarity else "")
        return self.one(sql + " ORDER BY printing_id", (code, rarity) if rarity else (code,))

    def item(self, code, language, rarity=None):
        return collection.add_item(self.conn, {"printing_id": self.printing(code, rarity), "language": language,
                                               "merge": False})["item"]["item_id"]

    def detail(self, item_id):
        return api_collection.item_get(ctx(self.conn, item_id))

    def ask(self, item_id):
        return api_collection.item_asian_code(ctx(self.conn, item_id))

    def test_the_card_page_answer_never_fetches_and_the_route_fetches_once(self):
        item_id = self.item("MACR-EN036", "JP")
        first = self.detail(item_id)
        self.assertEqual(first["asian_code_state"], "not_checked")
        self.assertIsNone(first["asian_code"])
        self.assertEqual(self.web.calls, [])                              # opening the card sends nothing
        got = self.ask(item_id)
        self.assertEqual((got["asian_code"], got["asian_code_state"]), ("MACR-JP036", "found"))
        self.assertEqual(self.web.calls, [yamlyugi.URL % ASH])
        again = self.detail(item_id)                                       # now from the saved file
        self.assertEqual((again["asian_code"], again["asian_code_state"]), ("MACR-JP036", "found"))
        self.assertEqual(self.ask(item_id)["asian_code"], "MACR-JP036")
        self.assertEqual(len(self.web.calls), 1)                          # one request, kept 30 days
        self.assertIsNone(self.one("SELECT last_error FROM source_status WHERE source = 'yamlyugi'"))
        self.assertIsNotNone(self.one("SELECT last_ok FROM source_status WHERE source = 'yamlyugi'"))
        json.dumps(again)

    def test_unclear_rows_and_other_rows_of_the_same_card_share_the_file(self):
        unclear = self.item("RA01-EN008", "JP", "Secret Rare")
        ae = self.item("MACR-EN036", "AE")
        got = self.ask(unclear)
        self.assertEqual(got["asian_code_state"], "unclear")
        self.assertIn("RC02-JP009", got["asian_code_options"])
        self.assertEqual(self.detail(ae)["asian_code"], "MACR-AE036")     # same card: no second request
        self.assertEqual(len(self.web.calls), 1)

    def test_english_rows_get_nothing_and_send_nothing(self):
        item_id = self.item("MACR-EN036", "EN")
        self.assertFalse(FIELDS & set(self.detail(item_id)))
        self.assertEqual(self.ask(item_id), {})
        self.assertEqual(self.web.calls, [])

    def test_a_row_that_already_carries_an_asian_code_keeps_it(self):
        manual = collection.add_manual_card(self.conn, {"name": "New Japanese Card", "set_code": "QCCU-JP001"})
        item_id = collection.add_item(self.conn, {"manual_id": manual["manual_id"], "language": "JP"})["item"]["item_id"]
        got = self.ask(item_id)
        self.assertEqual((got["asian_code"], got["asian_code_state"]), ("QCCU-JP001", "own"))
        self.assertEqual(self.detail(item_id)["asian_code"], "QCCU-JP001")
        # the same entry marked Asian-English is not linked to a card: no code, no request
        other = collection.add_item(self.conn, {"manual_id": manual["manual_id"], "language": "AE",
                                                "merge": False})["item"]["item_id"]
        got = self.ask(other)
        self.assertEqual((got["asian_code"], got["asian_code_state"]), (None, "none"))
        self.assertIn("not linked to a card", got["asian_code_note"])
        self.assertEqual(self.web.calls, [])

    def test_a_card_without_a_file_and_a_card_without_a_passcode(self):
        item_id = self.item("LOB-119", "JP")                               # Pot of Greed: no file in the fake web
        got = self.ask(item_id)
        self.assertEqual((got["asian_code"], got["asian_code_state"]), (None, "none"))
        self.assertIn("no file", got["asian_code_note"])
        skill = self.item("SGX3-ENS01", "JP")                             # card id above 99999999
        self.assertEqual(self.ask(skill)["asian_code_state"], "none")
        self.assertIn("no passcode", self.ask(skill)["asian_code_note"])
        self.assertEqual(self.web.count("55144522"), 1)

    def test_no_connection_is_failed_and_the_page_keeps_working(self):
        self.web.routes[yamlyugi.URL % ASH] = OSError("no network")
        item_id = self.item("MACR-EN036", "JP")
        got = self.ask(item_id)
        self.assertEqual((got["asian_code"], got["asian_code_state"]), (None, "failed"))
        self.assertIn("guess", got["asian_code_note"])
        self.assertIsNotNone(self.one("SELECT last_error FROM source_status WHERE source = 'yamlyugi'"))
        self.assertEqual(self.detail(item_id)["asian_code_state"], "not_checked")   # nothing saved: ask again later
        self.web.routes[yamlyugi.URL % ASH] = SAMPLE
        self.assertEqual(self.ask(item_id)["asian_code"], "MACR-JP036")

    def test_a_broken_saved_file_is_dropped(self):
        self.web.routes[yamlyugi.URL % ASH] = b"not json"
        item_id = self.item("MACR-EN036", "JP")
        self.assertEqual(self.ask(item_id)["asian_code_state"], "failed")
        self.assertIsNone(self.client.cached(yamlyugi.URL % ASH, cache_age=yamlyugi.CACHE_AGE))

    def test_unknown_row_is_404(self):
        with self.assertRaises(collection.NotFound):
            self.ask(99999)

    def test_route_is_registered(self):
        self.assertIn(("GET", "/api/items/{item_id}/asian-code", api_collection.item_asian_code),
                      api_collection.ROUTES)

    def test_cached_never_sends(self):
        self.assertIsNone(self.client.cached(yamlyugi.URL % ASH, cache_age=60))
        self.assertEqual(self.web.calls, [])
        with self.assertRaises(net.Refused):
            self.client.cached("https://www.tcgplayer.com/x", cache_age=60)


class CostTests(DataCase):
    def setUp(self):
        super().setUp()
        catalog.import_cards(self.conn, test_cards(), TEST_SETS)
        pid = self.one("SELECT printing_id FROM printings WHERE set_code = 'MACR-EN036'")
        add = lambda **kw: collection.add_item(self.conn, dict({"printing_id": pid, "merge": False}, **kw))["item"]  # noqa: E731
        self.unknown = add(quantity=2)
        self.paid = add(paid_total_cents=1250, condition="LP")
        self.free = add(paid_total_cents=0, condition="MP")

    def listing(self, **query):
        return api_collection.items_list(ctx(self.conn, query=dict({"page_size": "200"}, **query)))

    def test_only_cards_with_no_cost(self):
        got = self.listing(no_cost="1")
        self.assertEqual([r["item_id"] for r in got["items"]], [self.unknown["item_id"]])
        self.assertEqual(got["totals"]["cards"], 2)
        self.assertEqual(got["totals"]["cost_unknown_cards"], 2)
        self.assertEqual(self.listing(no_cost="0")["total"], 3)
        self.assertEqual(self.listing()["total"], 3)
        with self.assertRaises(collection.ValidationError):
            self.listing(no_cost="yes")

    def test_typed_cost_zero_and_empty_through_the_usual_edit(self):
        item_id = self.unknown["item_id"]
        out = api_collection.item_change(ctx(self.conn, item_id, {"paid_total_cents": 0}))
        self.assertEqual((out["item"]["paid_total_cents"], out["item"]["cost_known"]), (0, True))   # 0 = free
        self.assertIsNotNone(out["change_id"])
        self.assertEqual(self.listing(no_cost="1")["total"], 0)
        out = api_collection.item_change(ctx(self.conn, item_id, {"paid_total_cents": 999}))
        self.assertEqual(out["item"]["paid_total_cents"], 999)
        out = api_collection.item_change(ctx(self.conn, item_id, {"paid_total_cents": None}))
        self.assertEqual((out["item"]["paid_total_cents"], out["item"]["cost_known"]), (None, False))
        self.assertIsNone(out["item"]["gain_cents"])                       # unknown cost: no gain, never $0
        collection.undo(self.conn, out["change_id"])                       # Undo in the message
        self.assertEqual(collection.get_item(self.conn, item_id)["paid_total_cents"], 999)
        same = api_collection.item_change(ctx(self.conn, item_id, {"paid_total_cents": 999}))
        self.assertIsNone(same["change_id"])                               # nothing changed, nothing logged
        with self.assertRaises(collection.ValidationError):
            api_collection.item_change(ctx(self.conn, item_id, {"paid_total_cents": -5}))


if __name__ == "__main__":
    unittest.main()
