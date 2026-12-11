"""Alert notifications (ygocol/notify.py, ygocol/webpush.py, net.py's sending door): a PC pop-up, the iPhone
through Web Push, the owner's Discord webhook. Temp data folder, fake senders, no network, no pop-ups."""
import json
import os
import unittest
from types import SimpleNamespace
from unittest import mock

import test_core_support as support
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from ygocol import alerts, api_value, db, net, notify, secretstore, settings, webpush

APPLE = "https://web.push.apple.com/QGv1aBcD-efGhIjKlMnOp_qRsTuVwXyZ0123456789"
HOOK = "https://discord.com/api/webhooks/123456789012345678/AbCdEfGhIjKlMnOpQrStUvWxYz_0123456789-xyz"


def a_phone():
    """A made-up phone: its private key (to read what it gets) and its sign-up."""
    key = ec.generate_private_key(ec.SECP256R1())
    raw = webpush._raw_public(key)
    return key, {"endpoint": APPLE, "p256dh": webpush.b64url(raw), "auth": webpush.b64url(os.urandom(16))}


class FakeClient:
    """Stands in for net.Client.post: records what would be sent, answers with the given status."""

    def __init__(self, status=201):
        self.sent, self.status = [], status

    def post(self, url, body, *, headers=None, timeout=30):
        net.check_send_url(url)
        self.sent.append((url, body, headers or {}))
        if not 200 <= self.status < 300:
            raise net.NetError("refused (its code %d)" % self.status, status=self.status)
        return SimpleNamespace(status=self.status)


class WebPush(unittest.TestCase):
    def test_only_the_phone_can_read_the_message(self):
        key, sub = a_phone()
        body = webpush.encrypt(b'{"title": "Price alert"}', sub["p256dh"], sub["auth"])
        self.assertEqual(webpush.decrypt(body, key, sub["auth"]), b'{"title": "Price alert"}')
        other, _ = a_phone()
        with self.assertRaises(Exception):
            webpush.decrypt(body, other, sub["auth"])

    def test_vapid_token_is_signed_by_the_app_key(self):
        private = webpush.new_private_key()
        token = webpush.vapid_token(APPLE, private, now=1_000_000)
        head, claims, sig = token.split(".")
        payload = json.loads(webpush.unb64url(claims))
        self.assertEqual(payload["aud"], "https://web.push.apple.com")
        self.assertEqual(payload["exp"], 1_000_000 + 12 * 3600)
        self.assertTrue(payload["sub"].startswith("https://"))          # never the owner's own address
        raw = webpush.unb64url(sig)
        public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), webpush.unb64url(webpush.public_key_b64(private)))
        public.verify(encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
                      ("%s.%s" % (head, claims)).encode(), ec.ECDSA(hashes.SHA256()))
        headers = webpush.headers(APPLE, private)
        self.assertEqual(headers["Content-Encoding"], "aes128gcm")
        self.assertTrue(headers["Authorization"].startswith("vapid t="))

    def test_a_broken_sign_up_is_refused(self):
        with self.assertRaises(ValueError):
            webpush.check_subscription("abc", "def")


class SendingDoor(unittest.TestCase):
    def test_only_the_notification_places(self):
        self.assertEqual(net.check_send_url(HOOK), "discord.com")
        self.assertEqual(net.check_send_url(APPLE), "web.push.apple.com")
        for bad in ("https://discord.com/channels/1/2", "http://discord.com/api/webhooks/1234567/" + "a" * 30,
                    HOOK + "?wait=true", "https://example.com/api/webhooks/1234567/" + "a" * 30,
                    "https://fcm.googleapis.com/fcm/send/abc"):
            with self.assertRaises(net.Refused, msg=bad):
                net.check_send_url(bad)
        with self.assertRaises(net.Refused):            # never read from
            net.check_url(HOOK)
        with self.assertRaises(net.Refused):            # nothing else is ever posted to
            net.Client(send_transport=lambda *a: (200, {}, b"")).post("https://tcgcsv.com/x", b"")

    def test_post_goes_through_the_send_transport(self):
        seen = []
        client = net.Client(send_transport=lambda url, headers, body, timeout: seen.append((url, body)) or (204, {}, b""),
                            sleep=lambda s: None)
        self.assertEqual(client.post(HOOK, b"{}").status, 204)
        self.assertEqual(seen, [(HOOK, b"{}")])


class MissingRoot(unittest.TestCase):
    def test_a_certificate_failure_is_tried_once_more_with_fetched_roots(self):
        import ssl
        import urllib.error
        calls = []

        def post_once(url, headers, body, timeout, context):
            calls.append(context)
            if len(calls) == 1:
                raise urllib.error.URLError(ssl.SSLCertVerificationError("unable to get local issuer certificate"))
            return 201, {}, b""
        asked = []
        with mock.patch.object(net, "OFFLINE", False), mock.patch.dict(os.environ, {"YGOCOL_OFFLINE": ""}), \
                mock.patch.object(net, "_post_once", post_once), \
                mock.patch.object(net, "_send_context", lambda fetch_roots_for=None: asked.append(fetch_roots_for)):
            self.assertEqual(net._real_send(APPLE, {}, b"x", 5)[0], 201)
        self.assertEqual(asked, [None, "web.push.apple.com"])


class Base(unittest.TestCase):
    def setUp(self):
        self.folder = support.temp_data("ygocol_notify_")
        self.conn = db.connect()
        self.popups = []
        notify.ENABLED = False

    def tearDown(self):
        notify.ENABLED = False
        self.conn.close()
        support.drop_data(self.folder)

    def popup(self, title, body):
        self.popups.append((title, body))

    def event(self, text="Azure Test Wyrm (TSTL-EN001, Ultra Rare) is up 12.0% in 7 days: $10.00 to $11.20 per copy."):
        with self.conn:
            self.conn.execute("INSERT INTO alert_events (alert_id, item_id, at, text, seen) VALUES (1, 1, ?, ?, 0)",
                              (db.now_iso(), text))


class Messages(Base):
    def test_words(self):
        self.assertEqual(notify.message(["A is up 12%."])[0], "Price alert")
        self.assertEqual(notify.message(["Banlist change (TCG) for a card you own: X"])[0], "Banlist alert")
        title, body = notify.message(["line %d" % i for i in range(6)])
        self.assertEqual(title, "6 alerts")
        self.assertIn("And 2 more on the Value tab.", body)


class Sending(Base):
    def test_each_alert_is_sent_once_and_old_ones_never(self):
        self.event("Old alert from before.")
        notify.start()
        self.assertTrue(notify.ENABLED)
        self.assertEqual(notify.send_new(self.conn, popup=self.popup, client=FakeClient())["sent"], 0)
        self.event()
        got = notify.send_new(self.conn, popup=self.popup, client=FakeClient())
        self.assertEqual((got["sent"], got["results"]), (1, {"pc": "sent"}))
        self.assertEqual(self.popups[0][0], "Price alert")
        self.assertIn("up 12.0% in 7 days", self.popups[0][1])
        self.assertEqual(notify.send_new(self.conn, popup=self.popup, client=FakeClient())["sent"], 0)
        self.assertEqual(len(self.popups), 1)

    def test_an_alert_already_seen_on_the_page_is_not_sent(self):
        notify.start()
        self.event()
        self.conn.execute("UPDATE alert_events SET seen = 1")
        self.conn.commit()
        self.assertEqual(notify.send_new(self.conn, popup=self.popup)["sent"], 0)

    def test_pop_ups_can_be_switched_off(self):
        settings.update(self.conn, {"notify_pc": False})
        self.assertEqual(notify.send_test(self.conn, popup=self.popup), {})
        self.assertEqual(self.popups, [])

    def test_the_phone_gets_a_message_only_it_can_read(self):
        key, sub = a_phone()
        notify.public_key()
        notify.add_phone(sub["endpoint"], sub["p256dh"], sub["auth"])
        client = FakeClient()
        results = notify.send_test(self.conn, popup=self.popup, client=client)
        self.assertEqual(results["phone"], "sent")
        url, body, headers = client.sent[0]
        self.assertEqual(url, APPLE)
        self.assertEqual(json.loads(webpush.decrypt(body, key, sub["auth"]))["title"], "Test from Yu-Gi-Oh! Collection")
        self.assertTrue(headers["Authorization"].startswith("vapid t="))

    def test_a_phone_that_signed_out_is_forgotten(self):
        _, sub = a_phone()
        notify.public_key()
        notify.add_phone(sub["endpoint"], sub["p256dh"], sub["auth"])
        results = notify.send_test(self.conn, popup=self.popup, client=FakeClient(status=410))
        self.assertIn("Turn them on again", results["phone"])
        self.assertEqual(notify.status(self.conn)["phones"], 0)

    def test_discord_and_one_place_failing_does_not_stop_the_others(self):
        notify.set_discord(HOOK.replace("discord.com", "discordapp.com"))
        self.assertEqual(secretstore.read()["discord_webhook"], HOOK)          # kept in the one standard form
        client = FakeClient()

        def broken(title, body):
            raise RuntimeError("Windows did not show the pop-up.")
        results = notify.send_test(self.conn, popup=broken, client=client)
        self.assertEqual(results, {"pc": "Windows did not show the pop-up.", "discord": "sent"})
        sent = json.loads(client.sent[0][1])
        self.assertEqual(sent["allowed_mentions"], {"parse": []})
        self.assertIn("**Test from Yu", sent["content"])
        gone = notify.send_test(self.conn, popup=self.popup, client=FakeClient(status=404))
        self.assertIn("no longer exists", gone["discord"])

    def test_addresses_are_checked_and_never_shown_back(self):
        for bad in ("", "hello", "https://discord.com/channels/1/2", "https://evil.example/api/webhooks/1/abc"):
            with self.assertRaises(notify.NotifyError):
                notify.set_discord(bad)
        with self.assertRaises(notify.NotifyError):
            notify.add_phone("https://fcm.googleapis.com/fcm/send/abcdef", "x", "y")
        notify.set_discord(HOOK)
        status = notify.status(self.conn)
        self.assertTrue(status["discord"])
        self.assertNotIn("webhooks", json.dumps(status))
        notify.drop_discord()
        self.assertFalse(notify.status(self.conn)["discord"])

    def test_tests_and_copies_never_send(self):
        self.assertFalse(notify.ENABLED)
        with mock.patch("threading.Thread") as thread:
            notify.soon()
        thread.assert_not_called()

    def test_alerts_check_asks_for_sending(self):
        with mock.patch.object(notify, "soon") as soon, \
                mock.patch.object(alerts, "_fired", return_value=(set(), set())), \
                mock.patch.object(alerts, "_banlist_changes", return_value=None), \
                mock.patch.object(alerts, "_split_changes", return_value=("TCG", [{"card_id": 1}])), \
                mock.patch.object(alerts, "_read_change", return_value=(1, "Unlimited", "Forbidden")):
            seed = support.seed(self.conn)
            from ygocol import collection
            collection.add_item(self.conn, {"printing_id": seed["ultra"]})
            card_id = self.conn.execute("SELECT card_id FROM printings WHERE printing_id = ?", (seed["ultra"],)).fetchone()[0]
            with mock.patch.object(alerts, "_read_change", return_value=(card_id, "Unlimited", "Forbidden")):
                self.conn.execute("INSERT INTO alerts (kind, enabled, created_at) VALUES ('banlist', 1, ?)", (db.now_iso(),))
                self.conn.commit()
                self.assertEqual(alerts.check(self.conn), 1)
        soon.assert_called_once()

    def test_page_routes(self):
        ctx = SimpleNamespace(conn=self.conn, params={}, query={}, json={"url": HOOK}, body=b"", headers={}, via="pc")
        self.assertTrue(api_value.put_notify_discord(ctx)["discord"])
        ctx.json = {"url": "nope"}
        with self.assertRaises(Exception) as caught:
            api_value.put_notify_discord(ctx)
        self.assertEqual(getattr(caught.exception, "status", None), 400)
        self.assertFalse(api_value.delete_notify_discord(ctx)["discord"])
        with mock.patch.object(notify, "show_popup", self.popup):
            self.assertEqual(api_value.post_notify_test(ctx)["results"], {"pc": "sent"})


class PhoneRoute(unittest.TestCase):
    """The phone page's sign-up, through the real phone listener (port 5687, fake app behind it)."""

    def setUp(self):
        from test_phone_support import Running, sign_in, temp_data
        self.data = temp_data()
        support.paths.set_data_dir(self.data)
        self.run_ = Running(self.data)
        self.cookie, _, _ = sign_in(self.run_)

    def tearDown(self):
        from test_phone_support import forget
        self.run_.close()
        forget(self.data)

    def test_sign_up_and_off(self):
        from test_phone_support import call
        status, _, _ = call("GET", "/api/phone/push")
        self.assertEqual(status, 401)                                   # signed-in phones only
        status, _, got = call("GET", "/api/phone/push", cookie=self.cookie)
        self.assertEqual((status, got["on"]), (200, False))
        self.assertEqual(len(webpush.unb64url(got["key"])), 65)
        _, sub = a_phone()
        status, _, got = call("POST", "/api/phone/push", cookie=self.cookie,
                              json_body={"endpoint": sub["endpoint"], "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]}})
        self.assertEqual((status, got["on"]), (200, True))
        _, _, got = call("GET", "/api/phone/push?endpoint=" + sub["endpoint"], cookie=self.cookie)
        self.assertTrue(got["on"])
        status, _, got = call("POST", "/api/phone/push", cookie=self.cookie,
                              json_body={"endpoint": "https://fcm.googleapis.com/fcm/send/x", "keys": {"p256dh": "a", "auth": "b"}})
        self.assertEqual(status, 400)
        self.assertIn("iPhone", got["error"])
        call("POST", "/api/phone/push", cookie=self.cookie, json_body={"endpoint": sub["endpoint"], "off": True})
        self.assertFalse(notify.phone_known(sub["endpoint"]))


if __name__ == "__main__":
    unittest.main()
