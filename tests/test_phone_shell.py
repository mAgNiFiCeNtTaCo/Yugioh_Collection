"""The phone page's files: the service-worker version guard, what the service worker keeps, no outside
addresses, the IndexedDB rule, and the set-up tool (canned Tailscale answers, never the PIN)."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from ygocol import paths, phone

from test_phone_support import forget, temp_data

ROOT = Path(__file__).resolve().parent.parent
# The only outside addresses in the phone page: the same look-up links the PC page has (card.js), each opened
# by the owner in Safari. Nothing is fetched from them.
LOOKUPS = {"https://www.ebay.com/sch/i.html?_nkw=", "https://www.pricecharting.com/search-products?type=prices&q=",
           "https://yuyu-tei.jp/sell/ygo/s/search?search_word=", "https://www.google.com/search?q="}
_spec = importlib.util.spec_from_file_location("phone_setup_tool", ROOT / "tools" / "phone_setup.py")
phone_setup = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(phone_setup)


class ShellGuardTests(unittest.TestCase):
    def test_files_did_not_change_under_the_same_version(self):
        """Fails when a phone page file changed but VERSION in web/phone/sw.js did not. A phone keeps the old
        files until the version changes. Fix: give VERSION a new number, then run
        python tools/phone_setup.py --stamp-shell"""
        lock = json.loads(phone.shell_lock_path().read_text(encoding="utf-8"))
        self.assertEqual(lock["version"], phone.shell_version(),
                         "VERSION in sw.js changed: run  python tools/phone_setup.py --stamp-shell")
        self.assertEqual(lock["sha256"], phone.shell_fingerprint(),
                         "Phone page files changed under version %s. Give VERSION in web/phone/sw.js a new "
                         "number, then run  python tools/phone_setup.py --stamp-shell" % lock["version"])

    def test_the_guard_sees_a_change_and_the_stamp_tool_refuses_it(self):
        temp = Path(tempfile.mkdtemp(prefix="ygocol-phone-web-"))
        real = paths.WEB_DIR
        try:
            shutil.copytree(real / "phone", temp / "phone")
            (temp / "js").mkdir()
            for f in (real / "js").glob("phone*.js"):
                shutil.copy(f, temp / "js" / f.name)
            paths.WEB_DIR = temp
            before = phone.shell_fingerprint()
            self.assertEqual(before, json.loads(phone.shell_lock_path().read_text(encoding="utf-8"))["sha256"])
            for name in ("js/phone-queue.js", "phone/phone.css", "phone/index.html", "phone/sw.js"):
                target = temp / name
                kept = target.read_bytes()
                target.write_bytes(kept + b"\n/* changed */\n")
                self.assertNotEqual(phone.shell_fingerprint(), before, name)
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(phone_setup.stamp_shell(), 1, name)       # same version: refused
                self.assertIn("new number", out.getvalue())
                target.write_bytes(kept)
            self.assertEqual(phone.shell_fingerprint(), before)
            sw = temp / "phone" / "sw.js"                                      # a new version may be recorded
            sw.write_text(sw.read_text(encoding="utf-8").replace(phone.shell_version(), "ygocol-phone-v999"),
                          encoding="utf-8", newline="\n")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(phone_setup.stamp_shell(), 0)
            lock = json.loads(phone.shell_lock_path().read_text(encoding="utf-8"))
            self.assertEqual((lock["version"], lock["sha256"]), ("ygocol-phone-v999", phone.shell_fingerprint()))
        finally:
            paths.WEB_DIR = real
            shutil.rmtree(temp, ignore_errors=True)

    def test_service_worker_keeps_the_page_files_and_nothing_else(self):
        text = (paths.WEB_DIR / "phone" / "sw.js").read_text(encoding="utf-8")
        block = re.search(r"const SHELL = \[(.*?)\];", text, re.S).group(1)
        kept = set(re.findall(r"'([^']+)'", block))
        served = set(phone.shell_files()) - {"/sw.js"}
        self.assertEqual(kept, served)                 # every page file is kept, and each kept file is served
        self.assertFalse([u for u in kept if u.startswith(("/api", "/img", "/photo"))])
        self.assertIn("!SHELL.includes(url.pathname)) return;", text)          # anything else: plain network
        self.assertIn("req.method !== 'GET'", text)
        self.assertIn("skipWaiting", text)
        self.assertIn("clients.claim", text)
        self.assertIn("cache: 'reload'", text)
        page = (paths.WEB_DIR / "js" / "phone.js").read_text(encoding="utf-8")
        self.assertIn("controllerchange", page)
        self.assertIn("reg.update()", page)

    def test_no_outside_addresses_and_no_inline_code(self):
        for url, path in phone.shell_files().items():
            if path.suffix == ".png":
                continue
            text = path.read_text(encoding="utf-8")
            found = [u for u in re.findall(r"https?://[^\s'\"`)]+", text) if u != "http://www.w3.org/2000/svg"]
            if url == "/js/phone-lookup.js":       # look-up links the owner opens in Safari; nothing is fetched
                found = [u for u in found if u not in LOOKUPS]
            self.assertEqual(found, [], url)
            self.assertNotIn("//cdn", text, url)
        html = (paths.WEB_DIR / "phone" / "index.html").read_text(encoding="utf-8")
        self.assertNotRegex(html, r"<script(?![^>]*\bsrc=)")                   # the CSP allows no inline script
        self.assertNotRegex(html, r"\sstyle=|<style|\son[a-z]+=")
        self.assertIn('capture="environment"', html)
        self.assertIn("multiple", html)
        self.assertIn("apple-touch-icon", html)
        manifest = json.loads((paths.WEB_DIR / "phone" / "manifest.webmanifest").read_text(encoding="utf-8"))
        self.assertEqual(manifest["display"], "standalone")
        for icon in manifest["icons"]:
            self.assertIn(icon["src"], phone.shell_files())
        self.assertEqual((paths.WEB_DIR / "phone" / "icon-180.png").read_bytes()[:8], b"\x89PNG\r\n\x1a\n")

    def test_indexeddb_stays_at_version_1(self):
        text = (paths.WEB_DIR / "js" / "phone-queue.js").read_text(encoding="utf-8")
        opens = re.findall(r"indexedDB\.open\(([^)]*)\)", text)
        self.assertEqual(opens, ["name, 1"])
        self.assertEqual(len(set(re.findall(r"'(ygocol-phone-[a-z]+)'", text))), 2)      # two databases
        self.assertLess(text.index("await pics.put("), text.index("await lines.put({"))  # bytes before the line
        self.assertIn("'X-Client-Id': line.id", text)
        self.assertNotIn("toBlob", text)                                       # the photo is sent as it is


class SetupToolTests(unittest.TestCase):
    STATUS = {"BackendState": "Running", "Self": {"DNSName": "TestPC.tail0000.ts.net."},
              "CertDomains": ["testpc.tail0000.ts.net"]}
    SERVE_OURS = {"TCP": {"5681": {"HTTPS": True}},
                  "Web": {"testpc.tail0000.ts.net:5681": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:5681"}}}}}
    SERVE_OTHER = {"TCP": {"5681": {"HTTPS": True}, "8743": {"HTTPS": True}},
                   "Web": {"testpc.tail0000.ts.net:5681": {"Handlers": {"/": {"Path": "C:\\some\\folder"}}}}}

    def test_reads_tailscales_answers(self):
        info = phone_setup.describe(self.STATUS, {})
        self.assertEqual((info["name"], info["running"], info["https"]), ("testpc.tail0000.ts.net", True, True))
        self.assertFalse(info["serve"]["ours"])
        text = "\n".join(phone_setup.commands(info))
        self.assertIn("tailscale serve --bg --https=5681 http://127.0.0.1:5681", text)
        self.assertIn("https://testpc.tail0000.ts.net:5681/", text)

        info = phone_setup.describe(self.STATUS, self.SERVE_OURS)
        self.assertTrue(info["serve"]["ours"])
        self.assertIn("Nothing to run", "\n".join(phone_setup.commands(info)))
        self.assertIn("https://testpc.tail0000.ts.net:5681/", "\n".join(phone_setup.check_lines(info)))

        info = phone_setup.describe(self.STATUS, self.SERVE_OTHER)             # the port points elsewhere
        self.assertFalse(info["serve"]["ours"])
        text = "\n".join(phone_setup.commands(info))
        self.assertIn("already used", text)
        self.assertNotIn("--bg", text)

        info = phone_setup.describe({"BackendState": "Running", "Self": {"DNSName": "testpc.tail0000.ts.net."},
                                     "CertDomains": None}, {})
        self.assertIsNone(info["https"])
        info = phone_setup.describe({"BackendState": "Stopped", "Self": {}}, None)
        self.assertEqual((info["name"], info["running"]), (None, False))

    def test_name_must_be_a_real_tailnet_name(self):
        for bad in ("evil.example.com.", "", "ts.net", "a b.ts.net", "x.ts.net.evil.com", None, 7):
            self.assertIsNone(phone.tailnet_name({"Self": {"DNSName": bad}}), bad)
        self.assertEqual(phone.tailnet_name({"Self": {"DNSName": "My-PC.Tail12ab.ts.net."}}), "my-pc.tail12ab.ts.net")
        self.assertIsNone(phone.tailnet_name({}))

    def test_prints_commands_and_never_the_pin(self):
        data = temp_data()
        real_look = phone_setup.look
        try:
            paths.set_data_dir(data)
            pin = phone.state().new_pin()
            phone_setup.look = lambda: phone_setup.describe(self.STATUS, {})   # the test never asks Tailscale
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(phone_setup.main([]), 0)
                self.assertEqual(phone_setup.main(["--check"]), 0)
                self.assertEqual(phone_setup.main(["--print-commands"]), 0)
            text = out.getvalue()
            self.assertIn("tailscale serve --bg --https=5681", text)
            self.assertIn("Tailscale installed", text)
            self.assertNotIn(pin, text)
            source = (ROOT / "tools" / "phone_setup.py").read_text(encoding="utf-8")
            self.assertNotIn("subprocess", source)                             # it only reads, through phone.py
            self.assertNotIn("phone_pin", source)
        finally:
            phone_setup.look = real_look
            forget(data)


if __name__ == "__main__":
    unittest.main()
