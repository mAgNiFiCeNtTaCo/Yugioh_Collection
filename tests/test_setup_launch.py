"""launch.pyw for the installer (station H4): --stop --quiet says nothing, and --only-this-copy stops the app only
when the app answering is this copy (asked through GET /api/setup/where on a real server, port 5689, temp data).
No window opens and no message box shows."""
from __future__ import annotations

import importlib.util
import io
import os
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
PORT = 5689                                    # this station's port only

_NO_BOXES = mock.patch.dict(os.environ, {"YGOCOL_NO_DIALOG": "1", "YGOCOL_OFFLINE": "1"})


def setUpModule():
    _NO_BOXES.start()


def tearDownModule():
    _NO_BOXES.stop()


def load_launch(data_dir, port=PORT):
    env = {"YGOCOL_PORT": str(port), "YGOCOL_DATA": str(data_dir), "YGOCOL_NO_DIALOG": "1"}
    with mock.patch.dict(os.environ, env):
        spec = importlib.util.spec_from_file_location("launch_setup_test", ROOT / "launch.pyw")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    return mod


class QuietStopTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.launch = load_launch(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def run_main(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            self.launch.main(list(args))
        return out.getvalue()

    def test_quiet_stop_says_nothing(self):
        self.launch.running = lambda: None
        self.assertEqual(self.run_main("--stop", "--quiet"), "")
        self.launch.SILENT = False
        self.assertIn("was not running", self.run_main("--stop"))

    def test_another_copy_is_left_running(self):
        self.launch.running = lambda: True
        self.launch.this_copy = lambda: False
        self.launch.stop = mock.Mock(return_value=True)
        said = self.run_main("--stop", "--only-this-copy")
        self.launch.stop.assert_not_called()
        self.assertIn("Another copy", said)

    def test_this_copy_is_stopped(self):
        self.launch.running = lambda: True
        self.launch.this_copy = lambda: True
        self.launch.stop = mock.Mock(return_value=True)
        self.run_main("--stop", "--quiet", "--only-this-copy")
        self.launch.stop.assert_called_once()

    def test_this_copy_asks_the_real_server(self):
        from ygocol import paths, server
        srv = server.make_server(PORT, self._tmp.name)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            self.assertTrue(self.launch.this_copy())
            with mock.patch.object(paths, "ROOT", Path(self._tmp.name)):
                self.assertFalse(self.launch.this_copy())            # an app in another folder
        finally:
            srv.close()
            paths.set_data_dir(None)
        self.assertFalse(self.launch.this_copy())                    # nothing on the port

    def test_the_short_and_long_spelling_of_one_folder_match(self):
        import ctypes
        buf = ctypes.create_unicode_buffer(1024)
        ctypes.windll.kernel32.GetShortPathNameW(str(ROOT), buf, 1024)
        short = buf.value or str(ROOT)
        answer = mock.Mock(status=200)
        answer.read.return_value = ('{"app_folder": %s}' % __import__("json").dumps(short)).encode()
        with mock.patch("http.client.HTTPConnection") as conn:
            conn.return_value.getresponse.return_value = answer
            self.assertTrue(self.launch.this_copy())


if __name__ == "__main__":
    unittest.main()
