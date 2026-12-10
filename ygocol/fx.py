"""Exchange rates: ECB reference rates through Frankfurter, once a day. Stdlib only.

    fx.sync(conn)                                   stores today's rates under the rate's OWN date
    fx.to_usd(conn, amount_cents, "EUR")            -> (usd_cents, rate, rate_date) or None when no rate
    fx.convert_cents(amount_cents, usd_per_unit)    -> whole US cents, exact decimal sum, half rounds up

Rows in fx_rates are (day, base 'USD', quote, rate): `rate` units of the quote currency for one US dollar.
Weekends and holidays return the last working day's rates; the reply's own date is what gets stored.
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from . import net
from .sources import status

CURRENCIES = ("EUR", "GBP", "JPY", "CAD", "AUD", "KRW", "CNY", "HKD", "SGD", "MXN", "CHF")
URL = "https://api.frankfurter.dev/v1/latest?base=USD&symbols=" + ",".join(CURRENCIES)
SOURCE = "ECB reference rate via Frankfurter"
MIN_HOURS = 20


def sync(conn, client=None, force=False) -> dict:
    """Fetch the rates once a day. On failure the old rates stay and source_status gets last_error."""
    client = client or net.default_client()
    row = status.get(conn, "fx")
    age = status.hours_since(row["last_ok"]) if row else None
    if not force and age is not None and age < MIN_HOURS:
        return {"changed": False, "message": "Exchange rates were already fetched today."}
    status.tried(conn, "fx")
    try:
        reply = client.get_json(URL)
        day, rates = save(conn, reply)
    except net.NetError as e:
        status.failed(conn, "fx", e)
        raise
    detail = {"rate_date": day, "currencies": len(rates), "source": SOURCE}
    status.ok(conn, "fx", detail)
    return dict(detail, changed=True)


def save(conn, reply) -> tuple:
    """Store one Frankfurter reply. Returns (the rate's own date, {currency: rate})."""
    if not isinstance(reply, dict) or not isinstance(reply.get("rates"), dict) or not reply.get("date"):
        raise net.NetError("The exchange-rate service gave an answer the app did not expect. The old rates are kept.")
    day = str(reply["date"])[:10]
    base = str(reply.get("base") or "USD").upper()
    rates = {}
    for quote, rate in reply["rates"].items():
        try:
            rate = float(rate)
        except (TypeError, ValueError):
            continue
        if rate > 0:
            rates[str(quote).upper()] = rate
    conn.executemany("INSERT INTO fx_rates (day, base, quote, rate, source) VALUES (?,?,?,?,?) "
                     "ON CONFLICT(day, base, quote) DO UPDATE SET rate = excluded.rate, source = excluded.source",
                     [(day, base, quote, rate, SOURCE) for quote, rate in rates.items()])
    return day, rates


def rate(conn, currency, on=None):
    """The newest stored rate for a currency, not after `on` when given: (rate, day) or None."""
    currency = str(currency or "").upper()
    if on:
        row = conn.execute("SELECT rate, day FROM fx_rates WHERE base='USD' AND quote=? AND day<=? "
                           "ORDER BY day DESC LIMIT 1", (currency, on)).fetchone()
        if row is not None:
            return row[0], row[1]
    row = conn.execute("SELECT rate, day FROM fx_rates WHERE base='USD' AND quote=? ORDER BY day DESC LIMIT 1",
                       (currency,)).fetchone()
    return (row[0], row[1]) if row is not None else None


def convert_cents(amount_cents, usd_per_unit) -> int:
    """Whole cents of another currency -> whole US cents at a rate of US dollars for one unit. The sum is
    done in decimal, never in floating point, and a half cent rounds up."""
    usd = (Decimal(int(amount_cents)) * Decimal(str(usd_per_unit))).quantize(Decimal("1"),
                                                                             rounding=ROUND_HALF_UP)
    return int(usd)


def to_usd(conn, amount_cents, currency, on=None):
    """(usd_cents, fx_rate, fx_date) for an amount in another currency; fx_rate is US dollars for one unit
    of that currency. USD passes through as (amount, None, None). None when no rate is stored: the caller
    must then say so instead of guessing."""
    currency = str(currency or "USD").upper()
    if currency == "USD":
        return int(amount_cents), None, None
    found = rate(conn, currency, on)
    if found is None:
        return None
    per_usd, day = found
    usd_per_unit = Decimal(1) / Decimal(str(per_usd))
    usd = (Decimal(int(amount_cents)) * usd_per_unit).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return int(usd), float(round(usd_per_unit, 8)), day
