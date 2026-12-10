"""Getting Started (station H4): the "already set up" check, where each step stands, skipping, starting,
"Download everything", the scanner pack download (with a fake pip), the picture index job (with a fake picture
model), the routes, the zip's own data folder, and the build's refusal of odd files. Temp data, no network."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from test_data_helpers import DataCase

from ygocol import api_setup, db, getstarted, jobs, net, paths, scan, scanpack
from ygocol.sources import status

ROOT = Path(__file__).resolve().parents[1]


def ctx_for(conn, json_body=None):
    return types.SimpleNamespace(conn=conn, params={}, query={}, json=json_body, body=b"", headers={}, via="pc")


def installed_copy():
    """The installer's copy: its own Python, and it may download the scanner pack."""
    return mock.patch.object(scanpack, "can_install", return_value=(True, ""))


def rows_by_id(view):
    return {r["id"]: r for r in view["steps"]}


class SetupCase(DataCase):
    def setUp(self):
        super().setUp()
        getstarted._chain = None
        for event in getstarted._stops.values():
            event.clear()
        scan.force_off("The scanner is switched off (test).")
        self.addCleanup(scan.force_off, None)
        self.addCleanup(scan.force_on, False)

    def add_card(self, card_id=1, artworks=1, small=0, cropped=0):
        now = db.now_iso()
        with db.tx(self.conn):
            self.conn.execute("INSERT INTO cards (card_id, name, type, kind, updated_at) VALUES (?,?,?,?,?)",
                              (card_id, "Test Card %d" % card_id, "Normal Monster", "Monster", now))
            for i in range(artworks):
                self.conn.execute("INSERT INTO artworks (image_id, card_id, has_small, has_cropped) VALUES (?,?,?,?)",
                                  (card_id * 100 + i, card_id, 1 if i < small else 0, 1 if i < cropped else 0))

    def prices_done(self):
        with db.tx(self.conn):
            status.meta_set(self.conn, "last_refresh_at", db.now_iso())

    def write_index(self, count):
        folder = paths.index_dir()
        (folder / (getstarted.INDEX_SLUG + ".json")).write_text(json.dumps({"count": count}), encoding="utf-8")


class AlreadySetUpTests(SetupCase):
    def test_an_empty_data_folder_opens_getting_started_and_keeps_it_open(self):
        view = getstarted.status_view(self.conn)
        self.assertTrue(view["show"])
        self.assertTrue(view["began"])
        self.assertIsNotNone(getstarted.load_state(self.conn))
        self.assertEqual([r["id"] for r in view["steps"]], ["cards", "pictures", "scanner", "index"])
        self.assertTrue(getstarted.status_view(self.conn)["show"])          # the next start too, until done

    def test_a_folder_with_cards_already_never_opens_it_by_itself(self):
        self.add_card()
        view = getstarted.status_view(self.conn)
        self.assertFalse(view["show"])
        self.assertFalse(view["began"])
        self.assertIsNone(getstarted.load_state(self.conn))                 # nothing is written into it

    def test_a_folder_with_only_a_collection_or_pictures_or_an_index_counts_as_set_up(self):
        f = getstarted.facts(self.conn)
        self.assertTrue(getstarted.is_empty(f))
        for key in ("items", "manual", "small", "cropped", "index"):
            self.assertFalse(getstarted.is_empty(dict(f, **{key: 1})), key)

    def test_the_index_file_alone_makes_a_folder_set_up(self):
        self.write_index(12)
        self.assertEqual(getstarted.index_count(), 12)
        self.assertFalse(getstarted.status_view(self.conn)["show"])

    def test_a_flag_alone_does_not_decide(self):
        """An old record that the screen began, in a folder that holds everything: every step reads as done."""
        getstarted.status_view(self.conn)
        self.add_card(artworks=2, small=2, cropped=2)
        self.prices_done()
        scan.force_off(None)
        scan.force_on(True)
        self.write_index(2)
        view = getstarted.status_view(self.conn)
        self.assertEqual({r["state"] for r in view["steps"]}, {"done"})
        self.assertTrue(view["finished"])
        self.assertFalse(view["show"])

    def test_closing_stops_it_opening_by_itself(self):
        getstarted.status_view(self.conn)
        getstarted.close(self.conn)
        view = getstarted.status_view(self.conn)
        self.assertFalse(view["show"])
        self.assertTrue(view["began"])


class StepTests(SetupCase):
    def test_states_come_from_the_data(self):
        r = rows_by_id(getstarted.status_view(self.conn))
        self.assertEqual(r["cards"]["state"], "todo")
        self.assertEqual(r["pictures"]["state"], "blocked")
        self.assertIn("step 1", r["pictures"]["message"])
        self.assertEqual(r["index"]["state"], "blocked")
        self.add_card(artworks=4, small=4, cropped=1)
        r = rows_by_id(getstarted.status_view(self.conn))
        self.assertEqual(r["cards"]["state"], "partly")                   # the card list, no prices yet
        self.assertEqual(r["pictures"]["state"], "partly")
        self.assertAlmostEqual(r["pictures"]["progress"], 5 / 8)
        self.prices_done()
        self.assertEqual(rows_by_id(getstarted.status_view(self.conn))["cards"]["state"], "done")

    def test_pictures_the_server_does_not_have_do_not_hold_the_step_open(self):
        self.add_card(artworks=3, small=2, cropped=2)
        with db.tx(self.conn):
            status.meta_set(self.conn, "images_not_found", json.dumps({"small": [102], "cropped": [102]}))
        self.assertEqual(rows_by_id(getstarted.status_view(self.conn))["pictures"]["state"], "done")

    def test_scanner_step_in_a_project_folder_copy_says_how_instead(self):
        r = rows_by_id(getstarted.status_view(self.conn))["scanner"]
        self.assertEqual(r["state"], "manual")
        self.assertFalse(r["can_start"])
        self.assertIn("pip install -r requirements.txt", r["message"])

    def test_scanner_step_in_the_installed_copy_can_start(self):
        with installed_copy():
            r = rows_by_id(getstarted.status_view(self.conn))["scanner"]
        self.assertEqual((r["state"], r["can_start"]), ("todo", True))

    def test_index_needs_the_scanner_and_the_pictures(self):
        self.add_card(artworks=2, small=2, cropped=2)
        self.assertIn("step 3", rows_by_id(getstarted.status_view(self.conn))["index"]["message"])
        scan.force_off(None)
        scan.force_on(True)
        r = rows_by_id(getstarted.status_view(self.conn))["index"]
        self.assertEqual((r["state"], r["can_start"]), ("todo", True))
        self.write_index(1)
        self.assertEqual(rows_by_id(getstarted.status_view(self.conn))["index"]["state"], "partly")
        self.write_index(2)
        self.assertEqual(rows_by_id(getstarted.status_view(self.conn))["index"]["state"], "done")

    def test_skip_and_start_again(self):
        getstarted.status_view(self.conn)
        getstarted.skip(self.conn, "cards")
        self.assertEqual(rows_by_id(getstarted.status_view(self.conn))["cards"]["state"], "skipped")
        gate = threading.Event()
        with mock.patch.object(getstarted, "_runner", return_value=(lambda progress: gate.wait(5) and "ok", ())):
            job_id = getstarted.start(self.conn, "cards")
            r = rows_by_id(getstarted.status_view(self.conn))["cards"]
            self.assertEqual((r["state"], r["job_id"]), ("running", job_id))
            self.assertEqual(getstarted.start(self.conn, "cards"), job_id)   # the one running, not a second one
            gate.set()
            jobs.wait(job_id)
        self.assertNotIn("cards", getstarted.load_state(self.conn)["skipped"])

    def test_skipping_a_running_download_asks_it_to_stop(self):
        getstarted.skip(self.conn, "scanner")
        self.assertTrue(getstarted._stops["scanner"].is_set())
        with mock.patch("ygocol.images.request_stop") as stop:
            getstarted.skip(self.conn, "pictures")
        stop.assert_called_once()

    def test_a_blocked_or_finished_step_cannot_start(self):
        with self.assertRaises(getstarted.StepError):
            getstarted.start(self.conn, "pictures")
        with self.assertRaises(getstarted.StepError):
            getstarted.start(self.conn, "nonsense")

    def test_the_installers_tick_box_starts_the_scanner_once(self):
        getstarted.status_view(self.conn)
        with installed_copy(), \
                mock.patch.object(getstarted, "installer_wants_scanner", return_value=True):
            self.assertEqual(getstarted.status_view(self.conn)["auto_start"], ["scanner"])
            with mock.patch.object(getstarted, "_runner", return_value=(lambda progress: "ok", ())):
                jobs.wait(getstarted.start(self.conn, "scanner"))
            self.assertEqual(getstarted.status_view(self.conn)["auto_start"], [])

    def test_install_json_is_read_from_the_app_folder(self):
        root = Path(tempfile.mkdtemp(prefix="ygocol-root-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        with mock.patch.object(paths, "ROOT", root):
            self.assertFalse(getstarted.installer_wants_scanner())
            (root / "install.json").write_text('{"version": "1.0.0", "scanner": true}', encoding="utf-8")
            self.assertTrue(getstarted.installer_wants_scanner())
            (root / "install.json").write_text('{"scanner": false}', encoding="utf-8")
            self.assertFalse(getstarted.installer_wants_scanner())


class RunAllTests(SetupCase):
    def test_download_everything_runs_each_step_in_order_and_stops_by_itself(self):
        order = []

        def cards(progress):
            order.append("cards")
            conn = db.connect()
            try:
                now = db.now_iso()
                with db.tx(conn):
                    conn.execute("INSERT INTO cards (card_id, name, type, kind, updated_at) VALUES (1,'A','x','Monster',?)", (now,))
                    conn.execute("INSERT INTO artworks (image_id, card_id) VALUES (100, 1)")
                    status.meta_set(conn, "last_refresh_at", now)
            finally:
                conn.close()
            return "cards"

        def pictures(progress):
            order.append("pictures")
            conn = db.connect()
            try:
                with db.tx(conn):
                    conn.execute("UPDATE artworks SET has_small = 1, has_cropped = 1")
            finally:
                conn.close()
            return "pictures"

        def scanner(progress):
            time.sleep(0.2)
            order.append("scanner")
            scan.force_off(None)
            scan.force_on(True)
            return "scanner"

        def index(progress):
            order.append("index")
            self.write_index(1)
            return "index"

        fakes = {"cards": cards, "pictures": pictures, "scanner": scanner, "index": index}
        getstarted.status_view(self.conn)
        with installed_copy(), \
                mock.patch.object(getstarted, "_runner", side_effect=lambda step: (fakes[step], ())):
            self.assertTrue(getstarted.run_all(self.conn))
            self.assertFalse(getstarted.run_all(self.conn))                   # already running
            getstarted._chain.join(20)
            view = getstarted.status_view(self.conn)
        self.assertEqual(order.index("index"), 3)
        self.assertLess(order.index("cards"), order.index("pictures"))
        self.assertTrue(view["finished"], view["steps"])
        self.assertFalse(view["chain"])
        self.assertFalse(getstarted.load_state(self.conn)["chain"])

    def test_skipped_steps_stay_skipped(self):
        getstarted.status_view(self.conn)
        getstarted.skip(self.conn, "cards")
        ran = []
        with mock.patch.object(getstarted, "_runner", side_effect=lambda step: (lambda p: ran.append(step), ())):
            getstarted.run_all(self.conn)
            getstarted._chain.join(10)
        self.assertNotIn("cards", ran)

    def test_after_a_restart_it_asks_to_carry_on(self):
        getstarted.status_view(self.conn)
        getstarted._change(self.conn, lambda s: s.__setitem__("chain", True))
        self.assertTrue(getstarted.status_view(self.conn)["resume"])


class ScannerPackTests(SetupCase):
    """scanpack.install() with a fake pip: the real one is never run by the tests."""

    def fake(self, script, code=0):
        return [("rest", [sys.executable, "-c", script + "\nraise SystemExit(%d)" % code], 2)]

    def test_the_pins_are_exact_and_torch_is_the_processor_build(self):
        torch, rest = scanpack.pins()
        self.assertEqual(torch, ["torch==2.14.1+cpu"])
        self.assertGreater(len(rest), 30)
        names = {line.split("==")[0] for line in rest}
        for need in ("transformers", "numpy", "opencv-python-headless", "rapidocr", "onnxruntime", "pillow-heif",
                     "rapidfuzz", "winrt-windows-media-ocr"):
            self.assertIn(need, names)
        for bundled in ("pillow", "pywebview", "pythonnet"):
            self.assertNotIn(bundled, names)                               # already in the installer

    def test_each_pip_run_uses_one_official_index_only_wheels_and_no_extra_packages(self):
        with mock.patch.object(paths, "ROOT", Path("C:/App")):
            runs = scanpack.commands()
        self.assertEqual([r[0] for r in runs], ["torch", "rest"])
        for what, argv, _n in runs:
            self.assertIn("--only-binary=:all:", argv)
            self.assertIn("--no-deps", argv)
            self.assertEqual(argv.count("--index-url"), 1)
            self.assertNotIn("--extra-index-url", argv)
            index = argv[argv.index("--index-url") + 1]
            self.assertEqual(index, scanpack.TORCH_INDEX if what == "torch" else scanpack.PYPI_INDEX)
            self.assertEqual(Path(argv[0]), Path("C:/App/python/python.exe"))

    def test_pip_never_sees_this_users_own_settings(self):
        with mock.patch.dict(os.environ, {"PIP_INDEX_URL": "https://example.invalid/simple", "PYTHONPATH": "x"}):
            env = scanpack._env()
        self.assertNotIn("PIP_INDEX_URL", env)
        self.assertNotIn("PYTHONPATH", env)
        self.assertEqual(env["PYTHONNOUSERSITE"], "1")

    def test_only_a_copy_with_its_own_python_can_download_it(self):
        ok, why = scanpack.can_install()
        self.assertFalse(ok)
        self.assertIn("project folder", why)

    def test_a_good_run_reports_progress_and_switches_the_scanner_on(self):
        seen = []
        script = ("print('Collecting numpy==2.5.4'); print('  Downloading numpy-2.5.4-cp314-cp314-win_amd64.whl (12.9 MB)');"
                  "print('Collecting rapidocr==3.10.1'); print('Installing collected packages: numpy, rapidocr');"
                  "print('Successfully installed numpy rapidocr')")
        with mock.patch.object(scanpack, "can_install", return_value=(True, "")), \
                mock.patch.object(scanpack, "commands", return_value=self.fake(script)), \
                mock.patch.object(scan, "recheck", side_effect=lambda: (scan.force_off(None), scan.force_on(True))):
            text = scanpack.install(lambda f, m: seen.append((f, m)))
        self.assertEqual(text, "The card scanner is installed.")
        words = [m for _, m in seen]
        self.assertIn("Getting part 1 of 2: numpy", words)
        self.assertIn("Downloading numpy (12.9 MB), part 1 of 2", words)
        self.assertTrue(any("Putting the parts in place" in m for m in words))
        self.assertEqual([f for f, _ in seen], sorted(f for f, _ in seen))   # the bar only moves forward

    def test_no_connection_says_so_in_plain_words(self):
        script = "print('ERROR: Could not find a version (connection error: [Errno 11001] getaddrinfo failed)')"
        with mock.patch.object(scanpack, "can_install", return_value=(True, "")), \
                mock.patch.object(scanpack, "commands", return_value=self.fake(script, 1)):
            with self.assertRaises(net.NetError) as caught:
                scanpack.install(lambda f, m: None)
        self.assertIn("no connection to pypi.org", str(caught.exception))
        self.assertIn("Continue", str(caught.exception))

    def test_skipping_stops_pip_halfway(self):
        stop = threading.Event()
        threading.Timer(0.5, stop.set).start()
        with mock.patch.object(scanpack, "can_install", return_value=(True, "")), \
                mock.patch.object(scanpack, "commands", return_value=self.fake("import time; print('Collecting torch==2'); time.sleep(30)")):
            t0 = time.monotonic()
            with self.assertRaises(scanpack.Stopped):
                scanpack.install(lambda f, m: None, stop)
        self.assertLess(time.monotonic() - t0, 10)
        self.assertFalse(scanpack.running())

    def test_the_scanner_message_of_the_installed_copy_points_at_getting_started(self):
        scan.force_off(None)
        scan._checked = None
        with mock.patch.object(paths, "bundled", return_value=True), \
                mock.patch("importlib.util.find_spec", return_value=None):
            ok, why = scan.available()
        scan.recheck()
        self.assertFalse(ok)
        self.assertIn("Getting Started", why)
        self.assertNotIn(".venv", why)


class IndexJobTests(SetupCase):
    def test_the_slug_matches_the_scanner(self):
        from ygocol.scan import embed
        self.assertEqual(getstarted.INDEX_SLUG, embed.slug(embed.DEFAULT_MODEL))

    def test_the_index_job_adds_every_picture_and_can_stop_and_carry_on(self):
        import numpy as np
        from PIL import Image
        folder = paths.img_dir("cropped")
        for i in range(1, 6):
            Image.new("RGB", (80, 80), (i * 40, 20, 90)).save(folder / ("%d.jpg" % i))

        class Fake:
            calls = 0

            def embed(self, images, batch_size=64):
                Fake.calls += 1
                rows = np.random.default_rng(len(images)).random((len(images), 8)).astype(np.float32)
                return rows / np.linalg.norm(rows, axis=1, keepdims=True)

        scan.force_off(None)
        scan.force_on(True)
        stop = threading.Event()
        stop.set()                                                    # stopped at the first look
        text = getstarted.index_job(lambda f, m: None, stop, make_embedder=Fake)
        self.assertIn("Stopped", text)
        self.assertEqual(getstarted.index_count(), 5)                 # what was done is kept
        self.assertEqual(int(status.meta_get(self.conn, getstarted.INDEX_DONE_KEY) or 0), 0)
        for i in range(6, 9):
            Image.new("RGB", (80, 80), (i * 20, 90, 20)).save(folder / ("%d.jpg" % i))
        seen = []
        text = getstarted.index_job(lambda f, m: seen.append(m), None, make_embedder=Fake)
        self.assertIn("8 pictures (3 new)", text)
        self.assertEqual(getstarted.index_count(), 8)
        self.assertEqual(int(status.meta_get(self.conn, getstarted.INDEX_DONE_KEY)), 8)
        self.assertIn("Pictures in the index: 8 of 8", seen)


class RouteTests(SetupCase):
    def test_status_start_skip_all_close(self):
        view = api_setup.get_status(ctx_for(self.conn))
        self.assertTrue(view["show"])
        self.assertEqual(view["version"], __import__("ygocol").APP_VERSION)
        with self.assertRaises(Exception) as caught:
            api_setup.post_start(ctx_for(self.conn, {"step": "pictures"}))
        self.assertEqual(caught.exception.status, 409)
        with self.assertRaises(Exception) as caught:
            api_setup.post_start(ctx_for(self.conn, {"step": "../../x"}))
        self.assertEqual(caught.exception.status, 400)
        with self.assertRaises(Exception):
            api_setup.post_skip(ctx_for(self.conn, ["cards"]))
        after = api_setup.post_skip(ctx_for(self.conn, {"step": "cards"}))
        self.assertEqual(rows_by_id(after)["cards"]["state"], "skipped")
        with mock.patch.object(getstarted, "_runner", side_effect=lambda step: (lambda p: "ok", ())):
            self.assertTrue(api_setup.post_all(ctx_for(self.conn, {}))["started"])
            getstarted._chain.join(10)
        self.assertEqual(api_setup.post_close(ctx_for(self.conn, {})), {"ok": True})
        self.assertFalse(api_setup.get_status(ctx_for(self.conn))["show"])

    def test_where_names_this_copy(self):
        where = api_setup.get_where(ctx_for(self.conn))
        self.assertEqual(Path(where["app_folder"]), ROOT)
        self.assertFalse(where["portable"])

    def test_the_server_loads_the_setup_routes(self):
        from ygocol import server
        self.assertIn("ygocol.api_setup", server.ROUTE_MODULES)


class PortableTests(unittest.TestCase):
    def test_the_zip_keeps_its_data_next_to_it(self):
        root = Path(tempfile.mkdtemp(prefix="ygocol-zip-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        env = {k: v for k, v in os.environ.items() if k != "YGOCOL_DATA"}
        with mock.patch.object(paths, "ROOT", root), mock.patch.object(paths, "_override", None), \
                mock.patch.dict(os.environ, env, clear=True):
            self.assertFalse(paths.portable())
            (root / paths.PORTABLE_MARK).write_text("zip", encoding="utf-8")
            self.assertTrue(paths.portable())
            self.assertEqual(paths.data_dir(), root / "data")
            with mock.patch.dict(os.environ, {"YGOCOL_DATA": str(root / "other")}):
                self.assertEqual(paths.data_dir(), root / "other")     # a test's folder still wins

    def test_bundled_means_its_own_python(self):
        root = Path(tempfile.mkdtemp(prefix="ygocol-inst-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        with mock.patch.object(paths, "ROOT", root):
            self.assertFalse(paths.bundled())
            (root / "python").mkdir()
            (root / "python" / "python.exe").write_bytes(b"")
            self.assertTrue(paths.bundled())


class BuildTests(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import build_installer
        self.b = build_installer

    def test_the_version_comes_from_app_version(self):
        from ygocol import APP_VERSION, __version__
        self.assertEqual(self.b.app_version(), APP_VERSION)
        self.assertEqual(__version__, APP_VERSION)
        self.assertRegex(APP_VERSION, r"^\d+\.\d+\.\d+$")

    def test_the_project_has_nothing_that_would_be_refused(self):
        rels = [rel for _, rel in self.b.app_files()]
        self.assertIn("ygocol/scanner_pins.txt", rels)
        self.assertIn("web/js/setup.js", rels)
        self.assertFalse([r for r in rels if r.startswith(("tests/", "tools/", ".venv/", "specs/", "research/"))])

    def test_data_keys_and_card_pictures_stop_the_build(self):
        root = Path(tempfile.mkdtemp(prefix="ygocol-build-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        for rel in ("ygocol/a.py", "web/index.html", "assets/app.ico", "docs/img/x.png", "launch.pyw", "run.py",
                    "README.md", "HOW_TO_USE.md"):
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text("x", encoding="utf-8")
        with mock.patch.object(self.b, "ROOT", str(root)):
            self.assertEqual(len(self.b.app_files()), 8)
            for bad in ("web/collection.db", "ygocol/secrets.json", "web/img/89631144.jpg", "web/art.png",
                        "ygocol/notes.docx"):
                (root / bad).parent.mkdir(parents=True, exist_ok=True)
                (root / bad).write_text("x", encoding="utf-8")
                with self.assertRaises(SystemExit, msg=bad):
                    self.b.app_files()
                (root / bad).unlink()

    def test_the_installer_script_says_what_the_brief_asks(self):
        iss = (ROOT / "installer" / "YugiohCollection.iss").read_text(encoding="utf-8")
        for line in ("PrivilegesRequired=lowest", "DefaultDirName={autopf}\\Yugioh Collection", "WizardStyle=modern dark",
                     'Name: "scanner"; Description: "Download the card scanner too (about 1 GB)"',
                     'Description: "Open Yu-Gi-Oh! Collection now"; Flags: postinstall nowait skipifsilent',
                     "UninstallDisplayIcon={app}\\assets\\app.ico", "AppPublisher=", "--only-this-copy"):
            self.assertIn(line, iss)
        self.assertNotIn("DelTree", iss)                                 # the data folder is never deleted
        self.assertNotIn("Yugioh_Collection\\data}", iss.split("[UninstallDelete]")[1].split("[Code]")[0])


if __name__ == "__main__":
    unittest.main()
