"""The accuracy tool (tools/scan_eval.py): saving after every photo, resuming, scoring. No model is loaded:
the scanner is a fake that answers from a list."""
import importlib.util
import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HAVE = all(importlib.util.find_spec(m) is not None for m in ("cv2", "numpy", "PIL"))

if HAVE:
    sys.path.insert(0, str(ROOT / "tools"))
    import numpy as np
    import scan_eval
    from PIL import Image

CORNERS = [[10, 10], [110, 10], [110, 156], [10, 156]]


def answer(card_id, code, confident=True, edition="1st Edition"):
    return {"corners": CORNERS, "candidates": [{"card_id": card_id, "image_id": card_id, "name": "x", "score": 0.9}],
            "set_code": {"text": code, "raw": code, "confident": confident}, "passcode": None,
            "edition": {"value": edition, "confident": True}, "printing_ids": [1],
            "best": {"card_id": card_id, "printing_id": 1, "confident": confident, "why": "picture and set code agree"},
            "rarity_hints": [],
            "debug": {"problems": [], "embed_cards": [card_id], "recheck_cards": [card_id], "raws": [code] if code else [],
                      "ranked": [{"image_id": card_id, "cosine": 0.8, "inliers": 40}], "strict": [code] if code else [],
                      "loose": [], "passcode_read": [None, False], "name_lines": [], "measures": {},
                      "edition_read": [edition, 2], "clear": [True, True], "match_ms": 1, "read_ms": 1}}


class FakePipe:
    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = 0

    def scan(self, image, conn, debug=False):
        self.calls += 1
        cards = self.answers.pop(0)
        return {"photo": None, "quality": {}, "cards": cards, "message": None, "took_ms": 1,
                "debug": {"find_ms": 1, "embed_ms": 1}}


class FakeRef:
    """codes_of: newest set first, like the app."""

    def __init__(self, codes):
        self.codes = codes

    def codes_of(self, card_id):
        return self.codes.get(card_id, [])


@unittest.skipUnless(HAVE, "OpenCV, NumPy or Pillow is not installed")
class Resume(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="ygocol-eval-"))
        photos = []
        for i in range(4):
            name = f"bare-{i:04d}.jpg"
            Image.new("RGB", (240, 240), (40 * i, 90, 160)).save(self.folder / name, "JPEG")
            photos.append({"photo": name, "situation": "bare", "cards": [
                {"card_id": 100 + i, "name": "Made Up Mage", "set_code": f"TEST-EN00{i}", "edition": "1st Edition",
                 "layout": "new", "pendulum": False, "corners": CORNERS}]})
        (self.folder / "truth.json").write_text(json.dumps({"seed": 1, "photos": photos}), encoding="utf-8")
        self.out = self.folder / "run-test.jsonl"
        self.conn = sqlite3.connect(":memory:")

    def tearDown(self):
        self.conn.close()
        shutil.rmtree(self.folder, ignore_errors=True)

    def answers(self, first=0):
        return [[answer(100 + i, f"TEST-EN00{i}")] for i in range(first, 4)]

    def test_every_photo_is_saved_at_once_and_a_second_run_carries_on(self):
        pipe = FakePipe(self.answers())
        done, total, stopped = scan_eval.run_synth(pipe, self.conn, self.folder, self.out, limit=2)
        self.assertEqual((done, total, stopped, pipe.calls), (2, 2, None, 2))
        self.assertEqual(len(scan_eval.load_run(self.out)), 2)
        pipe = FakePipe(self.answers(2))                        # only the two photos that are left get scanned
        done, total, stopped = scan_eval.run_synth(pipe, self.conn, self.folder, self.out)
        self.assertEqual((done, total, stopped, pipe.calls), (4, 4, None, 2))
        pipe = FakePipe([])
        self.assertEqual(scan_eval.run_synth(pipe, self.conn, self.folder, self.out)[0], 4)
        self.assertEqual(pipe.calls, 0)
        records = scan_eval.load_run(self.out)
        self.assertEqual([r["photo"] for r in records], [f"bare-{i:04d}.jpg" for i in range(4)])
        self.assertNotIn("name", json.dumps(records[0]["cards"][0]["truth"]))

    def test_a_run_stops_itself_and_keeps_what_it_has(self):
        pipe = FakePipe(self.answers())
        done, total, stopped = scan_eval.run_synth(pipe, self.conn, self.folder, self.out, minutes=0)
        self.assertEqual((done, pipe.calls), (0, 0))
        self.assertIn("time limit", stopped)
        done, total, stopped = scan_eval.run_synth(pipe, self.conn, self.folder, self.out, max_gb=0.000001)
        self.assertIn("memory", stopped)

    def test_a_line_cut_off_by_a_stop_is_done_again(self):
        scan_eval.run_synth(FakePipe(self.answers()), self.conn, self.folder, self.out, limit=2)
        with open(self.out, "ab") as fh:
            fh.write(b'{"photo": "bare-0002.jpg", "situation": "ba')
        self.assertEqual(len(scan_eval.load_run(self.out)), 2)
        with open(self.out, "ab") as fh:
            fh.write(b"\n")
        pipe = FakePipe(self.answers(2))
        self.assertEqual(scan_eval.run_synth(pipe, self.conn, self.folder, self.out)[0], 4)
        self.assertEqual(pipe.calls, 2)

    def test_a_card_that_was_not_found_counts_as_not_found(self):
        far = answer(100, "TEST-EN000")
        far["corners"] = [[150, 150], [230, 150], [230, 230], [150, 230]]
        scan_eval.run_synth(FakePipe([[far], []]), self.conn, self.folder, self.out, limit=2)
        records = scan_eval.load_run(self.out)
        self.assertIsNone(records[0]["cards"][0]["out"])
        self.assertEqual((records[0]["extra"], records[1]["n_found"]), (1, 0))
        rows = scan_eval.rows_of(records, FakeRef({}))
        self.assertEqual([r["found"] for r in rows], [False, False])
        self.assertEqual(scan_eval.summarise(rows)["ALL"]["extra_found"], 1)


@unittest.skipUnless(HAVE, "OpenCV, NumPy or Pillow is not installed")
class Scoring(unittest.TestCase):
    TRUTH = {"card_id": 7, "set_code": "AAA-EN001", "edition": "1st Edition"}

    def out(self, card_id, code, confident, edition="1st Edition"):
        return scan_eval._slim(answer(card_id, code, confident, edition))

    def test_right_card_and_code(self):
        row = scan_eval.score_card(self.TRUTH, self.out(7, "AAA-EN001", True), FakeRef({7: ["AAA-EN001"]}))
        self.assertTrue(row["found"] and row["fin1"] and row["code_ok"] and row["printing_ok"] and row["confident"])
        self.assertFalse(row["wrong_confident"] or row["named_wrong"] or row["multi_code"])
        self.assertTrue(row["edition_right"])

    def test_confident_with_a_wrong_code_or_a_wrong_card_is_counted(self):
        ref = FakeRef({7: ["BBB-EN050", "AAA-EN001"]})
        wrong_code = scan_eval.score_card(self.TRUTH, self.out(7, "BBB-EN050", True), ref)
        self.assertTrue(wrong_code["wrong_confident"] and wrong_code["code_wrong"])
        self.assertFalse(wrong_code["wrong_card_confident"])
        wrong_card = scan_eval.score_card(self.TRUTH, self.out(8, "CCC-EN001", True), ref)
        self.assertTrue(wrong_card["wrong_confident"] and wrong_card["wrong_card_confident"] and wrong_card["named_wrong"])
        unsure = scan_eval.score_card(self.TRUTH, self.out(8, None, False, edition="Limited"), ref)
        self.assertFalse(unsure["wrong_confident"])
        self.assertTrue(unsure["named_wrong"] and unsure["code_blank"] and unsure["edition_wrong"])

    def test_a_reprint_the_picture_alone_would_get_wrong_and_the_code_fixes(self):
        ref = FakeRef({7: ["BBB-EN050", "AAA-EN001"]})           # the newest printing is listed first
        row = scan_eval.score_card(self.TRUTH, self.out(7, "AAA-EN001", True), ref)
        self.assertTrue(row["multi_code"] and row["pic_printing_wrong"] and row["code_fixed"])
        newest = dict(self.TRUTH, set_code="BBB-EN050")
        row = scan_eval.score_card(newest, self.out(7, "BBB-EN050", True), ref)
        self.assertFalse(row["pic_printing_wrong"] or row["code_fixed"])
        row = scan_eval.score_card(newest, self.out(7, "AAA-EN001", True), ref)
        self.assertTrue(row["pic_printing_right_code_broke"])

    def test_tables_hold_numbers_and_no_card_names(self):
        ref = FakeRef({7: ["AAA-EN001"]})
        records = [{"photo": "p.jpg", "situation": "bare", "ms": 500.0, "n_truth": 1, "n_found": 1, "extra": 0,
                    "find_ms": 100, "embed_ms": 100,
                    "cards": [{"truth": dict(self.TRUTH, tags=["frame: spell"]), "iou": 0.95, "out": self.out(7, "AAA-EN001", True)}]}]
        summary = scan_eval.summarise(scan_eval.rows_of(records, ref))
        self.assertEqual(summary["ALL"]["cards"], 1)
        self.assertEqual(summary["tag:frame: spell"]["code_ok"], 1)
        text = scan_eval.tables(summary, "test")
        self.assertIn("| plain | 1 | 1/1 (100.0%)", text)
        self.assertIn("frame: spell", text)
        self.assertNotIn("Made Up Mage", text)

    def test_iou(self):
        self.assertAlmostEqual(scan_eval.iou(CORNERS, CORNERS), 1.0, places=3)
        self.assertEqual(scan_eval.iou(CORNERS, [[150, 150], [230, 150], [230, 230], [150, 230]]), 0.0)
        self.assertTrue(isinstance(np.float32(1).item(), float))


@unittest.skipUnless(HAVE, "OpenCV, NumPy or Pillow is not installed")
class OwnerPhotos(unittest.TestCase):
    """The owner's photos against a truth list: one line per card, and the replay keeps what was read."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="ygocol-owner-"))
        for name in ("aaaaaaaa1111.jpg", "bbbbbbbb2222.jpg", "cccccccc3333.jpg"):
            Image.new("RGB", (240, 240), (90, 90, 160)).save(self.folder / name, "JPEG")
        (self.folder / "truth.csv").write_text(
            "photo,set_code,rarity,edition\naaaaaaaa1111.jpg,TEST-EN001,,1st Edition\n"
            "bbbbbbbb2222.jpg,TEST-EN002,,1st Edition\ncccccccc3333.jpg,TEST-EN003,,Unlimited\n", encoding="utf-8")
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("CREATE TABLE printings (set_code TEXT, card_id INTEGER)")
        self.conn.executemany("INSERT INTO printings VALUES (?, ?)", [("TEST-EN001", 101), ("TEST-EN002", 102), ("TEST-EN003", 103)])

    def tearDown(self):
        self.conn.close()
        shutil.rmtree(self.folder, ignore_errors=True)

    def test_one_line_per_card_with_right_open_and_not_found(self):
        open_code = answer(102, None, confident=False, edition=None)
        pipe = FakePipe([[answer(101, "TEST-EN001")], [open_code], []])
        numbers = scan_eval.run_owner(pipe, self.conn, self.folder, self.folder / "truth.csv")
        self.assertEqual((numbers["cards"], numbers["found"], numbers["code_right"], numbers["code_blank"]), (3, 2, 1, 1))
        self.assertEqual((numbers["confident"], numbers["wrong_confident"], numbers["card_named_wrong"]), (1, 0, 0))
        rows = numbers["rows"]
        self.assertEqual([r["photo"] for r in rows], ["aaaaaaaa", "bbbbbbbb", "cccccccc"])
        self.assertEqual((rows[0]["card"], rows[0]["code"], rows[0]["edition"], rows[0]["confident"]), (True, True, True, True))
        self.assertEqual((rows[1]["card"], rows[1]["code"], rows[1]["edition"], rows[1]["confident"]), (True, None, None, False))
        self.assertFalse(rows[2]["found"])
        table = "\n".join(scan_eval.owner_table(rows))
        self.assertIn("| aaaaaaaa | TEST-EN001 | right | right | right | right | yes |", table)
        self.assertIn("left open", table)
        self.assertIn("not found", table)
        self.assertNotIn("1111", table)                      # photo names are cut short

    def test_what_was_read_is_kept_for_a_replay(self):
        card = answer(101, "TEST-EN001")
        card["debug"].update(reading={"card_id": 101, "exact": True, "source": "name"}, foil={"full": 0.7})
        slim = scan_eval._slim(card)
        self.assertEqual(slim["reading"], {"card_id": 101, "exact": True, "source": "name"})
        self.assertEqual(slim["foil_full"], 0.7)
        self.assertEqual(scan_eval._slim(answer(101, "TEST-EN001"))["foil_full"], 0.0)


if __name__ == "__main__":
    unittest.main()
