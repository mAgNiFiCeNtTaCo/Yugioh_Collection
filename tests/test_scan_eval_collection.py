"""tools/scan_eval.py --from-collection: the owner's confirmed scans become the truth list (temp data only)."""
import csv
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from ygocol import db  # noqa: E402

try:
    import scan_eval  # noqa: E402  (loads the scanner modules; skip when they cannot load here)
except Exception as exc:                         # pragma: no cover
    scan_eval = None
    WHY = str(exc)


@unittest.skipIf(scan_eval is None, "scan_eval could not load")
class CollectionTruth(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="ygocol_evalcol_"))
        path = self.folder / "collection.db"
        conn = db.connect(path)
        now = db.now_iso()
        conn.execute("INSERT INTO cards (card_id, name, updated_at) VALUES (1, 'Made-up Dragon', ?)", (now,))
        conn.execute("INSERT INTO printings (printing_id, card_id, set_code, rarity, source)"
                     " VALUES (10, 1, 'TEST-EN001', 'Ultra Rare', 'test')")
        rows = [("a.jpg", "confirmed", "1st Edition"),     # confirmed scan: in the list
                ("b.jpg", "discarded", "Unlimited"),       # discarded scan: not in the list
                (None, None, "Unlimited")]                  # typed in by hand, no photo: not in the list
        for photo, status, edition in rows:
            conn.execute("INSERT INTO items (printing_id, edition, quantity, photo, created_at, updated_at)"
                         " VALUES (10, ?, 1, ?, ?, ?)", (edition, photo, now, now))
            if photo:
                conn.execute("INSERT INTO scans (source, photo, status, created_at, updated_at) VALUES"
                             " ('upload', ?, ?, ?, ?)", (photo, status, now, now))
        conn.close()
        self.conn = scan_eval.open_ro(path)

    def tearDown(self):
        self.conn.close()
        import shutil
        shutil.rmtree(self.folder, ignore_errors=True)

    def test_only_confirmed_scans_with_a_photo(self):
        target = self.folder / "truth.csv"
        self.assertEqual(scan_eval.collection_truth(self.conn, target), 1)
        with open(target, newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(rows, [{"photo": "a.jpg", "set_code": "TEST-EN001", "rarity": "Ultra Rare",
                                 "edition": "1st Edition"}])

    def test_the_database_is_only_read(self):
        with self.assertRaises(sqlite3.OperationalError):
            self.conn.execute("DELETE FROM items")


if __name__ == "__main__":
    unittest.main()
