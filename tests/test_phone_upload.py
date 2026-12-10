"""Phone listener: uploads are taken in once per client id; body limits; pictures and photos by strict name."""
from __future__ import annotations

import threading
import unittest
from pathlib import Path

from ygocol import paths, phone

from test_phone_support import PORT, Running, call, forget, png, sign_in, temp_data

PHOTO = png(8, 12)


def upload(cookie, client_id=None, body=PHOTO, batch="b7", **more):
    headers = {"Content-Type": "image/png", "X-Batch-Id": batch, "X-Scan-Source": "phone"}
    if client_id is not None:
        headers["X-Client-Id"] = client_id
    return call("POST", "/api/scan", cookie=cookie, body=body, headers=headers, **more)


class UploadTests(unittest.TestCase):
    def setUp(self):
        self.data = temp_data()
        self.run_ = Running(self.data)
        self.fake = self.run_.fake
        self.cookie, _, _ = sign_in(self.run_)

    def tearDown(self):
        self.run_.close()
        forget(self.data)

    def test_needs_sign_in(self):
        self.assertEqual(upload(None, "a" * 32)[0], 401)
        self.assertEqual(self.fake.uploads, [])

    def test_same_client_id_is_taken_in_once(self):
        status, _, first = upload(self.cookie, "c" * 32)
        self.assertEqual(status, 200)
        self.assertEqual(self.fake.uploads[0]["size"], len(PHOTO))             # the original bytes, untouched
        self.assertEqual((self.fake.uploads[0]["via"], self.fake.uploads[0]["source"]), ("phone", "phone"))
        for _ in range(3):
            status, _, again = upload(self.cookie, "c" * 32)
            self.assertEqual(status, 200)
            self.assertEqual((again["scan_id"], again["batch_id"]), (first["scan_id"], first["batch_id"]))
            self.assertTrue(again["duplicate"])
        self.assertEqual(len(self.fake.uploads), 1)
        status, _, other = upload(self.cookie, "d" * 32)                       # another photo: its own scan
        self.assertNotEqual(other["scan_id"], first["scan_id"])
        self.assertEqual(len(self.fake.uploads), 2)

    def test_same_client_id_at_the_same_moment(self):
        self.fake.delay = 0.3
        answers = []

        def go():
            answers.append(upload(self.cookie, "e" * 32))

        threads = [threading.Thread(target=go) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertEqual(len(answers), 6)
        self.assertEqual({a[0] for a in answers}, {200})
        self.assertEqual(len({a[2]["scan_id"] for a in answers}), 1)
        self.assertEqual(len(self.fake.uploads), 1)

    def test_known_ids_last_through_a_restart(self):
        first = upload(self.cookie, "f" * 32)[2]
        self.run_.close()
        phone._states.clear()
        self.run_ = Running(self.data, self.fake)
        again = upload(self.cookie, "f" * 32)[2]
        self.assertEqual(again["scan_id"], first["scan_id"])
        self.assertEqual(len(self.fake.uploads), 1)

    def test_a_refused_upload_is_not_remembered(self):
        self.fake.scanner = "off"
        status, _, data = upload(self.cookie, "g" * 32)
        self.assertEqual(status, 503)
        self.assertIn("scanner", data["error"])
        self.fake.scanner = "ready"
        status, _, data = upload(self.cookie, "g" * 32)
        self.assertEqual(status, 200)
        self.assertNotIn("duplicate", data)
        self.assertEqual(len(self.fake.uploads), 1)

    def test_bad_ids_and_no_id(self):
        for bad in ("short", "has space in it 123", "x" * 65, "../../etc/passwd", "<script>12345"):
            self.assertEqual(upload(self.cookie, bad)[0], 400, bad)
        self.assertEqual(self.fake.uploads, [])
        self.assertEqual(upload(self.cookie)[0], 200)                          # no id: plain pass-through
        self.assertEqual(upload(self.cookie)[0], 200)
        self.assertEqual(len(self.fake.uploads), 2)

    def test_body_limits(self):
        too_big = str(40 * 1024 * 1024 + 1)
        head = {"Content-Type": "image/png", "X-Client-Id": "h" * 32}
        self.assertEqual(call("POST", "/api/scan", cookie=self.cookie, headers=head,
                              raw_headers={"Content-Length": too_big})[0], 413)
        self.assertEqual(call("POST", "/api/scan", cookie=self.cookie, headers=head,
                              raw_headers={"Content-Length": "-5"})[0], 411)
        self.assertEqual(call("POST", "/api/scan", cookie=self.cookie, headers=head,
                              raw_headers={"X-No-Length": "1"})[0], 411)
        self.assertEqual(self.fake.uploads, [])
        self.assertEqual(upload(self.cookie, "h" * 32)[0], 200)                # and a normal one still works

    def test_pictures_and_photos_by_strict_name(self):
        (paths.img_dir("small") / "1001.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"drawn-by-code" * 4)
        (paths.photos_dir() / "scan_abc123.png").write_bytes(PHOTO)
        (paths.photos_dir() / "notes.jpg").write_bytes(b"this is not a picture")
        (Path(self.data) / "secrets.jpg").write_bytes(b"\xff\xd8\xff\xe0 outside the photo folder")
        self.assertEqual(call("GET", "/img/small/1001.jpg")[0], 401)           # signed-in phones only
        self.assertEqual(call("GET", "/photo/scan_abc123.png")[0], 401)
        status, heads, body = call("GET", "/img/small/1001.jpg", cookie=self.cookie)
        self.assertEqual((status, heads["content-type"]), (200, "image/jpeg"))
        status, heads, body = call("GET", "/photo/scan_abc123.png", cookie=self.cookie)
        self.assertEqual((status, heads["content-type"], body), (200, "image/png", PHOTO))
        self.assertEqual(heads["cache-control"], "no-store")
        for path in ("/img/small/9999.jpg", "/img/large/1001.jpg", "/img/small/1001.png", "/img/small/abc.jpg",
                     "/img/small/../../secrets.jpg", "/img/small/..%2f..%2fsecrets.jpg", "/img/small/",
                     "/img/1001.jpg", "/photo/notes.jpg", "/photo/../secrets.jpg", "/photo/..%2fsecrets.jpg",
                     "/photo/%2e%2e%2fsecrets.jpg", "/photo/secrets.json", "/photo/collection.db", "/photo/",
                     "/photo/.hidden.jpg", "/photo/a/b.jpg", "/photo/scan_abc123.png/x"):
            self.assertEqual(call("GET", path, cookie=self.cookie)[0], 404, path)


if __name__ == "__main__":
    unittest.main()
