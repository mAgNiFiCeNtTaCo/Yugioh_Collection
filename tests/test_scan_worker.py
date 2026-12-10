"""The scan queue and the scan routes, with a fake pipeline: no model, no GPU. Test port 5685."""
import importlib.util
import io
import json
import os
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from ygocol import api_scan, db, paths
from ygocol import scan as scanner
from ygocol.scan import worker as worker_mod

PORT = 5685
HAVE_PIL = importlib.util.find_spec("PIL") is not None
try:
    from ygocol import server as server_mod
except Exception:                                   # another station's module: skip, never fail
    server_mod = None
try:
    from ygocol import collection
except Exception:
    collection = None


def fake_result(photo, cards=1):
    card = {"corners": [[0, 0], [10, 0], [10, 14], [0, 14]], "candidates": [], "passcode": None,
            "set_code": {"text": None, "raw": None, "confident": False}, "edition": {"value": None, "confident": False},
            "printing_ids": [], "best": {"card_id": None, "printing_id": None, "confident": False, "why": "test"},
            "rarity_hints": []}
    return {"photo": photo, "quality": {"ok": True, "sharpness": 1.0, "brightness": 1.0, "glare": 0.0, "tips": []},
            "cards": [dict(card) for _ in range(cards)], "message": None, "took_ms": 1}


class FakePipeline:
    def __init__(self, cards=1, gate=None):
        self.calls = []
        self.cards = cards
        self.gate = gate
        self.thread_names = set()

    def scan_file(self, path, conn, photo=None):
        self.thread_names.add(threading.current_thread().name)
        if self.gate is not None:
            self.gate.wait(10)
        self.calls.append(photo)
        if photo and photo.startswith("bad"):
            raise RuntimeError("boom")
        return fake_result(photo, self.cards)


class Ctx:
    def __init__(self, conn, body=b"", headers=None, params=None, data=None, via="pc"):
        self.conn, self.body, self.headers, self.params, self.json, self.via = conn, body, headers or {}, params or {}, data, via
        self.query = {}


def jpeg(size=(320, 240)):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", size, (90, 120, 200)).save(buf, "JPEG")
    return buf.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="ygocol-scan-")
        paths.set_data_dir(self.folder)
        self.conn = db.connect()
        self.fake = FakePipeline()
        self.worker = worker_mod.ScanWorker(factory=lambda: self.fake)
        worker_mod.set_worker(self.worker)
        worker_mod.quiet = True
        scanner.force_off(None)
        scanner.force_on(True)

    def tearDown(self):
        worker_mod.set_worker(None)
        scanner.force_off(None)
        scanner.force_on(False)
        self.conn.close()
        paths.set_data_dir(None)
        shutil.rmtree(self.folder, ignore_errors=True)

    def add_row(self, photo, status="queued"):
        now = db.now_iso()
        with db.tx(self.conn):
            return self.conn.execute("INSERT INTO scans (batch_id, source, photo, status, created_at, updated_at) "
                                     "VALUES ('b1', 'upload', ?, ?, ?, ?)", (photo, status, now, now)).lastrowid

    def row(self, scan_id):
        return self.conn.execute("SELECT * FROM scans WHERE scan_id = ?", (scan_id,)).fetchone()

    def status_of(self, exc):
        return getattr(exc, "status", None)


class Queue(Base):
    def test_jobs_run_in_order_on_one_background_thread(self):
        ids = [self.add_row(f"p{i}.jpg") for i in range(4)]
        self.assertEqual(self.worker.state(), "loading")
        for i in ids:
            self.worker.submit(i)
        self.assertTrue(self.worker.wait_idle(20))
        self.assertEqual(self.worker.state(), "ready")
        self.assertEqual(self.fake.calls, [f"p{i}.jpg" for i in range(4)])
        self.assertEqual(self.fake.thread_names, {"scan-worker"})
        for i in ids:
            r = self.row(i)
            self.assertEqual(r["status"], "ready")
            self.assertEqual(json.loads(r["result_json"])["photo"], r["photo"])

    def test_a_failing_photo_is_marked_failed_and_the_queue_goes_on(self):
        bad, good = self.add_row("bad.jpg"), self.add_row("good.jpg")
        self.worker.submit(bad)
        self.worker.submit(good)
        self.assertTrue(self.worker.wait_idle(20))
        self.assertEqual(self.row(bad)["status"], "failed")
        self.assertTrue(self.row(bad)["error"])
        self.assertNotIn("boom", self.row(bad)["error"])
        self.assertEqual(self.row(good)["status"], "ready")

    def test_photos_left_from_before_a_restart_are_picked_up(self):
        left = [self.add_row("left1.jpg", "queued"), self.add_row("left2.jpg", "processing")]
        done = self.add_row("done.jpg", "ready")
        self.assertIn(scanner.status(), ("loading", "ready"))   # asking for the state starts the worker
        for _ in range(200):
            if self.worker.state() == "ready" and all(self.row(i)["status"] == "ready" for i in left):
                break
            threading.Event().wait(0.05)
        self.assertEqual([self.row(i)["status"] for i in left], ["ready", "ready"])
        self.assertEqual(sorted(self.fake.calls), ["left1.jpg", "left2.jpg"])
        self.assertIsNone(self.row(done)["result_json"])

    def test_a_model_that_cannot_load_switches_the_scanner_off(self):
        def broken():
            raise ImportError("no torch here")
        w = worker_mod.ScanWorker(factory=broken)
        worker_mod.set_worker(w)
        scan_id = self.add_row("p.jpg")
        w.submit(scan_id)
        self.assertTrue(w.wait_idle(20))
        self.assertEqual(w.state(), "off")
        self.assertEqual(scanner.status(), "off")
        self.assertEqual(self.row(scan_id)["status"], "failed")
        with self.assertRaises(Exception) as caught:
            api_scan.post_scan(Ctx(self.conn, body=b"x"))
        self.assertEqual(self.status_of(caught.exception), 503)


class Routes(Base):
    def test_503_when_the_scanner_is_off_and_nothing_else_breaks(self):
        scanner.force_off("The scanner is switched off: this PC is missing torch.")
        self.assertEqual(api_scan.scanner_state(), "off")
        with self.assertRaises(Exception) as caught:
            api_scan.post_scan(Ctx(self.conn, body=b"anything"))
        self.assertEqual(self.status_of(caught.exception), 503)
        self.assertIn("switched off", caught.exception.message)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM scans").fetchone()[0], 0)
        done = self.add_row("old.jpg", "ready")
        self.assertEqual([s["scan_id"] for s in api_scan.get_pending(Ctx(self.conn))["scans"]], [done])
        self.assertEqual(api_scan.discard_scan(Ctx(self.conn, params={"scan_id": str(done)}))["status"], "discarded")
        self.assertEqual(self.fake.calls, [])

    @unittest.skipUnless(HAVE_PIL, "Pillow is not installed")
    def test_post_stores_a_clean_photo_and_answers_at_once(self):
        gate = threading.Event()
        self.fake.gate = gate
        out = api_scan.post_scan(Ctx(self.conn, body=jpeg(), headers={"X-Batch-Id": "batch-7", "X-Scan-Source": "camera"}))
        self.assertEqual(out["batch_id"], "batch-7")
        first = api_scan.get_scan(Ctx(self.conn, params={"scan_id": str(out["scan_id"])}))
        self.assertIn(first["status"], ("queued", "processing"))            # the answer did not wait for the work
        self.assertIsNone(first["result"])
        self.assertRegex(first["photo"], r"^[0-9a-f]{32}\.jpg$")
        self.assertTrue((paths.photos_dir() / first["photo"]).exists())
        gate.set()
        self.assertTrue(self.worker.wait_idle(20))
        got = api_scan.get_scan(Ctx(self.conn, params={"scan_id": str(out["scan_id"])}))
        self.assertEqual((got["status"], got["error"], got["source"]), ("ready", None, "camera"))
        self.assertEqual(got["result"]["photo"], first["photo"])
        self.assertEqual(len(api_scan.get_batch(Ctx(self.conn, params={"batch_id": "batch-7"}))["scans"]), 1)
        self.assertEqual(len(api_scan.get_pending(Ctx(self.conn))["scans"]), 1)

    @unittest.skipUnless(HAVE_PIL, "Pillow is not installed")
    def test_bad_uploads_are_refused_in_plain_words(self):
        for body, status in ((b"", 400), (b"%PDF-1.7 not a photo", 415), (jpeg((100, 80)), 400)):
            with self.assertRaises(Exception) as caught:
                api_scan.post_scan(Ctx(self.conn, body=body))
            self.assertEqual(self.status_of(caught.exception), status)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM scans").fetchone()[0], 0)
        self.assertEqual(list(paths.photos_dir().iterdir()), [])
        out = api_scan.post_scan(Ctx(self.conn, body=jpeg(), headers={"X-Batch-Id": "../../etc", "X-Scan-Source": "nope"}, via="phone"))
        self.assertRegex(out["batch_id"], r"^[0-9a-f]{32}$")                # a bad batch id is replaced, not used
        self.assertTrue(self.worker.wait_idle(20))
        self.assertEqual(self.row(out["scan_id"])["source"], "phone")

    def test_unknown_scans_and_wrong_states(self):
        for params in ({"scan_id": "999"}, {"scan_id": "abc"}, {"scan_id": "1;drop"}):
            with self.assertRaises(Exception) as caught:
                api_scan.get_scan(Ctx(self.conn, params=params))
            self.assertEqual(self.status_of(caught.exception), 404)
        queued = self.add_row("q.jpg", "queued")
        with self.assertRaises(Exception) as caught:
            api_scan.confirm_scan(Ctx(self.conn, params={"scan_id": str(queued)}, data={"card_index": 0, "item": {}}))
        self.assertEqual(self.status_of(caught.exception), 409)
        ready = self.add_row("r.jpg", "ready")
        with db.tx(self.conn):
            self.conn.execute("UPDATE scans SET result_json = ? WHERE scan_id = ?", (json.dumps(fake_result("r.jpg")), ready))
        for data in (None, {"card_index": 0}, {"card_index": 5, "item": {}}, {"card_index": -1, "item": {}}, {"card_index": "0", "item": {}}):
            with self.assertRaises(Exception) as caught:
                api_scan.confirm_scan(Ctx(self.conn, params={"scan_id": str(ready)}, data=data))
            self.assertEqual(self.status_of(caught.exception), 400, data)
        self.assertEqual(api_scan.discard_scan(Ctx(self.conn, params={"scan_id": str(ready)}))["status"], "discarded")
        self.assertEqual(api_scan.get_pending(Ctx(self.conn))["scans"], [])

    @unittest.skipUnless(collection is not None, "the collection module (B1) is not there yet")
    def test_confirm_adds_the_card_and_keeps_the_photo_name(self):
        now = db.now_iso()
        with db.tx(self.conn):
            self.conn.execute("INSERT INTO cards (card_id, name, kind, updated_at) VALUES (1, 'Made Up Mage', 'Monster', ?)", (now,))
            pid = self.conn.execute("INSERT INTO printings (card_id, set_code, set_name, rarity, source) VALUES "
                                    "(1, 'TEST-EN001', 'Test Set', 'Common', 'manual')").lastrowid
        photo = "0123456789abcdef0123456789abcdef.jpg"
        scan_id = self.add_row(photo, "ready")
        with db.tx(self.conn):
            self.conn.execute("UPDATE scans SET result_json = ? WHERE scan_id = ?", (json.dumps(fake_result(photo, 2)), scan_id))
        params = {"scan_id": str(scan_id)}
        item = api_scan.confirm_scan(Ctx(self.conn, params=params, data={"card_index": 0, "item": {
            "printing_id": pid, "edition": "1st Edition", "condition": "NM", "quantity": 1, "photo": "evil.jpg"}}))
        self.assertEqual((item["printing_id"], item["photo"], item["edition"]), (pid, photo, "1st Edition"))
        self.assertEqual(self.row(scan_id)["status"], "ready")              # the second card of the photo is still open
        with self.assertRaises(Exception) as caught:                         # the same card twice is refused
            api_scan.confirm_scan(Ctx(self.conn, params=params, data={"card_index": 0, "item": {"printing_id": pid, "quantity": 1}}))
        self.assertEqual(self.status_of(caught.exception), 409)
        with self.assertRaises(Exception) as caught:                         # the collection's own refusal comes through
            api_scan.confirm_scan(Ctx(self.conn, params=params, data={"card_index": 1, "item": {"printing_id": pid, "quantity": 0}}))
        self.assertEqual(self.status_of(caught.exception), 400)
        api_scan.confirm_scan(Ctx(self.conn, params=params, data={"card_index": 1, "item": {"printing_id": pid, "quantity": 2, "merge": False}}))
        self.assertEqual(self.row(scan_id)["status"], "confirmed")
        self.assertEqual(self.conn.execute("SELECT SUM(quantity) FROM items WHERE status = 'owned'").fetchone()[0], 3)
        self.assertEqual(api_scan.get_pending(Ctx(self.conn))["scans"], [])

    # ------------------------------------------------------------------ the "Keep scan photos" setting
    def ready_scan(self, photo, cards=1):
        (paths.photos_dir() / photo).write_bytes(b"photo bytes")
        scan_id = self.add_row(photo, "ready")
        with db.tx(self.conn):
            self.conn.execute("UPDATE scans SET result_json = ? WHERE scan_id = ?", (json.dumps(fake_result(photo, cards)), scan_id))
        return scan_id

    def keep_photos(self, on):
        from ygocol import settings
        settings.update(self.conn, {"keep_scan_photos": on})

    def a_printing(self):
        now = db.now_iso()
        with db.tx(self.conn):
            self.conn.execute("INSERT INTO cards (card_id, name, kind, updated_at) VALUES (1, 'Made Up Mage', 'Monster', ?)", (now,))
            return self.conn.execute("INSERT INTO printings (card_id, set_code, set_name, rarity, source) VALUES "
                                     "(1, 'TEST-EN001', 'Test Set', 'Common', 'manual')").lastrowid

    def test_discard_keeps_the_photo_file_while_the_setting_is_on(self):
        photo = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.jpg"
        scan_id = self.ready_scan(photo)
        api_scan.discard_scan(Ctx(self.conn, params={"scan_id": str(scan_id)}))
        self.assertTrue((paths.photos_dir() / photo).exists())

    def test_discard_deletes_the_photo_file_when_the_setting_is_off(self):
        self.keep_photos(False)
        photo = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb.jpg"
        scan_id = self.ready_scan(photo)
        other = paths.photos_dir() / "cccccccccccccccccccccccccccccccc.jpg"
        other.write_bytes(b"another photo")
        self.assertEqual(api_scan.discard_scan(Ctx(self.conn, params={"scan_id": str(scan_id)}))["status"], "discarded")
        self.assertFalse((paths.photos_dir() / photo).exists())
        self.assertTrue(other.exists())                                       # only this scan's own file goes
        self.assertEqual(api_scan.discard_scan(Ctx(self.conn, params={"scan_id": str(scan_id)}))["status"], "discarded")

    def test_only_a_scan_photo_name_inside_the_photo_folder_is_ever_deleted(self):
        self.keep_photos(False)
        outside = os.path.join(self.folder, "keep-me.jpg")
        with open(outside, "wb") as fh:
            fh.write(b"not a scan photo")
        for name in ("../keep-me.jpg", "..\\keep-me.jpg", "keep-me.jpg", "", None, os.path.abspath(outside)):
            self.assertFalse(api_scan._drop_photo(self.conn, name), name)
        self.assertTrue(os.path.exists(outside))

    @unittest.skipUnless(collection is not None, "the collection module (B1) is not there yet")
    def test_confirm_with_the_setting_off_adds_the_card_without_the_photo_and_deletes_the_file(self):
        pid = self.a_printing()
        self.keep_photos(False)
        photo = "dddddddddddddddddddddddddddddddd.jpg"
        scan_id = self.ready_scan(photo, cards=2)
        params = {"scan_id": str(scan_id)}
        item = api_scan.confirm_scan(Ctx(self.conn, params=params, data={"card_index": 0, "item": {"printing_id": pid, "quantity": 1}}))
        self.assertIsNone(item["photo"])
        self.assertTrue((paths.photos_dir() / photo).exists())               # the second card still needs the photo
        api_scan.confirm_scan(Ctx(self.conn, params=params, data={"card_index": 1, "item": {"printing_id": pid, "quantity": 1, "merge": False}}))
        self.assertEqual(self.row(scan_id)["status"], "confirmed")
        self.assertFalse((paths.photos_dir() / photo).exists())

    @unittest.skipUnless(collection is not None, "the collection module (B1) is not there yet")
    def test_a_photo_a_card_kept_is_never_deleted(self):
        pid = self.a_printing()
        photo = "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee.jpg"
        scan_id = self.ready_scan(photo, cards=2)
        params = {"scan_id": str(scan_id)}
        item = api_scan.confirm_scan(Ctx(self.conn, params=params, data={"card_index": 0, "item": {"printing_id": pid, "quantity": 1}}))
        self.assertEqual(item["photo"], photo)                               # added while the setting was on
        self.keep_photos(False)
        self.assertEqual(api_scan.discard_scan(Ctx(self.conn, params=params))["status"], "confirmed")
        self.assertTrue((paths.photos_dir() / photo).exists())
        # with the setting off, a request that names the scan's own photo keeps it on the card
        photo2 = "ffffffffffffffffffffffffffffffff.jpg"
        scan2 = self.ready_scan(photo2)
        item2 = api_scan.confirm_scan(Ctx(self.conn, params={"scan_id": str(scan2)}, data={"card_index": 0, "item": {
            "printing_id": pid, "quantity": 1, "merge": False, "photo": photo2}}))
        self.assertEqual(item2["photo"], photo2)
        self.assertTrue((paths.photos_dir() / photo2).exists())


@unittest.skipUnless(server_mod is not None and HAVE_PIL, "the server module (B1) or Pillow is not there")
class OverHttp(Base):
    def setUp(self):
        super().setUp()
        self.server = server_mod.make_server(PORT, self.folder, modules=["ygocol.api_scan"])
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)
        super().tearDown()

    def call(self, method, path, body=None, headers=None):
        req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=body, method=method, headers=dict(
            {"Origin": f"http://127.0.0.1:{PORT}"}, **(headers or {})))
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read().decode("utf-8") or "{}")

    def test_scan_over_http(self):
        status, out = self.call("POST", "/api/scan", jpeg(), {"Content-Type": "image/jpeg", "X-Batch-Id": "web1"})
        self.assertEqual(status, 200, out)
        self.assertEqual(out["batch_id"], "web1")
        self.assertTrue(self.worker.wait_idle(20))
        status, got = self.call("GET", f"/api/scan/{out['scan_id']}")
        self.assertEqual((status, got["status"]), (200, "ready"))
        status, batch = self.call("GET", "/api/scan/batch/web1")
        self.assertEqual(len(batch["scans"]), 1)
        status, pending = self.call("GET", "/api/scan/pending")
        self.assertEqual((status, len(pending["scans"])), (200, 1))
        status, gone = self.call("POST", f"/api/scan/{out['scan_id']}/discard", b"{}", {"Content-Type": "application/json"})
        self.assertEqual((status, gone["status"]), (200, "discarded"))
        self.assertEqual(self.call("GET", "/api/scan/12345")[0], 404)
        status, bad = self.call("POST", "/api/scan", b"not a photo", {"Content-Type": "image/jpeg"})
        self.assertEqual(status, 415)
        self.assertIn("error", bad)

    def test_503_over_http_when_the_scanner_is_off(self):
        scanner.force_off("The scanner is switched off: this PC is missing torch.")
        status, out = self.call("POST", "/api/scan", jpeg(), {"Content-Type": "image/jpeg"})
        self.assertEqual(status, 503)
        self.assertIn("switched off", out["error"])
        self.assertEqual(self.call("GET", "/api/scan/pending")[0], 200)


if __name__ == "__main__":
    unittest.main()
