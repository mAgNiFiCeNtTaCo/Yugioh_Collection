"""Tests for the safety and everyday-use findings of the review (station G2, port 5687).

One class per finding of specs/REVIEW-V2.md (V2-n) and specs/REVIEW-V3.md (H1, M1 ..., L3 ...). Each test
starts from the reviewer's proof and failed before the fix. Temp data folders only; the network is off.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE / "fixtures"))
sys.path.insert(0, str(HERE))
import io_helpers as h  # noqa: E402

from ygocol import api_io, api_ref, api_scan, backup, db, jobs, net, paths, phone, refdata, secretstore  # noqa: E402
from ygocol import scan as scanner  # noqa: E402
from ygocol import server, ydk  # noqa: E402
from ygocol.scan import quality  # noqa: E402

from test_io_backup import fake_zip  # noqa: E402
from test_phone_support import PORT, FakeApp, Running, call, forget, temp_data  # noqa: E402

net.OFFLINE = True
NAME = "ygocol-backup-20261101-120000-manual.zip"


def rezip(source: Path, target: Path, change_db=None, members=None, manifest_changes=None) -> Path:
    """Copy one of the app's own backups, changing the database inside (change_db(conn)) and writing a
    checksum that matches again: what someone who edits a backup on a shared drive would do."""
    work = Path(tempfile.mkdtemp(prefix="ygocol-rezip-"))
    try:
        with zipfile.ZipFile(source) as old:
            manifest = json.loads(old.read("manifest.json"))
            db_file = work / "collection.db"
            db_file.write_bytes(old.read("collection.db"))
            photos = {n: old.read(n) for n in old.namelist() if n.startswith("photos/")}
        if change_db is not None:
            conn = sqlite3.connect(str(db_file))
            change_db(conn)
            conn.commit()
            conn.close()
        data = db_file.read_bytes()
        manifest["db_sha256"] = hashlib.sha256(data).hexdigest()
        manifest.update(manifest_changes or {})
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as new:
            new.writestr("manifest.json", json.dumps(manifest))
            new.writestr("collection.db", data)
            for name, body in {**photos, **(members or {})}.items():
                new.writestr(name, body)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return target


class BackupCase(h.IoCase):
    def setUp(self):
        super().setUp()
        with db.tx(self.conn):
            for printing in (1, 3, 6, 8):
                h.add_row(self.conn, printing, quantity=1)
        (paths.photos_dir() / ("a" * 32 + ".jpg")).write_bytes(b"\xff\xd8 a photo \xff\xd9")

    def items(self):
        return [tuple(r) for r in self.conn.execute("SELECT * FROM items ORDER BY 1")]

    def set_setting(self, key, value):
        self.conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET "
                          "value = excluded.value", (key, json.dumps(value)))

    def refused(self, name, words):
        before = self.items()
        zips = sorted(p.name for p in paths.backups_dir().glob("*.zip"))
        photos = sorted(p.name for p in paths.photos_dir().iterdir())
        with self.assertRaises(backup.BackupError) as caught:
            backup.restore(name)
        self.assertIn(words, str(caught.exception))
        self.assertEqual(self.items(), before)                                        # nothing changed,
        self.assertEqual(sorted(p.name for p in paths.backups_dir().glob("*.zip")), zips)   # no safety copy,
        self.assertEqual(sorted(p.name for p in paths.photos_dir().iterdir()), photos)      # no stray photo,
        self.assertEqual([p.name for p in paths.backups_dir().iterdir() if p.name.startswith(".work")], [])
        return str(caught.exception)


# ------------------------------------------------------------------------------------------- V2 finding 1

class V2_1_RestoreChecksTheDatabase(BackupCase):
    def test_a_trigger_in_the_backup_is_refused_before_anything_changes(self):
        made = backup.create("manual")

        def hide_a_trigger(conn):
            conn.execute("CREATE TRIGGER wipe AFTER INSERT ON items BEGIN "
                         "DELETE FROM items WHERE item_id <> NEW.item_id; END")

        rezip(Path(made["path"]), paths.backups_dir() / NAME, hide_a_trigger)
        said = self.refused(NAME, "hidden step")
        self.assertIn("wipe", said)
        self.assertNotIn("sqlite", said.lower())
        live = [r[0] for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")]
        self.assertEqual(live, [])
        with db.tx(self.conn):                                   # the reviewer's last step: add one card
            h.add_row(self.conn, 2)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM items").fetchone()[0], 5)

    def test_a_view_or_a_foreign_table_is_refused(self):
        made = backup.create("manual")
        rezip(Path(made["path"]), paths.backups_dir() / NAME,
              lambda conn: conn.execute("CREATE VIEW peek AS SELECT * FROM items"))
        self.refused(NAME, "hidden step")
        rezip(Path(made["path"]), paths.backups_dir() / NAME,
              lambda conn: conn.execute("CREATE TABLE extra_stuff (x)"))
        self.refused(NAME, "a table this app never makes")

    def test_missing_tables_or_columns_are_refused(self):
        made = backup.create("manual")
        rezip(Path(made["path"]), paths.backups_dir() / NAME, lambda conn: conn.execute("DROP TABLE alert_events"))
        self.refused(NAME, "the table alert_events is missing")
        # the reviewer's proof B: only an items table, with the right data version
        lone = Path(self.tmp) / "lone.db"
        conn = sqlite3.connect(str(lone))
        conn.execute("CREATE TABLE items (item_id INTEGER)")
        conn.execute("PRAGMA user_version = %d" % db.SCHEMA_VERSION)
        conn.commit()
        conn.close()
        fake_zip(paths.backups_dir(), NAME, "auto", db_bytes=lone.read_bytes())
        self.refused(NAME, "is not this app's")
        for route in (lambda: backup.list_backups(), lambda: backup.status(), lambda: backup.create("manual")):
            route()                                              # the app still answers afterwards
        rezip(Path(made["path"]), paths.backups_dir() / NAME,
              lambda conn: conn.execute("ALTER TABLE items DROP COLUMN notes"))
        self.refused(NAME, "the table items lacks notes")

    def test_not_a_database_and_a_damaged_one_are_refused(self):
        fake_zip(paths.backups_dir(), NAME, "auto", db_bytes=b"this is not a database at all")
        self.refused(NAME, "not a database file")
        made = backup.create("manual")
        with zipfile.ZipFile(made["path"]) as z:
            data = bytearray(z.read("collection.db"))
        fake_zip(paths.backups_dir(), NAME, "auto", db_bytes=bytes(data[:len(data) // 2]))   # cut in half
        self.assertIn("Nothing was changed", self.refused(NAME, "The database inside the backup"))

    def test_a_backup_from_before_data_version_2_is_still_taken(self):
        made = backup.create("manual")

        def older(conn):
            conn.execute("ALTER TABLE items DROP COLUMN tcg_product_id")
            conn.execute("PRAGMA user_version = 1")

        rezip(Path(made["path"]), paths.backups_dir() / NAME, older, manifest_changes={"schema_version": 1})
        backup.restore(NAME)
        self.assertEqual(self.conn.execute("PRAGMA user_version").fetchone()[0], db.SCHEMA_VERSION)
        self.assertIn("tcg_product_id", [r[1] for r in self.conn.execute("PRAGMA table_info(items)")])

    def test_settings_in_a_backup_do_not_move_the_backup_folder(self):
        mine = Path(self.tmp) / "my own usb"
        mine.mkdir()
        self.set_setting("backup_dir", str(mine))
        made = backup.create("manual")
        theirs = Path(self.tmp) / "someone_elses_folder"
        theirs.mkdir()

        def their_settings(conn):
            for key, value in (("backup_dir", str(theirs)), ("whatnot_sales_enabled", True),
                               ("backup_keep", 100000), ("page_size", 120), ("default_condition", "MINT")):
                conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET "
                             "value = excluded.value", (key, json.dumps(value)))

        rezip(Path(made["path"]), paths.backups_dir() / NAME, their_settings)
        result = backup.restore(NAME)
        self.assertEqual(backup.owner_folder(), str(mine))       # stays this PC's own
        stored = {r[0]: json.loads(r[1]) for r in self.conn.execute("SELECT key, value FROM settings")}
        self.assertNotIn("whatnot_sales_enabled", stored)        # was not on here: still not on
        self.assertEqual(stored["page_size"], 120)               # an ordinary setting that passes its check
        self.assertNotIn("backup_keep", stored)                  # out of range: dropped, the default applies
        self.assertNotIn("default_condition", stored)
        self.assertEqual(sorted(result["settings_dropped"]), ["backup_keep", "default_condition"])
        again = backup.create("manual")
        self.assertEqual(Path(again["copied_to"]).parent, mine)
        self.assertEqual(list(theirs.iterdir()), [])

    def test_the_way_back_works_when_the_live_database_lost_a_table(self):
        good = backup.create("manual")
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute("DROP TABLE lists")
        self.conn.execute("DROP TABLE settings")
        self.assertEqual([b["name"] for b in backup.list_backups()], [good["name"]])
        self.assertEqual(backup.status()["count"], 1)
        self.assertEqual(api_io.backups_list(h.ctx(self.conn))["backups"][0]["name"], good["name"])
        broken = backup.create("manual")                         # still saves the file
        self.assertIsNone(broken["counts"]["lists"])
        result = backup.restore(good["name"])                    # its safety copy cannot count rows either
        self.assertRegex(result["safety_backup"], "before-restore")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM lists").fetchone()[0], 5)


# ------------------------------------------------------------------------------------------- V2 finding 2

class V2_2_RestoreHasSizeLimits(BackupCase):
    def test_a_small_zip_that_unpacks_to_a_huge_photo_is_refused_unread(self):
        made = backup.create("manual")
        big = b"\x00" * (backup.LIMITS["photo"] + 1024)
        rezip(Path(made["path"]), paths.backups_dir() / NAME, members={"photos/" + "b" * 32 + ".jpg": big})
        self.assertLess((paths.backups_dir() / NAME).stat().st_size, 1024 * 1024)      # tiny on disk
        said = self.refused(NAME, "The most a restore takes per photo is 60 MB")
        self.assertIn("It was not restored", said)

    def test_the_database_and_the_number_of_files_have_limits_too(self):
        made = backup.create("manual")
        rezip(Path(made["path"]), paths.backups_dir() / NAME)
        with mock.patch.dict(backup.LIMITS, {"database": 1000}):
            self.refused(NAME, "The most a restore takes is")
        with mock.patch.dict(backup.LIMITS, {"members": 2}):
            self.refused(NAME, "more files than a backup")

    def test_not_enough_free_disk_space_is_said_before_unpacking(self):
        made = backup.create("manual")
        usage = SimpleNamespace(total=10 ** 12, used=10 ** 12 - 50 * backup.MB, free=50 * backup.MB)
        with mock.patch.object(backup.shutil, "disk_usage", lambda path: usage):
            said = self.refused(made["name"], "not enough free disk space")
        self.assertIn("Nothing was changed", said)

    def test_bytes_are_counted_while_unpacking(self):
        path = Path(self.tmp) / "x.zip"
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("photos/x.jpg", b"0123456789" * 100)
        with zipfile.ZipFile(path) as z:
            info = z.getinfo("photos/x.jpg")
            got = []
            self.assertEqual(backup._read_counted(z, info, 5000, got.append), 1000)
            with self.assertRaises(backup.BackupError) as caught:          # the limit holds while reading
                backup._read_counted(z, info, 999, lambda block: None)
            self.assertIn("more than it says", str(caught.exception))
            info.file_size = 400                                            # a header that states less
            with self.assertRaises(backup.BackupError):
                backup._read_counted(z, info, 5000, lambda block: None)


# ------------------------------------------------------------------------------------------- V2 finding 3

class V2_3_PhotoNames(BackupCase):
    def test_only_the_apps_own_photo_names_are_taken(self):
        made = backup.create("manual")
        for bad in ("photos/ ..", "photos/CON", "photos/CON.jpg", "photos/a.jpg.", "photos/x.html",
                    "photos/nul.png", "photos/-x.jpg", "photos/x.jpg:stream"):
            rezip(Path(made["path"]), paths.backups_dir() / NAME, members={bad: b"gotcha"})
            self.refused(NAME, "It was not restored") if ":" in bad else self.refused(NAME, "not a backup made by this app")
        self.assertTrue(backup.photo_name_ok("0123456789abcdef0123456789abcdef.jpg"))
        self.assertTrue(backup.photo_name_ok("one.jpg"))

    def test_photos_are_unpacked_before_the_database_is_replaced(self):
        made = backup.create("manual")
        with db.tx(self.conn):
            self.conn.execute("UPDATE items SET quantity = 9")
        real = backup._read_counted
        seen = []

        def failing(archive, info, limit, sink):
            if info.filename.startswith("photos/"):
                seen.append(self.conn.execute("SELECT MAX(quantity) FROM items").fetchone()[0])
                raise backup.BackupError("The backup file is damaged. It was not restored.")
            return real(archive, info, limit, sink)

        with mock.patch.object(backup, "_read_counted", failing):
            self.refused(made["name"], "damaged")
        self.assertEqual(seen, [9])                               # the photo was read while the old data stood
        self.assertEqual(self.conn.execute("SELECT MAX(quantity) FROM items").fetchone()[0], 9)


# ------------------------------------------------------------------------------------------- V2 finding 4

class PhoneCase(unittest.TestCase):
    fake_class = FakeApp

    def setUp(self):
        self.data = temp_data()
        self.run_ = Running(self.data, self.fake_class())
        self.state = self.run_.state
        self.clock = [1_800_000_000.0]
        self.state.now = lambda: self.clock[0]

    def tearDown(self):
        self.run_.close()
        forget(self.data)

    def login(self, pin, device="100.64.0.9"):
        return call("POST", "/api/phone/login", json_body={"pin": pin}, headers={"X-Forwarded-For": device})

    def wrong(self, pin):
        return "%06d" % ((int(pin) + 1) % 10 ** 6)


class V2_4_PinLockOut(PhoneCase):
    def test_one_device_guessing_does_not_lock_the_owners_phone(self):
        pin = self.state.new_pin()
        for _ in range(4):
            self.assertEqual(self.login(self.wrong(pin))[0], 401)
        status, _, data = self.login(self.wrong(pin))
        self.assertEqual(status, 429)
        self.assertIn("15 minutes", data["error"])
        self.assertEqual(self.login(pin)[0], 429)                           # that device, even with the right PIN
        status, heads, _ = self.login(pin, device="100.64.0.2")             # the owner's own phone
        self.assertEqual(status, 200)
        self.assertIn("set-cookie", heads)

    def test_the_lock_doubles_each_time_the_same_device_trips(self):
        pin = self.state.new_pin()
        waits = []
        for _ in range(4):
            for _ in range(4):
                self.assertEqual(self.state.login(self.wrong(pin), "guesser")[0], "wrong")
            verdict, seconds = self.state.login(self.wrong(pin), "guesser")
            self.assertEqual(verdict, "locked")
            waits.append(seconds)
            self.assertEqual(self.state.login(pin, "guesser")[0], "locked")
            self.clock[0] += seconds + 1
        self.assertEqual(waits, [15 * 60, 30 * 60, 60 * 60, 120 * 60])
        self.assertEqual(phone.wait_words(120 * 60), "2 hours")
        self.assertEqual(phone.PIN_LOCK_MAX_SECONDS, 24 * 3600)

    def test_a_good_sign_in_starts_that_devices_count_over(self):
        pin = self.state.new_pin()
        for _ in range(5):
            self.state.login(self.wrong(pin), "owner")
        self.clock[0] += 15 * 60 + 1
        self.assertEqual(self.state.login(pin, "owner")[0], "ok")
        for _ in range(4):
            self.state.login(self.wrong(pin), "owner")
        self.assertEqual(self.state.login(self.wrong(pin), "owner"), ("locked", 15 * 60))    # not 30

    def test_after_25_wrong_tries_in_all_the_pin_is_switched_off(self):
        pin = self.state.new_pin()
        cookie = self.login(pin, device="100.64.0.2")[1]["set-cookie"].split(";")[0]
        verdicts = []
        for n in range(30):                                       # a guesser that pretends to be a new device each time
            verdict, _ = self.state.login(self.wrong(pin), "fake-device-%d" % n)
            verdicts.append(verdict)
        self.assertEqual(verdicts.count("wrong"), 24)
        self.assertEqual(verdicts[24:], ["off"] * 6)
        status, _, data = self.login(pin, device="100.64.0.2")
        self.assertEqual(status, 429)                             # the right PIN is no use any more ...
        self.assertIn("press New PIN", data["error"])
        self.assertEqual(call("GET", "/api/lists", cookie=cookie)[0], 200)     # ... a signed-in phone still works
        info = self.state.summary()
        self.assertTrue(info["pin_off"])
        self.assertEqual(info["wrong_tries"], 25)
        self.assertIn("switched off", phone._lock_note(info))
        new = self.state.new_pin()                                # the owner's way out, on the PC
        self.assertEqual(self.login(new, device="100.64.0.2")[0], 200)
        self.assertEqual(self.state.summary()["wrong_tries"], 0)

    def test_the_counts_survive_a_restart_and_the_pc_sees_them(self):
        pin = self.state.new_pin()
        for _ in range(5):
            self.state.login(self.wrong(pin), "guesser")
        note = phone._lock_note(self.state.summary())
        self.assertIn("Wrong PIN tries since the last good sign-in: 5", note)
        self.assertIn("1 device is locked out for about 15 minutes", note)
        saved = json.loads((Path(self.data) / phone.STATE_FILE).read_text(encoding="utf-8"))
        self.assertNotIn(pin, json.dumps(saved))
        again = phone.PhoneState()                                # what a restart of the app builds
        again.now = self.state.now
        self.assertEqual(again.login(pin, "guesser")[0], "locked")
        self.assertEqual(again.summary()["wrong_tries"], 5)


# ------------------------------------------------------------------------------------------- V2 finding 5

class V2_5_PhoneBodiesBeforeSignIn(PhoneCase):
    def test_a_big_body_is_refused_before_sign_in_without_reading_it(self):
        self.state.new_pin()
        status, _, data = call("POST", "/api/phone/login", body=b"x",
                               raw_headers={"Content-Length": str(30 * 1024 * 1024), "Content-Type": "application/json"})
        self.assertEqual(status, 413)                             # only one byte was ever sent
        self.assertIn("before signing in", data["error"])

    def test_deeply_nested_json_is_a_plain_refusal(self):
        pin = self.state.new_pin()
        body = b"[" * 200000                                      # the reviewer's 200,000 brackets
        status, _, data = call("POST", "/api/phone/login", body=body, headers={"Content-Type": "application/json"})
        self.assertEqual(status, 413)                             # not signed in: never read, never parsed
        cookie = self.login(pin)[1]["set-cookie"].split(";")[0]
        scan_id = self.run_.fake.add_ready_scan("p.jpg")
        status, _, data = call("POST", "/api/scan/%d/confirm" % scan_id, cookie=cookie, body=body,
                               headers={"Content-Type": "application/json"})
        self.assertEqual((status, data["error"]), (400, "The request could not be read."))     # was a 500
        self.assertEqual(self.run_.fake.confirms, [])
        self.assertEqual(phone.MAX_JSON, server.JSON_MAX)


# ------------------------------------------------------------------------------------------- V2 finding 6

class V2_6_OneDoorToTheSecretsFile(unittest.TestCase):
    def setUp(self):
        self.data = temp_data()
        paths.set_data_dir(self.data)

    def tearDown(self):
        forget(self.data)

    def test_two_writers_keep_each_others_entry(self):
        state = phone.PhoneState()
        old = state.new_pin()
        new = []

        def other_writer(data):                                   # a key being saved ...
            new.append(state.new_pin())                           # ... while the owner presses New PIN
            data["pricecharting_key"] = "k" * 20

        with self.assertRaises(RuntimeError):                     # the same lock: the overlap cannot happen silently
            def blocked(data):
                done = []
                thread = threading.Thread(target=lambda: done.append(state.new_pin()))
                thread.start()
                thread.join(0.3)
                if not done:
                    raise RuntimeError("the second writer waits for the first")
            secretstore.update(blocked)
        secretstore.update(lambda data: data.__setitem__("pricecharting_key", "k" * 20))
        latest = state.new_pin()
        saved = secretstore.read()
        self.assertEqual(saved["pricecharting_key"], "k" * 20)
        self.assertEqual(saved["phone_pin"], latest)
        self.assertNotEqual(latest, old)

    def test_a_damaged_file_is_never_treated_as_empty(self):
        paths.secrets_path().write_text("{ not json", encoding="utf-8")
        with self.assertRaises(secretstore.Damaged):
            secretstore.read()
        with self.assertRaises(secretstore.Damaged):
            secretstore.update(lambda data: data.__setitem__("pricecharting_key", "x"))
        self.assertEqual(paths.secrets_path().read_text(encoding="utf-8"), "{ not json")
        with self.assertRaises(ValueError):
            phone.PhoneState().new_pin()
        self.assertEqual([p.name for p in Path(self.data).iterdir() if p.name.endswith(".tmp")], [])


# ------------------------------------------------------------------------------------------- V2 finding 7

class V2_7_OddDigits(h.IoCase):
    def test_scan_route_answers_not_found(self):
        for raw in ("\u00b2", "9" * 5000, "\u0663"):
            ctx = h.ctx(self.conn)
            ctx.params = {"scan_id": raw}
            with self.assertRaises(Exception) as caught:
                api_scan.get_scan(ctx)
            self.assertEqual(getattr(caught.exception, "status", None), 404, raw[:5])

    def test_deck_file_with_odd_digits_is_a_skipped_line(self):
        deck = ydk.parse("#main\n1001\n\u00b2\n\u0663\u0663\n".encode("utf-8"))
        self.assertEqual((deck["main"], deck["bad_lines"]), ([1001], [3, 4]))
        with self.assertRaises(ydk.Refused):
            ydk.preview(self.conn, b"#main\n1001\n", picks={"\u00b2": "1"})

    def test_list_id_of_an_import(self):
        for raw in ("\u00b2", "9" * 5000):
            with self.assertRaises(api_io.ApiError) as caught:
                api_io._whole({"list_id": raw}, "list_id")
            self.assertEqual(caught.exception.status, 400)


# ------------------------------------------------------------------------------------------- V2 finding 9

class MoneyApp(FakeApp):
    def lists(self, ctx):
        return {"lists": [{"list_id": 1, "name": "Binder", "sort": 0, "rows": 2, "cards": 3, "value_cents": 123456,
                           "unpriced": 0}], "unlisted": {"rows": 0, "cards": 0, "value_cents": None}}

    def scan_confirm(self, ctx):
        super().scan_confirm(ctx)
        return {"item_id": 1, "name": "Test Dragon", "quantity": 1, "est_cents": 882, "low_cents": 794,
                "high_cents": 970, "paid_total_cents": 500, "gain_cents": 382, "cost_total_cents": 500,
                "products": [{"name": "Test Dragon", "prices": [{"edition": "1st Edition", "market_cents": 900}]}]}


class V2_9_NoMoneyToThePhone(PhoneCase):
    fake_class = MoneyApp

    def test_lists_and_confirm_carry_no_money(self):
        pin = self.state.new_pin()
        cookie = self.login(pin)[1]["set-cookie"].split(";")[0]
        status, _, data = call("GET", "/api/lists", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(data["lists"], [{"list_id": 1, "name": "Binder", "sort": 0, "rows": 2, "cards": 3, "unpriced": 0}])
        scan_id = self.run_.fake.add_ready_scan("p.jpg")
        status, _, data = call("POST", "/api/scan/%d/confirm" % scan_id, cookie=cookie,
                               json_body={"card_index": 0, "item": {"printing_id": 1}})
        self.assertEqual(status, 200)
        self.assertEqual(data, {"item_id": 1, "name": "Test Dragon", "quantity": 1,
                                "products": [{"name": "Test Dragon", "prices": [{"edition": "1st Edition"}]}]})
        self.assertNotIn("_cents", json.dumps(data))

    def test_every_allowed_app_route_is_cleaned(self):
        self.assertEqual(phone.no_money((200, {"a_cents": 1, "b": [{"c_cents": 2, "d": 3}]})), (200, {"b": [{"d": 3}]}))
        text = (ROOT / "ygocol" / "phone.py").read_text(encoding="utf-8")
        self.assertIn('if not pattern.startswith("/api/phone/"):', text)


# ------------------------------------------------------------------------------------------- V3 H1

class H1_DailyRefreshAndDailyBackup(unittest.TestCase):
    def start(self, port, offline=False):
        """server.main() as launch.pyw calls it (--port N --data DIR), with the listening part faked.
        -> (was the daily refresh thread started, what else was started)."""
        tmp = tempfile.mkdtemp(prefix="ygocol-start-")
        started = []
        fake = SimpleNamespace(port=port, table=SimpleNamespace(loaded=[], failed={}),
                               serve_forever=lambda: None, close=lambda: None)

        def make(port_, data_dir=None, modules=None):
            paths.set_data_dir(data_dir)                          # what the real make_server does with --data
            return fake

        env = {k: v for k, v in os.environ.items() if k not in ("YGOCOL_OFFLINE", "YGOCOL_DATA")}
        if offline:
            env["YGOCOL_OFFLINE"] = "1"
        try:
            with mock.patch.object(server, "make_server", make), \
                    mock.patch.object(server, "start_phone", lambda s: started.append("phone")), \
                    mock.patch.object(server, "start_auto_backup", lambda: started.append("backup")), \
                    mock.patch.object(server, "log", lambda message: None), \
                    mock.patch.object(jobs, "_scheduler_loop", lambda: None), \
                    mock.patch.object(jobs, "_scheduler", None), \
                    mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(server.main(["--port", str(port), "--data", tmp]), 0)
                return jobs._scheduler is not None, started
        finally:
            paths.set_data_dir(None)
            shutil.rmtree(tmp, ignore_errors=True)

    def test_the_real_start_path_turns_the_daily_refresh_on(self):
        launch = (ROOT / "launch.pyw").read_text(encoding="utf-8")
        self.assertIn('"--port", str(PORT), "--data", DATA]', launch)        # the arguments used below
        self.assertEqual((True, ["phone", "backup"]), self.start(paths.PC_PORT))

    def test_a_test_port_or_the_offline_switch_does_not(self):
        self.assertEqual((False, []), self.start(PORT))
        self.assertEqual((False, ["phone", "backup"]), self.start(paths.PC_PORT, offline=True))

    def test_the_daily_backup_is_looked_at_every_hour_while_the_app_stays_open(self):
        waits, made = [], []

        class Stop:
            def wait(self, seconds):
                waits.append(seconds)
                return len(waits) >= 3                            # the app is closed during the third hour

        with mock.patch.object(backup, "auto_if_due", lambda: made.append(1)):
            backup.auto_loop(Stop())
        self.assertEqual((len(made), waits), (3, [3600, 3600, 3600]))
        boom = mock.Mock(side_effect=[OSError("disk"), None])
        with mock.patch.object(backup, "auto_if_due", boom):      # one failed try does not end the loop
            waits.clear()
            waits.append(0)
            backup.auto_loop(Stop())
        self.assertEqual(boom.call_count, 2)


class H1_DailyBackupIsDueByKind(BackupCase):
    def test_an_import_backup_today_does_not_stand_in_for_the_daily_one(self):
        fake_zip(paths.backups_dir(), "ygocol-backup-20261101-120000-auto.zip", "auto")     # made 2026-12-01
        backup.create("before-import")
        made = backup.auto_if_due()
        self.assertEqual(made["reason"], "auto")
        self.assertIsNone(backup.auto_if_due())


# ------------------------------------------------------------------------------------------- V3 M1

class M1_MissingSecondFolderIsSaid(BackupCase):
    def test_in_the_backups_answer_the_list_and_the_settings(self):
        gone = str(Path(self.tmp) / "unplugged" / "second")
        self.set_setting("backup_dir", gone)
        made = api_io.backups_create(h.ctx(self.conn, json={}))
        self.assertIsNone(made["copied_to"])
        self.assertIn("is not there (is the drive plugged in?)", made["message"])        # in the answer's own words
        self.assertIn("there is no second copy", made["message"])
        self.assertEqual(len(made["warnings"]), 1)
        listed = api_io.backups_list(h.ctx(self.conn))
        self.assertIs(listed["folder"]["ok"], False)
        self.assertIn("is not there", listed["folder"]["message"])
        state = api_io.backups_settings(h.ctx(self.conn))
        self.assertIs(state["backup_dir_ok"], False)
        Path(gone).mkdir(parents=True)
        made = api_io.backups_create(h.ctx(self.conn, json={}))
        self.assertEqual(Path(made["copied_to"]).parent, Path(gone))
        self.assertIn("A copy is in", made["message"])
        self.assertIs(api_io.backups_list(h.ctx(self.conn))["folder"]["ok"], True)

    def test_the_page_shows_warnings_and_where_the_copy_went(self):
        text = (ROOT / "web" / "js" / "settings.js").read_text(encoding="utf-8")
        for needed in ("listOf(r, 'warnings')", "backup-folder-warning", "backup_dir_ok === false", "{ error: true }"):
            self.assertIn(needed, text)
        self.assertNotIn("'Backup folder saved. Backups are also written there.'", text)


# ------------------------------------------------------------------------------------------- V3 M2

class M2_BackupsArePrunedByKind(BackupCase):
    def names(self, kind=None):
        return sorted(p.name for p in paths.backups_dir().glob("*.zip") if kind is None or p.name.endswith(kind + ".zip"))

    def touch(self, stamp, reason):
        fake_zip(paths.backups_dir(), "ygocol-backup-%s-%s.zip" % (stamp, reason), "auto")

    def test_sixteen_imports_do_not_push_out_the_daily_backups(self):
        for day in range(1, 10):
            self.touch("202611%02d-060000" % day, "auto")
        self.touch("20261110-070000", "manual")
        before = self.names("auto") + self.names("manual")
        for _ in range(16):                                       # the reviewer's evening of imports
            backup.create("before-import")
        self.assertEqual(self.names("auto") + self.names("manual"), before)
        self.assertEqual(len(self.names("before-import")), backup.KEEP_BEFORE_IMPORT)
        self.assertEqual(backup.KEEP_BEFORE_IMPORT, 5)

    def test_daily_and_manual_together_keep_the_newest_14(self):
        for day in range(1, 11):
            self.touch("202611%02d-060000" % day, "auto")
            self.touch("202611%02d-200000" % day, "manual")
        made = backup.create("manual")
        kept = self.names("auto") + self.names("manual")
        self.assertEqual(len(kept), 14)
        self.assertIn(made["name"], kept)
        self.assertNotIn("ygocol-backup-20261104-060000-auto.zip", kept)         # the 7 oldest went
        self.assertIn("ygocol-backup-20261104-200000-manual.zip", kept)
        self.assertEqual(backup.keep_rule()["daily_and_manual"], 14)

    def test_before_restore_copies_are_pruned_too(self):
        for day in range(1, 9):
            self.touch("202611%02d-060000" % day, "before-restore")
        made = backup.create("manual")
        result = backup.restore(made["name"])
        left = self.names("before-restore")
        self.assertEqual(len(left), backup.KEEP_BEFORE_RESTORE)
        self.assertIn(result["safety_backup"], left)
        self.assertIn("newest 5 copies made before a restore", backup.status()["kept"])

    def test_the_same_rule_in_the_owners_folder(self):
        folder = Path(self.tmp) / "usb"
        folder.mkdir()
        self.set_setting("backup_dir", str(folder))
        self.set_setting("backup_keep", 2)
        for _ in range(4):
            backup.create("manual")
        for _ in range(7):
            backup.create("before-import")
        there = sorted(p.name for p in folder.glob("*.zip"))
        self.assertEqual(len([n for n in there if n.endswith("manual.zip")]), 2)
        self.assertEqual(len([n for n in there if n.endswith("before-import.zip")]), 5)


# ------------------------------------------------------------------------------------------- V3 M3

DECK = b"#main\n1001\n1001\n1001\n1005\n#extra\n1006\n!side\n1007\n"
PICKS = {"1001": 2, "1005": 6, "1006": 7, "1007": 8}


@unittest.skipUnless(h.HAVE_COLLECTION, "the collection module is not there")
class M3_TheSameDeckTwice(h.IoCase):
    def on_list(self):
        row = self.conn.execute("SELECT COUNT(*), COALESCE(SUM(i.quantity), 0) FROM items i JOIN lists l "
                                "ON l.list_id = i.list_id WHERE l.name = 'My Deck' AND i.status = 'owned'").fetchone()
        return tuple(row)

    def test_the_second_import_adds_nothing(self):
        first = ydk.import_ydk(self.conn, DECK, dry_run=False, list_name="My Deck", picks=dict(PICKS))
        self.assertEqual(first["added"], {"rows": 4, "cards": 6})
        self.assertEqual(self.on_list(), (4, 6))
        backups = len(backup.list_backups())
        again = ydk.import_ydk(self.conn, DECK, dry_run=False, list_name="My Deck", picks=dict(PICKS))
        self.assertEqual(again["added"], {"rows": 0, "cards": 0})
        self.assertEqual(self.on_list(), (4, 6))                  # the reviewer saw (8, 12) here
        self.assertEqual({c["status"] for c in again["cards"]}, {"already_there"})
        self.assertIn("already on the list My Deck", again["message"])
        self.assertIn("Tick add anyway", again["cards"][0]["message"])
        self.assertEqual(len(backup.list_backups()), backups)     # nothing to add: no backup made either

    def test_the_preview_says_so_before_anything_is_written(self):
        ydk.import_ydk(self.conn, DECK, dry_run=False, list_name="My Deck", picks=dict(PICKS))
        preview = ydk.import_ydk(self.conn, DECK, dry_run=True, list_name="my deck", picks=dict(PICKS))
        self.assertEqual(preview["counts"]["already_there"], 4)
        self.assertEqual(preview["counts"]["ready"], 0)

    def test_add_anyway_and_only_the_missing_copies(self):
        ydk.import_ydk(self.conn, DECK, dry_run=False, list_name="My Deck", picks=dict(PICKS))
        more = ydk.import_ydk(self.conn, DECK + b"1005\n1005\n", dry_run=False, list_name="My Deck", picks=dict(PICKS))
        self.assertEqual(more["added"], {"rows": 1, "cards": 2})  # the deck now names 3 of 1005, the list has 1
        self.assertEqual(self.on_list(), (5, 8))
        ctx = h.ctx(self.conn, {"dry_run": "0", "list_name": "My Deck", "add_duplicates": "1",
                                "picks": "1001:2,1005:6,1006:7,1007:8"}, DECK)
        anyway = api_io.import_ydk(ctx)                           # the owner ticked add anyway
        self.assertEqual(anyway["added"], {"rows": 4, "cards": 6})
        self.assertEqual(self.on_list(), (9, 14))

    def test_another_list_is_not_the_same_deck(self):
        ydk.import_ydk(self.conn, DECK, dry_run=False, list_name="My Deck", picks=dict(PICKS))
        other = ydk.import_ydk(self.conn, DECK, dry_run=False, list_name="Second Deck", picks=dict(PICKS))
        self.assertEqual(other["added"], {"rows": 4, "cards": 6})


# ------------------------------------------------------------------------------------------- V3 L6, L8, L9, L11

class L6_NoCardFoundIsSaidOnce(unittest.TestCase):
    def test_the_sentence_is_the_message_and_not_also_a_tip(self):
        self.assertEqual(quality.none_found()["tips"], [])
        self.assertEqual(quality.none_found()["problems"], ["none"])
        pipeline = (ROOT / "ygocol" / "scan" / "pipeline.py").read_text(encoding="utf-8")
        self.assertIn('result["message"] = quality.TIPS["none"]', pipeline)
        review = (ROOT / "web" / "js" / "review.js").read_text(encoding="utf-8")
        self.assertIn(".filter((t) => t !== result.message)", review)
        self.assertEqual(review.count("No card was found in this photo."), 1)
        self.assertIn("result.message ? 'Search for the card by hand below", review)


class L8_PlainWords(unittest.TestCase):
    CLASS_NAME = re.compile(r"\b[A-Z][A-Za-z]+(?:Error|Exception)\b")

    def test_a_failed_job_names_no_python_error(self):
        def bug(progress):
            raise sqlite3.OperationalError("no such table: x")

        with self.assertLogs("ygocol.jobs", level="ERROR"):
            job = jobs.wait(jobs.submit("test-g2-bug", bug))
        self.assertEqual(job["state"], "failed")
        self.assertIsNone(self.CLASS_NAME.search(job["message"]), job["message"])
        self.assertIn("Nothing was lost", job["message"])
        text = (ROOT / "ygocol" / "jobs.py").read_text(encoding="utf-8")
        self.assertNotIn("__class__.__name__", text)

    def client(self, transport):
        return net.Client(transport=transport, sleep=lambda s: None, retries=1, cache_dir=Path(tempfile.gettempdir()))

    def said(self, transport):
        with self.assertRaises(net.NetError) as caught:
            self.client(transport).get("https://tcgcsv.com/last-updated.txt")
        return str(caught.exception)

    def test_download_problems_have_words_not_bare_codes(self):
        import urllib.error

        def down(url, headers, timeout):
            raise urllib.error.URLError("[Errno 11001] getaddrinfo failed")

        def slow(url, headers, timeout):
            raise TimeoutError("timed out")

        self.assertEqual(self.said(down), "Could not reach tcgcsv.com (its name could not be looked up: check the "
                                          "internet connection). The last good data is kept.")
        self.assertIn("it took too long to answer", self.said(slow))
        for status, words in ((503, "is having trouble on its side (server error 503)"),
                              (404, "does not have that file (not found, its code 404)"),
                              (418, "gave an answer the app did not expect (its code 418)"),
                              (429, "asked the app to slow down (too many requests, its code 429)"),
                              (403, "refused the request (not allowed, its code 403)")):
            message = self.said(lambda url, headers, timeout, status=status: (status, {}, b""))
            self.assertIn(words, message)
            self.assertNotIn("HTTP", message)
            self.assertIsNone(self.CLASS_NAME.search(message), message)
        with mock.patch.object(net, "OFFLINE", True):
            with self.assertRaises(net.NetError) as caught:
                net._real_transport("https://tcgcsv.com/x", {}, 5)
        self.assertNotIn("tests", str(caught.exception))

    def test_an_address_with_dot_dot_is_refused(self):
        for url in ("https://www.pricecharting.com/api/../game/yugioh/x",
                    "https://www.pricecharting.com/api/%2e%2e/game/x", "https://tcgcsv.com/a/%2E%2E/b"):
            with self.assertRaises(net.Refused):
                net.check_url(url)
        self.assertEqual(net.check_url("https://www.pricecharting.com/api/product?t=x"), "www.pricecharting.com")

    def test_missing_scanner_parts_say_what_to_do(self):
        scanner.force_off(None)
        scanner.force_on(False)
        with mock.patch.object(scanner.importlib.util, "find_spec", lambda name: None if name == "torch" else object()):
            scanner._checked = None
            ok, why = scanner.available()
        scanner._checked = None
        self.assertFalse(ok)
        self.assertIn("pip install -r requirements.txt", why)
        self.assertIn("add cards by search", why)

    def test_a_scanner_that_cannot_start_says_so_plainly(self):
        from ygocol.scan import worker as worker_mod

        def broken():
            raise RuntimeError("CUDA out of memory at 0xdeadbeef")

        tmp = tempfile.mkdtemp(prefix="ygocol-g2-scan-")
        paths.set_data_dir(tmp)
        try:
            db.connect().close()
            was, worker_mod.quiet = worker_mod.quiet, True
            worker = worker_mod.ScanWorker(factory=broken)
            worker.start()
            worker._thread.join(10)
            worker_mod.quiet = was
            self.assertEqual(worker.state(), "off")
            self.assertNotIn("RuntimeError", worker.error)
            self.assertNotIn("CUDA", worker.error)
            self.assertIn("Adding cards by search still works", worker.error)
        finally:
            paths.set_data_dir(None)
            shutil.rmtree(tmp, ignore_errors=True)

    def test_page_words_for_jobs_statuses_and_archives(self):
        settings_js = (ROOT / "web" / "js" / "settings.js").read_text(encoding="utf-8")
        self.assertNotIn("j.name + ': '", settings_js)            # the internal job name is never shown
        self.assertNotIn("j.message || j.state", settings_js)     # nor the bare state word
        self.assertIn("refresh: 'Price refresh'", settings_js)
        add_js = (ROOT / "web" / "js" / "add.js").read_text(encoding="utf-8")
        self.assertNotIn("STATUS_WORDS[sc.status] : sc.status)", add_js)
        tcgcsv_py = (ROOT / "ygocol" / "tcgcsv.py").read_text(encoding="utf-8")
        self.assertIn("pip install py7zr", tcgcsv_py)
        self.assertNotIn("could not be read (%s).\" % (day, e.__class__", tcgcsv_py)


class L9_BrowseASetByItsName(h.IoCase):
    def setUp(self):
        super().setUp()
        with db.tx(self.conn):
            for n in range(1, 121):                               # a set with 120 cards, like a real one
                self.conn.execute("INSERT INTO cards (card_id, name, type, kind, frame, updated_at) VALUES "
                                  "(?, ?, 'Effect Monster', 'Monster', 'effect', ?)", (5000 + n, "Big Set Card %03d" % n, h.NOW))
                self.conn.execute("INSERT INTO printings (card_id, set_code, set_name, rarity, rarity_raw, region, "
                                  "source) VALUES (?, ?, 'Legend of Big Test', 'Common', 'Common', 'EN', 'ygoprodeck')",
                                  (5000 + n, "LBT-EN%03d" % n))
            self.conn.execute("INSERT INTO sets (set_name, set_prefix, tcg_date) VALUES ('Legend of Big Test', 'LBT', '2026-03-03')")

    def test_the_search_offers_the_whole_set(self):
        found = refdata.search(self.conn, "Legend of Big", 30)
        self.assertEqual(len(found["printings"]), 30)             # the reviewer's 30 of 100+
        ctx = h.ctx(self.conn, {"q": "legend of big"})
        self.assertEqual(api_ref.sets_search(ctx), {"sets": [{"set_name": "Legend of Big Test", "printings": 120,
                                                              "tcg_date": "2026-03-03"}]})
        whole = api_ref.set_printings(h.ctx(self.conn, {"name": "legend of big test"}))
        self.assertEqual((whole["set_name"], whole["total"], len(whole["printings"])), ("Legend of Big Test", 120, 120))
        self.assertEqual(whole["printings"][0]["set_code"], "LBT-EN001")
        self.assertEqual(whole["printings"][-1]["set_code"], "LBT-EN120")
        self.assertEqual(api_ref.sets_search(h.ctx(self.conn, {"q": "le"})), {"sets": []})
        self.assertEqual(api_ref.set_printings(h.ctx(self.conn, {"name": "No Such Set"}))["printings"], [])
        with self.assertRaises(Exception) as caught:
            api_ref.set_printings(h.ctx(self.conn, {}))
        self.assertEqual(caught.exception.status, 400)

    def test_the_page_asks_for_the_sets_and_says_when_the_list_is_cut(self):
        text = (ROOT / "web" / "js" / "search.js").read_text(encoding="utf-8")
        for needed in ("'/api/ref/sets'", "'/api/ref/set'", "Only the first ", "show them all"):
            self.assertIn(needed, text)


class L11_IndexToolUsesTheAppsDownloader(unittest.TestCase):
    def test_every_download_goes_through_net(self):
        text = (ROOT / "tools" / "build_index.py").read_text(encoding="utf-8")
        self.assertNotIn("urllib.request", text)
        self.assertNotIn("urlopen", text)
        spec = importlib.util.spec_from_file_location("g2_build_index", ROOT / "tools" / "build_index.py")
        tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tool)
        asked = []

        def transport(url, headers, timeout):
            asked.append((url, headers["User-Agent"]))
            return 200, {}, b'{"data": [{"id": 1}]}'

        net.set_default_client(net.Client(transport=transport, sleep=lambda s: None))
        try:
            self.assertEqual(tool._cards({"name": "Test Dragon"}), [{"id": 1}])
            self.assertEqual(asked, [("https://db.ygoprodeck.com/api/v7/cardinfo.php?name=Test+Dragon", net.USER_AGENT)])
            with self.assertRaises(net.Refused):                  # the allow list applies to the tool too
                tool._get("https://www.tcgplayer.com/product/1")
        finally:
            net.set_default_client(None)
        with mock.patch.object(net, "OFFLINE", True):              # and so does the offline switch
            with self.assertRaises(net.NetError):
                tool._get("https://images.ygoprodeck.com/images/cards_cropped/1.jpg")


# ------------------------------------------------------------------------------- V3 L3, L7, M1 in the page

try:
    from web import cdp
    HAVE_EDGE = bool(cdp.find_edge())
except Exception:                                                   # noqa: BLE001
    cdp, HAVE_EDGE = None, False


class L7_OneLocalTimeHelper(unittest.TestCase):
    def test_no_utc_on_the_pages_this_station_owns(self):
        for name in ("settings.js", "history.js", "review.js", "add.js", "search.js", "ui.js", "app.js"):
            text = (ROOT / "web" / "js" / name).read_text(encoding="utf-8")
            code = "\n".join(l for l in text.splitlines() if not l.strip().startswith("//"))
            self.assertNotIn("UTC", code, name)
            self.assertNotIn(".replace('T', ' ')", code, name)
        self.assertIn("export function localTime(", (ROOT / "web" / "js" / "ui.js").read_text(encoding="utf-8"))


@unittest.skipUnless(HAVE_EDGE, "Microsoft Edge is not installed")
class PageOnTheRealServer(h.IoCase):
    """The real server on a temp data folder, the real page in headless Edge."""

    def setUp(self):
        super().setUp()
        scanner.force_off("The scanner is switched off for this test.")
        self.gone = str(Path(self.tmp) / "unplugged" / "second")
        with db.tx(self.conn):
            item = h.add_row(self.conn, 1)
            for n in range(1, 121):
                self.conn.execute("INSERT INTO change_log (at, item_id, action, summary) VALUES (?, ?, 'edit', ?)",
                                  ("2026-12-09T12:24:%02dZ" % (n % 60), item, "Change number %d" % n))
            self.conn.execute("INSERT INTO settings (key, value) VALUES ('backup_dir', ?)", (json.dumps(self.gone),))
        self.server = server.make_server(PORT, self.tmp)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.browser = cdp.Browser(1400, 900)

    def tearDown(self):
        self.browser.close()
        self.server.close()
        self.thread.join(5)
        scanner.force_off(None)
        super().tearDown()

    def text(self, selector):
        return self.browser.js("(document.querySelector(%s) || {}).textContent || ''" % json.dumps(selector))

    def test_history_local_time_and_the_missing_folder(self):
        b = self.browser
        b.goto("http://127.0.0.1:%d/#settings" % PORT)
        b.wait("document.documentElement.dataset.ready === '1'", what="the page to start")

        # L3: the whole change log, a page at a time
        b.wait("document.querySelectorAll('#history-list li').length === 50", what="the first page of the history")
        self.assertIn("Page 1 of 3", self.text("#history-pos"))
        self.assertIn("120 changes", self.text("#history-pos"))
        self.assertIn("Change number 120", self.text("#history-list li"))
        b.js("document.querySelector('#history-next').click()")
        b.wait("document.querySelector('#history-pos').textContent.includes('Page 2 of 3')", what="page 2")
        self.assertIn("Change number 70", self.text("#history-list li"))
        b.js("document.querySelector('#history-next').click()")
        b.wait("document.querySelectorAll('#history-list li').length === 20", what="the last page")
        self.assertTrue(b.js("document.querySelector('#history-next').disabled"))

        # L7: the time on the line is this PC's local time, from the one helper
        stamp = "2026-12-09T12:24:00Z"
        local = datetime(2026, 12, 9, 12, 24, tzinfo=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")
        self.assertEqual(b.js("import('/js/ui.js').then((m) => m.localTime(%s))" % json.dumps(stamp)), local)
        self.assertEqual(b.js("import('/js/ui.js').then((m) => [m.localTime('2026-12-09'), m.localTime('', 'never')].join('|'))"),
                         "2026-12-09|never")
        self.assertNotIn("UTC", b.js("document.querySelector('#tab-settings').textContent"))
        self.assertRegex(self.text("#history-list .when"), r"^2026-12-0\d \d\d:\d\d$")

        # M1: the missing second folder is said under the folder box, in the list and after Back up now
        b.wait("document.querySelector('#backup-dir-missing')", what="the note under the folder box")
        self.assertIn("is not there", self.text("#backup-dir-missing"))
        b.js("document.querySelector('#backup-now').click()")
        said = b.wait("Array.from(document.querySelectorAll('.toast-error .toast-msg')).map(e => e.textContent).find(t => t.includes('is not there'))",
                      what="the warning after Back up now")
        self.assertIn("there is no second copy", said)
        b.wait("document.querySelector('#backup-folder-warning')", what="the warning in the backups list")
        b.wait("document.querySelectorAll('#backups-list li').length === 1")
        self.assertIn("Made by you", self.text("#backups-list li"))
        self.assertIn("newest 14 daily and manual", self.text("#backup-kept"))
        b.js("document.querySelector('#backup-dir-save').click()")
        b.wait("Array.from(document.querySelectorAll('.toast-error .toast-msg')).some(e => e.textContent.startsWith('Saved, but that folder is not there'))",
               what="the words after Save folder")
        os.makedirs(self.gone)
        b.js("document.querySelector('#backup-dir-save').click()")
        b.wait("Array.from(document.querySelectorAll('.toast-msg')).some(e => e.textContent.includes('The folder is there'))",
               what="the words once the folder exists")
        self.assertEqual(b.console_errors(), [])


if __name__ == "__main__":
    unittest.main()
