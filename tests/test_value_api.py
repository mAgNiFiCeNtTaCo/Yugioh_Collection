"""The Value routes, called the way the server calls them: handler(ctx). One more test goes through the
real server on port 5684 and is skipped while B1's server module is not there.
"""
import importlib.util
import json
import tempfile
import threading
import unittest
from types import SimpleNamespace

from test_value_support import TODAY, ValueCase, add_card, add_item, add_price, add_printing, day, new_db, simple_card

from ygocol import api_value, db, valuation

HAS_SERVER = importlib.util.find_spec("ygocol.server") is not None
TEST_PORT = 5684


def ctx(conn, params=None, query=None, body=None):
    return SimpleNamespace(conn=conn, params=params or {}, query=query or {}, json=body, body=b"",
                           headers={}, via="pc")


def refusal(fn, context):
    """(status, message) of the refusal a handler raises, or None when it answers."""
    try:
        fn(context)
    except Exception as error:                       # server.ApiError, or the stand-in without a server
        return getattr(error, "status", None), getattr(error, "message", str(error))
    return None


class RouteTableTests(ValueCase):
    def test_routes_cover_the_contract(self):
        wanted = {("GET", "/api/prices/item/{item_id}"), ("POST", "/api/prices/manual"),
                  ("DELETE", "/api/prices/manual/{obs_id}"), ("GET", "/api/value/summary"),
                  ("GET", "/api/value/history"), ("GET", "/api/value/movers"), ("GET", "/api/value/sold"),
                  ("GET", "/api/alerts"), ("POST", "/api/alerts"), ("PATCH", "/api/alerts/{alert_id}"),
                  ("DELETE", "/api/alerts/{alert_id}"), ("GET", "/api/alerts/events"),
                  ("POST", "/api/alerts/events/seen")}
        have = {(m, p) for m, p, _ in api_value.ROUTES}
        self.check("routes", "missing routes", [], sorted(wanted - have))
        self.check("routes", "handlers callable", True, all(callable(h) for _, _, h in api_value.ROUTES))


class PriceRouteTests(ValueCase):
    def setUp(self):
        self.conn = new_db()
        self.item = simple_card(self.conn, 1, 1000, quantity=2)
        self.printing = self.conn.execute("SELECT printing_id FROM items WHERE item_id = ?",
                                          (self.item,)).fetchone()[0]

    def tearDown(self):
        self.conn.close()

    def test_item_estimate(self):
        e = api_value.get_item_estimate(ctx(self.conn, {"item_id": str(self.item)}))
        self.check("GET estimate", "value_cents", 1000, e["value_cents"])
        self.check("GET estimate", "keys",
                   ["as_of", "asking", "assumptions", "basis", "confidence", "high_cents", "item_id", "low_cents", "price_on",
                    "product", "sources", "stale", "value_cents"], sorted(e))
        self.check("GET estimate", "JSON-able", True, bool(json.dumps(e)))

    def test_item_estimate_unknown_card(self):
        self.check("GET estimate, unknown card", "refusal", (404, "That card was not found."),
                   refusal(api_value.get_item_estimate, ctx(self.conn, {"item_id": "999"})))
        self.check("GET estimate, not a number", "status", 404,
                   refusal(api_value.get_item_estimate, ctx(self.conn, {"item_id": "abc"}))[0])

    def test_typed_in_sold_price_revalues_the_item(self):
        # Before: TCGplayer market $10.00 only -> 1000.
        # Typed in: sold $14.00 yesterday. Sold weight 1.0 x 0.5^(1/14) = 0.952, market 0.6 x 1 = 0.6.
        # Total 1.552, half 0.776: sorted 1000 (0.6), 1400 (0.952) -> passed at 1400. Value 1400.
        valuation.revalue(self.conn, today=TODAY)
        out = api_value.post_manual_price(ctx(self.conn, body={
            "printing_id": self.printing, "edition": "1st Edition", "language": "EN", "condition": "NM",
            "amount_cents": 1400, "kind": "sold", "observed_on": day(-1), "note": "local shop"}))
        self.check("POST manual price", "stored usd_cents / source / kind", [1400, "manual", "sold"],
                   [out["usd_cents"], out["source"], out["kind"]])
        self.check("POST manual price", "items revalued", 1, out["revalued"])
        self.check("POST manual price", "label given by the app", True, bool(out["label"]))
        e = valuation.estimate_item(self.conn, self.item, TODAY)
        self.check("POST manual price", "estimate now", 1400, e["value_cents"])
        # item_current is written with the real clock's day, where yesterday's test dates may be a few
        # days older; the stored estimate must still be a number, never 0
        stored = self.conn.execute("SELECT est_cents FROM item_current WHERE item_id = ?",
                                   (self.item,)).fetchone()[0]
        self.check("POST manual price", "stored estimate is a price", True, stored in (1000, 1400))

        gone = api_value.delete_manual_price(ctx(self.conn, {"obs_id": str(out["obs_id"])}))
        self.check("DELETE manual price", "deleted", out["obs_id"], gone["deleted"])
        e = valuation.estimate_item(self.conn, self.item, TODAY)
        self.check("DELETE manual price", "estimate back to", 1000, e["value_cents"])

    def test_typed_in_euro_price(self):
        # 10.00 EUR on 2026-12-07; newest stored rate on or before that day: 1.08 USD per EUR, dated
        # 2026-12-05 -> 1000 x 1.08 = 1080 US cents. The rate and its own date are kept.
        self.conn.execute("INSERT INTO fx_rates (day, base, quote, rate, source) VALUES (?,?,?,?,?)",
                          ("2026-12-05", "EUR", "USD", 1.08, "test"))
        self.conn.execute("INSERT INTO fx_rates (day, base, quote, rate, source) VALUES (?,?,?,?,?)",
                          ("2026-11-01", "EUR", "USD", 1.02, "test"))
        out = api_value.post_manual_price(ctx(self.conn, body={
            "printing_id": self.printing, "amount_cents": 1000, "currency": "eur", "kind": "sold",
            "observed_on": "2026-12-07"}))
        self.check("POST euro price", "usd_cents", 1080, out["usd_cents"])
        self.check("POST euro price", "amount / currency / rate / rate date",
                   [1000, "EUR", 1.08, "2026-12-05"],
                   [out["amount_cents"], out["currency"], out["fx_rate"], out["fx_date"]])
        e = valuation.estimate_item(self.conn, self.item, TODAY)
        euro = [s for s in e["sources"] if s["source"] == "manual"][0]
        self.check("POST euro price", "original in the estimate",
                   {"amount_cents": 1000, "currency": "EUR", "fx_rate": 1.08, "fx_date": "2026-12-05"},
                   euro["original"])

    def test_rate_stored_the_other_way_round(self):
        # Stored as USD -> EUR 0.8: 1 EUR = 1 / 0.8 = 1.25 USD. 8.00 EUR = 1000 US cents.
        self.conn.execute("INSERT INTO fx_rates (day, base, quote, rate, source) VALUES (?,?,?,?,?)",
                          ("2026-12-05", "USD", "EUR", 0.8, "test"))
        out = api_value.post_manual_price(ctx(self.conn, body={
            "printing_id": self.printing, "amount_cents": 800, "currency": "EUR", "observed_on": "2026-12-07"}))
        self.check("POST euro price, inverse rate", "usd_cents", 1000, out["usd_cents"])

    def test_no_exchange_rate_is_refused(self):
        status, message = refusal(api_value.post_manual_price, ctx(self.conn, body={
            "printing_id": self.printing, "amount_cents": 1000, "currency": "EUR"}))
        self.check("POST euro price, no rate", "status", 400, status)
        self.check("POST euro price, no rate", "nothing stored", 0,
                   self.conn.execute("SELECT COUNT(*) FROM price_obs").fetchone()[0])
        self.check("POST euro price, no rate", "message names the currency", True, "EUR" in message)

    def test_bad_prices_are_refused(self):
        base = {"printing_id": self.printing, "amount_cents": 1000}
        cases = [
            ("zero amount", dict(base, amount_cents=0), 400),
            ("negative amount", dict(base, amount_cents=-5), 400),
            ("amount not whole cents", dict(base, amount_cents=10.5), 400),
            ("no card", {"amount_cents": 1000}, 400),
            ("printing and manual card together", dict(base, manual_id=1), 400),
            ("unknown printing", dict(base, printing_id=999), 404),
            ("bad kind", dict(base, kind="guess"), 400),
            ("bad date", dict(base, observed_on="12/08/2026"), 400),
            ("future date", dict(base, observed_on="2999-01-01"), 400),
            ("bad condition", dict(base, condition="Mint"), 400),
            ("grade without grader", dict(base, grade="10"), 400),
            ("grader without grade", dict(base, grader="PSA"), 400),
        ]
        for name, body, status in cases:
            got = refusal(api_value.post_manual_price, ctx(self.conn, body=body))
            self.check("POST manual price refused", name, status, got[0] if got else None)
        self.check("POST manual price refused", "nothing stored", 0,
                   self.conn.execute("SELECT COUNT(*) FROM price_obs").fetchone()[0])

    def test_only_typed_in_prices_can_be_deleted(self):
        cur = self.conn.execute(
            "INSERT INTO price_obs (printing_id, source, kind, amount_cents, usd_cents, observed_on, fetched_at)"
            " VALUES (?, 'whatnot_own', 'sold', 500, 500, ?, ?)", (self.printing, TODAY, db.now_iso()))
        self.check("DELETE someone else's price", "status", 400,
                   refusal(api_value.delete_manual_price, ctx(self.conn, {"obs_id": str(cur.lastrowid)}))[0])
        self.check("DELETE unknown price", "status", 404,
                   refusal(api_value.delete_manual_price, ctx(self.conn, {"obs_id": "999"}))[0])


class ValueRouteTests(ValueCase):
    def setUp(self):
        self.conn = new_db()
        self.a = simple_card(self.conn, 1, 1000, quantity=2, paid_total_cents=1500)
        self.b = simple_card(self.conn, 2, None, quantity=3)
        valuation.revalue(self.conn)

    def tearDown(self):
        self.conn.close()

    def test_summary(self):
        s = api_value.get_summary(ctx(self.conn))
        self.check("GET summary", "total / cards / priced / unpriced", [2000, 5, 2, 3],
                   [s["total_cents"], s["cards"], s["priced"], s["unpriced"]])
        self.check("GET summary", "contract keys present", True,
                   {"total_cents", "cost_cents", "gain_cents", "cards", "priced", "unpriced", "as_of",
                    "change", "lists"} <= set(s))
        self.check("GET summary", "change keys", ["1d", "30d", "7d"], sorted(s["change"]))

    def test_history_movers_sold(self):
        h = api_value.get_history(ctx(self.conn, query={"days": "30"}))
        self.check("GET history", "newest point total", 2000, h["points"][-1]["total_cents"])
        self.check("GET history", "point keys", True,
                   {"day", "total_cents", "cost_cents", "cards", "unpriced"} <= set(h["points"][-1]))
        top = api_value.get_movers(ctx(self.conn, query={"kind": "top", "limit": "5"}))
        self.check("GET movers top", "items", [self.a], [x["item_id"] for x in top["items"]])
        self.check("GET movers", "bad kind refused", 400,
                   refusal(api_value.get_movers, ctx(self.conn, query={"kind": "best"}))[0])
        sold = api_value.get_sold(ctx(self.conn, query={"year": "2026"}))
        self.check("GET sold", "empty", [0, None], [sold["total"], sold["totals"]["profit_cents"]])
        self.check("GET sold", "bad year refused", 400,
                   refusal(api_value.get_sold, ctx(self.conn, query={"year": "20x6"}))[0])


class AlertRouteTests(ValueCase):
    def setUp(self):
        self.conn = new_db()
        self.a = simple_card(self.conn, 1, 1000)

    def tearDown(self):
        self.conn.close()

    def test_alert_life(self):
        made = api_value.post_alert(ctx(self.conn, body={"kind": "pct_change", "pct": 20, "days": 7}))
        self.check("alerts API", "new alert", ["pct_change", None, 20, 7, True],
                   [made[k] for k in ("kind", "item_id", "pct", "days", "enabled")])
        one = api_value.post_alert(ctx(self.conn, body={"kind": "banlist", "item_id": self.a}))
        self.check("alerts API", "card name on a one-card alert", "Test Monster 1 (TEST-EN001, Ultra Rare)",
                   one["card"])
        self.check("alerts API", "list", 2, len(api_value.get_alerts(ctx(self.conn))["alerts"]))
        changed = api_value.patch_alert(ctx(self.conn, {"alert_id": str(made["alert_id"])},
                                            body={"pct": 35, "enabled": False}))
        self.check("alerts API", "after change", [35, 7, False],
                   [changed["pct"], changed["days"], changed["enabled"]])
        api_value.delete_alert(ctx(self.conn, {"alert_id": str(one["alert_id"])}))
        self.check("alerts API", "after delete", 1, len(api_value.get_alerts(ctx(self.conn))["alerts"]))

    def test_bad_alerts_are_refused(self):
        cases = [("unknown kind", {"kind": "moon"}), ("no percent", {"kind": "pct_change", "days": 7}),
                 ("percent 0", {"kind": "pct_change", "pct": 0, "days": 7}),
                 ("days 0", {"kind": "pct_change", "pct": 10, "days": 0}),
                 ("percent as text", {"kind": "pct_change", "pct": "10", "days": 7})]
        for name, body in cases:
            self.check("alerts API refused", name, 400, refusal(api_value.post_alert, ctx(self.conn, body=body))[0])
        self.check("alerts API refused", "card not owned", 404, refusal(
            api_value.post_alert, ctx(self.conn, body={"kind": "pct_change", "pct": 10, "days": 7,
                                                       "item_id": 999}))[0])
        self.check("alerts API refused", "patch unknown alert", 404,
                   refusal(api_value.patch_alert, ctx(self.conn, {"alert_id": "999"}, body={"pct": 5}))[0])
        self.check("alerts API refused", "nothing stored", 0,
                   self.conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0])

    def test_events_and_seen(self):
        for n in range(3):
            self.conn.execute("INSERT INTO alert_events (alert_id, item_id, at, text) VALUES (1, ?, ?, ?)",
                              (self.a, f"2026-12-0{n + 1}T10:00:00Z", f"event {n}"))
        got = api_value.get_events(ctx(self.conn, query={"unseen": "1"}))
        self.check("alert events", "unseen, newest first", ["event 2", "event 1", "event 0"],
                   [e["text"] for e in got["events"]])
        first = got["events"][-1]["event_id"]
        self.check("alert events", "mark one", 1,
                   api_value.post_events_seen(ctx(self.conn, body={"event_ids": [first]}))["marked"])
        self.check("alert events", "unseen left", 2,
                   api_value.get_events(ctx(self.conn, query={"unseen": "1"}))["unseen"])
        self.check("alert events", "mark the rest", 2, api_value.post_events_seen(ctx(self.conn, body={}))["marked"])
        self.check("alert events", "all still listed", 3, len(api_value.get_events(ctx(self.conn))["events"]))


@unittest.skipUnless(HAS_SERVER, "B1's ygocol.server is not there yet")
class ServerTests(ValueCase):
    def test_summary_through_the_server(self):
        import http.client

        from ygocol import paths, server
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            paths.set_data_dir(tmp)
            try:
                conn = db.connect()
                add_card(conn, 1, "Test Monster 1")
                printing = add_printing(conn, 1, "TEST-EN001", product_id=9001)
                add_price(conn, 9001, "1st Edition", db.today(), db.today(), 1000)
                add_item(conn, printing_id=printing, quantity=2)
                valuation.revalue(conn)
                conn.close()
                srv = server.make_server(TEST_PORT, tmp)
                thread = threading.Thread(target=srv.serve_forever, daemon=True)
                thread.start()
                try:
                    client = http.client.HTTPConnection("127.0.0.1", TEST_PORT, timeout=10)
                    client.request("GET", "/api/value/summary")
                    reply = client.getresponse()
                    body = json.loads(reply.read().decode("utf-8"))
                    client.close()
                finally:
                    srv.shutdown()
                    if hasattr(srv, "server_close"):
                        srv.server_close()
                    thread.join(timeout=5)
                self.check("server", "status", 200, reply.status)
                self.check("server", "total / cards", [2000, 2], [body["total_cents"], body["cards"]])
            finally:
                paths.set_data_dir(None)


if __name__ == "__main__":
    unittest.main()
