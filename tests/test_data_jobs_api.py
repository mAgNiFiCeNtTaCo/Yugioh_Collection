"""jobs.py and api_prices.py: the job runner, the refresh job, the routes. No network."""
from __future__ import annotations

import json
import threading
import types
import unittest

from test_data_helpers import TEST_SETS, DataCase, sample, test_cards
from test_data_sources import LIST_1, make_sales_db
from test_data_tcgcsv import LOB_GROUP, RA01_GROUP, STAMP

from ygocol import api_prices, banlist, catalog, db, fx, jobs, net, paths, tcgcsv
from ygocol.sources import pricecharting, status

VER = "https://db.ygoprodeck.com/api/v7/checkDBVer.php"


def ctx_for(conn, json_body=None, query=None, params=None, body=b""):
    return types.SimpleNamespace(conn=conn, params=params or {}, query=query or {}, json=json_body, body=body,
                                 headers={}, via="pc")


def refusal(exc):
    return getattr(exc, "status", None), str(getattr(exc, "message", "") or exc)


class JobTests(DataCase):
    def test_a_job_runs_reports_progress_and_finishes(self):
        seen = []

        def work(progress, a, b=0):
            progress(0.5, "half way")
            seen.append(jobs.get(job_id_box[0]))
            return "added %d" % (a + b)
        job_id_box = [None]
        gate = threading.Event()

        def gated(progress, a, b=0):
            gate.wait(5)
            return work(progress, a, b)
        job_id_box[0] = jobs.submit("test-sum", gated, 2, b=3)
        self.assertIn(jobs.get(job_id_box[0])["state"], ("queued", "running"))
        gate.set()
        done = jobs.wait(job_id_box[0])
        self.assertEqual((done["state"], done["message"], done["progress"]), ("done", "added 5", 1.0))
        self.assertEqual((seen[0]["state"], seen[0]["progress"], seen[0]["message"]), ("running", 0.5, "half way"))
        self.assertEqual(set(done), {"job_id", "name", "state", "progress", "message", "started_at", "finished_at"})
        self.assertRegex(done["started_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        self.assertIn(done, jobs.all())

    def test_one_job_per_name_at_a_time(self):
        gate = threading.Event()
        first = jobs.submit("test-single", lambda progress: gate.wait(5) and "x")
        second = jobs.submit("test-single", lambda progress: "never")
        other = jobs.submit("test-other", lambda progress: "y")
        self.assertEqual(first, second)
        self.assertNotEqual(first, other)
        gate.set()
        jobs.wait(first)
        third = jobs.submit("test-single", lambda progress: "again")       # finished: a new one may start
        self.assertNotEqual(third, first)
        self.assertEqual(jobs.wait(third)["message"], "again")

    def test_a_failed_job_keeps_its_message(self):
        def blocked(progress):
            raise net.Blocked("tcgcsv.com asked us to slow down (HTTP 429).")

        def bug(progress):
            raise KeyError("secret detail")
        a = jobs.wait(jobs.submit("test-blocked", blocked))
        self.assertEqual((a["state"], a["message"]), ("failed", "tcgcsv.com asked us to slow down (HTTP 429)."))
        with self.assertLogs("ygocol.jobs", level="ERROR"):
            b = jobs.wait(jobs.submit("test-bug", bug))
        self.assertEqual(b["state"], "failed")
        self.assertIn("Something went wrong", b["message"])
        self.assertNotIn("secret detail", b["message"])
        self.assertEqual(jobs.get(a["job_id"])["message"], a["message"])
        self.assertIsNone(jobs.get("no-such-job"))

    def test_scheduler_never_starts_in_a_test_folder(self):
        self.assertFalse(jobs.ensure_scheduler())
        self.assertTrue(jobs.refresh_due(self.conn))
        status.meta_set(self.conn, "last_refresh_at", db.now_iso())
        self.assertFalse(jobs.refresh_due(self.conn))
        status.meta_set(self.conn, "last_refresh_at", "2026-01-01T00:00:00Z")
        self.assertTrue(jobs.refresh_due(self.conn))

    def test_prices_are_looked_for_every_hour(self):
        import time
        self.assertTrue(jobs.prices_due(self.conn))                       # never asked
        status.meta_set(self.conn, "tcgcsv_checked_at", time.time() - 600)
        self.assertFalse(jobs.prices_due(self.conn))                      # asked 10 minutes ago
        status.meta_set(self.conn, "tcgcsv_checked_at", time.time() - 3700)
        self.assertTrue(jobs.prices_due(self.conn))                       # over an hour ago

    def test_scheduler_tick_full_refresh_then_hourly_price_checks(self):
        import time
        started = []

        def start(name, fn, *args):
            started.append((name, fn, args))
        state = {}
        # the full refresh is due: it runs (it includes the prices)
        self.assertEqual(jobs.scheduler_tick(state, self.conn, now=0, start=start), "all")
        self.assertEqual(started[-1], ("refresh", jobs.refresh, ("all",)))
        # done a minute later; TCGCSV was asked then
        status.meta_set(self.conn, "last_refresh_at", db.now_iso())
        status.meta_set(self.conn, "tcgcsv_checked_at", time.time())
        self.assertIsNone(jobs.scheduler_tick(state, self.conn, now=60, start=start))
        # an hour on: only the price check, under the same job name (never two at once)
        status.meta_set(self.conn, "tcgcsv_checked_at", time.time() - 3700)
        self.assertEqual(jobs.scheduler_tick(state, self.conn, now=3700, start=start), "prices")
        self.assertEqual(started[-1], ("refresh", jobs.price_check, ()))
        # TCGCSV down (the check failed, so it still looks due): not asked again within the hour
        self.assertIsNone(jobs.scheduler_tick(state, self.conn, now=3760, start=start))
        self.assertIsNone(jobs.scheduler_tick(state, self.conn, now=7200, start=start))
        self.assertEqual(jobs.scheduler_tick(state, self.conn, now=7300, start=start), "prices")
        self.assertEqual(len(started), 3)


class RefreshTests(DataCase):
    def serve(self):
        ra01 = sample("R1-tcgcsv-RA01-EN008-sample.json")
        lob = sample("R2-tcgcsv-lob-original-trimmed.json")
        self.web.routes.update({
            VER: [{"database_version": "148.14", "last_update": "x"}],
            catalog.URL_CARDS: {"data": test_cards()}, catalog.URL_SETS: TEST_SETS,
            tcgcsv.URL_UPDATED: STAMP,
            tcgcsv.URL_GROUPS: {"results": [RA01_GROUP, LOB_GROUP]},
            tcgcsv.URL_PRODUCTS % 23233: {"results": ra01["products"]},
            tcgcsv.URL_PRICES % 23233: {"results": ra01["prices"]},
            tcgcsv.URL_PRODUCTS % 330: {"results": lob["products"]},
            tcgcsv.URL_PRICES % 330: {"results": lob["prices"]},
            fx.URL: sample("R2-frankfurter-latest.json")["reply"],
            banlist.URL: LIST_1,
        })

    def test_refresh_all_as_a_job(self):
        self.serve()
        job = jobs.wait(jobs.submit("test-refresh", jobs.refresh, "all", client=self.client, recheck_after=0))
        self.assertEqual(job["state"], "done", job["message"])
        self.assertIn("New TCGplayer prices of 2026-12-08", job["message"])
        self.assertEqual(self.one("SELECT COUNT(*) FROM cards"), 12)
        self.assertEqual(self.one("SELECT COUNT(*) FROM tcg_prices"), 11)
        self.assertEqual(self.one("SELECT COUNT(*) FROM fx_rates"), 3)
        self.assertEqual(self.one("SELECT COUNT(*) FROM banlist"), 27)
        self.assertIsNotNone(status.meta_get(self.conn, "last_refresh_at"))
        self.assertEqual(self.web.count("pricecharting"), 0)                # off without a key
        # the page asks again a minute later: no request to TCGCSV at all
        calls = self.web.count("tcgcsv.com")
        jobs.refresh(lambda f, m=None: None, "owned", client=self.client)
        self.assertEqual(self.web.count("tcgcsv.com"), calls)

    def test_hourly_price_check_downloads_only_when_tcgcsv_has_new_prices(self):
        self.serve()
        first = jobs.price_check(lambda f, m=None: None, client=self.client, recheck_after=0)
        self.assertIn("New TCGplayer prices of 2026-12-08", first)
        self.assertEqual(self.one("SELECT COUNT(*) FROM tcg_prices"), 11)
        self.assertEqual(self.one("SELECT COUNT(*) FROM fx_rates"), 0)         # prices only, nothing else
        self.assertEqual(self.one("SELECT COUNT(*) FROM banlist"), 0)
        # nothing new published: one small question, no price downloads
        calls = self.web.count("tcgcsv.com")
        same = jobs.price_check(lambda f, m=None: None, client=self.client, recheck_after=0)
        self.assertIn("up to date", same)
        self.assertEqual(self.web.count("tcgcsv.com"), calls + 1)
        # TCGCSV publishes the next day's prices: they come in
        self.web.routes[tcgcsv.URL_UPDATED] = "2026-12-09T20:06:35+0000"
        new = jobs.price_check(lambda f, m=None: None, client=self.client, recheck_after=0)
        self.assertIn("New TCGplayer prices of 2026-12-09", new)
        self.assertGreater(self.web.count("tcgcsv.com"), calls + 1)

    def test_one_source_down_does_not_stop_the_others(self):
        self.serve()
        self.web.routes[tcgcsv.URL_UPDATED] = (503, b"")
        self.web.routes[banlist.URL] = ConnectionResetError("gone")
        message = jobs.refresh(lambda f, m=None: None, "all", client=self.client, recheck_after=0)
        self.assertIn("Prices:", message)
        self.assertIn("Banlist:", message)
        self.assertEqual(self.one("SELECT COUNT(*) FROM cards"), 12)
        self.assertEqual(self.one("SELECT COUNT(*) FROM fx_rates"), 3)
        self.assertIsNotNone(status.get(self.conn, "tcgcsv")["last_error"])
        self.assertIsNotNone(status.get(self.conn, "banlist")["last_error"])
        self.assertIsNone(status.get(self.conn, "fx")["last_error"])

    def test_everything_down_is_a_failed_job_with_a_plain_message(self):
        job = jobs.wait(jobs.submit("test-refresh-down", jobs.refresh, "all", client=self.client, recheck_after=0))
        self.assertEqual(job["state"], "failed")
        self.assertIn("the last good data is kept", job["message"])

    def test_catalog_job_then_pictures(self):
        self.serve()
        self.web.routes["https://images.ygoprodeck.com/*"] = b"\xff\xd8\xff\xe0" + b"x" * 400
        message = jobs.catalog_refresh(lambda f, m=None: None, client=self.client)
        self.assertIn("12 cards", message)
        total = self.one("SELECT COUNT(*) FROM artworks")
        self.assertEqual(self.one("SELECT COUNT(*) FROM artworks WHERE has_small = 1 AND has_cropped = 1"), total)
        self.assertEqual(len(list(paths.img_dir("cropped").glob("*.jpg"))), total)
        self.assertEqual(status.get(self.conn, "images")["detail"], {"total": total, "small": total, "cropped": total})


class ApiTests(DataCase):
    def setUp(self):
        super().setUp()
        catalog.import_cards(self.conn, test_cards(), TEST_SETS)

    def test_routes_table(self):
        seen = {(m, p) for m, p, h in api_prices.ROUTES}
        for route in (("POST", "/api/prices/refresh"), ("GET", "/api/jobs"), ("GET", "/api/jobs/{job_id}"),
                      ("POST", "/api/catalog/refresh"), ("GET", "/api/prices/status"),
                      ("POST", "/api/sources/seller-csv"), ("POST", "/api/sources/whatnot-sales"),
                      ("POST", "/api/sources/whatnot-sales/confirm"), ("POST", "/api/sources/pricecharting/key"),
                      ("POST", "/api/catalog/ocg-lookup")):
            self.assertIn(route, seen)
        self.assertTrue(all(callable(h) for _m, _p, h in api_prices.ROUTES))

    def test_refresh_returns_a_job_at_once(self):
        out = api_prices.post_prices_refresh(ctx_for(self.conn, {"scope": "owned"}))
        job = jobs.wait(out["job_id"])
        self.assertEqual(api_prices.get_job(ctx_for(self.conn, params={"job_id": out["job_id"]}))["job_id"],
                         out["job_id"])
        self.assertEqual(job["state"], "failed")                  # the fake web has nothing: plain message, no crash
        self.assertIn(out["job_id"], [j["job_id"] for j in api_prices.get_jobs(ctx_for(self.conn))["jobs"]])
        with self.assertRaises(Exception) as cm:
            api_prices.post_prices_refresh(ctx_for(self.conn, {"scope": "everything"}))
        self.assertEqual(refusal(cm.exception)[0], 400)
        with self.assertRaises(Exception) as cm:
            api_prices.get_job(ctx_for(self.conn, params={"job_id": "nope"}))
        self.assertEqual(refusal(cm.exception)[0], 404)

    def test_status_sentences_and_stale_marks(self):
        out = api_prices.get_prices_status(ctx_for(self.conn))
        rows = {r["source"]: r for r in out["sources"]}
        self.assertIn("not fetched yet", rows["tcgcsv"]["sentence"])
        self.assertFalse(rows["pricecharting"]["enabled"])
        status.ok(self.conn, "tcgcsv", {"price_day": "2026-12-08", "joined": 5, "sets_with_gaps": {"x": 1}})
        status.failed(self.conn, "tcgcsv", "tcgcsv.com is having trouble (HTTP 503).")
        self.conn.execute("UPDATE source_status SET last_ok = '2026-12-01T10:00:00Z' WHERE source = 'tcgcsv'")
        row = {r["source"]: r for r in api_prices.get_prices_status(ctx_for(self.conn))["sources"]}["tcgcsv"]
        self.assertTrue(row["stale"])
        self.assertIn("prices of 2026-12-08", row["sentence"])
        self.assertIn("HTTP 503", row["sentence"])
        self.assertIn("still in use", row["sentence"])
        self.assertNotIn("sets_with_gaps", row["detail"])          # the long table is not sent with every poll
        json.dumps(out)                                             # JSON-able

    def test_seller_csv_route(self):
        with self.assertRaises(Exception) as cm:
            api_prices.post_seller_csv(ctx_for(self.conn, body=b""))
        self.assertEqual(refusal(cm.exception)[0], 400)
        with self.assertRaises(Exception) as cm:
            api_prices.post_seller_csv(ctx_for(self.conn, body=b"Name,Qty,Shelf\nX,1,A\n"))
        code, message = refusal(cm.exception)
        self.assertEqual(code, 400)
        self.assertIn("Shelf", message)
        good = b"TCGplayer Id,Product Name,Condition,TCG Market Price\n1,Nothing,Near Mint,1.00\n"
        out = api_prices.post_seller_csv(ctx_for(self.conn, body=good))
        self.assertTrue(out["dry_run"])                             # a preview unless dry_run=0 is asked
        self.assertEqual(out["counts"]["unknown_card"], 1)
        out = api_prices.post_seller_csv(ctx_for(self.conn, body=good, query={"dry_run": "0"}))
        self.assertFalse(out["dry_run"])

    def test_whatnot_is_off_unless_the_setting_is_on(self):
        with self.assertRaises(Exception) as cm:
            api_prices.post_whatnot_sales(ctx_for(self.conn))
        code, message = refusal(cm.exception)
        self.assertEqual(code, 403)
        self.assertIn("switched off", message)
        with self.assertRaises(Exception) as cm:
            api_prices.post_whatnot_confirm(ctx_for(self.conn, {"rows": [{"ext_key": "a", "printing_id": 1}]}))
        self.assertEqual(refusal(cm.exception)[0], 403)

    def test_whatnot_on_reads_candidates(self):
        from ygocol.sources import whatnot_sales
        self.conn.execute("INSERT INTO settings (key, value) VALUES ('whatnot_sales_enabled', 'true')")
        sales = self.tmp / "analytics.db"
        make_sales_db(sales, [("Pot of Greed LP", 250, {})])
        real = whatnot_sales.default_path
        whatnot_sales.default_path = lambda: sales
        try:
            out = api_prices.post_whatnot_sales(ctx_for(self.conn))
            self.assertEqual(len(out["candidates"]), 1)
            pick = out["candidates"][0]
            done = api_prices.post_whatnot_confirm(ctx_for(self.conn, {"rows": [
                {"ext_key": pick["ext_key"], "printing_id": pick["suggestion"]["printing_id"], "condition": "LP"}]}))
            self.assertEqual(done["added"], 1)
        finally:
            whatnot_sales.default_path = real

    def test_pricecharting_key_is_never_echoed_and_removal_purges(self):
        key = "abcDEF1234567890abcdef"
        out = api_prices.post_pricecharting_key(ctx_for(self.conn, {"key": key}))
        self.assertEqual(out, {"enabled": True})
        self.assertNotIn(key, json.dumps(api_prices.get_prices_status(ctx_for(self.conn))))
        self.assertNotIn(key, json.dumps(api_prices.get_pricecharting(ctx_for(self.conn))))
        self.assertIsNone(self.one("SELECT 1 FROM settings WHERE value LIKE ?", ("%" + key + "%",)))
        printing_id = self.one("SELECT printing_id FROM printings LIMIT 1")
        self.conn.execute("INSERT INTO price_obs (printing_id, source, kind, amount_cents, usd_cents, observed_on, "
                          "fetched_at, ext_key) VALUES (?, 'pricecharting', 'guide', 5, 5, '2026-12-01', 'x', 'k')",
                          (printing_id,))
        gone = api_prices.delete_pricecharting_key(ctx_for(self.conn))
        self.assertEqual((gone["enabled"], gone["purged"]), (False, 1))
        self.assertFalse(pricecharting.has_key())
        with self.assertRaises(Exception) as cm:
            api_prices.post_pricecharting_key(ctx_for(self.conn, {"key": "x y"}))
        self.assertEqual(refusal(cm.exception)[0], 400)

    def test_ocg_lookup_route(self):
        from test_data_helpers import FIXTURES
        from ygocol.sources import yamlyugi
        self.web.routes[yamlyugi.URL % 14558127] = (FIXTURES / "data_yamlyugi_sample.json").read_bytes()
        out = api_prices.post_ocg_lookup(ctx_for(self.conn, {"card_id": 14558127}))
        self.assertEqual(out["added"], 10)
        json.dumps(out)
        for body in ({}, {"card_id": "abc"}, {"card_id": None}, None):
            with self.assertRaises(Exception) as cm:
                api_prices.post_ocg_lookup(ctx_for(self.conn, body))
            self.assertEqual(refusal(cm.exception)[0], 400)
        with self.assertRaises(Exception) as cm:
            api_prices.post_ocg_lookup(ctx_for(self.conn, {"card_id": 55144522}))
        self.assertEqual(refusal(cm.exception)[0], 404)


if __name__ == "__main__":
    unittest.main()
