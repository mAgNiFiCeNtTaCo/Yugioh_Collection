"""net.py: refusal list, allowlist, per-host gap, retries, blocks, cache. No network."""
from __future__ import annotations

import unittest

from test_data_helpers import DataCase

from ygocol import net

OK_URL = "https://tcgcsv.com/last-updated.txt"


class NetTests(DataCase):
    def test_refusal_list(self):
        for url in ("https://www.tcgplayer.com/product/1", "https://tcgplayer.com/", "https://api.ebay.com/x",
                    "https://www.ebay.com/sch/i.html", "https://tcgplayer-cdn.tcgplayer.com/product/1_400w.jpg",
                    "https://www.yugioh-card.com/en/limited/", "https://www.db.yugioh-card.com/yugiohdb/",
                    "https://www.cardmarket.com/en/YuGiOh", "https://downloads.s3.cardmarket.com/x.json",
                    "https://www.pricecharting.com/game/yugioh/x", "https://pricecharting.com/api/product"):
            with self.assertRaises(net.Refused, msg=url):
                self.client.get(url)
        self.assertEqual(self.web.calls, [])                 # nothing left the PC

    def test_pricecharting_api_is_the_one_exception(self):
        self.assertEqual(net.check_url("https://www.pricecharting.com/api/product?t=x&id=1"),
                         "www.pricecharting.com")

    def test_unknown_host_and_plain_http_refused(self):
        for url in ("https://example.com/", "http://tcgcsv.com/last-updated.txt", "https://tcgcsv.com:8443/x",
                    "https://evil.example/tcgcsv.com", "https://tcgcsv.com.evil.example/", "file:///C:/x",
                    "https://user:pw@tcgcsv.com/x"):
            with self.assertRaises(net.Refused, msg=url):
                self.client.get(url)
        self.assertEqual(self.web.calls, [])

    def test_named_user_agent(self):
        self.web.routes[OK_URL] = "2026-12-08T20:09:21+0000"
        self.client.get(OK_URL)
        agent = self.web.headers_seen[0]["User-Agent"]
        self.assertRegex(agent, r"^YugiohCollection/\d+\.\d+")

    def test_rate_gap_is_honoured(self):
        self.web.routes["https://tcgcsv.com/*"] = "x"
        self.web.routes["https://images.ygoprodeck.com/*"] = "x"
        for i in range(5):
            self.client.get("https://tcgcsv.com/tcgplayer/2/%d/prices" % i)
        gaps = [b - a for a, b in zip(self.web.times, self.web.times[1:])]
        self.assertEqual(len(gaps), 4)
        self.assertTrue(all(g >= 0.12 for g in gaps), gaps)   # the contract: at least 120 ms
        self.web.times.clear()
        for i in range(9):
            self.client.get("https://images.ygoprodeck.com/images/cards_small/%d.jpg" % i)
        span = self.web.times[-1] - self.web.times[0]
        self.assertGreaterEqual(span, 1.0)                    # 9 pictures need at least a second: 8 a second

    def test_gap_is_per_host(self):
        self.web.routes["https://tcgcsv.com/*"] = "x"
        self.web.routes["https://api.frankfurter.dev/*"] = "x"
        self.client.get("https://api.frankfurter.dev/v1/latest")
        self.client.get("https://tcgcsv.com/a")
        self.assertEqual(self.clock.sleeps, [])               # two hosts: no waiting on each other

    def test_retry_on_5xx_then_success(self):
        replies = [(503, b""), (500, b""), "fine"]
        self.web.routes[OK_URL] = lambda url: replies.pop(0)
        self.assertEqual(self.client.get_text(OK_URL), "fine")
        self.assertEqual(len(self.web.calls), 3)

    def test_retry_on_timeout_gives_up_with_plain_words(self):
        self.web.routes[OK_URL] = TimeoutError("slow")
        with self.assertRaises(net.NetError) as cm:
            self.client.get(OK_URL)
        self.assertIn("Could not reach tcgcsv.com", str(cm.exception))
        self.assertEqual(len(self.web.calls), 4)              # one try and three retries

    def test_429_stops_at_once_and_is_not_worked_around(self):
        self.web.routes[OK_URL] = (429, b"")
        with self.assertRaises(net.Blocked):
            self.client.get(OK_URL)
        self.assertEqual(len(self.web.calls), 1)              # no retry
        self.web.routes[OK_URL] = "back"
        with self.assertRaises(net.Blocked):                  # the host stays off limits for this run
            self.client.get(OK_URL)
        self.assertEqual(len(self.web.calls), 1)
        self.clock.now += net.BLOCK_SECONDS + 1
        self.assertEqual(self.client.get_text(OK_URL), "back")

    def test_403_is_a_block_and_404_is_not_retried(self):
        self.web.routes[OK_URL] = (403, b"")
        with self.assertRaises(net.Blocked):
            self.client.get(OK_URL)
        other = "https://db.ygoprodeck.com/api/v7/nothing.php"
        with self.assertRaises(net.NetError) as cm:
            self.client.get(other)
        self.assertEqual(cm.exception.status, 404)
        self.assertEqual(self.web.count("nothing.php"), 1)

    def test_cache_and_cache_tag(self):
        self.web.routes[OK_URL] = "one"
        self.assertFalse(self.client.get(OK_URL, cache_age=3600, cache_tag="a").from_cache)
        self.web.routes[OK_URL] = "two"
        again = self.client.get(OK_URL, cache_age=3600, cache_tag="a")
        self.assertTrue(again.from_cache)
        self.assertEqual(again.text(), "one")
        self.assertEqual(self.client.get(OK_URL, cache_age=3600, cache_tag="b").text(), "two")
        self.assertEqual(self.client.get(OK_URL, cache_age=0, cache_tag="a").text(), "two")   # too old
        self.assertEqual(len(self.web.calls), 3)

    def test_gzip_reply_is_unpacked(self):
        import gzip
        packed = gzip.compress(b'{"a": 1}')
        self.web.routes[OK_URL] = None

        def transport(url, headers, timeout):
            return 200, {"content-encoding": "gzip"}, packed
        client = net.Client(transport=transport, clock=self.clock.clock, sleep=self.clock.sleep)
        self.assertEqual(client.get_json(OK_URL), {"a": 1})

    def test_error_messages_never_carry_the_query(self):
        url = "https://www.pricecharting.com/api/product?t=SECRETKEY123&id=1"
        self.web.routes[url] = (500, b"")
        with self.assertRaises(net.NetError) as cm:
            self.client.get(url)
        self.assertNotIn("SECRETKEY123", str(cm.exception))

    def test_real_transport_is_off_in_tests(self):
        with self.assertRaises(net.NetError):
            net.Client(sleep=lambda s: None).get(OK_URL)


if __name__ == "__main__":
    unittest.main()
