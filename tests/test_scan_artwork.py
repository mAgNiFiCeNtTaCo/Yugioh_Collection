"""Which artwork a scanned card shows, and the owner's own photo as the picture (brief F5).

Made-up cards and drawn pictures only, temp data folders, a fake pipeline (no model). Test ports 5688 (PC)
and 5689 (phone).
"""
import http.client
import io
import json
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest

import numpy as np

from ygocol import api_collection, api_scan, backup, collection, db, paths, phone, server
from ygocol import scan as scanner
from ygocol.scan import cutout, embed, pipeline
from ygocol.scan import worker as worker_mod

PC_PORT, PHONE_PORT = 5688, 5689
CORNERS = [[150, 100], [450, 100], [450, 537], [150, 537]]          # the drawn card in photo()


def photo(size=(600, 800)) -> bytes:
    """A drawn photo: a dark table with one bright made-up card at CORNERS (red band on top)."""
    from PIL import Image, ImageDraw
    img = Image.new("RGB", size, (30, 34, 40))
    d = ImageDraw.Draw(img)
    d.rectangle([150, 100, 450, 537], fill=(200, 170, 90))
    d.rectangle([150, 100, 450, 160], fill=(200, 40, 40))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=92)
    return buf.getvalue()


def result(name, best=None, artworks=(), cards=1):
    card = {"corners": CORNERS, "candidates": [], "passcode": None,
            "set_code": {"text": None, "raw": None, "confident": False}, "edition": {"value": None, "confident": False},
            "printing_ids": [], "artworks": list(artworks), "rarity_hints": [],
            "best": dict({"card_id": None, "printing_id": None, "confident": False, "why": "test", "image_id": None,
                          "art_sure": False}, **(best or {}))}
    return {"photo": name, "quality": {"ok": True, "sharpness": 1.0, "brightness": 1.0, "glare": 0.0, "tips": []},
            "cards": [json.loads(json.dumps(card)) for _ in range(cards)], "message": None, "took_ms": 1}


class FakePipeline:
    def __init__(self):
        self.next = None

    def scan_file(self, path, conn, photo=None):
        return self.next or result(photo)


class Ctx:
    def __init__(self, conn, params=None, data=None, via="pc"):
        self.conn, self.params, self.json, self.via = conn, params or {}, data, via
        self.body, self.headers, self.query = b"", {}, {}


class Ref:
    def __init__(self, arts):
        self.arts = arts

    def artworks_of(self, card_id):
        return list(self.arts.get(card_id, []))


class FakeIndex:
    def __init__(self, scores):
        self.scores = scores

    def __len__(self):
        return len(self.scores)

    def scores_for(self, vecs, image_ids, flip=False):
        return {i: self.scores[i] for i in image_ids if i in self.scores}


# ------------------------------------------------------------------------------------------ the artwork rule

class ArtworkRule(unittest.TestCase):
    def pipe(self, scores):
        p = pipeline.Pipeline(recheck=False)
        p.index = FakeIndex(scores)
        return p

    def test_limits_are_the_measured_ones(self):
        self.assertEqual((pipeline.ART_STRONG, pipeline.ART_GAP), (0.65, 0.10))

    def test_one_artwork_is_that_one_and_sure(self):
        self.assertEqual(pipeline.choose_art([7], []), (7, True))
        got = self.pipe({})._artwork(1, None, False, None, Ref({1: [7]}))
        self.assertEqual((got["image_id"], got["art_sure"], got["artworks"]), (7, True, [7]))

    def test_no_card_or_no_artwork_at_all(self):
        self.assertEqual(pipeline.choose_art([], []), (None, False))
        for card_id in (None, 1):
            got = self.pipe({})._artwork(card_id, None, False, None, Ref({}))
            self.assertEqual((got["image_id"], got["art_sure"], got["artworks"]), (None, False, []))

    def test_a_clear_match_is_sure(self):
        ranked = [{"image_id": 12, "score": 0.91}, {"image_id": 1, "score": 0.40}, {"image_id": 11, "score": 0.33}]
        self.assertEqual(pipeline.choose_art([1, 11, 12], ranked), (12, True))

    def test_a_strong_score_without_a_gap_is_not_sure(self):
        ranked = [{"image_id": 12, "score": 0.91}, {"image_id": 11, "score": 0.85}]
        self.assertEqual(pipeline.choose_art([1, 11, 12], ranked), (1, False))      # the first artwork stands in

    def test_a_gap_without_a_strong_score_is_not_sure(self):
        ranked = [{"image_id": 12, "score": 0.60}, {"image_id": 11, "score": 0.20}]
        self.assertEqual(pipeline.choose_art([1, 11, 12], ranked), (1, False))

    def test_the_owners_first_photo_case(self):
        """Eight artworks, none of them the card's: scores as measured on the real photo (0.36 down)."""
        own = list(range(1, 9))
        ranked = [{"image_id": i, "score": s} for i, s in zip((6, 1, 2, 3, 4, 5, 7, 8),
                                                              (0.3583, 0.3475, 0.3268, 0.3244, 0.31, 0.30, 0.29, 0.28))]
        self.assertEqual(pipeline.choose_art(own, ranked), (1, False))

    def test_pictures_are_compared_through_the_index(self):
        vecs = np.zeros((4, 3), np.float32)
        p = self.pipe({1: 0.2, 11: 0.3, 12: 0.5})
        got = p._artwork(5, None, False, vecs, Ref({5: [1, 11, 12]}))
        # without the second look the cosine counts half: 0.25 is far from strong
        self.assertEqual((got["image_id"], got["art_sure"]), (1, False))
        self.assertEqual(got["artworks"], [12, 11, 1])                               # best first, for the pages
        p.index = FakeIndex({1: 0.1, 11: 0.2, 12: 1.0})        # alike as a whole, but no detail was compared:
        got = p._artwork(5, None, False, vecs, Ref({5: [1, 11, 12]}))                # that alone is never sure
        self.assertEqual((got["image_id"], got["art_sure"], got["artworks"][0]), (1, False, 12))

    def test_an_artwork_missing_from_the_data_is_never_sure(self):
        p = self.pipe({})                                   # no picture of the card is in the index
        got = p._artwork(5, None, False, np.zeros((4, 3), np.float32), Ref({5: [1, 11, 12]}))
        self.assertEqual((got["image_id"], got["art_sure"], got["artworks"]), (1, False, [1, 11, 12]))
        got = p._artwork(5, None, False, None, Ref({5: [1, 11, 12]}))               # no pictures indexed at all
        self.assertEqual((got["image_id"], got["art_sure"]), (1, False))
        # one of two is in the index and looks alike: strong, and 0 for the one that could not be compared
        self.assertEqual(pipeline.choose_art([1, 11], [{"image_id": 11, "score": 0.9}]), (11, True))
        self.assertEqual(pipeline.choose_art([1, 11], [{"image_id": 11, "score": 0.5}]), (1, False))

    def test_index_scores_use_the_right_window_and_way_up(self):
        index = embed.Index(tempfile.gettempdir() + "/ygocol-no-index-here")
        index.add([10, 20], np.array([[1, 0], [0, 1]], np.float32), [False, True])
        vecs = np.array([[1, 0], [0, 1], [0.5, 0], [0, 0.25]], np.float32)   # normal, pendulum, then both turned
        self.assertEqual(index.scores_for(vecs, [10, 20, 30]), {10: 1.0, 20: 1.0})
        self.assertEqual(index.scores_for(vecs, [10, 20], flip=True), {10: 0.5, 20: 0.25})

    def test_being_unsure_of_the_artwork_does_not_touch_confident(self):
        """The artwork is chosen after the decision: the same answer with one artwork or several."""
        from ygocol.scan import decide

        class R:
            def codes_of(self, c): return ["TEST-EN001"]
            def printings(self, c): return [{"printing_id": 1, "set_code": "TEST-EN001", "rarity": "Common", "tcg_date": None}]
            def card_of_passcode(self, d): return None
            def card_name(self, c): return "Made Up Mage"
            def image_of(self, c): return 1
            def codebook(self): raise AssertionError("not needed: the code is the candidate's own")
        cands = [{"card_id": 1, "image_id": 1, "name": "Made Up Mage", "score": 0.9}]
        answer = decide.decide(cands, ["TEST-EN001"], (None, False), [], R())
        self.assertTrue(answer["best"]["confident"])
        art = self.pipe({})._artwork(1, None, False, None, Ref({1: [1, 11, 12]}))
        self.assertFalse(art["art_sure"])
        self.assertTrue(answer["best"]["confident"])


# ------------------------------------------------------------------------------------------ data helpers

class Data(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="ygocol-art-")
        paths.set_data_dir(self.folder)
        self.conn = db.connect()
        self.fake = FakePipeline()
        self.worker = worker_mod.ScanWorker(factory=lambda: self.fake)
        worker_mod.set_worker(self.worker)
        worker_mod.quiet = True
        scanner.force_off(None)
        scanner.force_on(True)
        now = db.now_iso()
        with db.tx(self.conn):
            for card_id, name in ((1, "Made Up Mage"), (2, "Solo Sprite"), (3, "Pictureless Golem")):
                self.conn.execute("INSERT INTO cards (card_id, name, kind, updated_at) VALUES (?, ?, 'Monster', ?)",
                                  (card_id, name, now))
            for image_id, card_id in ((1, 1), (11, 1), (12, 1), (2, 2)):
                self.conn.execute("INSERT INTO artworks (image_id, card_id) VALUES (?, ?)", (image_id, card_id))
            self.p = {}
            for card_id, code in ((1, "TEST-EN001"), (2, "TEST-EN002"), (3, "TEST-EN003")):
                self.p[card_id] = self.conn.execute(
                    "INSERT INTO printings (card_id, set_code, set_name, rarity, source) VALUES (?, ?, 'Test Set', "
                    "'Common', 'manual')", (card_id, code)).lastrowid

    def tearDown(self):
        worker_mod.set_worker(None)
        scanner.force_off(None)
        scanner.force_on(False)
        self.conn.close()
        paths.set_data_dir(None)
        shutil.rmtree(self.folder, ignore_errors=True)

    def scanned(self, best=None, artworks=(), cards=1, cut=True):
        """A photo read by the worker (fake pipeline, real cut-outs). Returns (scan_id, photo, result)."""
        name = cutout.store(photo(), paths.photos_dir())
        self.fake.next = result(name, best, artworks, cards)
        now = db.now_iso()
        with db.tx(self.conn):
            scan_id = self.conn.execute("INSERT INTO scans (batch_id, source, photo, status, created_at, updated_at) "
                                        "VALUES ('b', 'upload', ?, 'queued', ?, ?)", (name, now, now)).lastrowid
        if cut:
            self.worker.submit(scan_id)
            self.assertTrue(self.worker.wait_idle(20))
        else:                                               # a scan read before cut-outs existed
            with db.tx(self.conn):
                self.conn.execute("UPDATE scans SET status = 'ready', result_json = ? WHERE scan_id = ?",
                                  (json.dumps(self.fake.next), scan_id))
        row = self.conn.execute("SELECT status, result_json FROM scans WHERE scan_id = ?", (scan_id,)).fetchone()
        self.assertEqual(row["status"], "ready")
        return scan_id, name, json.loads(row["result_json"])

    def confirm(self, scan_id, item, index=0):
        return api_scan.confirm_scan(Ctx(self.conn, {"scan_id": str(scan_id)}, {"card_index": index, "item": item}))

    def patch(self, item_id, data):
        return api_collection.item_change(Ctx(self.conn, {"item_id": str(item_id)}, data))

    def files(self):
        return sorted(p.name for p in paths.photos_dir().iterdir())

    def keep_photos(self, on):
        from ygocol import settings
        settings.update(self.conn, {"keep_scan_photos": on})


# ------------------------------------------------------------------------------------------ the cut-out

class Cutouts(Data):
    def test_the_worker_cuts_every_card_out_small_upright_and_clean(self):
        from PIL import Image
        scan_id, name, res = self.scanned(cards=2)
        names = [c["cutout"] for c in res["cards"]]
        self.assertEqual(len(set(names + [name])), 3)
        for cut in names:
            self.assertRegex(cut, r"^[0-9a-f]{32}\.jpg$")
            data = (paths.photos_dir() / cut).read_bytes()
            self.assertLess(len(data), 120_000)
            img = Image.open(io.BytesIO(data))
            self.assertEqual(img.size, (cutout.WIDTH, cutout.HEIGHT))
            self.assertFalse(img.getexif())                              # pixels only
            self.assertNotIn(b"Exif", data)
            r, g, b = img.convert("RGB").getpixel((210, 30))             # the card's red band is at the top
            self.assertTrue(r > 150 and g < 90 and b < 90, (r, g, b))
            r, g, b = img.convert("RGB").getpixel((210, 400))            # and the table is cut away
            self.assertTrue(r > 150 and g > 130, (r, g, b))
        self.assertEqual(sorted(p.suffix for p in paths.photos_dir().iterdir()), [".jpg"] * 3)   # no .part left

    def test_an_upside_down_card_comes_out_upright(self):
        import cv2
        img = cv2.imdecode(np.frombuffer(photo(), np.uint8), cv2.IMREAD_COLOR)
        turned = cv2.rotate(img, cv2.ROTATE_180)
        h, w = img.shape[:2]
        corners = [[w - 1 - x, h - 1 - y] for x, y in CORNERS]           # the card's own top-left first
        out = cv2.imdecode(np.frombuffer(cutout.cut(turned, corners), np.uint8), cv2.IMREAD_COLOR)
        b, g, r = out[30, 210]
        self.assertTrue(r > 150 and g < 90, (r, g, b))

    def test_without_corners_the_whole_photo_is_scaled_down(self):
        import cv2
        img = cv2.imdecode(np.frombuffer(photo(), np.uint8), cv2.IMREAD_COLOR)
        for corners in (None, [[0, 0], [599, 0], [599, 799], [0, 799]], [[1, 2]], "junk"):
            out = cv2.imdecode(np.frombuffer(cutout.cut(img, corners), np.uint8), cv2.IMREAD_COLOR)
            self.assertEqual(out.shape[:2], (560, 420))

    def test_a_cut_out_that_cannot_be_made_never_fails_the_scan(self):
        name = "0123456789abcdef0123456789abcdef.jpg"
        (paths.photos_dir() / name).write_bytes(b"not a picture")
        res = result(name)
        self.assertEqual(cutout.for_scan(res, paths.photos_dir() / name, paths.photos_dir()), 0)
        self.assertNotIn("cutout", res["cards"][0])

    def test_served_to_the_pc_and_to_a_signed_in_phone_only(self):
        scan_id, name, res = self.scanned()
        cut = res["cards"][0]["cutout"]
        pc = server.make_server(PC_PORT, self.folder, modules=["ygocol.api_scan"])
        threading.Thread(target=pc.serve_forever, daemon=True).start()
        ph = phone.make_phone_server(PHONE_PORT, self.folder, tailnet=None, allow_loopback=True)
        threading.Thread(target=ph.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        try:
            def get(port, path, cookie=None, host=None):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
                headers = {"Host": host or "127.0.0.1:%d" % port}
                if cookie:
                    headers["Cookie"] = cookie
                conn.request("GET", path, headers=headers)
                reply = conn.getresponse()
                body = reply.read()
                conn.close()
                return reply.status, reply.getheader("Content-Type"), body
            status, kind, body = get(PC_PORT, "/photo/" + cut)
            self.assertEqual((status, kind), (200, "image/jpeg"))
            self.assertEqual(body, (paths.photos_dir() / cut).read_bytes())
            self.assertEqual(get(PC_PORT, "/photo/" + cut, host="evil.example")[0], 403)   # the PC page only
            self.assertEqual(get(PHONE_PORT, "/photo/" + cut)[0], 401)                       # no PIN, no picture
            self.assertEqual(get(PHONE_PORT, "/photo/" + cut, cookie=phone.COOKIE + "=" + "0" * 43)[0], 401)
            pin = ph.phone.new_pin()
            conn = http.client.HTTPConnection("127.0.0.1", PHONE_PORT, timeout=20)
            conn.request("POST", "/api/phone/login", body=json.dumps({"pin": pin}),
                         headers={"Host": "127.0.0.1:%d" % PHONE_PORT, "Content-Type": "application/json"})
            reply = conn.getresponse()
            reply.read()
            cookie = reply.getheader("Set-Cookie").split(";")[0]
            conn.close()
            self.assertEqual(reply.status, 200)
            status, kind, body = get(PHONE_PORT, "/photo/" + cut, cookie=cookie)
            self.assertEqual((status, kind), (200, "image/jpeg"))
            self.assertEqual(get(PHONE_PORT, "/photo/" + "f" * 32 + ".jpg", cookie=cookie)[0], 404)
        finally:
            ph.close()
            pc.close()
            phone._states.clear()

    def test_deleted_with_the_photo_unless_a_card_points_to_it(self):
        self.keep_photos(False)
        scan_id, name, res = self.scanned(cards=2)
        self.assertEqual(len(self.files()), 3)
        api_scan.discard_scan(Ctx(self.conn, {"scan_id": str(scan_id)}))
        self.assertEqual(self.files(), [])                                # the photo and both cut-outs
        # "Keep scan photos" off and the card confirmed: no photo, no cut-out, nothing left on disk
        scan_id, name, res = self.scanned()
        item = self.confirm(scan_id, {"printing_id": self.p[1], "quantity": 1})
        self.assertEqual((item["photo"], item["cutout"], item["picture"]), (None, None, None))
        self.assertEqual(self.files(), [])
        # switched on: everything stays
        self.keep_photos(True)
        scan_id, name, res = self.scanned()
        api_scan.discard_scan(Ctx(self.conn, {"scan_id": str(scan_id)}))
        self.assertEqual(len(self.files()), 2)

    def test_a_cut_out_a_card_points_to_survives_its_photo(self):
        scan_id, name, res = self.scanned(cards=2)
        first, second = (c["cutout"] for c in res["cards"])
        item = self.confirm(scan_id, {"printing_id": self.p[1], "quantity": 1})
        self.assertEqual(item["cutout"], first)
        with db.tx(self.conn):                                           # the card lets go of the big photo
            self.conn.execute("UPDATE items SET photo = NULL WHERE item_id = ?", (item["item_id"],))
        self.keep_photos(False)
        api_scan.discard_scan(Ctx(self.conn, {"scan_id": str(scan_id)}))
        self.assertEqual(self.files(), [first])

    def test_pending_says_whether_photos_are_kept(self):
        self.assertTrue(api_scan.get_pending(Ctx(self.conn))["keep_photos"])
        self.keep_photos(False)
        self.assertFalse(api_scan.get_pending(Ctx(self.conn))["keep_photos"])


# ------------------------------------------------------------------------------------------ which picture is shown

class Pictures(Data):
    SURE = {"card_id": 1, "image_id": 12, "art_sure": True, "confident": True}
    UNSURE = {"card_id": 1, "image_id": 1, "art_sure": False, "confident": True}

    def test_order_rule_on_plain_rows(self):
        """Picked artwork, else the owner's cut-out, else the card's first artwork. Old rows keep their meaning."""
        by_hand = collection.add_item(self.conn, {"printing_id": self.p[1], "image_id": 11, "merge": False})["item"]
        self.assertEqual((by_hand["image_id"], by_hand["own_image_id"], by_hand["picture"]), (11, 11, None))
        plain = collection.add_item(self.conn, {"printing_id": self.p[1], "merge": False})["item"]
        self.assertEqual((plain["image_id"], plain["own_image_id"], plain["picture"], plain["has_photo"]),
                         (1, None, None, False))
        self.assertEqual(plain["art_count"], 3)
        cut = "a" * 32 + ".jpg"
        own = collection.add_item(self.conn, {"printing_id": self.p[1], "cutout": cut, "merge": False})["item"]
        self.assertEqual((own["image_id"], own["picture"], own["has_photo"]), (1, "/photo/" + cut, True))
        both = collection.add_item(self.conn, {"printing_id": self.p[1], "cutout": cut, "image_id": 12, "merge": False})["item"]
        self.assertEqual((both["image_id"], both["picture"]), (12, None))              # the pick wins
        listed = {i["item_id"]: i for i in collection.list_items(self.conn, {})["items"]}
        self.assertEqual(listed[own["item_id"]]["picture"], "/photo/" + cut)
        self.assertIsNone(listed[by_hand["item_id"]]["picture"])
        with self.assertRaises(collection.ValidationError):
            collection.add_item(self.conn, {"printing_id": self.p[1], "cutout": "../evil.jpg"})

    def test_a_page_never_names_the_file(self):
        with self.assertRaises(Exception) as caught:
            api_collection.item_add(Ctx(self.conn, data={"printing_id": self.p[1], "cutout": "a" * 32 + ".jpg"}))
        self.assertEqual(caught.exception.status, 400)
        item = collection.add_item(self.conn, {"printing_id": self.p[1]})["item"]
        with self.assertRaises(Exception) as caught:
            self.patch(item["item_id"], {"cutout": "a" * 32 + ".jpg"})
        self.assertEqual(caught.exception.status, 400)

    def test_scan_sure_of_the_artwork(self):
        scan_id, name, res = self.scanned(self.SURE, [12, 1, 11])
        item = self.confirm(scan_id, {"printing_id": self.p[1], "quantity": 1})     # nothing said about the picture
        self.assertEqual((item["own_image_id"], item["image_id"], item["picture"]), (12, 12, None))
        self.assertEqual(item["cutout"], res["cards"][0]["cutout"])                 # kept for "use my photo" later

    def test_scan_not_sure_shows_the_owners_photo(self):
        scan_id, name, res = self.scanned(self.UNSURE, [1, 11, 12])
        item = self.confirm(scan_id, {"printing_id": self.p[1], "quantity": 1})
        cut = res["cards"][0]["cutout"]
        self.assertEqual((item["own_image_id"], item["cutout"], item["picture"]), (None, cut, "/photo/" + cut))
        self.assertEqual(item["image_id"], 1)                                       # the stand-in, for when the file is gone
        self.assertEqual(item["photo"], name)

    def test_review_pick_an_artwork_or_my_photo(self):
        scan_id, name, res = self.scanned(self.UNSURE, [1, 11, 12], cards=2)
        picked = self.confirm(scan_id, {"printing_id": self.p[1], "quantity": 1, "image_id": 11, "merge": False}, 0)
        self.assertEqual((picked["own_image_id"], picked["picture"]), (11, None))
        # the scanner was sure, the owner says "None of these: use my photo"
        scan2, name2, res2 = self.scanned(self.SURE, [12, 1, 11])
        mine = self.confirm(scan2, {"printing_id": self.p[1], "quantity": 1, "image_id": None, "merge": False})
        self.assertEqual((mine["own_image_id"], mine["picture"]), (None, "/photo/" + res2["cards"][0]["cutout"]))
        with self.assertRaises(Exception) as caught:                                # another card's picture is refused
            self.confirm(scan_id, {"printing_id": self.p[1], "quantity": 1, "image_id": 2, "merge": False}, 1)
        self.assertEqual(caught.exception.status, 400)

    def test_the_scanners_artwork_counts_only_for_the_card_it_named(self):
        scan_id, name, res = self.scanned(self.SURE, [12, 1, 11])
        other = self.confirm(scan_id, {"printing_id": self.p[2], "quantity": 1})    # the owner chose another card
        self.assertEqual((other["own_image_id"], other["image_id"], other["picture"], other["cutout"]),
                         (None, 2, None, None))                                     # one artwork: that one

    def test_a_card_with_no_artwork_shows_the_owners_photo(self):
        scan_id, name, res = self.scanned({"card_id": 3})
        item = self.confirm(scan_id, {"printing_id": self.p[3], "quantity": 1})
        self.assertEqual((item["image_id"], item["picture"]), (None, "/photo/" + res["cards"][0]["cutout"]))

    def test_a_scan_read_before_cut_outs_gets_one_when_it_is_confirmed(self):
        scan_id, name, res = self.scanned(self.UNSURE, [1, 11, 12], cut=False)
        self.assertNotIn("cutout", res["cards"][0])
        item = self.confirm(scan_id, {"printing_id": self.p[1], "quantity": 1})
        self.assertRegex(item["cutout"], r"^[0-9a-f]{32}\.jpg$")
        self.assertTrue((paths.photos_dir() / item["cutout"]).is_file())
        saved = json.loads(self.conn.execute("SELECT result_json FROM scans WHERE scan_id = ?", (scan_id,)).fetchone()[0])
        self.assertEqual(saved["cards"][0]["cutout"], item["cutout"])

    def test_edit_form_pick_then_undo(self):
        scan_id, name, res = self.scanned(self.UNSURE, [1, 11, 12])
        item = self.confirm(scan_id, {"printing_id": self.p[1], "quantity": 1})
        cut = item["cutout"]
        changed = self.patch(item["item_id"], {"image_id": 12})
        self.assertEqual((changed["item"]["own_image_id"], changed["item"]["picture"], changed["item"]["cutout"]),
                         (12, None, cut))
        log = collection.changes(self.conn, item["item_id"])["changes"][0]
        self.assertEqual((log["action"], log["summary"]), ("edit", "Changed Made Up Mage (TEST-EN001, Common): picture"))
        collection.undo(self.conn, changed["change_id"])
        back = collection.get_item(self.conn, item["item_id"])
        self.assertEqual((back["own_image_id"], back["picture"]), (None, "/photo/" + cut))
        with self.assertRaises(Exception) as caught:
            self.patch(item["item_id"], {"image_id": 2})                             # not this card's picture
        self.assertEqual(getattr(caught.exception, "http_status", None), 400)

    def test_the_row_saved_with_a_guessed_artwork_can_be_put_right(self):
        """Like item 6 of the owner: saved from a scan with a guessed image id, before cut-outs existed."""
        scan_id, name, res = self.scanned(self.UNSURE, [1, 11, 12], cut=False)
        item = self.confirm(scan_id, {"printing_id": self.p[1], "quantity": 1, "image_id": 11})
        self.assertEqual((item["own_image_id"], item["picture"], item["cutout"], item["has_photo"]), (11, None, None, True))
        self.assertEqual(self.files(), [name])
        fixed = self.patch(item["item_id"], {"use_photo": True})
        cut = fixed["item"]["cutout"]
        self.assertRegex(cut, r"^[0-9a-f]{32}\.jpg$")
        self.assertEqual((fixed["item"]["own_image_id"], fixed["item"]["picture"]), (None, "/photo/" + cut))
        from PIL import Image
        with Image.open(paths.photos_dir() / cut) as img:
            self.assertEqual(img.size, (cutout.WIDTH, cutout.HEIGHT))                # cut to the card: corners were known
            r, g, b = img.convert("RGB").getpixel((210, 30))
        self.assertTrue(r > 150 and g < 90, (r, g, b))
        log = collection.changes(self.conn, item["item_id"])["changes"][0]
        self.assertEqual(log["summary"], "Changed Made Up Mage (TEST-EN001, Common): picture, your photo as the picture")
        again = self.patch(item["item_id"], {"use_photo": True})                     # nothing new is made
        self.assertIsNone(again["change_id"])
        self.assertEqual(len(self.files()), 2)
        collection.undo(self.conn, fixed["change_id"])
        back = collection.get_item(self.conn, item["item_id"])
        self.assertEqual((back["own_image_id"], back["picture"]), (11, None))

    def test_use_my_photo_without_known_corners_takes_the_whole_photo(self):
        name = cutout.store(photo(), paths.photos_dir())
        item = collection.add_item(self.conn, {"printing_id": self.p[1], "image_id": 11, "photo": name})["item"]
        fixed = self.patch(item["item_id"], {"use_photo": True})["item"]
        from PIL import Image
        with Image.open(paths.photos_dir() / fixed["cutout"]) as img:
            self.assertEqual(img.size, (420, 560))
        self.assertEqual(fixed["picture"], "/photo/" + fixed["cutout"])

    def test_use_my_photo_is_refused_in_plain_words_when_there_is_none(self):
        item = collection.add_item(self.conn, {"printing_id": self.p[1]})["item"]
        for data in ({"use_photo": True}, {"use_photo": True, "notes": "x"}):
            with self.assertRaises(Exception) as caught:
                self.patch(item["item_id"], data)
            self.assertEqual(caught.exception.status, 400)
            self.assertEqual(caught.exception.message, "This card has no photo of yours to use. Pick one of the pictures instead.")
        gone = collection.add_item(self.conn, {"printing_id": self.p[1], "photo": "f" * 32 + ".jpg", "merge": False})["item"]
        with self.assertRaises(Exception):
            self.patch(gone["item_id"], {"use_photo": True})                         # the photo file is not there
        with self.assertRaises(Exception) as caught:
            self.patch(item["item_id"], {"use_photo": True, "image_id": 11})
        self.assertEqual(caught.exception.status, 400)
        with self.assertRaises(Exception) as caught:
            api_collection.item_add(Ctx(self.conn, data={"printing_id": self.p[1], "use_photo": True}))
        self.assertEqual(caught.exception.status, 400)

    def test_rows_that_join_keep_the_picture_of_the_row_that_stays(self):
        cut = "b" * 32 + ".jpg"
        mine = collection.add_item(self.conn, {"printing_id": self.p[1], "cutout": cut})["item"]
        more = collection.add_item(self.conn, {"printing_id": self.p[1], "image_id": 12})      # joins the first row
        self.assertTrue(more["merged"])
        self.assertEqual((more["item"]["own_image_id"], more["item"]["picture"]), (None, "/photo/" + cut))
        a = collection.add_item(self.conn, {"printing_id": self.p[2], "merge": False})["item"]
        b = collection.add_item(self.conn, {"printing_id": self.p[2], "cutout": cut, "merge": False})["item"]
        joined = collection.merge_items(self.conn, [a["item_id"], b["item_id"]])["item"]
        self.assertEqual(joined["cutout"], cut)

    def test_csv_export_has_no_cut_out_and_an_imported_row_has_none(self):
        from ygocol import csvio
        cut = "c" * 32 + ".jpg"
        collection.add_item(self.conn, {"printing_id": self.p[1], "cutout": cut})
        text = json.dumps(csvio.export(self.conn, "full"), default=repr)
        self.assertIn("Made Up Mage", text)
        self.assertNotIn(cut, text)
        self.assertNotIn("cutout", " ".join(csvio.FULL_HEADER).lower())
        parsed = {"edition": "Unknown", "language": "EN", "condition": "NM", "quantity": 1, "is_graded": False,
                  "cutout": cut, "photo": None}
        self.assertNotIn("cutout", csvio._item_fields(parsed, None))


# ------------------------------------------------------------------------------------------ schema 3 and backups

class Upgrade(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="ygocol-art-db-")
        paths.set_data_dir(self.folder)

    def tearDown(self):
        paths.set_data_dir(None)
        shutil.rmtree(self.folder, ignore_errors=True)

    def older(self, version, drop):
        conn = db.connect()
        now = db.now_iso()
        with db.tx(conn):
            conn.execute("INSERT INTO cards (card_id, name, updated_at) VALUES (1, 'Made Up Mage', ?)", (now,))
            conn.execute("INSERT INTO artworks (image_id, card_id) VALUES (1, 1), (11, 1)")
            pid = conn.execute("INSERT INTO printings (card_id, set_code, rarity, source) VALUES (1, 'TEST-EN001', "
                               "'Common', 'manual')").lastrowid
        item = collection.add_item(conn, {"printing_id": pid, "image_id": 11, "quantity": 2})
        conn.close()
        raw = sqlite3.connect(str(paths.db_path()))
        for column in drop:
            raw.execute("ALTER TABLE items DROP COLUMN " + column)
        raw.execute("PRAGMA user_version = %d" % version)
        raw.commit()
        columns = [r[1] for r in raw.execute("PRAGMA table_info(items)")]
        raw.close()
        for column in drop:
            self.assertNotIn(column, columns)
        return item["item"]["item_id"], item["change_id"]

    def test_schema_version_is_5(self):
        self.assertEqual(db.SCHEMA_VERSION, 5)                # 3 added the cut-out; 4 the owner's picture choice (F6); 5 their own asking price

    def test_upgrade_from_schema_2_keeps_every_row_as_it_was(self):
        item_id, change_id = self.older(2, ["cutout"])
        conn = db.connect()
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 5)
        self.assertIn("cutout", [r[1] for r in conn.execute("PRAGMA table_info(items)")])
        view = collection.get_item(conn, item_id)
        self.assertEqual((view["own_image_id"], view["image_id"], view["cutout"], view["picture"], view["quantity"]),
                         (11, 11, None, None, 2))                    # an image id set by hand keeps its meaning
        changed = collection.update_item(conn, item_id, {"cutout": "d" * 32 + ".jpg", "image_id": None})
        self.assertEqual(changed["item"]["picture"], "/photo/" + "d" * 32 + ".jpg")
        collection.undo(conn, changed["change_id"])
        collection.undo(conn, change_id)                             # a change logged before the upgrade still undoes
        self.assertIsNone(conn.execute("SELECT 1 FROM items WHERE item_id = ?", (item_id,)).fetchone())
        conn.close()
        db.connect().close()                                         # opening again changes nothing

    def test_upgrade_from_schema_1_adds_both_columns(self):
        item_id, _ = self.older(1, ["cutout", "tcg_product_id"])
        conn = db.connect()
        columns = [r[1] for r in conn.execute("PRAGMA table_info(items)")]
        self.assertIn("cutout", columns)
        self.assertIn("tcg_product_id", columns)
        self.assertEqual(collection.get_item(conn, item_id)["own_image_id"], 11)
        conn.close()


class Backups(Data):
    def test_backup_and_restore_keep_the_cut_outs(self):
        scan_id, name, res = self.scanned(Pictures.UNSURE, [1, 11, 12])
        item = self.confirm(scan_id, {"printing_id": self.p[1], "quantity": 1})
        cut = item["cutout"]
        before = (paths.photos_dir() / cut).read_bytes()
        made = backup.create("manual")
        import zipfile
        with zipfile.ZipFile(made["path"]) as z:
            self.assertEqual(sorted(z.namelist()), sorted(["collection.db", "manifest.json", "photos/" + name, "photos/" + cut]))
            self.assertEqual(json.loads(z.read("manifest.json"))["schema_version"], 5)
        (paths.photos_dir() / cut).unlink()
        collection.update_item(self.conn, item["item_id"], {"image_id": 12, "cutout": None})
        self.conn.close()
        backup.restore(made["name"])
        self.conn = db.connect()
        self.assertEqual((paths.photos_dir() / cut).read_bytes(), before)
        back = collection.get_item(self.conn, item["item_id"])
        self.assertEqual((back["own_image_id"], back["cutout"], back["picture"]), (None, cut, "/photo/" + cut))


if __name__ == "__main__":
    unittest.main()
