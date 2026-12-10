"""The routes of api_io: called directly, and through the real server on port 5688 when B1's server is there."""
import json
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))
import io_helpers as h  # noqa: E402

from ygocol import api_io, backup, db, paths  # noqa: E402

try:
    from ygocol import server
    HAVE_SERVER = True
except ImportError:
    HAVE_SERVER = False

PORT = 5688
CSV = b"Name,Set code,Rarity,Qty\nIo Test Dragon,IOT-EN001,Common,2\nLonely Print,IO2-EN010,,1\n"
DECK = b"#main\n1001\n1001\n1005\n!side\n1007\n"


class TestHandlers(h.IoCase):
    def test_routes_match_the_contract(self):
        self.assertEqual([(m, p) for m, p, _ in api_io.ROUTES],
                         [("GET", "/api/export.csv"), ("POST", "/api/import/csv"), ("POST", "/api/import/ydk"),
                          ("GET", "/api/backups"), ("POST", "/api/backups"), ("POST", "/api/backups/restore"),
                          ("GET", "/api/backups/settings")])

    def test_export_is_a_dated_download(self):
        with db.tx(self.conn):
            h.add_row(self.conn, 2, value=12550)
        raw = api_io.export_csv(h.ctx(self.conn, {"format": "whatnot"}))
        self.assertEqual(raw.status, 200)
        self.assertTrue(raw.content_type.startswith("text/csv"))
        self.assertRegex(raw.headers["Content-Disposition"],
                         r'^attachment; filename="yugioh-collection-whatnot-\d{4}-\d\d-\d\d\.csv"$')
        header, rows = h.read_csv(raw.body)
        self.assertEqual(len(rows), 1)
        default = api_io.export_csv(h.ctx(self.conn))
        self.assertIn("-full-", default.headers["Content-Disposition"])
        preview = api_io.export_csv(h.ctx(self.conn, {"format": "store", "preview": "1"}))
        self.assertEqual((preview["rows"], preview["skipped"]), (0, []))       # nothing on the For sale list
        with self.assertRaises(api_io.ApiError) as caught:
            api_io.export_csv(h.ctx(self.conn, {"format": "magic"}))
        self.assertEqual(caught.exception.status, 400)

    def test_import_defaults_to_a_dry_run(self):
        before = h.count_all(self.conn)
        answer = api_io.import_csv(h.ctx(self.conn, {}, CSV))                  # no dry_run given
        self.assertTrue(answer["dry_run"])
        self.assertEqual([r["status"] for r in answer["rows"]], ["ok", "ok"])
        self.assertEqual(set(answer["rows"][0]), {"line", "status", "message", "parsed", "will_add"})
        self.assertIsNone(answer["batch_id"])
        self.assertEqual(h.count_all(self.conn), before)
        for query in ({"dry_run": "maybe"}, {"list_id": "abc"}):
            with self.assertRaises(api_io.ApiError):
                api_io.import_csv(h.ctx(self.conn, query, CSV))
        with self.assertRaises(api_io.ApiError) as caught:
            api_io.import_csv(h.ctx(self.conn, {"dry_run": "0"}, b"\x89PNG\r\n\x1a\n\x00\x00"))
        self.assertEqual(caught.exception.status, 400)
        self.assertEqual(h.count_all(self.conn), before)

    @unittest.skipUnless(h.HAVE_COLLECTION, "B1's collection module is not there yet")
    def test_import_and_ydk_for_real(self):
        answer = api_io.import_csv(h.ctx(self.conn, {"dry_run": "0"}, CSV))
        self.assertEqual(answer["added"], {"rows": 2, "cards": 3})
        self.assertTrue(answer["batch_id"])
        deck = api_io.import_ydk(h.ctx(self.conn, {"dry_run": "1", "list_name": "Test Deck"}, DECK))
        self.assertEqual(deck["counts"]["not_added"], 3)
        deck = api_io.import_ydk(h.ctx(self.conn, {"dry_run": "0", "list_name": "Test Deck", "picks": "1001:2"},
                                       DECK))
        self.assertEqual(deck["added"], {"rows": 1, "cards": 2})
        as_json = api_io.import_ydk(h.ctx(self.conn, {"dry_run": "0"}, json={
            "ydk": DECK.decode(), "list_name": "Test Deck", "picks": {"1005": 6}}))
        self.assertEqual(as_json["added"], {"rows": 1, "cards": 1})
        with self.assertRaises(api_io.ApiError):
            api_io.import_ydk(h.ctx(self.conn, {"dry_run": "0", "picks": "1001:6"}, DECK))

    def test_backup_routes(self):
        with db.tx(self.conn):
            h.add_row(self.conn, 2, quantity=4)
        listed = api_io.backups_list(h.ctx(self.conn))
        self.assertEqual(listed["backups"], [])
        self.assertEqual(listed["folder"], {"backup_dir": "", "ok": None, "message": None})
        made = api_io.backups_create(h.ctx(self.conn, json={}))
        self.assertEqual(made["counts"]["cards"], 4)
        listed = api_io.backups_list(h.ctx(self.conn))["backups"]
        self.assertEqual([b["name"] for b in listed], [made["name"]])
        state = api_io.backups_settings(h.ctx(self.conn))
        self.assertEqual(state["newest"]["name"], made["name"])
        self.assertIn("secrets.json", state["not_included"])
        missing = api_io.backups_create(h.ctx(self.conn, json={"dest": str(Path(self.tmp) / "no such folder")}))
        self.assertEqual(len(missing["warnings"]), 1)
        with db.tx(self.conn):
            self.conn.execute("UPDATE items SET quantity = 40")
        answer = api_io.backups_restore(h.ctx(self.conn, json={"name": made["name"]}))
        self.assertIn("Restored", answer["message"])
        self.assertEqual(self.conn.execute("SELECT quantity FROM items").fetchone()[0], 4)
        for body in ({}, {"name": "../../x.zip"}, {"name": 5}, None):
            with self.assertRaises(api_io.ApiError):
                api_io.backups_restore(h.ctx(self.conn, json=body))
        with self.assertRaises(api_io.ApiError):
            api_io.backups_create(h.ctx(self.conn, json={"dest": 5}))


@unittest.skipUnless(HAVE_SERVER and h.HAVE_COLLECTION, "B1's server is not there yet")
class TestOverHttp(h.IoCase):
    def setUp(self):
        super().setUp()
        self.server = server.make_server(PORT, self.tmp, modules=["ygocol.api_io"])
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)
        super().tearDown()

    def call(self, method, path, body=None, ctype=None):
        request = urllib.request.Request("http://127.0.0.1:%d%s" % (PORT, path), data=body, method=method)
        request.add_header("Origin", "http://127.0.0.1:%d" % PORT)
        if ctype:
            request.add_header("Content-Type", ctype)
        try:
            with urllib.request.urlopen(request, timeout=20) as answer:
                return answer.status, dict(answer.headers), answer.read()
        except urllib.error.HTTPError as err:
            with err:
                return err.code, dict(err.headers), err.read()

    def test_the_whole_trip(self):
        status, _, body = self.call("POST", "/api/import/csv?dry_run=1", CSV, "text/csv")
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["counts"]["will_add"], 2)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM items").fetchone()[0], 0)

        status, _, body = self.call("POST", "/api/import/csv?dry_run=0", CSV, "text/csv")
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["added"], {"rows": 2, "cards": 3})

        status, headers, body = self.call("GET", "/api/export.csv?format=full")
        self.assertEqual(status, 200)
        self.assertIn("text/csv", headers["Content-Type"])
        self.assertRegex(headers["Content-Disposition"], r'filename="yugioh-collection-full-\d{4}-\d\d-\d\d\.csv"')
        header, rows = h.read_csv(body)
        self.assertEqual(sorted(r["Set code"] for r in rows), ["IO2-EN010", "IOT-EN001"])

        status, _, body = self.call("POST", "/api/import/csv?dry_run=0", body, "text/csv")   # its own export
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["counts"]["duplicate"], 2)

        status, _, body = self.call("GET", "/api/export.csv?format=nonsense")
        self.assertEqual(status, 400)
        self.assertIn("error", json.loads(body))
        status, _, body = self.call("POST", "/api/import/csv?dry_run=0", b"PK\x03\x04junk", "text/csv")
        self.assertEqual(status, 400)
        self.assertIn("Excel workbook", json.loads(body)["error"])

        status, _, body = self.call("POST", "/api/import/ydk?dry_run=1&list_name=Http%20Deck", DECK, "text/plain")
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["counts"]["copies"], 4)

        status, _, body = self.call("POST", "/api/backups", b"{}", "application/json")
        self.assertEqual(status, 200, body)
        name = json.loads(body)["name"]
        status, _, body = self.call("GET", "/api/backups")
        self.assertIn(name, [b["name"] for b in json.loads(body)["backups"]])
        status, _, body = self.call("GET", "/api/backups/settings")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["app_folder"], str(paths.backups_dir()))

        with db.tx(self.conn):
            self.conn.execute("UPDATE items SET quantity = 77")
        status, _, body = self.call("POST", "/api/backups/restore", json.dumps({"name": name}).encode(),
                                    "application/json")
        self.assertEqual(status, 200, body)
        self.assertEqual(self.conn.execute("SELECT SUM(quantity) FROM items").fetchone()[0], 3)
        status, _, body = self.call("POST", "/api/backups/restore", b'{"name": "..\\\\evil.zip"}', "application/json")
        self.assertEqual(status, 400)
        self.assertEqual(len([b for b in backup.list_backups() if b["reason"] == "before-restore"]), 1)


if __name__ == "__main__":
    unittest.main()
