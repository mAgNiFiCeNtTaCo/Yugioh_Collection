"""Core tests: the web server (server.py) and the routes of api_collection.py and api_ref.py, on port 5682."""
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

import test_core_support as support
from test_core_support import HOST, PORT, call, raw_request
from ygocol import db, paths, server

OWN = {"Origin": "http://" + HOST}
MODULES = ["ygocol.api_collection", "ygocol.api_ref", "ygocol.core_test_not_there", "core_test_broken_module"]


def fake_web(folder) -> Path:
    """A small made-up web folder, so these tests do not depend on the real pages."""
    web = Path(folder) / "web"
    for rel, text in (("index.html", "<!doctype html><title>core test page</title>"),
                      ("css/app.css", "body { margin: 0 }"), ("js/app.js", "export const x = 1;"),
                      ("guide/notes.json", "{}"), ("phone/index.html", "<!doctype html><title>phone test</title>"),
                      ("phone/app.js", "export const y = 2;"), ("secret.py", "print('no')"),
                      (".hidden.html", "<p>no</p>")):
        target = web / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
    return web


class ServerCase(unittest.TestCase):
    """One PC server for the whole class, on a temp data folder and a made-up web folder."""

    @classmethod
    def setUpClass(cls):
        cls.guard = support.NoValuation()
        cls.guard.__enter__()
        cls.folder = support.temp_data()
        cls.extra = tempfile.mkdtemp(prefix="ygocol_core_web_")
        cls.real_web = paths.WEB_DIR
        paths.WEB_DIR = fake_web(cls.extra)
        with open(os.path.join(cls.extra, "core_test_broken_module.py"), "w", encoding="utf-8", newline="\n") as f:
            f.write("raise RuntimeError('made-up import failure')\n")
        sys.path.insert(0, cls.extra)
        cls.server = support.start(lambda: server.make_server(PORT, cls.folder, modules=MODULES))
        conn = db.connect()
        cls.p = support.seed(conn)
        conn.close()

    @classmethod
    def tearDownClass(cls):
        cls.server.close()
        sys.path.remove(cls.extra)
        sys.modules.pop("core_test_broken_module", None)
        paths.WEB_DIR = cls.real_web
        cls.guard.__exit__(None, None, None)
        shutil.rmtree(cls.extra, ignore_errors=True)
        support.drop_data(cls.folder)

    def post(self, path, body=None, method="POST"):
        return call(method, path, body, OWN)


class A_Basics(ServerCase):
    def test_page_files_types_and_safety_headers(self):
        status, headers, body = call("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"core test page", body)
        self.assertTrue(headers["content-type"].startswith("text/html"))
        csp = headers["content-security-policy"]
        self.assertIn("default-src 'self'", csp)
        self.assertIn("img-src 'self' data: blob:", csp)
        self.assertNotIn("unsafe", csp)
        self.assertNotIn("http:", csp.replace("data:", ""))
        self.assertEqual(headers["x-content-type-options"], "nosniff")
        self.assertEqual(headers["x-frame-options"], "DENY")
        self.assertTrue(headers["server"].startswith("YugiohCollection/"))
        self.assertNotIn("access-control-allow-origin", headers)
        for path, kind in (("/index.html", "text/html"), ("/css/app.css", "text/css"),
                           ("/js/app.js", "text/javascript"), ("/guide/notes.json", "application/json")):
            status, headers, _ = call("GET", path)
            self.assertEqual((status, headers["content-type"].split(";")[0]), (200, kind), path)

    def test_no_folder_listing_and_no_stray_files(self):
        self.assertEqual(call("GET", "/css/app.css")[0], 200)       # a real file is served ...
        for path in ("/css", "/css/", "/js/", "/guide", "/secret.py", "/.hidden.html", "/css/../secret.py",
                     "/css/%2e%2e/index.html", "/..%2findex.html", "/css//app.css", "/nothing.html",
                     "/css/app.css/", "/index.html%00.css", "/C:/Windows/win.ini", "/css\\app.css"):
            self.assertIn(call("GET", path)[0], (400, 404), path)   # ... and none of these is

    def test_status_route(self):
        status, _, body = call("GET", "/api/status")
        self.assertEqual(status, 200)
        self.assertEqual((body["cards"], body["printings"], body["data_dir_ok"]), (5, 7, True))
        self.assertEqual(set(body), {"version", "cards", "printings", "pictures", "scanner", "data_dir_ok", "sources"})

    def test_a_missing_or_broken_route_module_does_not_stop_the_server(self):
        table = self.server.table
        self.assertEqual(table.loaded, ["ygocol.api_collection", "ygocol.api_ref"])
        self.assertEqual(sorted(table.failed), ["core_test_broken_module", "ygocol.core_test_not_there"])
        self.assertIn("made-up import failure", table.failed["core_test_broken_module"])
        self.assertEqual(call("GET", "/api/lists")[0], 200)          # the loaded routes answer ...
        self.assertEqual(call("GET", "/api/export.csv")[0], 404)     # ... a route nobody loaded is simply not there
        self.assertEqual(call("GET", "/api/scan/pending")[0], 404)
        table.failed["ygocol.api_scan"] = "made-up: the scanner could not load"
        try:
            status, _, body = call("GET", "/api/scan/pending")
            self.assertEqual(status, 503)
            self.assertIn("scanner", body["error"])
            self.assertEqual(call("GET", "/api/items")[0], 200)      # and the collection still works
        finally:
            del table.failed["ygocol.api_scan"]

    def test_unknown_addresses_and_wrong_methods(self):
        self.assertEqual(call("GET", "/api/nothing")[0], 404)
        self.assertEqual(call("GET", "/api/items/abc")[0], 404)
        self.assertEqual(call("GET", "/api/items/999999")[0], 404)
        self.assertEqual(self.post("/api/status")[0], 405)
        self.assertEqual(call("DELETE", "/api/settings", headers=OWN)[0], 405)
        self.assertEqual(self.post("/index.html")[0], 404)
        status, _, body = call("GET", "/api/items/999999")
        self.assertEqual(set(body), {"error"})

    def test_a_second_copy_cannot_take_the_port_or_touch_another_data_folder(self):
        other = tempfile.mkdtemp(prefix="ygocol_core_other_")
        try:
            with self.assertRaises(OSError):
                server.make_server(PORT, other)
            self.assertEqual(os.listdir(other), [])                  # the port is taken before any database work
            self.assertEqual(str(paths.data_dir()), self.folder)
            self.assertEqual(call("GET", "/api/status")[0], 200)     # the first copy is still the one answering
        finally:
            shutil.rmtree(other, ignore_errors=True)


class B_WhoIsAsking(ServerCase):
    def test_host_must_be_exactly_ours(self):
        self.assertEqual(call("GET", "/api/status")[0], 200)
        self.assertEqual(call("GET", "/api/status", host="localhost:%d" % PORT)[0], 200)
        self.assertEqual(call("GET", "/api/status", host="LOCALHOST:%d" % PORT)[0], 200)
        for host in ("evil.example", "evil.example:%d" % PORT, "127.0.0.1", "127.0.0.1:5680", "localhost",
                     "127.0.0.1:%d.evil.example" % PORT, "x127.0.0.1:%d" % PORT, "[::1]:%d" % PORT, "", None):
            status, _, body = call("GET", "/api/status", host=host)
            self.assertEqual(status, 403 if host is not None else 403, host)
            self.assertNotIn(b"cards", body if isinstance(body, bytes) else b"")
            self.assertEqual(call("GET", "/", host=host)[0], 403, host)

    def test_changes_must_come_from_our_own_page(self):
        body = {"name": "Origin test list"}
        refused = [{"Origin": "http://evil.example"}, {"Origin": "null"}, {"Origin": "https://" + HOST},
                   {"Origin": "http://127.0.0.1:5680"}, {"Origin": "http://%s.evil.example" % HOST},
                   {"Origin": "http://" + HOST, "Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}]
        for headers in refused:
            status, _, answer = call("POST", "/api/lists", body, headers)
            self.assertEqual(status, 403, headers)
            self.assertIn("own page", answer["error"])
        for method, path in (("DELETE", "/api/items/1"), ("PATCH", "/api/items/1"), ("PUT", "/api/settings")):
            self.assertEqual(call(method, path, {}, {"Origin": "http://evil.example"})[0], 403, method)
        names = [entry["name"] for entry in call("GET", "/api/lists")[2]["lists"]]
        self.assertNotIn("Origin test list", names)                  # none of the refused requests did anything
        accepted = [{"Origin": "http://" + HOST}, {"Origin": "http://localhost:%d" % PORT, "Sec-Fetch-Site": "same-origin"},
                    {}]                                              # a program on this PC sends no Origin at all
        for n, headers in enumerate(accepted):
            status, _, answer = call("POST", "/api/lists", {"name": "Origin test list %d" % n}, headers)
            self.assertEqual(status, 200, headers)
        # reading with a foreign Origin is answered, but with no CORS header a browser never hands it to that page
        status, headers, _ = call("GET", "/api/lists", headers={"Origin": "http://evil.example"})
        self.assertEqual(status, 200)
        self.assertNotIn("access-control-allow-origin", headers)

    def test_request_lengths(self):
        head = b"POST /api/lists HTTP/1.1\r\nHost: " + HOST.encode() + b"\r\nContent-Type: application/json\r\n"
        good = b'{"name": "Length test list"}'
        self.assertEqual(raw_request(head + b"Content-Length: %d\r\n\r\n" % len(good) + good), 200)
        self.assertEqual(raw_request(head + b"Content-Length: -1\r\n\r\n"), 400)
        self.assertEqual(raw_request(head + b"Content-Length: -99999999999\r\n\r\n"), 400)
        self.assertEqual(raw_request(head + b"Content-Length: lots\r\n\r\n"), 400)
        self.assertEqual(raw_request(head + b"Content-Length: 1e3\r\n\r\n"), 400)
        self.assertEqual(raw_request(head + b"\r\n"), 411)                                   # no length at all
        self.assertEqual(raw_request(head + b"Transfer-Encoding: chunked\r\n\r\n0\r\n\r\n"), 411)
        over = 40 * 1024 * 1024 + 1
        self.assertEqual(raw_request(head + b"Content-Length: %d\r\n\r\n" % over), 413)       # refused before any byte
        self.assertEqual(raw_request(head + b"Content-Length: 99999999999999999999\r\n\r\n"), 400)
        self.assertEqual(server.BODY_MAX, 40 * 1024 * 1024)
        started = time.perf_counter()
        self.assertEqual(call("GET", "/api/status")[0], 200)                                 # still serving
        self.assertLess(time.perf_counter() - started, 5)

    def test_json_must_be_json(self):
        self.assertEqual(call("POST", "/api/lists", raw=b"{not json", headers=dict(OWN, **{"Content-Type": "application/json"}))[0], 400)
        self.assertEqual(call("POST", "/api/lists", raw=b'{"name": NaN}', headers=dict(OWN, **{"Content-Type": "application/json"}))[0], 400)
        status, _, body = call("POST", "/api/lists", raw=b'{"name": "No type"}', headers=OWN)
        self.assertEqual(status, 400)
        self.assertIn("JSON", body["error"])
        self.assertEqual(self.post("/api/lists", ["a", "b"])[0], 400)
        self.assertEqual(self.post("/api/lists", {"name": "Fine list"})[0], 200)


class C_PicturesAndPhotos(ServerCase):
    def test_only_exact_names_reach_a_file(self):
        (paths.img_dir("small") / "900001.jpg").write_bytes(b"\xff\xd8\xff made-up small picture")
        (paths.img_dir("cropped") / "900001.jpg").write_bytes(b"\xff\xd8\xff made-up cropped picture")
        (paths.photos_dir() / "scan_20261208_0001.jpg").write_bytes(b"\xff\xd8\xff made-up photo")
        (paths.photos_dir() / "notes.txt").write_bytes(b"not a photo")
        (Path(self.folder) / "secrets.json").write_text('{"made_up": true}', encoding="utf-8")
        # what is there can be fetched ...
        for path, text in (("/img/small/900001.jpg", b"small"), ("/img/cropped/900001.jpg", b"cropped"),
                           ("/photo/scan_20261208_0001.jpg", b"photo")):
            status, headers, body = call("GET", path)
            self.assertEqual((status, headers["content-type"]), (200, "image/jpeg"), path)
            self.assertIn(text, body)
        self.assertEqual(call("GET", "/img/small/900002.jpg")[0], 404)       # not downloaded yet
        # ... and no trick reaches anything else
        tricks = [
            "/img/small/../../collection.db", "/img/small/..%2f..%2fcollection.db", "/img/small/%2e%2e/%2e%2e/secrets.json",
            "/img/small/..\\..\\secrets.json", "/img/small/900001.jpg/../../../secrets.json", "/img/small/900001",
            "/img/small/900001.JPG", "/img/small/900001.png", "/img/small/abc.jpg", "/img/small/-1.jpg",
            "/img/small/900001.jpg%00.png", "/img/small/", "/img/small", "/img/", "/img/other/900001.jpg",
            "/img/small/cropped/900001.jpg", "/img/small/9000019000019000019.jpg", "/img/../collection.db",
            "/photo/../collection.db", "/photo/..%2fcollection.db", "/photo/%2e%2e%2fsecrets.json",
            "/photo/..\\collection.db", "/photo/..%5ccollection.db", "/photo/collection.db", "/photo/secrets.json",
            "/photo/notes.txt", "/photo/.jpg", "/photo/-x.jpg", "/photo/a/b.jpg", "/photo/a%2fb.jpg",
            "/photo/scan_20261208_0001.jpg/", "/photo/scan_20261208_0001.jpg%00", "/photo/C:%5Cx.jpg",
            "/photo/", "/photo", "/photo/scan 1.jpg".replace(" ", "%20"), "/photo/" + "a" * 200 + ".jpg",
            "/collection.db", "/secrets.json", "/data/collection.db",
        ]
        for path in tricks:
            status, _, body = call("GET", path)
            self.assertIn(status, (400, 404), path)
            blob = body if isinstance(body, bytes) else repr(body).encode()
            self.assertNotIn(b"made_up", blob, path)
            self.assertNotIn(b"SQLite format", blob, path)
        for line in (b"GET /photo/../collection.db HTTP/1.1", b"GET /img/small/..\\..\\collection.db HTTP/1.1",
                     b"GET //photo/../collection.db HTTP/1.1"):
            self.assertIn(raw_request(line + b"\r\nHost: " + HOST.encode() + b"\r\n\r\n"), (400, 404), line)


class D_CollectionRoutes(ServerCase):
    def test_the_whole_life_of_a_card_over_http(self):
        status, _, added = self.post("/api/items", {"printing_id": self.p["ultra"], "quantity": 3,
                                                    "paid_total_cents": 900, "edition": "1st Edition"})
        self.assertEqual(status, 200)
        self.assertEqual(set(added), {"item", "merged", "change_id"})
        item_id = added["item"]["item_id"]
        self.assertEqual(call("GET", "/api/items/%d" % item_id)[2]["name"], "Azure Test Wyrm")
        again = self.post("/api/items", {"printing_id": self.p["ultra"], "edition": "1st Edition",
                                         "paid_total_cents": 0})[2]
        self.assertEqual((again["merged"], again["item"]["quantity"]), (True, 4))

        status, _, changed = self.post("/api/items/%d" % item_id, {"condition": "LP"}, "PATCH")
        self.assertEqual((status, changed["item"]["condition"]), (200, "LP"))
        status, _, body = self.post("/api/items/%d" % item_id, {"quantity": 0}, "PATCH")
        self.assertEqual(status, 400)
        self.assertIn("1 or more", body["error"])
        self.assertEqual(self.post("/api/items", {"printing_id": self.p["ultra"], "quantity": -2})[0], 400)
        self.assertEqual(self.post("/api/items", {"printing_id": self.p["ultra"], "rarity": "Common"})[0], 400)

        listing = call("GET", "/api/items?q=wyrm&sort=name&page=1&page_size=10")[2]
        self.assertEqual((listing["total"], listing["totals"]["cards"], listing["totals"]["value_cents"]), (1, 4, None))
        self.assertEqual(set(listing), {"items", "total", "page", "page_size", "totals"})
        self.assertEqual(call("GET", "/api/items?status=nonsense")[0], 400)

        sold = self.post("/api/items/%d/sell" % item_id, {"quantity": 1, "sold_total_cents": 700,
                                                         "sold_platform": "Whatnot"})[2]
        self.assertEqual((sold["sold_item"]["paid_total_cents"], sold["remaining_item"]["paid_total_cents"]), (225, 675))
        self.assertEqual(call("GET", "/api/items?status=sold&q=wyrm")[2]["total"], 1)

        deleted = call("DELETE", "/api/items/%d" % item_id, headers=OWN)
        self.assertEqual((deleted[0], set(deleted[2])), (200, {"change_id"}))
        self.assertEqual(call("GET", "/api/items?q=wyrm")[2]["total"], 0)
        self.assertEqual(call("GET", "/api/items?status=deleted&q=wyrm")[2]["total"], 1)
        self.assertEqual(self.post("/api/items/%d/restore" % item_id)[0], 200)
        self.assertEqual(call("GET", "/api/items?q=wyrm")[2]["total"], 1)

        undone = self.post("/api/undo", {})                           # newest change: the restore
        self.assertEqual((undone[0], undone[2]["undone"]["action"]), (200, "restore"))
        self.assertEqual(call("GET", "/api/items?q=wyrm")[2]["total"], 0)
        status, _, body = self.post("/api/undo", {"change_id": added["change_id"]})
        self.assertEqual(status, 409)                                 # the row changed since: refused in plain words
        self.assertIn("newer changes", body["error"])
        self.assertEqual(self.post("/api/undo", {"change_id": 99999})[0], 404)
        history = call("GET", "/api/changes?item_id=%d&page_size=3" % item_id)[2]
        self.assertEqual((history["total"], len(history["changes"])), (7, 3))
        self.assertEqual(history["changes"][0]["action"], "undo")

    def test_move_merge_duplicates_lists_manual_and_settings_routes(self):
        a = self.post("/api/items", {"printing_id": self.p["spell"], "merge": False})[2]["item"]["item_id"]
        b = self.post("/api/items", {"printing_id": self.p["spell"], "merge": False, "quantity": 2})[2]["item"]["item_id"]
        groups = call("GET", "/api/items/duplicates")[2]["groups"]     # not read as /api/items/{item_id}
        self.assertIn([a, b], [g["item_ids"] for g in groups])
        made = self.post("/api/lists", {"name": "Route test list"})[2]
        self.assertEqual(self.post("/api/items/move", {"item_ids": [a, b], "list_id": made["list_id"]})[2]["moved"], 2)
        status, _, body = call("DELETE", "/api/lists/%d" % made["list_id"], headers=OWN)
        self.assertEqual(status, 400)
        self.assertIn("still holds 3 cards", body["error"])
        merged = self.post("/api/items/merge", {"item_ids": [a, b]})[2]
        self.assertEqual(merged["item"]["quantity"], 3)
        self.assertEqual(self.post("/api/items/merge", {"item_ids": [a]})[0], 400)
        self.assertEqual(self.post("/api/lists/%d" % made["list_id"], {"name": "Renamed"}, "PATCH")[2]["name"], "Renamed")
        counts = {entry["name"]: entry["cards"] for entry in call("GET", "/api/lists")[2]["lists"]}
        self.assertEqual(counts["Renamed"], 3)
        status, _, body = self.post("/api/items/move", {"item_ids": [a], "list_id": None})
        self.assertEqual(status, 400)                                 # a card always stays in a profile
        self.assertIn("always stays in a profile", body["error"])
        home = call("GET", "/api/lists")[2]["lists"][0]["list_id"]
        self.post("/api/items/move", {"item_ids": [a], "list_id": home})
        self.assertEqual(call("DELETE", "/api/lists/%d" % made["list_id"], headers=OWN)[0], 200)

        manual = self.post("/api/manual-cards", {"name": "Route Test Card", "set_code": "TSTL-EN002"})[2]
        self.assertEqual(call("GET", "/api/manual-cards")[2]["manual_cards"][0]["name"], "Route Test Card")
        suggestions = call("GET", "/api/manual-cards/suggestions")[2]["suggestions"]
        self.assertEqual(suggestions[0]["printings"][0]["printing_id"], self.p["fusion"])
        linked = self.post("/api/manual-cards/%d/link" % manual["manual_id"], {"printing_id": self.p["fusion"]})
        self.assertEqual((linked[0], linked[2]["manual"]["linked_printing_id"]), (200, self.p["fusion"]))

        current = call("GET", "/api/settings")[2]
        self.assertEqual(current["page_size"], 60)
        self.assertEqual(self.post("/api/settings", {"page_size": 25}, "PUT")[2]["page_size"], 25)
        status, _, body = self.post("/api/settings", {"secret_key": "x"}, "PUT")
        self.assertEqual(status, 400)
        self.assertIn("Unknown setting", body["error"])
        self.assertEqual(call("GET", "/api/items")[2]["page_size"], 25)
        self.post("/api/settings", {"page_size": 60}, "PUT")

    def test_reference_routes(self):
        found = call("GET", "/api/ref/search?q=0I0-ENOO1")[2]
        self.assertEqual([p["set_code"] for p in found["printings"]], ["OIO-EN001"])
        self.assertEqual(call("GET", "/api/ref/search?q=azure&limit=1")[2]["cards"][0]["card_id"], 900001)
        card = call("GET", "/api/ref/card/900001")[2]
        self.assertEqual((card["card"]["name"], card["artworks"], len(card["sets"])), ("Azure Test Wyrm", [900001, 900091], 2))
        self.assertEqual(call("GET", "/api/ref/card/123")[0], 404)
        self.assertEqual(call("GET", "/api/ref/printing/%d" % self.p["ultra"])[2]["editions"], ["1st Edition", "Unlimited"])
        self.assertEqual(call("GET", "/api/ref/printing/424242")[0], 404)
        self.assertEqual(len(call("GET", "/api/ref/by-code?code=tstl-en001")[2]["printings"]), 2)
        self.assertEqual(call("GET", "/api/ref/by-code")[0], 400)
        self.assertEqual(len(call("GET", "/api/ref/rarities")[2]["rarities"]), 45)
        self.assertEqual(set(call("GET", "/api/ref/filters")[2]),
                         {"archetypes", "attributes", "levels", "sets", "years", "rarities"})


class E_PhoneListenerHook(unittest.TestCase):
    """The second listener B6 can build: same route table, an allowlist, its own Host names, a gate."""

    @classmethod
    def setUpClass(cls):
        cls.guard = support.NoValuation()
        cls.guard.__enter__()
        cls.folder = support.temp_data()
        cls.extra = tempfile.mkdtemp(prefix="ygocol_core_web_")
        cls.real_web = paths.WEB_DIR
        paths.WEB_DIR = fake_web(cls.extra)
        db.connect().close()
        table = server.RouteTable()
        table.load(["ygocol.api_collection", "ygocol.api_ref"])
        cls.gate_calls = []

        def gate(ctx):
            cls.gate_calls.append((ctx.method, ctx.path, ctx.body))
            if ctx.path == "/api/phone/hello" or ctx.headers.get("X-Test-Pass") == "let-me-in":
                return None
            return 401, {"error": "Sign in first."}

        def hello(ctx):
            return {"via": ctx.via, "lists": ctx.conn.execute("SELECT COUNT(*) FROM lists").fetchone()[0]}

        cls.server = support.start(lambda: server.make_listener(
            table, PORT, allow=["GET /api/lists", "/api/ref/search"], via="phone",
            hosts=["pc.tail-test.ts.net", HOST], gate=gate, routes=[("GET", "/api/phone/hello", hello)],
            static_allow=("phone/",), index="phone/index.html"))

    @classmethod
    def tearDownClass(cls):
        cls.server.close()
        paths.WEB_DIR = cls.real_web
        cls.guard.__exit__(None, None, None)
        shutil.rmtree(cls.extra, ignore_errors=True)
        support.drop_data(cls.folder)

    PASS = {"X-Test-Pass": "let-me-in"}

    def test_only_the_allowlist_answers(self):
        self.assertEqual(call("GET", "/api/phone/hello")[2], {"via": "phone", "lists": 5})
        self.assertEqual(call("GET", "/api/lists", headers=self.PASS)[0], 200)             # allowed: answers
        self.assertEqual(call("GET", "/api/ref/search?q=test", headers=self.PASS)[0], 200)
        for method, path in (("POST", "/api/lists"), ("GET", "/api/settings"), ("PUT", "/api/settings"),
                             ("GET", "/api/items"), ("POST", "/api/items"), ("DELETE", "/api/items/1"),
                             ("POST", "/api/items/1/restore"), ("POST", "/api/undo"), ("GET", "/api/status"),
                             ("GET", "/api/ref/card/900001"), ("POST", "/api/quit")):
            status = call(method, path, {} if method != "GET" else None, dict(self.PASS, Origin="http://" + HOST))[0]
            self.assertEqual(status, 404, (method, path))
        self.assertEqual(len(call("GET", "/api/lists", headers=self.PASS)[2]["lists"]), 5)  # nothing was added

    def test_the_gate_runs_first_and_before_any_body_is_read(self):
        del self.gate_calls[:]
        status, _, body = call("GET", "/api/lists")
        self.assertEqual((status, body), (401, {"error": "Sign in first."}))
        self.assertEqual(call("GET", "/phone/app.js")[0], 401)
        self.assertEqual(call("POST", "/api/lists", {"name": "x"}, {"Origin": "http://" + HOST})[0], 401)
        self.assertEqual([c[2] for c in self.gate_calls], [b"", b"", b""])

    def test_its_own_host_names_exactly(self):
        self.assertEqual(call("GET", "/api/phone/hello", host="pc.tail-test.ts.net")[0], 200)
        self.assertEqual(call("GET", "/api/phone/hello", host="PC.Tail-Test.ts.net")[0], 200)
        for host in ("pc.tail-test.ts.net.evil.example", "xpc.tail-test.ts.net", "tail-test.ts.net",
                     "pc.tail-test.ts.net:5681", "localhost:%d" % PORT, "evil.example"):
            self.assertEqual(call("GET", "/api/phone/hello", host=host)[0], 403, host)
        ok = dict(self.PASS, Origin="https://pc.tail-test.ts.net")
        self.assertEqual(call("POST", "/api/lists", {"name": "x"}, ok, host="pc.tail-test.ts.net")[0], 404)
        bad = dict(self.PASS, Origin="https://pc.tail-test.ts.net.evil.example")
        self.assertEqual(call("POST", "/api/lists", {"name": "x"}, bad, host="pc.tail-test.ts.net")[0], 403)

    def test_only_its_own_page_files(self):
        status, _, body = call("GET", "/", headers=self.PASS)
        self.assertEqual(status, 200)
        self.assertIn(b"phone test", body)
        self.assertEqual(call("GET", "/phone/app.js", headers=self.PASS)[0], 200)
        for path in ("/index.html", "/css/app.css", "/js/app.js", "/guide/notes.json", "/phone", "/phone/"):
            self.assertEqual(call("GET", path, headers=self.PASS)[0], 404, path)


class F_Quit(unittest.TestCase):
    def test_quit_stops_the_pc_server_and_frees_the_port(self):
        folder = support.temp_data()
        try:
            running = support.start(lambda: server.make_server(PORT, folder, modules=["ygocol.api_ref"]))
            self.assertEqual(call("GET", "/api/status")[0], 200)
            self.assertEqual(call("POST", "/api/quit", {}, {"Origin": "http://evil.example"})[0], 403)
            self.assertEqual(call("GET", "/api/status")[0], 200)
            self.assertEqual(call("POST", "/api/quit", {}, OWN)[0], 200)
            again = support.start(lambda: server.make_server(PORT, folder, modules=["ygocol.api_ref"]))
            self.assertIsNot(again, running)
            self.assertEqual(call("GET", "/api/status")[0], 200)
            again.close()
        finally:
            support.drop_data(folder)


if __name__ == "__main__":
    unittest.main()
