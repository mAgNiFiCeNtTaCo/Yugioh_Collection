"""Backups: make, list, prune, the owner's folder, restore, and the zips a restore must refuse."""
import hashlib
import json
import sqlite3
import sys
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))
import io_helpers as h  # noqa: E402

from ygocol import backup, db, paths  # noqa: E402


def rows_of(conn, table):
    return [tuple(r) for r in conn.execute("SELECT * FROM %s ORDER BY 1" % table)]


def fake_zip(folder: Path, name: str, manifest=None, members=None, db_bytes=None) -> Path:
    """Build a zip by hand. manifest=None leaves it out; "auto" writes a correct one for db_bytes."""
    if db_bytes is None:
        tmp = folder / "tmp-fake.db"
        conn = sqlite3.connect(str(tmp))
        conn.execute("CREATE TABLE items (item_id INTEGER)")
        conn.commit()
        conn.close()
        db_bytes = tmp.read_bytes()
        tmp.unlink()
    path = folder / name
    with zipfile.ZipFile(path, "w") as z:
        if manifest == "auto":
            manifest = {"app": paths.APP_NAME, "format": 1, "schema_version": db.SCHEMA_VERSION,
                        "created_at": "2026-12-01T00:00:00Z", "reason": "manual", "counts": {"rows": 0, "cards": 0},
                        "db_sha256": hashlib.sha256(db_bytes).hexdigest()}
        if manifest is not None:
            z.writestr("manifest.json", json.dumps(manifest))
        z.writestr("collection.db", db_bytes)
        for member, data in (members or {}).items():
            z.writestr(member, data)
    return path


class BackupCase(h.IoCase):
    def setUp(self):
        super().setUp()
        with db.tx(self.conn):
            self.a = h.add_row(self.conn, 2, value=12550, quantity=2, paid_total_cents=10000, photo="one.jpg")
            self.b = h.add_row(self.conn, 6, value=None, quantity=1)
            self.conn.execute("INSERT INTO change_log (at, item_id, action, summary) VALUES (?, ?, 'add', 'x')",
                              (h.NOW, self.a))
        (paths.photos_dir() / "one.jpg").write_bytes(b"\xff\xd8 first photo \xff\xd9")
        (paths.photos_dir() / "two.jpg").write_bytes(b"\xff\xd8 second photo \xff\xd9")
        (paths.data_dir() / "secrets.json").write_text('{"pin": "not a real one"}', encoding="utf-8")
        (paths.img_dir("small") / "1001.jpg").write_bytes(b"reference picture")

    def set_setting(self, key, value):
        self.conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET "
                          "value = excluded.value", (key, json.dumps(value)))


class TestCreate(BackupCase):
    def test_backup_holds_the_database_and_photos_only(self):
        made = backup.create("manual")
        path = Path(made["path"])
        self.assertEqual(path.parent, paths.backups_dir())
        self.assertRegex(made["name"], r"^ygocol-backup-\d{8}-\d{6}-manual\.zip$")
        with zipfile.ZipFile(path) as z:
            names = sorted(z.namelist())
            self.assertEqual(names, ["collection.db", "manifest.json", "photos/one.jpg", "photos/two.jpg"])
            manifest = json.loads(z.read("manifest.json"))
            data = z.read("collection.db")
            self.assertEqual(z.read("photos/one.jpg"), b"\xff\xd8 first photo \xff\xd9")
        self.assertEqual(manifest["app"], "Yugioh_Collection")
        self.assertEqual(manifest["schema_version"], db.SCHEMA_VERSION)
        self.assertEqual(manifest["counts"], {"rows": 2, "cards": 3, "sold_rows": 0, "lists": 5, "changes": 1,
                                              "photos": 2})
        self.assertEqual(manifest["db_sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(data[:16], b"SQLite format 3\x00")
        self.assertEqual(data[18:20], b"\x01\x01")               # a plain one-file database, not WAL
        self.assertIn("secrets.json", made["message"])            # says what is not inside
        self.assertIn("Reference pictures", made["message"])
        self.assertEqual(backup.validate(path)["counts"]["cards"], 3)
        leftovers = [p.name for p in paths.backups_dir().iterdir() if p.name != made["name"]]
        self.assertEqual(leftovers, [])                           # no work folder, no .part file

    def test_backup_sees_changes_still_in_the_wal(self):
        other = db.connect()                                      # a second open connection, like the live app
        try:
            with db.tx(other):
                h.add_row(other, 3, quantity=7)
            made = backup.create("manual")
        finally:
            other.close()
        self.assertEqual(made["counts"]["cards"], 10)

    def test_list_newest_first(self):
        first = backup.create("manual")
        second = backup.create("before-import")
        listed = backup.list_backups()
        self.assertEqual([b["name"] for b in listed], [second["name"], first["name"]])
        self.assertEqual(listed[0]["reason"], "before-import")
        self.assertTrue(listed[0]["can_restore"])
        (paths.backups_dir() / "holiday-photos.zip").write_bytes(b"not ours")
        self.assertEqual(len(backup.list_backups()), 2)

    def test_auto_backup_only_when_the_newest_is_older_than_a_day(self):
        now = datetime.now(timezone.utc)
        first = backup.auto_if_due(now)
        self.assertEqual(first["reason"], "auto")                 # none yet: make one
        self.assertIsNone(backup.auto_if_due(now + timedelta(hours=23)))
        again = backup.auto_if_due(now + timedelta(hours=25))
        self.assertEqual(again["reason"], "auto")
        self.assertEqual(len(backup.list_backups()), 2)


class TestPrune(BackupCase):
    def touch(self, stamp, reason="auto"):
        return fake_zip(paths.backups_dir(), "ygocol-backup-%s-%s.zip" % (stamp, reason), "auto")

    def names(self):
        return sorted(p.name for p in paths.backups_dir().glob("*.zip"))

    def test_keeps_the_newest_n(self):
        for day in range(1, 8):
            self.touch("2026110%d-120000" % day)
        deleted = backup.prune(3)
        self.assertEqual(len(deleted), 4)
        self.assertEqual(self.names(), ["ygocol-backup-2026110%d-120000-auto.zip" % d for d in (5, 6, 7)])

    def test_never_deletes_the_last_one(self):
        self.touch("20261101-120000")
        self.assertEqual(backup.prune(0), [])
        self.assertEqual(backup.prune(-5), [])
        self.assertEqual(len(self.names()), 1)
        self.touch("20261102-120000")
        backup.prune(0)                                           # 0 is treated as 1
        self.assertEqual(self.names(), ["ygocol-backup-20261102-120000-auto.zip"])

    def test_leaves_other_files_and_safety_copies_alone(self):
        for day in range(1, 5):
            self.touch("2026110%d-120000" % day)
        self.touch("20261001-090000", "before-restore")
        other = paths.backups_dir() / "my-own-notes.zip"
        other.write_bytes(b"x")
        backup.prune(1)
        self.assertEqual(self.names(), ["my-own-notes.zip", "ygocol-backup-20261001-090000-before-restore.zip",
                                        "ygocol-backup-20261104-120000-auto.zip"])

    def test_create_prunes_by_the_setting(self):
        self.set_setting("backup_keep", 2)
        for day in range(1, 5):
            self.touch("2026110%d-120000" % day)
        made = backup.create("manual")
        self.assertEqual(len(made["pruned"]), 3)
        self.assertEqual(len(self.names()), 2)
        self.assertIn(made["name"], self.names())


class TestOwnerFolder(BackupCase):
    def test_copy_goes_to_the_chosen_folder(self):
        folder = Path(self.tmp) / "my usb stick"
        folder.mkdir()
        self.set_setting("backup_dir", str(folder))
        made = backup.create("manual")
        self.assertEqual(made["warnings"], [])
        self.assertEqual(Path(made["copied_to"]), folder / made["name"])
        self.assertEqual((folder / made["name"]).read_bytes(), Path(made["path"]).read_bytes())
        one_off = Path(self.tmp) / "one off"
        one_off.mkdir()
        made = backup.create("manual", dest=str(one_off))
        self.assertTrue((one_off / made["name"]).is_file())

    def test_a_folder_that_is_not_there_is_a_warning_not_a_crash(self):
        gone = str(Path(self.tmp) / "unplugged drive" / "backups")
        self.set_setting("backup_dir", gone)
        made = backup.create("manual")
        self.assertTrue(Path(made["path"]).is_file())             # the app's own copy was still made
        self.assertIsNone(made["copied_to"])
        self.assertEqual(len(made["warnings"]), 1)
        self.assertIn("is not there", made["warnings"][0])
        state = backup.status()
        self.assertFalse(state["backup_dir_ok"])
        self.assertIn("is not there", state["backup_dir_message"])
        made = backup.create("manual", dest="relative/folder")
        self.assertIn("full path", made["warnings"][0])


class TestRestore(BackupCase):
    def test_backup_change_restore_brings_back_rows_and_photos(self):
        tables = ("items", "item_current", "change_log", "lists", "printings", "cards")
        before = {t: rows_of(self.conn, t) for t in tables}
        made = backup.create("manual")

        with db.tx(self.conn):                                    # now change things
            self.conn.execute("UPDATE items SET quantity = 99, notes = 'changed' WHERE item_id = ?", (self.a,))
            self.conn.execute("DELETE FROM items WHERE item_id = ?", (self.b,))
            self.conn.execute("DELETE FROM item_current")
            h.add_row(self.conn, 3, quantity=5)
            self.conn.execute("INSERT INTO lists (name) VALUES ('Made later')")
        (paths.photos_dir() / "one.jpg").write_bytes(b"overwritten")
        (paths.photos_dir() / "two.jpg").unlink()
        (paths.photos_dir() / "later.jpg").write_bytes(b"taken after the backup")
        self.assertNotEqual(rows_of(self.conn, "items"), before["items"])

        other = db.connect()                                      # an idle second connection stays usable
        try:
            result = backup.restore(made["name"])
            self.assertEqual(other.execute("SELECT quantity FROM items WHERE item_id = ?", (self.a,)).fetchone()[0], 2)
        finally:
            other.close()
        for table in tables:
            self.assertEqual(rows_of(self.conn, table), before[table], table)
        self.assertEqual((paths.photos_dir() / "one.jpg").read_bytes(), b"\xff\xd8 first photo \xff\xd9")
        self.assertEqual((paths.photos_dir() / "two.jpg").read_bytes(), b"\xff\xd8 second photo \xff\xd9")
        self.assertTrue((paths.photos_dir() / "later.jpg").is_file())            # newer photos are left alone
        self.assertEqual(self.conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual(self.conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(self.conn.execute("PRAGMA user_version").fetchone()[0], db.SCHEMA_VERSION)

        self.assertEqual(result["restored"]["counts"]["cards"], 3)
        self.assertEqual(result["restored"]["photos"], 2)
        self.assertIn("3 cards in 2 rows", result["message"])
        self.assertIn("secrets.json", result["message"])
        # the safety copy holds the changed state, so the restore itself can be taken back
        safety = backup.find(result["safety_backup"])
        self.assertRegex(safety.name, r"before-restore\.zip$")
        self.assertEqual(backup.validate(safety)["counts"]["cards"], 99 + 5)
        with zipfile.ZipFile(safety) as z:
            self.assertEqual(z.read("photos/one.jpg"), b"overwritten")
        # secrets and reference pictures were never touched
        self.assertTrue((paths.data_dir() / "secrets.json").is_file())
        self.assertTrue((paths.img_dir("small") / "1001.jpg").is_file())

        backup.restore(result["safety_backup"])                   # and back again
        self.assertEqual(self.conn.execute("SELECT quantity FROM items WHERE item_id = ?", (self.a,)).fetchone()[0], 99)

    def refused(self, name, words):
        before = rows_of(self.conn, "items")
        count = len(list(paths.backups_dir().glob("*.zip")))
        with self.assertRaises(backup.BackupError) as caught:
            backup.restore(name)
        self.assertIn(words, str(caught.exception))
        self.assertEqual(rows_of(self.conn, "items"), before)                    # nothing changed ...
        self.assertEqual(len(list(paths.backups_dir().glob("*.zip"))), count)    # ... not even a safety copy

    def test_refuses_a_foreign_zip(self):
        folder = paths.backups_dir()
        name = "ygocol-backup-20261101-120000-manual.zip"
        fake_zip(folder, name, manifest=None)                                     # no manifest at all
        self.refused(name, "not a backup made by this app")
        fake_zip(folder, name, manifest={"app": "SomeOtherApp", "format": 1, "schema_version": 1, "counts": {}})
        self.refused(name, "not a backup made by this app")
        fake_zip(folder, name, "auto", members={"readme.txt": b"hi"})             # an extra file
        self.refused(name, "not a backup made by this app")
        (folder / name).write_bytes(b"this is not a zip at all")
        self.refused(name, "not a backup made by this app")
        good = json.loads(json.dumps({"app": paths.APP_NAME, "format": 1, "schema_version": 1, "counts": {},
                                      "db_sha256": "0" * 64}))
        fake_zip(folder, name, manifest=good)                                     # checksum does not match
        self.refused(name, "damaged")

    def test_refuses_path_tricks(self):
        folder = paths.backups_dir()
        name = "ygocol-backup-20261101-120000-manual.zip"
        outside = Path(self.tmp) / "evil.txt"
        for member in ("../evil.txt", "photos/../../evil.txt", "/evil.txt", "C:/evil.txt", "photos\\..\\evil.txt",
                       "photos/sub/evil.jpg", "photos/.hidden"):
            fake_zip(folder, name, "auto", members={member: b"gotcha"})
            with self.assertRaises(backup.BackupError, msg=member):
                backup.restore(name)
            self.assertFalse(outside.exists(), member)
        fake_zip(folder, name, "auto", members={"../evil.txt": b"gotcha"})
        self.refused(name, "point outside the backup")
        for bad in ("../" + name, "C:\\x\\" + name, "notes.zip", "", None, 7):   # the name is never a path
            with self.assertRaises(backup.BackupError):
                backup.restore(bad)
        (folder / name).unlink()
        with self.assertRaises(backup.BackupError) as caught:
            backup.restore(name)
        self.assertEqual(caught.exception.status, 404)

    def test_refuses_a_newer_schema(self):
        made = backup.create("manual")
        newer = "ygocol-backup-20270101-120000-manual.zip"
        with zipfile.ZipFile(made["path"]) as old, zipfile.ZipFile(paths.backups_dir() / newer, "w") as new:
            manifest = json.loads(old.read("manifest.json"))
            manifest["schema_version"] = db.SCHEMA_VERSION + 1
            new.writestr("manifest.json", json.dumps(manifest))
            new.writestr("collection.db", old.read("collection.db"))
        self.refused(newer, "newer version of the app")
        self.assertFalse([b for b in backup.list_backups() if b["name"] == newer][0]["can_restore"])
        backup.restore(made["name"])                                             # the same data, honest version

    def test_restore_from_the_owners_folder(self):
        folder = Path(self.tmp) / "usb"
        folder.mkdir()
        self.set_setting("backup_dir", str(folder))
        made = backup.create("manual")
        Path(made["path"]).unlink()                                              # only the copy on the stick is left
        self.assertEqual([b["where"] for b in backup.list_backups()], ["folder"])
        with db.tx(self.conn):
            self.conn.execute("UPDATE items SET quantity = 50")
        backup.restore(made["name"])
        self.assertEqual(self.conn.execute("SELECT SUM(quantity) FROM items").fetchone()[0], 3)


if __name__ == "__main__":
    unittest.main()
