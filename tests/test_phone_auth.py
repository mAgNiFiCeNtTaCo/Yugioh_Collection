"""Phone listener: PIN, lock-out, cookie, Host and Origin checks, the route allowlist, PC-only routes."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

from ygocol import db, paths, phone

from test_phone_support import PC_ONLY, PORT, TAILNET, Running, call, forget, sign_in, temp_data

HAVE_SERVER = importlib.util.find_spec("ygocol.server") is not None


class Base(unittest.TestCase):
    loopback = False

    def setUp(self):
        self.data = temp_data()
        self.run_ = Running(self.data, allow_loopback=self.loopback)
        self.fake = self.run_.fake
        self.state = self.run_.state

    def tearDown(self):
        self.run_.close()
        forget(self.data)


class PinTests(Base):
    def test_no_pin_yet(self):
        status, _, data = call("POST", "/api/phone/login", json_body={"pin": "123456"})
        self.assertEqual(status, 409)
        self.assertIn("New PIN", data["error"])

    def test_right_pin_gives_a_strict_cookie(self):
        pin = self.state.new_pin()
        self.assertRegex(pin, r"^[0-9]{6}$")
        status, heads, data = call("POST", "/api/phone/login", json_body={"pin": pin})
        self.assertEqual((status, data), (200, {"ok": True}))
        cookie = heads["set-cookie"]
        for part in ("HttpOnly", "Secure", "SameSite=Strict", "Path=/", "Max-Age=%d" % (30 * 86400)):
            self.assertIn(part, cookie)
        first = cookie.split(";")[0]
        self.assertEqual(call("GET", "/api/lists")[0], 401)                       # no cookie: refused
        self.assertEqual(call("GET", "/api/lists", cookie=first)[0], 200)         # with it: answered
        self.assertEqual(call("GET", "/api/lists", cookie=phone.COOKIE + "=not-the-token")[0], 401)

    def test_wrong_pin_then_lock_out_for_15_minutes(self):
        pin = self.state.new_pin()
        wrong = "%06d" % ((int(pin) + 1) % 10 ** 6)
        for left in (4, 3, 2, 1):
            status, _, data = call("POST", "/api/phone/login", json_body={"pin": wrong})
            self.assertEqual(status, 401)
            self.assertIn(str(left), data["error"])
        status, _, data = call("POST", "/api/phone/login", json_body={"pin": wrong})      # the 5th
        self.assertEqual(status, 429)
        self.assertIn("15 minutes", data["error"])
        status, heads, _ = call("POST", "/api/phone/login", json_body={"pin": pin})       # right PIN, still locked
        self.assertEqual(status, 429)
        self.assertNotIn("set-cookie", heads)
        real = self.state.now
        self.state.now = lambda: real() + 14 * 60
        self.assertEqual(call("POST", "/api/phone/login", json_body={"pin": pin})[0], 429)
        self.state.now = lambda: real() + 15 * 60 + 2
        self.assertEqual(call("POST", "/api/phone/login", json_body={"pin": pin})[0], 200)

    def test_a_right_pin_resets_the_count(self):
        pin = self.state.new_pin()
        wrong = "%06d" % ((int(pin) + 7) % 10 ** 6)
        for _ in range(4):
            self.assertEqual(call("POST", "/api/phone/login", json_body={"pin": wrong})[0], 401)
        self.assertEqual(call("POST", "/api/phone/login", json_body={"pin": pin})[0], 200)
        for _ in range(4):
            self.assertEqual(call("POST", "/api/phone/login", json_body={"pin": wrong})[0], 401)

    def test_odd_pin_values_are_refused(self):
        self.state.new_pin()
        for bad in ({"pin": 123456}, {"pin": None}, {"pin": "1" * 500}, {}, [], "123456"):
            status, _, _ = call("POST", "/api/phone/login", json_body=bad)
            self.assertIn(status, (400, 401), bad)
        status, _, _ = call("POST", "/api/phone/login", body=b"{not json", headers={"Content-Type": "application/json"})
        self.assertEqual(status, 400)

    def test_token_is_kept_hashed_and_pin_only_in_secrets(self):
        secrets_file = Path(self.data) / "secrets.json"
        secrets_file.write_text(json.dumps({"other_key": "keep-me"}), encoding="utf-8")
        cookie, token, pin = sign_in(self.run_)
        state_text = (Path(self.data) / phone.STATE_FILE).read_text(encoding="utf-8")
        self.assertNotIn(token, state_text)
        self.assertIn(hashlib.sha256(token.encode()).hexdigest(), state_text)
        self.assertNotIn(pin, state_text)
        saved = json.loads(secrets_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["phone_pin"], pin)
        self.assertEqual(saved["other_key"], "keep-me")                # another station's secret is untouched

    def test_a_broken_secrets_file_is_not_overwritten(self):
        secrets_file = Path(self.data) / "secrets.json"
        secrets_file.write_text("{broken", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.state.new_pin()
        self.assertEqual(secrets_file.read_text(encoding="utf-8"), "{broken")

    def test_new_pin_signs_every_phone_out(self):
        cookie, _, old = sign_in(self.run_)
        self.assertEqual(call("GET", "/api/lists", cookie=cookie)[0], 200)
        new = self.state.new_pin()
        self.assertEqual(call("GET", "/api/lists", cookie=cookie)[0], 401)
        if new != old:
            self.assertEqual(call("POST", "/api/phone/login", json_body={"pin": old})[0], 401)

    def test_cookie_lasts_through_a_restart_and_ends_after_30_days(self):
        cookie, _, _ = sign_in(self.run_)
        self.run_.close()
        phone._states.clear()                                          # as if the app was closed
        self.run_ = Running(self.data, self.fake)
        self.assertEqual(call("GET", "/api/lists", cookie=cookie)[0], 200)
        state = self.run_.state
        real = state.now
        state.now = lambda: real() + 29 * 86400
        self.assertEqual(call("GET", "/api/lists", cookie=cookie)[0], 200)
        state.now = lambda: real() + 30 * 86400 + 60
        self.assertEqual(call("GET", "/api/lists", cookie=cookie)[0], 401)

    def test_sign_out(self):
        cookie, _, _ = sign_in(self.run_)
        status, heads, _ = call("POST", "/api/phone/logout", cookie=cookie, json_body={})
        self.assertEqual(status, 200)
        self.assertIn("Max-Age=0", heads["set-cookie"])
        self.assertEqual(call("GET", "/api/lists", cookie=cookie)[0], 401)

    def test_session_route_says_little_before_sign_in(self):
        status, _, data = call("GET", "/api/phone/session")
        self.assertEqual(status, 200)
        self.assertFalse(data["signed_in"])
        self.assertNotIn("scanner", data)
        cookie, _, _ = sign_in(self.run_)
        self.fake.scanner = "loading"
        data = call("GET", "/api/phone/session", cookie=cookie)[2]
        self.assertTrue(data["signed_in"])
        self.assertEqual(data["scanner"], "loading")


class HostTests(Base):
    def test_only_the_exact_tailnet_name_is_accepted(self):
        self.assertEqual(call("GET", "/api/phone/ping")[0], 200)                       # proof: the right Host works
        self.assertEqual(call("GET", "/api/phone/ping", host=TAILNET)[0], 200)
        self.assertEqual(call("GET", "/api/phone/ping", host=TAILNET.upper() + ":%d" % PORT)[0], 200)
        look_alikes = [
            TAILNET + ".evil.example:%d" % PORT, "evil" + TAILNET + ":%d" % PORT, "x." + TAILNET + ":%d" % PORT,
            TAILNET[:-1] + ":%d" % PORT, TAILNET + ":%d" % (PORT + 1), TAILNET + ":80", TAILNET + ":",
            TAILNET.replace("tail0000", "tail0001") + ":%d" % PORT, "testpc:%d" % PORT, "127.0.0.1:%d" % PORT,
            "localhost:%d" % PORT, "127.0.0.1", "", TAILNET + ":%d@evil.example" % PORT,
            "evil.example", TAILNET + " :%d" % PORT + "x",
        ]
        for host in look_alikes:
            status, _, body = call("GET", "/api/phone/ping", host=host)
            self.assertEqual(status, 403, host)
            self.assertEqual(call("GET", "/", host=host)[0], 403, host)
        self.assertEqual(call("GET", "/api/phone/ping", host=None)[0], 403)            # no Host at all

    def test_no_tailnet_name_known_means_nobody_gets_in(self):
        self.run_.server.tailnet = None
        self.assertEqual(call("GET", "/api/phone/ping")[0], 403)
        self.assertEqual(call("GET", "/api/phone/ping", host="127.0.0.1:%d" % PORT)[0], 403)

    def test_changing_requests_need_our_own_origin(self):
        pin = self.state.new_pin()
        good = "https://%s:%d" % (TAILNET, PORT)
        for origin in ("https://evil.example", "null", "http://%s:%d" % (TAILNET, PORT),
                       "https://%s.evil.example:%d" % (TAILNET, PORT), "https://%s" % TAILNET):
            status, heads, _ = call("POST", "/api/phone/login", json_body={"pin": pin}, headers={"Origin": origin})
            self.assertEqual(status, 403, origin)
            self.assertNotIn("set-cookie", heads)
        status, _, _ = call("POST", "/api/phone/login", json_body={"pin": pin},
                            headers={"Origin": good, "Sec-Fetch-Site": "cross-site"})
        self.assertEqual(status, 403)
        status, _, _ = call("POST", "/api/phone/login", json_body={"pin": pin},
                            headers={"Origin": good, "Sec-Fetch-Site": "same-origin"})
        self.assertEqual(status, 200)

    def test_security_headers_and_no_cors(self):
        _, heads, _ = call("GET", "/")
        self.assertIn("default-src 'self'", heads["content-security-policy"])
        self.assertEqual(heads["x-content-type-options"], "nosniff")
        self.assertNotIn("access-control-allow-origin", heads)
        _, heads, _ = call("GET", "/api/phone/ping", headers={"Origin": "https://evil.example"})
        self.assertNotIn("access-control-allow-origin", heads)


class LoopbackTests(Base):
    loopback = True

    def test_loopback_host_only_when_switched_on_for_tests(self):
        self.assertEqual(call("GET", "/api/phone/ping", host="127.0.0.1:%d" % PORT)[0], 200)
        self.assertEqual(call("GET", "/api/phone/ping", host="localhost:%d" % PORT)[0], 403)


class AllowlistTests(Base):
    def test_allowed_routes_answer_and_everything_else_is_404(self):
        cookie, _, _ = sign_in(self.run_)
        scan_id = self.fake.add_ready_scan("p.png")
        allowed = [("GET", "/api/lists"), ("GET", "/api/scan/pending"), ("GET", "/api/scan/batch/ready"),
                   ("GET", "/api/scan/%d" % scan_id), ("GET", "/api/ref/search?q=test"), ("GET", "/api/ref/card/1001"),
                   ("GET", "/api/ref/by-code?code=TEST-EN001"), ("GET", "/api/ref/rarities"),
                   ("GET", "/api/phone/recent"), ("GET", "/api/phone/session"), ("GET", "/api/phone/ping")]
        for method, path in allowed:                                   # proof first: the port does answer routes
            self.assertEqual(call(method, path, cookie=cookie)[0], 200, path)
        self.assertEqual(call("POST", "/api/scan/%d/discard" % scan_id, cookie=cookie, json_body={})[0], 200)
        self.assertEqual(self.fake.discards, [scan_id])

        # the fake app HAS these routes (a direct call answers), yet the phone port says 404 for each
        self.assertEqual(self.fake.pc_only(SimpleNamespace(path="direct")), {"secret": "pc only"})
        self.fake.pc_only_calls.clear()
        for method, pattern in PC_ONLY + [(m, p) for m, p, _ in phone.ROUTES]:
            path = pattern.replace("{item_id}", "1").replace("{list_id}", "1").replace("{printing_id}", "1")
            body = {} if method in ("POST", "PUT", "PATCH") else None
            status, _, data = call(method, path, cookie=cookie, json_body=body)
            self.assertEqual(status, 404, "%s %s" % (method, path))
            self.assertNotIn("secret", json.dumps(data))
        self.assertEqual(self.fake.pc_only_calls, [])                  # no PC-only handler ever ran

        for method, path in [("DELETE", "/api/lists"), ("PUT", "/api/scan/pending"), ("POST", "/api/lists"),
                             ("OPTIONS", "/api/lists"), ("GET", "/api"), ("GET", "/api/"), ("GET", "/api/phone"),
                             ("GET", "/api/phone/status"), ("POST", "/api/phone/pin/new"),
                             ("GET", "/api/scan/1/confirm"), ("GET", "/api/lists/"), ("GET", "/api//lists")]:
            body = {} if method in ("POST", "PUT") else None
            self.assertEqual(call(method, path, cookie=cookie, json_body=body)[0], 404, "%s %s" % (method, path))

    def test_only_the_phone_pages_files_are_served(self):
        web = paths.WEB_DIR
        for path in ("/", "/sw.js", "/phone/phone.css", "/phone/manifest.webmanifest", "/phone/icon-180.png",
                     "/js/phone.js", "/js/phone-queue.js"):
            status, heads, body = call("GET", path)                    # no sign-in needed for the page itself
            self.assertEqual(status, 200, path)
            self.assertTrue(len(body) > 50, path)
        self.assertIn("text/javascript", call("GET", "/js/phone.js")[1]["content-type"])
        self.assertEqual(call("GET", "/sw.js")[1]["cache-control"], "no-store")
        self.assertTrue((web / "phone" / phone.SHELL_LOCK).is_file())  # it exists on disk, and is still not served
        others = ["/phone/" + phone.SHELL_LOCK, "/index.html", "/phone/index.html", "/phone/sw.js", "/phone/",
                  "/phone", "/js/", "/js/api.js", "/js/collection.js", "/css/app.css", "/guide/rarities.json",
                  "/../ygocol/phone.py", "/phone/../../ygocol/phone.py", "/phone/..%2f..%2fygocol%2fphone.py",
                  "/phone/%2e%2e/%2e%2e/CONTRACT.md", "/js/phone.js/", "/js/..\\phone.js", "/secrets.json",
                  "/phone_state.json", "/collection.db", "/favicon.ico"]
        cookie, _, _ = sign_in(self.run_)
        for path in others:
            self.assertEqual(call("GET", path, cookie=cookie)[0], 404, path)
        if (web / "js" / "api.js").is_file():                          # another station's file: there, not served
            self.assertEqual(call("GET", "/js/api.js", cookie=cookie)[0], 404)
        self.assertEqual(call("POST", "/", cookie=cookie, json_body={})[0], 404)

    def test_recent_items_show_names_and_no_money(self):
        cookie, _, _ = sign_in(self.run_)
        conn = db.connect()
        now = db.now_iso()
        conn.execute("INSERT INTO cards (card_id, name, updated_at) VALUES (1001, 'Test Dragon', ?)", (now,))
        conn.execute("INSERT INTO printings (printing_id, card_id, set_code, rarity, source) "
                     "VALUES (1, 1001, 'TEST-EN001', 'Secret Rare', 'manual')")
        conn.execute("INSERT INTO items (printing_id, edition, quantity, list_id, paid_total_cents, created_at, "
                     "updated_at) VALUES (1, '1st Edition', 3, 1, 98765, ?, ?)", (now, now))
        conn.execute("INSERT INTO items (printing_id, quantity, status, created_at, updated_at) "
                     "VALUES (1, 1, 'deleted', ?, ?)", (now, now))
        conn.close()
        status, _, data = call("GET", "/api/phone/recent?limit=5", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(len(data["items"]), 1)
        row = data["items"][0]
        self.assertEqual((row["name"], row["set_code"], row["rarity"], row["quantity"], row["list_name"]),
                         ("Test Dragon", "TEST-EN001", "Secret Rare", 3, "Binder"))
        self.assertNotIn("98765", json.dumps(data))
        self.assertFalse([k for k in row if "cents" in k])
        self.assertEqual(call("GET", "/api/phone/recent")[0], 401)
        # the phone's profile: ?list= keeps only that list's cards (brief H1)
        self.assertEqual(row["list_id"], 1)
        self.assertEqual(len(call("GET", "/api/phone/recent?list=1", cookie=cookie)[2]["items"]), 1)
        self.assertEqual(call("GET", "/api/phone/recent?list=2", cookie=cookie)[2]["items"], [])
        for bad in ("x", "-1", "1;2", "²", "1" * 13):
            status, _, answer = call("GET", "/api/phone/recent?list=" + quote(bad), cookie=cookie)
            self.assertEqual(status, 400, bad)
            self.assertEqual(answer["error"], "That list is not valid.")


class PcRouteTests(unittest.TestCase):
    """The two routes this module gives the PC port, called the way the PC server calls them."""

    def setUp(self):
        self.data = temp_data()
        paths.set_data_dir(self.data)

    def tearDown(self):
        forget(self.data)

    def ctx(self, via="pc"):
        return SimpleNamespace(conn=None, params={}, query={}, json=None, body=b"", headers={}, via=via)

    def test_status_and_new_pin(self):
        status = phone.pc_status(self.ctx())
        self.assertEqual((status["on"], status["pin_set"], status["address"]), (False, False, None))
        made = phone.pc_new_pin(self.ctx())
        self.assertRegex(made["pin"], r"^[0-9]{6}$")
        status = phone.pc_status(self.ctx())
        self.assertTrue(status["pin_set"])
        self.assertNotIn("pin", [k for k in status if k != "pin_set"])
        self.assertNotIn(made["pin"], json.dumps(status))              # the PIN is shown once, never again
        again = phone.pc_new_pin(self.ctx())
        self.assertRegex(again["pin"], r"^[0-9]{6}$")

    def test_they_refuse_a_phone(self):
        for handler in (phone.pc_status, phone.pc_new_pin):
            with self.assertRaises(Exception) as caught:
                handler(self.ctx("phone"))
            self.assertEqual(caught.exception.status, 404)
        self.assertFalse(phone.state().pin_exists())                   # nothing was made

    def test_status_with_the_listener_running(self):
        run = Running(self.data)
        try:
            phone._running = run.server
            run.server.tailscale_installed, run.server.served = True, True
            run.state.new_pin()
            status = phone.pc_status(self.ctx())
            self.assertTrue(status["on"])
            self.assertEqual(status["address"], "https://%s:%d/" % (TAILNET, PORT))
            run.server.served = False
            status = phone.pc_status(self.ctx())
            self.assertIsNone(status["address"])
            self.assertIn("set-up command", status["note"])
        finally:
            phone._running = None
            run.close()

    def test_start_uses_the_pc_servers_routes_and_closes_with_it(self):
        fake_routes = [SimpleNamespace(method="GET", pattern="/api/lists", handler=lambda ctx: {"lists": []}),
                       SimpleNamespace(method="GET", pattern="/api/settings", handler=lambda ctx: {"x": 1})]
        pc = SimpleNamespace(table=SimpleNamespace(routes=fake_routes), listeners=[])
        real_exe = phone.tailscale_exe
        phone.tailscale_exe = lambda: None                             # the test never asks Tailscale
        try:
            srv = phone.start(pc, port=PORT)
            try:
                self.assertIs(pc.listeners[0], srv)
                self.assertIs(phone._running, srv)
                self.assertEqual(call("GET", "/api/phone/ping")[0], 403)      # no Tailscale name: closed to all
                srv.tailnet = TAILNET
                pin = srv.phone.new_pin()
                _, heads, _ = call("POST", "/api/phone/login", json_body={"pin": pin})
                cookie = heads["set-cookie"].split(";")[0]
                self.assertEqual(call("GET", "/api/lists", cookie=cookie)[0], 200)
                self.assertEqual(call("GET", "/api/settings", cookie=cookie)[0], 404)
            finally:
                srv.close()
            self.assertIsNone(phone._running)
        finally:
            phone.tailscale_exe = real_exe


@unittest.skipUnless(HAVE_SERVER, "server.py (B1) is not there yet")
class RealPcServerTests(unittest.TestCase):
    """The PC server with this module's routes: a phone cookie and the Tailscale name prove nothing there."""

    def setUp(self):
        from ygocol import server
        self.data = temp_data()
        self.pc = server.make_server(PORT, self.data, modules=["ygocol.phone"])
        self.thread = threading.Thread(target=self.pc.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.pc.shutdown()
        self.pc.server_close()
        self.thread.join(5)
        forget(self.data)

    def test_pc_port(self):
        local = "127.0.0.1:%d" % PORT
        status, _, data = call("GET", "/api/phone/status", host=local)
        self.assertEqual(status, 200)
        self.assertFalse(data["pin_set"])
        status, _, made = call("POST", "/api/phone/pin/new", host=local, json_body={},
                               headers={"Origin": "http://" + local})
        self.assertEqual(status, 200)
        self.assertRegex(made["pin"], r"^[0-9]{6}$")
        # a signed-in phone's cookie, sent to the PC port under the Tailscale name: refused before any route
        verdict, token = phone.state().login(made["pin"])
        self.assertEqual(verdict, "ok")
        cookie = "%s=%s" % (phone.COOKIE, token)
        for path in ("/api/phone/status", "/api/phone/session", "/"):
            self.assertEqual(call("GET", path, host=TAILNET + ":%d" % PORT, cookie=cookie)[0], 403, path)
        # and the phone's own sign-in routes do not exist on the PC port
        self.assertEqual(call("GET", "/api/phone/session", host=local, cookie=cookie)[0], 404)
        self.assertEqual(call("POST", "/api/phone/login", host=local, json_body={"pin": made["pin"]},
                              headers={"Origin": "http://" + local})[0], 404)


if __name__ == "__main__":
    unittest.main()
