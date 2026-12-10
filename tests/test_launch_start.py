"""launch.pyw and tools/make_shortcut.py (station F7b): --browser, --quiet, --stop, --restart, the one-window
rule, the start wait, server.log, and the shortcut made in a temp folder. No window opens, no network: the
server parts are faked, and the few real sockets use a port Windows hands out, never 5680."""
from __future__ import annotations

import importlib.util
import io
import os
import socket
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from ygocol import desktop  # noqa: E402


_NO_BOXES = mock.patch.dict(os.environ, {"YGOCOL_NO_DIALOG": "1"})


def setUpModule():
    _NO_BOXES.start()                     # never a message box on the owner's screen, for the whole module


def tearDownModule():
    _NO_BOXES.stop()


def load_launch(data_dir, port=5686):
    """A fresh copy of launch.pyw pointed at a temp data folder and a test port."""
    env = {"YGOCOL_PORT": str(port), "YGOCOL_DATA": str(data_dir), "YGOCOL_NO_DIALOG": "1"}
    with mock.patch.dict(os.environ, env):
        spec = importlib.util.spec_from_file_location("launch_under_test", ROOT / "launch.pyw")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    assert mod.NO_DIALOG
    return mod


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class LaunchTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name
        self.launch = load_launch(self.dir)
        self.opened = []
        self.launch.webbrowser = mock.Mock(open=lambda url: self.opened.append(url) or True)
        self.launch.open_app = mock.Mock(name="open_app")

    def tearDown(self):
        self._tmp.cleanup()

    def run_main(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            self.launch.main(list(args))
        return out.getvalue()

    def test_never_the_live_port_in_tests(self):
        self.assertEqual(self.launch.PORT, 5686)
        self.assertEqual(self.launch.DATA, self.dir)

    def test_plain_start_opens_the_app_window(self):
        self.launch.running = lambda: True
        self.run_main()
        self.launch.open_app.assert_called_once()
        self.assertEqual(self.opened, [])

    def test_browser_opens_the_default_browser_and_no_window(self):
        self.launch.running = lambda: True
        self.run_main("--browser")
        self.assertEqual(self.opened, ["http://127.0.0.1:5686/"])
        self.launch.open_app.assert_not_called()
        with open(os.path.join(self.dir, "server.log"), encoding="utf-8") as f:
            self.assertIn("window: opened in the default browser (asked for with --browser)", f.read())

    def test_browser_starts_the_server_first(self):
        state = {"up": None}
        self.launch.running = lambda: state["up"]
        self.launch.start = lambda: state.update(up=True) or True
        self.run_main("--browser")
        self.assertEqual(self.opened, ["http://127.0.0.1:5686/"])

    def test_quiet_opens_nothing(self):
        started = []
        self.launch.running = lambda: None
        self.launch.start = lambda: started.append(1) or True
        self.run_main("--quiet")
        self.assertEqual((started, self.opened), ([1], []))
        self.launch.open_app.assert_not_called()

    def test_server_that_does_not_start(self):
        self.launch.running = lambda: None
        self.launch.start = lambda: False
        out = self.run_main("--quiet")
        self.assertIn("did not start within 60 seconds", out)
        self.assertIn("server.log", out)

    def test_port_held_by_another_program(self):
        self.launch.running = lambda: False
        out = self.run_main()
        self.assertIn("Port 5686 is used by another program", out)
        self.launch.open_app.assert_not_called()

    def test_stop_when_nothing_runs(self):
        self.launch.running = lambda: None
        out = self.run_main("--stop")
        self.assertIn("Yu-Gi-Oh! Collection was not running.", out)

    def test_stop_closes_the_window_too(self):
        self.launch.running = lambda: True
        self.launch.stop = lambda: True
        with mock.patch.object(desktop.OneWindow, "close_other", return_value=True) as close:
            out = self.run_main("--stop")
        close.assert_called_once()
        self.assertIn("Stopped. Everything is saved.", out)

    def test_restart_quiet_asks_an_open_window_to_load_again(self):
        calls = []
        state = {"up": True}
        self.launch.running = lambda: state["up"]
        self.launch.stop = lambda: calls.append("stop") or state.update(up=None) or True
        self.launch.start = lambda: calls.append("start") or state.update(up=True) or True
        with mock.patch.object(desktop.OneWindow, "ask_reload_if_open") as reload:
            self.run_main("--restart", "--quiet")
        self.assertEqual(calls, ["stop", "start"])
        reload.assert_called_once()

    def test_ways_are_tried_window_edge_browser(self):
        names = [name for name, way in self.launch.ways(object())]
        self.assertEqual(names, [desktop.NAME_WINDOW, desktop.NAME_EDGE, desktop.NAME_BROWSER])


class OneWindowStartTest(unittest.TestCase):
    """open_app(): a second start while the window is open brings it forward and opens nothing new."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.launch = load_launch(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_second_start(self):
        one = mock.Mock(claim=lambda: False, bring_forward=mock.Mock(return_value=True))
        self.launch.running = lambda: True
        with mock.patch.object(desktop, "OneWindow", return_value=one), \
                mock.patch.object(desktop, "open_first") as first:
            self.launch.open_app()
        first.assert_not_called()
        one.bring_forward.assert_called_once()

    def test_second_start_after_the_server_was_stopped(self):
        one = mock.Mock(claim=lambda: False, bring_forward=mock.Mock(return_value=True))
        started = []
        self.launch.running = lambda: None
        self.launch.start = lambda: started.append(1) or True
        with mock.patch.object(desktop, "OneWindow", return_value=one):
            self.launch.open_app()
        self.assertEqual(started, [1])
        one.ask_reload.assert_called_once()                              # the open window loads the page again
        one.bring_forward.assert_called_once()

    def test_first_start_opens_and_lets_go_of_the_lock(self):
        one = mock.Mock(claim=lambda: True)
        with mock.patch.object(desktop, "OneWindow", return_value=one), \
                mock.patch.object(desktop, "open_first", return_value=desktop.NAME_WINDOW) as first:
            self.launch.open_app()
        first.assert_called_once()
        one.release.assert_called_once()


class ServerWaitTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_nothing_there_is_known_fast(self):
        launch = load_launch(self.dir, port=free_port())
        began = time.monotonic()
        self.assertIsNone(launch.running())
        self.assertLess(time.monotonic() - began, 1.5)                    # Windows alone takes 2 s to refuse

    def test_start_gives_up_at_once_when_the_server_stops(self):
        launch = load_launch(self.dir, port=free_port())
        fake_root = Path(self.dir) / "root"
        fake_root.mkdir()
        (fake_root / "run.py").write_text("print('pretend server: could not start')\n", encoding="utf-8")
        launch.ROOT = str(fake_root)
        began = time.monotonic()
        self.assertFalse(launch.start())
        self.assertLess(time.monotonic() - began, 20)                     # not the whole minute
        time.sleep(0.3)
        log = Path(launch.LOG).read_text(encoding="utf-8")
        self.assertIn("--- started", log)
        self.assertIn("pretend server: could not start", log)

    def test_server_lines_never_overwrite_the_launcher_lines(self):
        launch = load_launch(self.dir)
        server_side = launch.open_log_for_server()                        # the handle the server writes through
        server_side.write("server line 1\n")
        server_side.flush()
        launch.note("window: opened in the app window")
        server_side.write("server line 2\n")
        server_side.close()
        text = Path(launch.LOG).read_text(encoding="utf-8")
        self.assertEqual([line.split(" ", 1)[1] if line[:1].isdigit() else line for line in text.splitlines()],
                         ["server line 1", "window: opened in the app window", "server line 2"])
        self.assertRegex(text.splitlines()[1], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ ")   # the server's own time format


class ShortcutTest(unittest.TestCase):
    def setUp(self):
        import make_shortcut
        self.sc = make_shortcut
        self._tmp = tempfile.TemporaryDirectory()
        self.desk = Path(self._tmp.name) / "Desktop"
        self.start = Path(self._tmp.name) / "Programs"

    def tearDown(self):
        self._tmp.cleanup()

    def run_tool(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            code = self.sc.main(["--desktop", str(self.desk), "--start-menu", str(self.start), *args])
        return code, out.getvalue()

    @unittest.skipUnless((ROOT / ".venv" / "Scripts" / "pythonw.exe").is_file(), "the project's .venv is not set up")
    def test_made_in_both_places_with_the_right_target(self):
        code, out = self.run_tool()
        self.assertEqual(code, 0, out)
        for folder in (self.desk, self.start):
            self.assertEqual([p.name for p in folder.iterdir()], ["Yu-Gi-Oh! Collection.lnk"])
            got = self.sc.read_shortcut(folder / self.sc.NAME)
            self.assertEqual(Path(got["target"]), ROOT / ".venv" / "Scripts" / "pythonw.exe")
            self.assertEqual(got["arguments"], '"%s"' % (ROOT / "launch.pyw"))
            self.assertEqual(Path(got["workdir"]), ROOT)
            self.assertEqual(Path(got["icon"]), ROOT / "assets" / "app.ico")
            self.assertEqual(got["app_id"], desktop.APP_ID)               # same id as the window: pins work
        code, out = self.run_tool()                                       # twice: still one each
        self.assertEqual(code, 0)
        self.assertEqual(len(list(self.desk.iterdir())) + len(list(self.start.iterdir())), 2)
        code, out = self.run_tool("--remove")
        self.assertEqual(list(self.desk.iterdir()) + list(self.start.iterdir()), [])
        self.assertIn("Removed", out)
        code, out = self.run_tool("--remove")
        self.assertIn("There were no Yu-Gi-Oh! Collection shortcuts to remove.", out)

    def test_missing_files_are_named(self):
        with self.assertRaises(FileNotFoundError):
            self.sc.make([self.desk], root=Path(self._tmp.name) / "nowhere")
        self.assertFalse(self.desk.exists() and any(self.desk.iterdir()))

    def test_desktop_comes_from_windows(self):
        desk = self.sc.known_folder(self.sc.FOLDER_DESKTOP)
        self.assertTrue(desk.is_absolute())
        self.assertEqual(self.sc.places(self.desk, self.start), [self.desk, self.start])

    def test_icon_is_the_projects_own(self):
        ico = (ROOT / "assets" / "app.ico").read_bytes()
        self.assertEqual(ico[:4], b"\x00\x00\x01\x00")                    # a Windows icon file
        self.assertGreaterEqual(int.from_bytes(ico[4:6], "little"), 5)    # several sizes, 16 to 256


if __name__ == "__main__":
    unittest.main()
