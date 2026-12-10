"""The desktop window's choices (station F7b): which way opens the page, the one-window rule, the remembered
window place, the start screens and the download note. Fakes only: no window opens, no network, temp folders."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ygocol import desktop  # noqa: E402


class FakeWin:
    """Stands in for the Windows calls of the one-window rule."""

    def __init__(self):
        self.locks = set()
        self.windows = {}            # hwnd -> pid
        self.front = []
        self.closed = []
        self.visible = {}            # pid -> [hwnd]

    def claim(self, name):
        if name in self.locks:
            return 1, False
        self.locks.add(name)
        return name, True

    def release(self, handle):
        if handle in self.locks:
            self.locks.discard(handle)

    def is_window(self, hwnd):
        return hwnd in self.windows

    def window_pid(self, hwnd):
        return self.windows.get(hwnd, 0)

    def to_front(self, hwnd):
        self.front.append(hwnd)
        return True

    def ask_to_close(self, hwnd):
        self.closed.append(hwnd)
        return True

    def windows_of(self, pid):
        return self.visible.get(pid, [])


class TempDir(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()


class ChoosingTest(unittest.TestCase):
    def test_first_way_that_works_is_used_and_the_log_says_why(self):
        lines, tried = [], []

        def broken(opened):
            tried.append("window")
            raise desktop.CannotStart("Microsoft Edge WebView2 is not installed")

        def edge(opened):
            tried.append("edge")
            opened()

        def browser(opened):
            tried.append("browser")

        used = desktop.open_first([("the app window", broken), ("Edge", edge), ("browser", browser)], lines.append)
        self.assertEqual(used, "Edge")
        self.assertEqual(tried, ["window", "edge"])                       # the browser is never tried
        self.assertEqual(lines, ["window: opened in Edge (the app window could not start: "
                                 "Microsoft Edge WebView2 is not installed)"])

    def test_a_crashing_way_falls_through_to_the_next(self):
        lines = []

        def crash(opened):
            raise RuntimeError("boom")

        used = desktop.open_first([("one", crash), ("two", lambda opened: None)], lines.append)
        self.assertEqual(used, "two")
        self.assertIn("one could not start: RuntimeError('boom')", lines[0])

    def test_first_way_needs_no_reason(self):
        lines = []
        self.assertEqual(desktop.open_first([("the app window", lambda opened: opened())], lines.append),
                         "the app window")
        self.assertEqual(lines, ["window: opened in the app window"])     # said once, even when opened() is called again

    def test_nothing_works(self):
        lines = []

        def no(opened):
            raise desktop.CannotStart("no")

        self.assertIsNone(desktop.open_first([("a", no), ("b", no)], lines.append))
        self.assertEqual(lines, ["window: the page could not be opened (a could not start: no; b could not start: no)"])

    def test_give_up_stops_everything(self):
        def give_up(opened):
            raise desktop.GiveUp()

        tried = []
        with self.assertRaises(desktop.GiveUp):
            desktop.open_first([("a", give_up), ("b", lambda opened: tried.append("b"))], lambda line: None)
        self.assertEqual(tried, [])

    def test_webview2_found_in_the_registry(self):
        class Reg:
            HKEY_LOCAL_MACHINE, HKEY_CURRENT_USER = "HKLM", "HKCU"

            def __init__(self, found):
                self.found = found

            def OpenKey(self, root, path):
                if root not in self.found:
                    raise OSError("no key")
                reg = self

                class Key:
                    def __enter__(self):
                        return root

                    def __exit__(self, *a):
                        return False
                return Key()

            def QueryValueEx(self, key, name):
                return (self.found[key], 1)

        self.assertEqual(desktop.webview2_version(Reg({"HKCU": "131.0.2903.70"})), "131.0.2903.70")
        self.assertIsNone(desktop.webview2_version(Reg({})))
        self.assertIsNone(desktop.webview2_version(Reg({"HKLM": "0.0.0.0"})))     # left behind by an uninstall

    def test_outside_addresses(self):
        origin = "http://127.0.0.1:5680/"
        self.assertTrue(desktop.is_ours("http://127.0.0.1:5680/#value", origin))
        self.assertTrue(desktop.is_ours("data:text/html;charset=utf-8,<p>", origin))
        self.assertTrue(desktop.is_ours("about:blank", origin))
        self.assertFalse(desktop.is_ours("https://www.ebay.com/sch/i.html", origin))
        self.assertFalse(desktop.is_ours("http://127.0.0.1:5681/", origin))         # the phone port is not the page
        self.assertTrue(desktop.is_web("https://www.tcgplayer.com/"))
        self.assertFalse(desktop.is_web("file:///C:/Windows/"))                     # never handed to the browser


class EdgeAndBrowserTest(TempDir):
    def test_edge_found_in_program_files(self):
        env = {"ProgramFiles(x86)": r"C:\PF86", "ProgramFiles": r"C:\PF"}
        want = os.path.join(r"C:\PF", "Microsoft", "Edge", "Application", "msedge.exe")
        self.assertEqual(desktop.find_edge(env, exists=lambda p: p == want), want)
        self.assertIsNone(desktop.find_edge(env, exists=lambda p: False))

    def test_edge_app_window_with_its_own_profile(self):
        win = FakeWin()
        one = desktop.OneWindow(self.dir, 5686, win=win)
        calls, said = [], []

        class Proc:
            pid = 4242

            def __init__(self):
                self.polls = 0

            def poll(self):
                return None

            def wait(self):
                calls.append("waited")

        def popen(cmd):
            calls.append(cmd)
            win.windows[77] = 4242
            win.visible[4242] = [77]
            return Proc()

        desktop.show_edge_app("http://127.0.0.1:5686/", self.dir, one, lambda: said.append(1), lambda: calls.append("ready"),
                              popen=popen, find=lambda: r"C:\Edge\msedge.exe", sleep=lambda s: None)
        cmd = calls[1]
        self.assertEqual(calls[0], "ready")                                # the server is up before Edge opens
        self.assertEqual(cmd[0], r"C:\Edge\msedge.exe")
        self.assertIn("--app=http://127.0.0.1:5686/", cmd)
        self.assertIn("--user-data-dir=%s" % os.path.join(self.dir, "edge-app"), cmd)
        self.assertEqual(said, [1])
        self.assertEqual(calls[-1], "waited")                              # stays until Edge's window is closed
        self.assertEqual(one.other(), 77)                                  # a second start finds this window

    def test_no_edge(self):
        with self.assertRaises(desktop.CannotStart):
            desktop.show_edge_app("http://x/", self.dir, None, lambda: None, lambda: None, find=lambda: None)

    def test_browser(self):
        opened, said = [], []
        desktop.show_browser("http://127.0.0.1:5686/", lambda: said.append(1), lambda: None,
                             open_url=lambda u: opened.append(u) or True)
        self.assertEqual((opened, said), (["http://127.0.0.1:5686/"], [1]))
        with self.assertRaises(desktop.CannotStart):
            desktop.show_browser("http://x/", lambda: None, lambda: None, open_url=lambda u: False)


class OneWindowTest(TempDir):
    def test_second_start_brings_the_open_window_forward(self):
        win = FakeWin()
        first = desktop.OneWindow(self.dir, 5686, win=win)
        self.assertTrue(first.claim())
        first.note(1001, pid=55)
        win.windows[1001] = 55
        second = desktop.OneWindow(self.dir, 5686, win=win)
        self.assertFalse(second.claim())                                   # no second window
        self.assertTrue(second.bring_forward(wait=0))
        self.assertEqual(win.front, [1001])

    def test_a_window_of_a_dead_process_is_not_ours(self):
        win = FakeWin()
        one = desktop.OneWindow(self.dir, 5686, win=win)
        one.note(1001, pid=55)
        win.windows[1001] = 99                                            # the handle now belongs to another program
        self.assertIsNone(one.other())
        self.assertFalse(one.bring_forward(wait=0, sleep=lambda s: None))
        self.assertFalse(one.close_other())
        self.assertEqual(win.front + win.closed, [])

    def test_damaged_file(self):
        with open(os.path.join(self.dir, desktop.OPEN_FILE), "w") as f:
            f.write("{not json")
        self.assertIsNone(desktop.OneWindow(self.dir, 5686, win=FakeWin()).other())

    def test_release_lets_the_next_start_open_a_window(self):
        win = FakeWin()
        one = desktop.OneWindow(self.dir, 5686, win=win)
        self.assertTrue(one.claim())
        one.note(5, pid=1)
        one.ask_reload()
        one.release()
        self.assertFalse(os.path.exists(one.path))
        self.assertFalse(os.path.exists(one.reload_path))
        self.assertTrue(desktop.OneWindow(self.dir, 5686, win=win).claim())

    def test_ports_have_their_own_window(self):
        win = FakeWin()
        self.assertTrue(desktop.OneWindow(self.dir, 5686, win=win).claim())
        self.assertTrue(desktop.OneWindow(self.dir, 5687, win=win).claim())

    def test_stop_closes_the_window_and_restart_asks_for_a_fresh_page(self):
        win = FakeWin()
        one = desktop.OneWindow(self.dir, 5686, win=win)
        one.note(1001, pid=55)
        win.windows[1001] = 55
        other = desktop.OneWindow(self.dir, 5686, win=win)
        other.ask_reload_if_open()
        self.assertTrue(one.take_reload())
        self.assertFalse(one.take_reload())                                # once
        self.assertTrue(other.close_other())
        self.assertEqual(win.closed, [1001])

    def test_no_reload_asked_when_no_window(self):
        one = desktop.OneWindow(self.dir, 5686, win=FakeWin())
        one.ask_reload_if_open()
        self.assertFalse(os.path.exists(one.reload_path))


class PlaceTest(TempDir):
    SCREEN = [(0, 0, 1920, 1040)]

    def test_first_run_is_1400_by_900_in_the_middle(self):
        self.assertEqual(desktop.place(None, self.SCREEN),
                         {"x": 260, "y": 70, "width": 1400, "height": 900, "maximized": False})

    def test_small_screen_gets_a_smaller_window(self):
        spot = desktop.place(None, [(0, 0, 1280, 680)])
        self.assertEqual((spot["width"], spot["height"], spot["x"], spot["y"]), (1280, 680, 0, 0))

    def test_display_scaling(self):
        spot = desktop.place(None, [(0, 0, 3840, 2100)], scale=1.5)
        self.assertEqual((spot["width"], spot["height"]), (2100, 1350))

    def test_saved_place_comes_back(self):
        saved = {"x": 100, "y": 50, "width": 1200, "height": 800, "maximized": True}
        self.assertEqual(desktop.place(saved, self.SCREEN), saved)

    def test_saved_on_a_screen_that_is_gone(self):
        saved = {"x": 2500, "y": 100, "width": 1200, "height": 800, "maximized": False}
        spot = desktop.place(saved, self.SCREEN)
        self.assertEqual((spot["x"], spot["y"], spot["width"]), (260, 70, 1400))

    def test_saved_on_the_second_screen(self):
        screens = [(0, 0, 1920, 1040), (1920, 0, 3840, 1040)]
        saved = {"x": 2000, "y": 100, "width": 1200, "height": 800, "maximized": False}
        self.assertEqual(desktop.place(saved, screens)["x"], 2000)

    def test_state_file_round_trip(self):
        self.assertIsNone(desktop.load_state(self.dir))
        self.assertTrue(desktop.save_state(self.dir, {"x": -8, "y": 0, "width": 1300, "height": 820, "maximized": True}))
        self.assertEqual(desktop.load_state(self.dir),
                         {"x": -8, "y": 0, "width": 1300, "height": 820, "maximized": True})
        with open(os.path.join(self.dir, desktop.STATE_FILE), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["width"], 1300)

    def test_damaged_or_tiny_state_is_ignored(self):
        path = os.path.join(self.dir, desktop.STATE_FILE)
        for text in ("{broken", '{"x": 1}', '{"x": 0, "y": 0, "width": 20, "height": 20}', "[]"):
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            self.assertIsNone(desktop.load_state(self.dir), text)


class WordsTest(unittest.TestCase):
    def test_start_and_failure_screens(self):
        self.assertIn("Starting...", desktop.start_screen())
        page = desktop.failed_screen(r"C:\data\server.log", 60)
        self.assertIn("did not answer within 60 seconds", page)
        self.assertIn(r"C:\data\server.log", page)

    def test_screens_escape_the_folder_name(self):
        self.assertNotIn("<b>", desktop.failed_screen(r"C:\<b>\server.log"))

    def test_download_note(self):
        self.assertEqual(desktop.download_note(r"C:\Users\me\Downloads\collection.csv", True),
                         r"Saved collection.csv in the folder C:\Users\me\Downloads.")
        self.assertEqual(desktop.download_note(r"C:\x\sheet.csv", False), "sheet.csv was not saved. Try again.")

    def test_toast_script_quotes_the_words(self):
        script = desktop.toast_script("Saved it's \"here\" </script>", error=True)
        self.assertIn(json.dumps("Saved it's \"here\" </script>"), script)
        self.assertTrue(script.endswith(",true)"))
        self.assertIn("getElementById('toasts')", script)

    def test_right_click_keeps_only_text_items(self):
        self.assertEqual(desktop.MENU_KEEP & {"inspectElement", "back", "saveAs", "print", "reload"}, set())
        self.assertTrue({"cut", "copy", "paste", "selectAll"} <= desktop.MENU_KEEP)


if __name__ == "__main__":
    unittest.main()
