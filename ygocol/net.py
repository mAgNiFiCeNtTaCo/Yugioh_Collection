"""The one polite downloader. Every request the app makes to the web goes through here. Stdlib only.

    client = net.default_client()
    reply = client.get(url, cache_age=3600)      # NetError / Blocked / Refused on trouble
    data = client.get_json(url)

Rules it enforces (CONTRACT.md section 9):
- https only, and only the hosts in HOSTS; anything else raises Refused before a byte leaves the PC.
- A hard refusal list (TCGplayer, eBay, Konami, Cardmarket, PriceCharting's web pages), checked first and
  again on every redirect. Two narrow corners of refused names are allowed: PriceCharting's paid API, and
  TCGplayer's product photos (one host, one kind of file name; the owner's decision of 2026-12-09, see
  RESEARCH.md and ygocol/tcgphoto.py). Every page, search, price and API address of tcgplayer.com stays
  refused.
- A named User-Agent, a minimum gap per host, timeouts, gzip.
- Retries with back-off on 5xx replies and network errors only. A 429 or a 403 means the site wants us to
  stop: Blocked is raised at once, the host stays off limits for an hour in this run, nothing is retried.
- An optional on-disk cache (cache_age in seconds).
- Sending (POST) goes only to SEND_HOSTS, the owner's own notifications: Apple's push service for the phone
  page and the owner's own Discord webhook. Those hosts are never read from; nothing else is ever posted to.
- Tests plug in fake replies: Client(transport=fn, clock=fn, sleep=fn), or net.set_default_client(client).
  With net.OFFLINE = True (or the YGOCOL_OFFLINE environment variable) the real transport refuses to run.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass, field

from . import __version__, paths

USER_AGENT = "YugiohCollection/%s" % __version__

# host -> the shortest time, in seconds, between the start of two requests to it
HOSTS = {
    "db.ygoprodeck.com": 0.25,            # their limit is 20 a second
    "images.ygoprodeck.com": 0.125,       # at most 8 pictures a second
    "tcgcsv.com": 0.15,                   # they ask for 100 ms; the contract says at least 120 ms
    "api.frankfurter.dev": 1.0,
    "raw.githubusercontent.com": 1.0,     # banlist file, YAML Yugi card files
    "www.pricecharting.com": 1.0,         # the paid API only (/api/...), 1 call a second
    "tcgplayer-cdn.tcgplayer.com": 2.0,   # product photos only (TCG_PHOTO below), one request every 2 seconds
}

# Never asked, whatever the caller says. A host matches when it is the name or ends with ".name".
REFUSED = ("tcgplayer.com", "ebay.com", "yugioh-card.com", "cardmarket.com", "pricecharting.com")
PRICECHARTING_API = ("www.pricecharting.com", "/api/")     # the one allowed corner of a refused name
# The other allowed corner: the stock photo of one TCGplayer product. Exactly this host, exactly these two
# file names, no query string. Nothing else at tcgplayer.com is ever asked.
TCG_PHOTO_HOST = "tcgplayer-cdn.tcgplayer.com"
TCG_PHOTO_PATH = re.compile(r"/product/[0-9]{1,12}_(?:in_1000x1000|200w)\.jpg")

# Hosts the app only SENDS the owner's own notifications to (POST, never GET). See ygocol/notify.py.
SEND_HOSTS = {
    "web.push.apple.com": 0.2,            # iPhone notifications for the phone page (Apple's push service)
    "discord.com": 1.0,                   # the owner's own Discord webhook, /api/webhooks/... only
}
DISCORD_HOOK_PATH = re.compile(r"/api/webhooks/[0-9]{5,25}/[A-Za-z0-9_\-]{20,100}")
PUSH_PATH = re.compile(r"/[A-Za-z0-9_\-=./]{8,500}")

MAX_BYTES = 96 * 1024 * 1024       # biggest reply accepted, packed or unpacked (the card list is ~25 MB)
BLOCK_SECONDS = 3600               # after a 429 / 403 the host is left alone this long
RETRY_STATUSES = (500, 502, 503, 504)

OFFLINE = False                    # tests set this True so nothing can reach the web by accident


class NetError(Exception):
    """A download failed. The message is plain words, safe to show and to store."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class Refused(NetError):
    """The address is not one this app is allowed to ask."""


class Blocked(NetError):
    """The site told us to stop (429 or 403). The job stops; nothing works around it."""


@dataclass
class Reply:
    url: str
    status: int
    headers: dict = field(default_factory=dict)      # lower-case names
    body: bytes = b""
    from_cache: bool = False
    fetched_at: float = 0.0                           # wall-clock seconds

    def text(self) -> str:
        return self.body.decode("utf-8-sig", errors="replace")

    def json(self):
        try:
            return json.loads(self.body.decode("utf-8-sig"))
        except ValueError:
            raise NetError("The reply from %s was not the data the app expected." % host_of(self.url)) from None


def host_of(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").lower()


def safe_url(url: str) -> str:
    """The address without its query string, for messages and cache notes (a query can hold a key)."""
    p = urllib.parse.urlsplit(url)
    return "%s://%s%s" % (p.scheme, p.netloc, p.path)


def check_url(url: str) -> str:
    """Raise Refused unless the address is one we may ask. Returns the host."""
    p = urllib.parse.urlsplit(url)
    host = (p.hostname or "").lower()
    for name in REFUSED:
        if host == name or host.endswith("." + name):
            if (host, True) == (PRICECHARTING_API[0], p.path.startswith(PRICECHARTING_API[1])):
                break
            if host == TCG_PHOTO_HOST and TCG_PHOTO_PATH.fullmatch(p.path) and not p.query and not p.fragment \
                    and "?" not in url and "#" not in url:
                break
            raise Refused("This app never reads %s by program." % name)
    if ".." in p.path.split("/") or "%2e" in p.path.lower() or "\\" in p.path:
        raise Refused("That address is not on the list of sources (%s)." % (host or "no host"))
    if p.scheme != "https":
        raise Refused("Only https addresses are asked (%s)." % (host or "no host"))
    if p.port not in (None, 443) or p.username or p.password:
        raise Refused("That address is not on the list of sources (%s)." % host)
    if host not in HOSTS:
        raise Refused("%s is not on the list of sources this app may ask." % (host or "That address"))
    return host


def check_send_url(url: str) -> str:
    """Raise Refused unless the address is one the app may send a notification to. Returns the host."""
    p = urllib.parse.urlsplit(url)
    host = (p.hostname or "").lower()
    if (p.scheme != "https" or p.port not in (None, 443) or p.username or p.password or p.query or p.fragment
            or "?" in url or "#" in url or ".." in p.path.split("/") or "\\" in p.path):
        raise Refused("That address is not one the app sends notifications to.")
    if host not in SEND_HOSTS:
        raise Refused("%s is not one of the places the app sends notifications to." % (host or "That address"))
    if host == "discord.com" and not DISCORD_HOOK_PATH.fullmatch(p.path):
        raise Refused("Only a Discord webhook address can be used (discord.com/api/webhooks/...).")
    if host == "web.push.apple.com" and not PUSH_PATH.fullmatch(p.path):
        raise Refused("That is not an iPhone notification address.")
    return host


class _CheckedRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_CheckedRedirects)


def _real_transport(url, headers, timeout):
    """-> (status, headers, body). Raises OSError on network trouble."""
    if OFFLINE or os.environ.get("YGOCOL_OFFLINE"):
        raise NetError("The network is switched off for this copy of the app, so nothing was downloaded.")
    req = urllib.request.Request(url, headers=headers)
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            body = r.read(MAX_BYTES + 1)
            return r.status, {k.lower(): v for k, v in r.headers.items()}, body
    except urllib.error.HTTPError as e:
        try:
            e.read(4096)
        except Exception:
            pass
        return e.code, {k.lower(): v for k, v in (e.headers or {}).items()}, b""


_ROOTS_FETCHED = set()          # hosts Windows was asked once (this run) to fetch a missing root for


def _send_context(fetch_roots_for=None):
    """The TLS settings for sending. Python reads Windows' certificate store but cannot make Windows
    download a root it does not have yet (Apple's push service needed one on 2026-12-11). certifi's list is
    added when the app has it; otherwise Windows is asked once to fetch the root by connecting itself."""
    ctx = ssl.create_default_context()
    try:
        import certifi
        ctx.load_verify_locations(certifi.where())
    except (ImportError, OSError, ssl.SSLError):
        if fetch_roots_for and os.name == "nt" and fetch_roots_for not in _ROOTS_FETCHED:
            _ROOTS_FETCHED.add(fetch_roots_for)
            try:                    # Windows' own HTTPS check fetches a missing root; the reply is not read
                subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                                "try { Invoke-WebRequest -UseBasicParsing -Method Head -TimeoutSec 15 -Uri "
                                "$env:YGOCOL_ROOT_URL | Out-Null } catch { }"],
                               env=dict(os.environ, YGOCOL_ROOT_URL="https://%s/" % fetch_roots_for),
                               capture_output=True, timeout=40,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except (OSError, subprocess.SubprocessError):
                pass
            ctx = ssl.create_default_context()
    return ctx


def _real_send(url, headers, body, timeout):
    """POST -> (status, headers, body). Raises OSError on network trouble. Redirects are not followed."""
    if OFFLINE or os.environ.get("YGOCOL_OFFLINE"):
        raise NetError("The network is switched off for this copy of the app, so nothing was sent.")
    try:
        return _post_once(url, headers, body, timeout, _send_context())
    except urllib.error.URLError as e:
        if not isinstance(getattr(e, "reason", None), ssl.SSLCertVerificationError):
            raise
    return _post_once(url, headers, body, timeout, _send_context(fetch_roots_for=host_of(url)))


def _post_once(url, headers, body, timeout, context):
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    opener = urllib.request.build_opener(_NoRedirects, urllib.request.HTTPSHandler(context=context))
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read(65536)
    except urllib.error.HTTPError as e:
        try:
            e.read(4096)
        except Exception:
            pass
        return e.code, {k.lower(): v for k, v in (e.headers or {}).items()}, b""


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _trouble_words(error) -> str:
    """Why a site could not be reached, in plain words (never the name of the Python error)."""
    text = str(error).lower()
    if isinstance(error, TimeoutError) or "timed out" in text:
        return "it took too long to answer"
    if "getaddrinfo" in text or "name or service" in text or "name resolution" in text:
        return "its name could not be looked up: check the internet connection"
    if "certificate" in text or "ssl" in text:
        return "the secure connection could not be set up"
    return "no connection, or the site is not answering"


def _unpack(body: bytes, headers: dict) -> bytes:
    enc = headers.get("content-encoding", "").lower()
    if enc == "gzip":
        d = zlib.decompressobj(16 + zlib.MAX_WBITS)
    elif enc == "deflate":
        d = zlib.decompressobj()
    else:
        return body
    try:
        out = d.decompress(body, MAX_BYTES + 1)
    except zlib.error:
        raise NetError("A reply could not be unpacked.") from None
    if len(out) > MAX_BYTES or d.unconsumed_tail:
        raise NetError("A reply was far bigger than expected and was not read.")
    return out


class Client:
    def __init__(self, transport=None, *, clock=time.monotonic, sleep=time.sleep, wall=time.time,
                 cache_dir=None, retries=3, backoff=2.0, timeout=60, user_agent=USER_AGENT, gaps=None,
                 send_transport=None):
        self.transport = transport or _real_transport
        self.send_transport = send_transport or _real_send     # (url, headers, body, timeout), POST only
        self.clock, self.sleep, self.wall = clock, sleep, wall
        self._cache_dir = cache_dir
        self.retries, self.backoff, self.timeout = retries, backoff, timeout
        self.user_agent = user_agent
        self.gaps = dict(HOSTS, **SEND_HOSTS)
        self.gaps.update(gaps or {})
        self._last = {}                 # host -> clock time the last request started
        self._blocked = {}              # host -> (clock time the block ends, message)
        self._lock = threading.Lock()
        self.requests = 0               # requests really sent (reports and tests)

    # ------------------------------------------------------------------ public
    def get(self, url, *, cache_age=None, cache_tag="", timeout=None, headers=None) -> Reply:
        """GET. cache_age: seconds a saved copy may be reused (None = no cache). cache_tag: put something
        here that changes when the content must be fetched again (e.g. the source's own update stamp)."""
        host = check_url(url)
        paths_ = self._cache_paths(url, cache_tag) if cache_age is not None else None
        if paths_:
            hit = self._cache_read(url, paths_, cache_age)
            if hit is not None:
                return hit
        h = {"User-Agent": self.user_agent, "Accept-Encoding": "gzip", "Accept": "*/*"}
        h.update(headers or {})
        status, rh, body = self._send(url, host, h, timeout or self.timeout)
        if len(body) > MAX_BYTES:
            raise NetError("A reply from %s was far bigger than expected and was not read." % host)
        body = _unpack(body, rh)
        reply = Reply(url, status, rh, body, fetched_at=self.wall())
        if paths_:
            self._cache_write(paths_, reply)
        return reply

    def cached(self, url, *, cache_age, cache_tag=""):
        """The saved copy of a GET when one is younger than cache_age, else None. Never sends a request."""
        check_url(url)
        return self._cache_read(url, self._cache_paths(url, cache_tag), cache_age)

    def get_json(self, url, **kw):
        return self.get(url, **kw).json()

    def post(self, url, body: bytes, *, headers=None, timeout=30) -> Reply:
        """Send one notification (SEND_HOSTS only). Not cached; a network error is tried once more."""
        host = check_send_url(url)
        h = {"User-Agent": self.user_agent}
        h.update(headers or {})
        status, rh, reply = self._send(url, host, h, timeout, body=body, retries=1)
        return Reply(url, status, rh, reply, fetched_at=self.wall())

    def get_text(self, url, **kw) -> str:
        return self.get(url, **kw).text()

    def forget(self, url, cache_tag="") -> None:
        """Drop a cached copy (used when a cached reply turned out to be broken)."""
        for p in self._cache_paths(url, cache_tag):
            try:
                p.unlink()
            except OSError:
                pass

    # ------------------------------------------------------------------ internals
    def _wait_turn(self, host):
        with self._lock:
            now = self.clock()
            last = self._last.get(host)
            start = now if last is None else max(now, last + self.gaps.get(host, 1.0))
            self._last[host] = start
        if start > now:
            self.sleep(start - now)

    def _send(self, url, host, headers, timeout, body=None, retries=None):
        retries = self.retries if retries is None else retries
        with self._lock:
            block = self._blocked.get(host)
            if block and self.clock() < block[0]:
                raise Blocked(block[1], status=429)
        attempt = 0
        while True:
            self._wait_turn(host)
            self.requests += 1
            try:
                if body is None:
                    status, rh, answer = self.transport(url, headers, timeout)
                else:
                    status, rh, answer = self.send_transport(url, headers, body, timeout)
            except NetError:
                raise
            except (OSError, ValueError) as e:          # timeouts, resets, DNS, TLS
                if attempt >= retries:
                    raise NetError("Could not reach %s (%s). The last good data is kept." %
                                   (host, _trouble_words(e))) from None
                self.sleep(self.backoff * (2 ** attempt))
                attempt += 1
                continue
            if status in (429, 403):
                what = ("asked the app to slow down (too many requests, its code 429)" if status == 429
                        else "refused the request (not allowed, its code 403)")
                message = ("%s %s. Stopped here; nothing was forced. Try again in an hour or later."
                           % (host, what))
                with self._lock:
                    self._blocked[host] = (self.clock() + BLOCK_SECONDS, message)
                raise Blocked(message, status=status)
            if status in RETRY_STATUSES:
                if attempt >= retries:
                    raise NetError("%s is having trouble on its side (server error %d). The last good data is kept." %
                                   (host, status), status=status)
                self.sleep(self.backoff * (2 ** attempt))
                attempt += 1
                continue
            if status == 404:
                raise NetError("%s does not have that file (not found, its code 404)." % host, status=404)
            if not (200 <= status < 300):
                raise NetError("%s gave an answer the app did not expect (its code %d)." % (host, status),
                               status=status)
            return status, rh, answer

    def _cache_paths(self, url, tag):
        base = self._cache_dir if self._cache_dir is not None else paths.cache_dir() / "net"
        key = hashlib.sha1((url + "\n" + str(tag)).encode("utf-8")).hexdigest()
        folder = base / host_of(url)
        return folder / (key + ".gz"), folder / (key + ".json")

    def _cache_read(self, url, paths_, cache_age):
        body_path, meta_path = paths_
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if self.wall() - float(meta["fetched_at"]) >= cache_age:
                return None
            with gzip.open(body_path, "rb") as f:
                body = f.read()
        except (OSError, ValueError, KeyError, EOFError, zlib.error):
            return None
        return Reply(url, int(meta.get("status", 200)), meta.get("headers", {}), body, from_cache=True,
                     fetched_at=float(meta["fetched_at"]))

    def _cache_write(self, paths_, reply):
        body_path, meta_path = paths_
        try:
            body_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = body_path.with_suffix(".tmp")
            with gzip.open(tmp, "wb", compresslevel=4) as f:
                f.write(reply.body)
            os.replace(tmp, body_path)
            keep = {k: v for k, v in reply.headers.items() if k in ("content-type", "last-modified")}
            meta = {"url": safe_url(reply.url), "status": reply.status, "headers": keep,
                    "fetched_at": reply.fetched_at}
            tmp = meta_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(meta), encoding="utf-8", newline="\n")
            os.replace(tmp, meta_path)
        except OSError:
            pass                        # a cache that cannot be written is not a failed download


def prune_cache(host: str, older_than_seconds: float, cache_dir=None) -> int:
    """Delete cached replies of one host that are older than the given age. Returns how many files went."""
    base = cache_dir if cache_dir is not None else paths.cache_dir() / "net"
    folder = base / host
    gone = 0
    if not folder.is_dir():
        return 0
    limit = time.time() - older_than_seconds
    for p in folder.iterdir():
        try:
            if p.is_file() and p.stat().st_mtime < limit:
                p.unlink()
                gone += 1
        except OSError:
            pass
    return gone


_default = None
_default_lock = threading.Lock()


def default_client() -> Client:
    """The shared client: one per process, so the per-host gap holds across threads."""
    global _default
    with _default_lock:
        if _default is None:
            _default = Client()
        return _default


def set_default_client(client) -> None:
    """Tests: plug in a client with fake replies (None puts the real one back on next use)."""
    global _default
    with _default_lock:
        _default = client
