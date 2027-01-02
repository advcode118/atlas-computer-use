"""The web layer behind the code pilot: open pages fast, read them as data, never submit anything unapproved.

``Web.get`` opens a page with a plain GET and falls back to a real Chromium when the page needs one (script-built
pages, refused plain requests). Every page that was really opened is kept in ``Web.opened``; receipts come only from
there. ``Web.browser`` gives an interactive session for search boxes, filters and pagination. Requests that could
commit something (form posts and the like) are stopped unless the caller approved commits.
"""
from __future__ import annotations

import contextlib
import ipaddress
import queue
import re
import socket
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlsplit

import httpcore
import httpx

from .pagedoc import NeedsApproval, Page, PageError, squash

__all__ = ["BrowserSession", "BrowserThread", "NeedsApproval", "Page", "PageError", "Web", "registrable", "squash"]

# Plain requests say what we are; sites that refuse a made-up Chrome version accept this.
UA = "Mozilla/5.0 (compatible; AtlasCompass/1.0)"
MAX_BYTES = 30_000_000
_CHALLENGE = re.compile(r"just a moment|verify you are human|checking your browser|cf-chl|enable javascript", re.I)
# Paths that read by POST: site search, filters and "load more". Only the path counts, never the query string.
_SEARCHY = re.compile(r"search|query|graphql|filter|suggest|autocomplete|lookup|find|results|algolia|load-?more|paginat"
                      r"|admin-ajax|views/ajax|queries", re.I)
# Visitor statistics. They are never sent, and dropping them is not worth stopping for.
_STATISTICS = re.compile(r"/(?:g/)?(?:collect|beacon|telemetry|analytics|track(?:ing)?|metrics|rum|pixel|sink|logs?|stats?|events?|hits?|counter)"
                         r"(?:[/.]|$)|/cdn-cgi/|/log_?events?\b|/prebid|(?:publish|send|log|track|record|push|report|emit|batch)\w*events?\b|heat-?map|page-?views?\b|click-?(?:stream|track|log)|web-?vitals|csp-?report", re.I)


# Paths that do something for the user. Even a step that only asks a question does not post there without a yes.
_ACTS = re.compile(r"(?<![a-z])(?:cart|basket|wish-?list|orders?|check-?out|pay(?:ments?)?|purchases?|subscri\w*|newsletter|log-?in|sign-?(?:in|up)|register|accounts?|password|contact|comments?"
                   r"|appl(?:y|ications?)|leads?|enquir\w*|inquir\w*|alerts?|saved?|reviews?|messages?|votes?|likes?|follow|favou?rites?|bookmarks?|delete|remove|upload|donat\w*|posts?|notes?|publish|charges?|deploy|merge|invites?|cancel|unsubscri\w*|destroy|book(?:ings?)?|reserv\w*|transfer|auth\w*|token)(?![a-z])", re.I)


# Addresses that may act by only being opened: "/cancel/12", "/vote?x=yes".
OPENED_ACTS = re.compile(r"(?<![a-z])(?:cancel|vote|(?:un)?subscribe|delete|remove|confirm|approve|accept|reject|log-?out|sign-?out|check-?out|add-to-\w+|(?:de)?activate|submit|apply|register|join|purchase|donate|follow|send"
                         r"|(?:(?<![a-z]-)|(?<=and-)|(?<=to-)|(?<=now-)|(?<=quick-)|(?<=click-)|(?<=auto-)|(?<=bill-))pay)(?![a-z])", re.I)  # not "sick-pay"
# An address that does it to one thing by being opened: "/delete/42", "/orders/42/cancel", "/unsubscribe?user=7". Not a page about it.
_OPENED_ON_ONE = re.compile(r"/(?:delete|remove|destroy|erase|cancel|unsubscribe|deactivate|approve|accept|reject|vote|pay|purchase|donate|transfer|publish)(?:\.\w{2,4})?(/[\w.-]*\d[\w.-]*)?/?$", re.I)


def acts_when_opened(url: str) -> bool:
    at = urlsplit(url)
    m = _OPENED_ON_ONE.search(at.path)
    if m is None or re.search(r"/filters?/", at.path, re.I):
        return False
    # "/docs/v2/delete", "/blog/2025/publish", "/cancel/2024-policy" are about it, and so is "/donate?utm_source=nav"
    names_one = lambda x: re.search(r"\d", x) and not re.fullmatch(r"v\d[\d.]*|(?:19|20)\d\d(?:-[a-z].*)?", x, re.I)  # noqa: E731
    return bool(names_one((m[1] or "").strip("/")) or names_one(at.path[:m.start()].rpartition("/")[2])
                or re.search(r"(?:^|&)(?!utm_)(?:id|[a-z]+_id|uid|pid|item|order|user|token|e?mail|key|hash)=.", at.query, re.I))


_REQUEST = re.compile(r"[/_-](?:place[-_]?order|purchases?|pay|payments?|charges?|delete|destroy|unsubscribe|subscribe|transfers?|donate)/?$", re.I)
_PAGE_POST = re.compile(r"/(?:orders?|bookings?|reservations?|checkout)/?$", re.I)


def commits_request(method: str, url: str, navigation: bool, by_step: bool = False) -> bool:
    """Does the request itself look like a commit? The net under the names, for controls that do not say what they do. ``by_step``: it
    was sent by something that was done on the page, not by the page itself, which may ask for its orders this way."""
    path = urlsplit(url).path
    if method.upper() == "POST" and re.search(r"(?<!/search)/(?:place[-_]?order|purchases?|pay|payments?|charges?)/?$", path, re.I):
        return True
    if re.search(r"cart|basket|\bbag\b|wishlist|log-?in|sign-?in|session|search|cookie|consent", path, re.I) or method.upper() in ("HEAD", "OPTIONS"):
        return False
    if method.upper() == "GET":
        return navigation and acts_when_opened(url)
    return method.upper() == "DELETE" or bool(_REQUEST.search(path)) or acts_when_opened(url) or navigation and bool(_PAGE_POST.search(path)) \
        or by_step and bool(re.search(r"/(?:orders?|bookings?|reservations?)/?$", path, re.I))


_PIXELS = re.compile(r"(?:^|\.)(?:facebook\.com/tr\b|(?:google-analytics|googletagmanager|scorecardresearch|quantserve|hotjar|clarity)\.|bat\.bing\.com/|px\.ads\.linkedin\.com/"
                     r"|(?:analytics|ct|t|p)\.(?:tiktok|pinterest|twitter|x|co)\b|google\.[a-z.]{2,6}/(?:ads|pagead)/)", re.I)
# Adverts, visitor statistics and film: they go on for as long as a page is open and never bring what it is read for. By the
# names of those who run them, or an address that only an advert auction has. Whoever is not known here may bring data.
_NO_DATA = re.compile(
    r"^[^/]*(?:^|\.)(?:(?:google-?analytics|googletagmanager|googlesyndication|googleadservices|doubleclick|2mdn|teads|ezoic|adthrive|rubiconproject|3lift|smartadserver|optable|criteo|pubmatic"
    r"|openx|adnxs|amazon-adsystem|casalemedia|indexww|sharethrough|taboola|outbrain|quantserve|scorecardresearch|hotjar|fullstory|bugsnag|liadm|33across|gumgum|sovrn|lijit|bidswitch"
    r"|adsrvr|ttdcdn|demdex|brainlyads|trustedstack|akctvcontrol|smartlook|mouseflow|crazyegg|chartbeat|adform|yieldmo|connatix)\.[a-z.]{2,6}"
    r"|mc\.yandex\.(?:ru|com)|analytics\.google\.com|pubgw\.yahoo\.com|(?:[\w-]+-)?id5-sync\.com|ad-delivery\.net|privacymanager\.io|raptive\.com|clarity\.ms|media\.net|ay\.delivery|nr-data\.net|sentry\.io|applicationinsights\.azure\.com|bat\.bing\.com|px\.ads\.linkedin\.com|(?:analytics|ct)\.(?:tiktok|pinterest)\.com)(?=/|$)"
    r"|/openrtb2?/|/g/collect$|\d\.(?:ts|m4s)$|\.m3u8$", re.I)
# What a search or a query is posted with when it also changes something.
_ALSO_ACTS = re.compile(r"""^\s*mutation\b|["']query["']\s*:\s*["'](?:\s|\\n)*mutation\b|(?:^|[&,{\s"'])(?:save|subscribe|newsletter|notify|alert|opt_?in)\w*["']?\s*[=:]\s*["']?(?:1|true|on|yes)\b""", re.I)


def _also_acts(request) -> bool:
    try:
        return bool(_ALSO_ACTS.search(request.post_data or ""))
    except Exception:  # noqa: BLE001 - not text
        return False


# Hosts that only serve adverts. Nothing a task asks for comes from them, and pages with them never come to rest.
_ADVERTS = re.compile(r"(?:^|\.)(?:doubleclick\.net|googlesyndication\.com|adnxs\.com|amazon-adsystem\.com|criteo\.(?:com|net)"
                      r"|rubiconproject\.com|pubmatic\.com|openx\.net|casalemedia\.com|adsrvr\.org|3lift\.com|bidswitch\.net"
                      r"|smartadserver\.com|taboola\.com|outbrain\.com|sharethrough\.com|connatix\.com|indexww\.com)$", re.I)


def public_addresses(host: str, port: int = 443, private_ok: bool = False) -> list[str]:
    """IPv4 addresses of ``host``, all public unless ``private_ok``; anything else is refused."""
    try:
        found = list(dict.fromkeys(i[4][0] for i in socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)))
    except OSError as exc:
        raise PageError(f"{host} does not resolve: {exc}") from exc
    ips = [ipaddress.ip_address(a) for a in found]
    if not ips or not (private_ok or all(ip.is_global and not ip.is_multicast for ip in ips)):
        raise PageError(f"{host} is not a public address")
    return found


_LOOKUPS: dict[str, tuple[float, Future]] = {}  # host -> when it was asked, its answer
_LOOKUP_LOCK = threading.Lock()
_REFUSED_S = 300.0  # a host that was refused is not asked again for this long


def _lookup(host: str) -> Future:
    """``public_addresses`` on another thread, so a name that takes seconds to resolve holds up nothing else.

    One lookup per host at a time. A refusal is remembered for a while; a good answer is not, since what a name points
    to can change and must be checked again.
    """
    with _LOOKUP_LOCK:
        asked, future = _LOOKUPS.get(host, (0.0, None))
        if future is not None and (not future.done() or (future.exception() and time.monotonic() - asked < _REFUSED_S)):
            return future
        future = Future()
        _LOOKUPS[host] = (time.monotonic(), future)

    def ask() -> None:
        try:
            future.set_result(public_addresses(host))
        except BaseException as exc:  # noqa: BLE001 - handed to whoever waits
            future.set_exception(exc)
    threading.Thread(target=ask, daemon=True, name="compass-dns").start()  # daemon: a slow name never delays the exit
    return future


class _PublicOnly(httpcore.NetworkBackend):
    """Connects only to the address that was checked, so a name cannot change its meaning in between.

    IPv4 only: a site with a dead IPv6 route costs 20 s per first connection. The browser covers the rest.
    """

    def __init__(self):
        self._real = httpcore.SyncBackend()

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        found = public_addresses(host, port, host.lower() in getattr(_NAMED, "hosts", frozenset()))[:3]
        for address in found[:-1]:
            try:
                return self._real.connect_tcp(address, port, timeout, None, socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout):
                continue
        return self._real.connect_tcp(found[-1], port, timeout, None, socket_options)

    def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise PageError("local sockets are not opened")

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


_NAMED = threading.local()  # hosts the current goal names itself; only those may be private


def _http_client() -> httpx.Client:
    global _CLIENT
    with _CLIENT_LOCK:
        if _CLIENT is None:
            transport = httpx.HTTPTransport(http2=True)
            transport._pool = httpcore.ConnectionPool(
                ssl_context=httpx.create_ssl_context(), http2=True, max_connections=64, max_keepalive_connections=64,
                keepalive_expiry=120.0, network_backend=_PublicOnly())
            _CLIENT = httpx.Client(
                transport=transport,
                follow_redirects=True, timeout=httpx.Timeout(25.0, connect=6.0),
                headers={"User-Agent": UA, "Accept-Language": "en-GB,en;q=0.9",
                         "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"})
        return _CLIENT


_CLIENT: httpx.Client | None = None
_CLIENT_LOCK = threading.Lock()
_CACHE_LOCK = threading.Lock()


class BrowserStuck(PageError):
    """A page froze and the browser's thread with it."""


@dataclass(frozen=True)
class BrowserChoice:
    """Which browser opens the pages, and where it says it is.

    ``name``: "" for Playwright's own Chromium (or, when that is not installed, the Chrome or Edge on this machine),
    "chrome", "msedge", or the address of a browser that is already running with remote debugging ("http://127.0.0.1:9222",
    "wss://..."): it gets separate private windows, never the tabs or sign-ins that are open there.
    ``location``: latitude and longitude, given to pages that ask for it."""

    name: str = ""
    headless: bool = True
    locale: str = "en-GB"
    timezone: str = ""
    location: tuple[float, float] | None = None

    def __post_init__(self):
        if self.name not in ("", "chrome", "msedge") and not re.match(r"(?:https?|wss?)://\S+$", self.name):
            raise ValueError(f"browser {self.name!r}: give chrome, msedge, or the http or ws address of a running browser")
        if self.location is not None and not (len(self.location) == 2 and abs(self.location[0]) <= 90 and abs(self.location[1]) <= 180):
            raise ValueError("location is a latitude (-90 to 90) and a longitude (-180 to 180)")

    def window(self) -> dict[str, Any]:
        """What a new private window is opened with."""
        out: dict[str, Any] = {"locale": self.locale}
        if self.timezone:
            out["timezone_id"] = self.timezone
        if self.location is not None:
            out.update(geolocation={"latitude": self.location[0], "longitude": self.location[1]}, permissions=["geolocation"])
        return out

    def start(self, pw):
        if "://" in self.name:
            return pw.chromium.connect_over_cdp(self.name, timeout=15_000)
        why = None
        for channel in ([self.name] if self.name else [None, "chrome", "msedge"]):
            try:
                return pw.chromium.launch(headless=self.headless, channel=channel)
            except Exception as exc:  # noqa: BLE001 - try the next one, tell of the first below
                why = why or exc
        if "Executable doesn't exist" in str(why) or "is not found at" in str(why):
            raise PageError(f"no {self.name or 'browser'} on this machine; run: playwright install {self.name or 'chromium'}") from None
        raise why


class BrowserThread:
    """One Chromium owned by one thread; other threads hand it work. A few are shared so pages open side by side."""

    SHARED = 5
    WARM_SHARED = 3
    _pool: list[BrowserThread] = []
    _pool_lock = threading.Lock()

    @classmethod
    def shared(cls, choice: BrowserChoice | None = None) -> BrowserThread:
        """The least busy shared browser of that kind."""
        choice = choice or BrowserChoice()
        kind = (choice.name, choice.headless)
        with cls._pool_lock:
            cls._pool = [b for b in cls._pool if b._thread.is_alive()]
            same = [b for b in cls._pool if (b.choice.name, b.choice.headless) == kind]
            free = next((b for b in same if b.load == 0), None)
            if free is None and len(same) < cls.SHARED:
                free = cls(choice)
                cls._pool.append(free)
            chosen = free or min(same, key=lambda b: b.load)
            chosen.load += 1  # given back when the work it was asked for is done
            return chosen

    def __init__(self, choice: BrowserChoice | None = None):
        self.choice = choice or BrowserChoice()
        self.load = 0
        self._jobs: queue.Queue = queue.Queue()
        self._warm_context = None
        self._warm_anchor = None
        self._warm_browser = None
        self._page_guards: dict[object, object] = {}
        self._tab_popups: dict[object, list[object]] = {}
        self._current_tab = None
        self.warm_reuses = 0
        self._thread = threading.Thread(target=self._loop, daemon=True, name="atlas-pilot-browser")
        self._thread.start()

    @classmethod
    def warm_up(cls) -> None:
        """Start the shared browsers and warm contexts ahead of the first page that needs one."""
        for browser in [cls.shared() for _ in range(cls.WARM_SHARED)]:
            browser.submit(lambda b, t=browser: t._ensure_warm_context(b)).add_done_callback(lambda _f, b=browser: b.done())

    def _on_context_page(self, page) -> None:
        if page in self._page_guards or page is self._warm_anchor:
            return
        cur = self._current_tab
        if cur is not None and cur in self._page_guards:
            self._page_guards[page] = self._page_guards[cur]
            self._tab_popups.setdefault(cur, []).append(page)

    def _dispatch_route(self, route) -> None:
        page = None
        try:
            page = route.request.frame.page
        except Exception:  # noqa: BLE001
            page = None
        guard = self._page_guards.get(page) if page is not None else None
        if guard is None and self._current_tab is not None:
            guard = self._page_guards.get(self._current_tab)
            if guard is not None and page is not None and page is not self._warm_anchor:
                self._page_guards[page] = guard
                self._tab_popups.setdefault(self._current_tab, []).append(page)
        if guard is not None:
            guard(route)
            return
        if route.request.method.upper() not in ("GET", "HEAD", "OPTIONS"):
            route.abort()
            return
        route.continue_()

    def _ensure_warm_context(self, browser):
        """Keep one reusable read-only BrowserContext warm across replays so Chromium, TLS and static caches persist."""
        if (
            self._warm_context is not None
            and self._warm_browser is browser
            and browser.is_connected()
        ):
            try:
                if self._warm_anchor is None or self._warm_anchor.is_closed():
                    self._warm_anchor = self._warm_context.new_page()
                self.warm_reuses += 1
                return self._warm_context
            except Exception:  # noqa: BLE001 - recreate broken context cleanly
                self._warm_context = None
                self._warm_anchor = None
        ctx = browser.new_context(
            user_agent=_browser_ua(browser), locale="en-GB", viewport={"width": 1280, "height": 1600}
        )
        self._page_guards.clear()
        self._tab_popups.clear()
        self._current_tab = None
        ctx.route("**/*", self._dispatch_route)
        ctx.route_web_socket("**/*", lambda ws: None)  # the page talks to nobody
        ctx.add_init_script(_NO_UNLOAD_SEND_JS)
        ctx.on("page", self._on_context_page)
        self._warm_context = ctx
        self._warm_browser = browser
        self._warm_anchor = ctx.new_page()
        return ctx

    def _loop(self) -> None:
        from playwright.sync_api import sync_playwright  # noqa: PLC0415
        again = None  # a job that found what starts browsers dead: done once more with a new one
        while True:
            driver = sync_playwright()
            try:
                pw = driver.start()
            except BaseException as exc:  # noqa: BLE001 - handed to the waiting caller
                (again or self._jobs.get())[1].set_exception(exc)
                again = None
                continue
            again = self._serve(pw, again)
            with contextlib.suppress(Exception):
                pw.stop()

    def _serve(self, pw, again):
        """Do one job after another. When no browser can be started any more, give back the job that found it so."""
        browser = None
        while True:
            fn, future = job = again or self._jobs.get()
            try:
                if browser is None or not browser.is_connected():
                    self._warm_context = None
                    self._warm_anchor = None
                    try:
                        browser = self.choice.start(pw)
                    except PageError:
                        raise
                    except Exception:
                        if job is again:
                            raise
                        return job
                future.set_result(fn(browser))
            except BaseException as exc:  # noqa: BLE001 - handed to the waiting caller
                future.set_exception(exc)
            again = None

    def done(self) -> None:
        with self._pool_lock:
            self.load = max(0, self.load - 1)

    def run(self, fn, timeout: float = 60.0, limit: float | None = None):
        """Do ``fn`` on the browser's thread. ``limit``: how long it may take once begun (waiting in line not counted);
        past that the thread is given up (``BrowserStuck``) and new work gets another browser."""
        began = threading.Event()

        def job(browser):
            began.set()
            return fn(browser)
        future = self.submit(job)
        if limit is None:
            return future.result(timeout=timeout)
        if not began.wait(timeout):
            raise TimeoutError("the browser is busy")
        try:
            return future.result(timeout=limit)
        except TimeoutError:
            if future.done():
                raise  # the work itself ran out of time
            with self._pool_lock:
                if self in self._pool:
                    self._pool.remove(self)
            raise BrowserStuck(f"the page did not react for {limit:.0f} s") from None

    def submit(self, fn) -> Future:
        future: Future = Future()
        self._jobs.put((fn, future))
        return future


def registrable(host: str) -> str:
    parts = (host or "").lower().strip(".").split(".")
    if len(parts) <= 2:
        return ".".join(parts)
    second = parts[-2] in {"co", "com", "org", "net", "gov", "ac", "edu", "gob", "go", "or", "ne", "nic", "mil"}
    return ".".join(parts[-3:] if second and len(parts[-1]) == 2 else parts[-2:])


class Web:
    """What a program sees as ``web``. One instance per attempt; ``cache`` may be shared so a page is opened once."""

    def __init__(self, goal: str = "", *, commit_approved: bool = False, deadline: float | None = None,
                 cache: dict | None = None, browser: BrowserThread | None = None, needs_browser=(), read_only: bool = False,
                 fresh: bool = False, state: dict | None = None, choice: BrowserChoice | None = None):
        self._choice = choice or BrowserChoice()
        self.pictures = False  # load images and fonts too: only when a picture of the page is wanted
        self.seen = False  # images only, once the client has asked to see the page
        self.unseen: set[str] = set()  # images that were asked for before that, and not again since
        self._needs_browser = set(needs_browser)  # addresses known to open only in a real browser
        self._sends_nothing = False  # not even a search or a sum, nor an address that acts when it is opened
        self.held: list[str] | None = None  # while saved steps run ahead: the addresses that act which were refused
        self._stops = None  # with sends approved: says of a request that it still may not go
        self._state = state  # a saved sign-in (cookies and storage) its tabs start with; needs ``fresh``
        self._fresh = bool(fresh)  # tabs get their own cookies and storage: what one task does never shows in another
        self._goal, self._approved = goal, bool(commit_approved)
        self._deadline = deadline
        self._named = frozenset(re.findall(r"(?:[a-z0-9-]+\.)+[a-z0-9]+|localhost", goal.lower()))
        self._public: set[str] = set()
        self._read_only = read_only and not commit_approved  # pages can be opened, nothing can be clicked or typed
        self._acted = self._read_only  # a program clicked or typed something; from then on sending needs approval
        self._cache: dict[str, Future] = {} if cache is None else cache
        self._cache_lock = _CACHE_LOCK  # the two solvers share one cache
        self._browser = browser
        self.opened: list[Page] = []
        self._log_lock = threading.Lock()
        self.blocked: list[str] = []
        self.refused_actions: list[str] = []
        self._sessions: list[BrowserSession] = []

    @property
    def refused(self) -> list[str]:
        """Refused sends triggered by an interactive step (click/fill/choose/check/press), not passive page loads."""
        out = list(self.refused_actions)
        for s in self._sessions:
            if s._touched and s._refusals:
                out.extend(s._refusals)
        return out

    def _left(self, want: float) -> float:
        if self._deadline is None:
            return want
        left = self._deadline - time.monotonic()
        if left <= 0.2:
            raise TimeoutError("out of time")
        return min(want, left)

    def _allowed(self, url: str, *, waiting=None, most_s: float = 25.0) -> None:
        """Raise unless ``url`` may be opened. ``waiting`` is called over and over while its host is looked up (at most
        ``most_s``), so a request handler can let everything else go on."""
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if parts.scheme not in ("http", "https") or not host:
            raise PageError(f"not a web address: {url[:200]}")
        if parts.username or parts.password:
            raise PageError("addresses with credentials are not opened")
        if host not in self._named and host not in self._public:
            found = _lookup(host)  # never reach into the caller's own network unless the goal names it
            end = time.monotonic() + most_s
            try:
                found.result(timeout=0.01 if waiting else most_s)
            except TimeoutError:
                while not found.done():
                    if waiting is None or time.monotonic() > end:
                        raise PageError(f"{host} took too long to resolve") from None
                    waiting()
                found.result()
            self._public.add(host)

    def _log(self, page: Page) -> Page:
        with self._log_lock:
            if page not in self.opened:
                self.opened.append(page)
        return page

    def get(self, url: str, render: bool = False, wait_for: str = "") -> Page:
        """Open ``url`` and return its Page. ``render=True`` forces a real browser.

        ``wait_for``: words (or a CSS selector) the page must show; a browser is used when the plain page lacks them.
        """
        url = str(url).strip()
        if not re.match(r"https?://", url, re.I):
            url = "https://" + url.lstrip("/")
        url = url.split("#", 1)[0]
        self._allowed(url)
        render = render or url in self._needs_browser
        key = ("r:" if render else "") + url + (f"\n{wait_for}" if wait_for else "")
        with self._cache_lock:
            future = self._cache.get(key)
            mine = future is None
            if mine:
                future = self._cache[key] = Future()
        if mine:
            try:
                page = self._open(url, render, wait_for)
                page.wait_for = wait_for
                if page.rendered and not render and not wait_for:
                    with self._cache_lock:
                        self._cache.setdefault("r:" + url, future)
                future.set_result(page)
            except BaseException as exc:  # noqa: BLE001 - every waiter sees the same failure
                with self._cache_lock:
                    self._cache.pop(key, None)
                future.set_exception(exc)
        page = future.result(timeout=self._left(60.0))
        return self._log(page)

    def get_many(self, urls, render: bool = False, wait_for: str = "") -> list[Page]:
        """Open several addresses at the same time, in order. A failure raises for the first failing one."""
        urls = [str(u) for u in urls][:200]
        results: list = [None] * len(urls)
        gate = threading.Semaphore(12)

        def one(i: int, u: str) -> None:
            with gate:
                try:
                    results[i] = self.get(u, render, wait_for)
                except BaseException as exc:  # noqa: BLE001 - re-raised below in the caller's thread
                    results[i] = exc

        threads = [threading.Thread(target=one, args=(i, u), daemon=True) for i, u in enumerate(urls)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        for r in results:
            if isinstance(r, BaseException):
                raise r
        return results

    def side_by_side(self, urls, same: Callable[[int, str], bool] | None = None) -> list[Page | None]:
        """Read several pages at once, in order; None for one that could not be read. Those that a script draws are opened as tabs
        of one window, so none waits for another. ``same``: does page n say what it is known to say? Then one that does not is None,
        and a page that a script draws has ``_Rest``'s time to say it."""
        urls = [str(u) for u in urls]
        pages: list[Page | None] = [None] * len(urls)

        def plain(n: int) -> None:
            for attempt in range(2):
                try:
                    self._allowed(urls[n])
                    pages[n] = self._plain(urls[n])
                    return
                except httpx.HTTPError:
                    time.sleep(0 if attempt else 0.3)
                except Exception:  # noqa: BLE001 - not opened, or too large
                    return
        threads = [threading.Thread(target=plain, args=(n,), daemon=True) for n in range(len(urls))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        by_script = [n for n, p in enumerate(pages) if p is None or _needs_browser(p) or p.status < 400 and len(squash(p.text)) < 80]
        drawn: dict[int, Page] = {}
        if by_script:
            with contextlib.suppress(Exception):  # what was read without a browser is still there
                drawn = self._drawn({n: urls[n] for n in by_script}, same)
        for n, page in drawn.items():
            old = pages[n]
            if old is None or old.status >= 400 or page.status < 400 and len(squash(page.text)) >= len(squash(old.text)):
                pages[n] = page
        return [p if p is not None and (same is None or same(n, p.text)) else None for n, p in enumerate(pages)]

    def _drawn(self, urls: dict[int, str], same: Callable[[int, str], bool] | None) -> dict[int, Page]:
        thread = self._browser or BrowserThread.shared(self._choice)

        def work(browser) -> dict[int, Page]:
            tab, context = _open_tab(browser, thread, self)
            if context is None:
                _close_tab(tab, None, thread)
                raise PageError("pages are read side by side in a window of their own only")
            done: dict[int, Page] = {}
            try:
                began, open_now = time.monotonic(), {}
                for n, url in urls.items():
                    tab = tab if not open_now and tab.url == "about:blank" else context.new_page()
                    busy = _loading(tab)
                    with contextlib.suppress(Exception):  # that one does not open: the others may
                        open_now[n] = [tab, busy, tab.goto(url, wait_until="commit", timeout=self._left(25.0) * 1000), None, ""]
                while open_now and time.monotonic() - began < self._left(25.0):
                    for n, one in list(open_now.items()):
                        page, busy, response, rest, last = one
                        with contextlib.suppress(Exception):  # it goes on to another address just now
                            if rest is None and page.evaluate("() => document.readyState") == "loading":
                                continue
                            rest = one[3] = rest or _Rest(busy, quiet_ms=500, most_s=10.0, patient=True)
                            over = rest.over(page)
                            if same is not None and not over:
                                one[4] = page.evaluate("() => document.body ? document.body.innerText : ''")
                                over = one[4] != last and same(n, _snapshot(page, urls[n], response).text)
                            if over or time.monotonic() > rest.end:
                                done[n] = _snapshot(page, urls[n], response)
                                del open_now[n]
                    tab.wait_for_timeout(50)
                return done
            finally:
                _close_tab(tab, context, thread)
        try:
            return thread.run(work, timeout=self._left(60.0))
        finally:
            thread.done()

    def browser(self, url: str) -> BrowserSession:
        """Open ``url`` in a real browser and keep it open for clicking, typing and choosing."""
        if self._read_only:
            raise NeedsApproval("this question may ask for something that needs the user's approval, so pages can only be read")
        if not re.match(r"https?://", str(url), re.I):
            url = "https://" + str(url)
        self._allowed(url)
        return BrowserSession(self, url)

    def close(self) -> None:
        """Close every browser tab a program left open."""
        for session in self._sessions:
            try:
                session.close()
            except Exception:  # noqa: BLE001 - the tab may never have opened
                pass
        self._sessions = []

    def _open(self, url: str, render: bool, wait_for: str = "") -> Page:
        plain: Page | None = None
        problem = ""
        if not render:
            for attempt in range(2):
                try:
                    plain = self._plain(url)
                    break
                except httpx.HTTPError as exc:
                    problem = f"{type(exc).__name__}: {exc}"
                    if attempt == 0:
                        time.sleep(0.3)
            if plain is not None and not _needs_browser(plain) and (not wait_for or _shown(wait_for, plain.text)):
                return plain
        try:
            return self._rendered(url, wait_for)
        except Exception as exc:
            if plain is not None and not wait_for:
                return plain
            raise PageError(f"could not open {url}: {problem or exc}") from exc

    def _plain(self, url: str) -> Page:
        _NAMED.hosts = self._named
        with _http_client().stream("GET", url, timeout=self._left(25.0)) as r:
            chunks, size = [], 0
            for chunk in r.iter_bytes():
                chunks.append(chunk)
                size += len(chunk)
                if size > MAX_BYTES:
                    raise PageError(f"{url} is larger than {MAX_BYTES // 1_000_000} MB")
            raw = b"".join(chunks)
            ctype = r.headers.get("content-type", "")
            return Page(url, str(r.url), r.status_code, ctype, _decode(raw, ctype),
                        hops=[str(h.url) for h in r.history])

    def _rendered(self, url: str, wait_for: str = "") -> Page:
        thread = self._browser or BrowserThread.shared(self._choice)

        def work(browser) -> Page:
            tab, own_context = _open_tab(browser, thread, self, refused=None)
            prev_tab = thread._current_tab
            thread._current_tab = tab
            try:
                busy = _loading(tab)
                response = tab.goto(url, wait_until="domcontentloaded", timeout=self._left(25.0) * 1000)
                if wait_for:
                    _stays(tab, wait_for, self._left(20.0), busy)
                else:
                    _settle(tab, busy)
                return _snapshot(tab, url, response)
            finally:
                thread._current_tab = prev_tab
                _close_tab(tab, own_context, thread)
        try:
            return thread.run(work, timeout=self._left(60.0))
        finally:
            thread.done()


def _decode(raw: bytes, ctype: str) -> str:
    named = re.search(r"charset=[\"']?([\w-]+)", ctype, re.I) or re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)",
                                                                              raw[:4096], re.I)
    names = []
    if named:
        name = named.group(1)
        names.append(name.decode() if isinstance(name, bytes) else name)
    for name in [*names, "utf-8"]:
        try:
            return raw.decode(name)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("cp1252", "replace")


def _needs_browser(page: Page) -> bool:
    if page.status in (401, 403, 405, 406, 429, 503):
        return True
    if not page.is_html:
        return False
    text = page.text
    return (len(text) < 600 and "<script" in page.html.lower()) or (len(text) < 3000
                                                                   and bool(_CHALLENGE.search(page.title + text[:500])))


def _browser_ua(browser) -> str:
    """The installed browser under its real version, as everywhere else in Atlas a normal Chrome name."""
    return (f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
            f"Chrome/{browser.version.split('.')[0]}.0.0.0 Safari/537.36")


def _yield_to_page(request) -> None:
    """Let the page and its other requests go on for a moment while this one waits."""
    try:
        request.frame.page.wait_for_timeout(20)
    except Exception:  # noqa: BLE001 - the page is gone, or the request has no page
        time.sleep(0.02)


def _no_picture(url: str) -> bool:
    """An address asked for as an image that counts a visitor or does something, instead of showing one."""
    at = urlsplit(url)
    return _PIXELS.search(f"{at.hostname}{at.path}") is not None or not re.search(r"\.(?:png|jpe?g|gif|svg|webp|avif|ico|bmp)$", at.path, re.I) and (
        OPENED_ACTS.search(at.path) or _STATISTICS.search(at.path) or re.search(r"/(?:cart|basket|bag|wish-?list)/add\b", at.path, re.I)) is not None


def _guard_for(web: Web, refused: list | None = None):
    def guard(route):
        request = route.request
        kind = request.resource_type
        if kind in ("media", "ping", "beacon") or kind == "font" and not web.pictures or kind == "image" and _no_picture(request.url):
            return route.abort()
        if kind == "image":
            if not (web.pictures or web.seen):
                if len(web.unseen) < 500:
                    web.unseen.add(request.url)
                return route.abort()
            web.unseen.discard(request.url)
        if _ADVERTS.search(urlsplit(request.url).hostname or "") and _other_site(request):
            return route.abort()
        if request.url.startswith(("http:", "https:")):
            try:
                web._allowed(request.url, waiting=lambda: _yield_to_page(request),
                             most_s=25.0 if request.is_navigation_request() else 4.0)
            except PageError:
                web.__dict__.setdefault("unsent", set()).add(request)
                return route.abort()
        if web._approved and web._stops is not None and (web._acted or request.method.upper() != "GET") and not (
                request.method.upper() == "GET" and _in_frame(request) or _other_site(request) and _STATISTICS.search(urlsplit(request.url).path)) and web._stops(request):
            if refused is not None and web._acted:  # what a page sends by itself while it opens is no step to say yes to
                refused.append(f"{request.method} {request.url[:300]}")
            return route.abort()
        if not web._approved and request.is_navigation_request() and (acts_when_opened(request.url) if not web._sends_nothing else OPENED_ACTS.search(urlsplit(request.url).path)) and (
                web.held is not None or web._acted and not _in_frame(request)):
            for log in (web.blocked, refused, web.held):
                if log is not None:
                    log.append(f"{request.method} {request.url[:300]}")
            return route.abort()
        if request.method.upper() not in ("GET", "HEAD", "OPTIONS") and not web._approved:
            # A page's own background calls while it loads are part of opening it. Once the program has clicked or
            # typed, sending anything but a search is the user's decision.
            path, step = urlsplit(request.url).path, getattr(web, "_step", "")
            asks = request.method.upper() == "POST" and (
                _SEARCHY.search(path) and not getattr(web, "_does", False)
                or step == "asks" and not _ACTS.search(path) and not _other_site(request)
            )
            if not web._acted and commits_request(request.method, request.url, request.is_navigation_request()):
                return route.abort()  # a page that orders or deletes by itself as it opens
            if (web._acted or request.is_navigation_request()) and (not asks or web._sends_nothing or _also_acts(request)):
                # Nothing is sent either way. A page reporting to another site, or its visitor counter, is dropped quietly,
                # and so is whatever it posts when the step only opened a link.
                if (step or not web._acted) and _in_frame(request) and request.is_navigation_request() or step and _embedded(request):
                    pass  # an advert's or a silent sign-in's own frame, or something else put into the page that talks to its own site
                elif request.is_navigation_request() or not (_STATISTICS.search(path) or _other_site(request) or step == "looks"):
                    for log in (web.blocked, refused):
                        if log is not None:
                            log.append(f"{request.method} {request.url[:300]}")
                return route.abort()
        if request.is_navigation_request() and request.method.upper() == "GET":
            _new_page_soon(web, request)
            if not _in_frame(request):
                web.unseen.clear()
            headers = dict(request.headers)
            headers["cache-control"] = "no-cache"
            return route.continue_(headers=headers)
        return route.continue_()
    return guard


def _in_frame(request) -> bool:
    try:
        return request.frame.parent_frame is not None
    except Exception:  # noqa: BLE001 - a popup has no page yet
        return False


def _embedded(request) -> bool:
    try:
        return request.frame.parent_frame is not None and registrable(urlsplit(request.frame.page.url).hostname or "") != registrable(urlsplit(request.url).hostname or "")
    except Exception:  # noqa: BLE001
        return False


def _new_page_soon(web: Web, request) -> None:
    """Nothing was done yet on a page that is just being opened: what it posts by itself while it loads is part of opening it."""
    try:
        frame = request.frame
        page = frame.page
        if frame != page.main_frame:
            return

        def arrived(now):
            if now == page.main_frame:
                web._acted = web._read_only
                page.remove_listener("framenavigated", arrived)
                page.remove_listener("requestfailed", not_a_page)

        def not_a_page(failed):  # a download, or no content: the page is still the one something was done on
            if failed == request:
                page.remove_listener("framenavigated", arrived)
                page.remove_listener("requestfailed", not_a_page)
        page.on("framenavigated", arrived)
        page.on("requestfailed", not_a_page)
    except Exception:  # noqa: BLE001 - a popup has no page yet
        pass


# Chromium runs keepalive fetches and pagehide/unload sends outside the tab's CDP Fetch interceptor when a tab navigates or closes.
# Strip keepalive on mutating fetches so they stay under the route guard, and drop mutating sends once pagehide/unload begins.
_NO_UNLOAD_SEND_JS = """(() => {
  const safe = new Set(['GET', 'HEAD', 'OPTIONS']);
  let leaving = false;
  addEventListener('pagehide', () => { leaving = true; }, true);
  addEventListener('unload', () => { leaving = true; }, true);
  const origFetch = window.fetch;
  if (origFetch) {
    window.fetch = function(input, init) {
      const isReq = typeof Request !== 'undefined' && input instanceof Request;
      const m = String((init && init.method) || (isReq && input.method) || 'GET').toUpperCase();
      if (!safe.has(m)) {
        if (leaving) return Promise.reject(new TypeError('Blocked during unload'));
        if (init && init.keepalive) init = Object.assign({}, init, {keepalive: false});
        else if (isReq && input.keepalive) input = new Request(input, {keepalive: false});
      }
      return origFetch.call(this, input, init);
    };
  }
  const origOpen = XMLHttpRequest.prototype.open;
  const origSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function(m) { this._compassM = String(m || 'GET').toUpperCase(); return origOpen.apply(this, arguments); };
  XMLHttpRequest.prototype.send = function() { if (leaving && !safe.has(this._compassM || 'GET')) return; return origSend.apply(this, arguments); };
  if (navigator.sendBeacon) {
    const origBeacon = navigator.sendBeacon.bind(navigator);
    navigator.sendBeacon = function() { return leaving ? false : origBeacon.apply(navigator, arguments); };
  }
})();"""


def _watch_redirects(page, web: Web) -> None:
    """Where a site sends a page or a frame on to does not come by the guard: while saved steps run ahead, not to an address that acts."""
    cdp = page.context.new_cdp_session(page)

    def paused(event):
        to, stop = event["request"]["url"], {}
        if web.held is not None and OPENED_ACTS.search(urlsplit(to).path):
            web.held.append(f"GET {to[:300]}")
            stop = {"errorReason": "BlockedByClient"}
        with contextlib.suppress(Exception):  # the page is gone
            cdp.send("Fetch.failRequest" if stop else "Fetch.continueRequest", {"requestId": event["requestId"], **stop})
    cdp.on("Fetch.requestPaused", paused)
    cdp.send("Fetch.enable", {"patterns": [{"resourceType": "Document"}]})


def _open_tab(browser, thread: BrowserThread, web: Web, refused: list | None = None):
    """Open an isolated tab. Read-only runs reuse the thread's warm BrowserContext; approved runs get a fresh one."""
    if web._approved or getattr(web, "_fresh", False):
        context = browser.new_context(
            user_agent=_browser_ua(browser), viewport={"width": 1280, "height": 1600}, **web._choice.window(),
            storage_state=getattr(web, "_state", None), http_credentials=getattr(web, "basic", None),
        )
        context.route("**/*", _guard_for(web, refused))
        if not web._approved:
            context.route_web_socket("**/*", lambda ws: None)  # the page talks to nobody
            context.add_init_script(_NO_UNLOAD_SEND_JS)
        tab = context.new_page()
        if web.held is not None:
            _watch_redirects(tab, web)
            context.on("page", lambda popup: _watch_redirects(popup, web))
        return tab, context
    context = thread._ensure_warm_context(browser)
    guard = _guard_for(web, refused)
    tab = context.new_page()
    thread._page_guards[tab] = guard
    thread._tab_popups[tab] = []
    return tab, None


def _refuse_the_rest(where) -> None:
    """Every request waits for this program's yes. One made since the last call still waits, and the browser would let it go as the
    window closes, whatever it is: refuse those, also where the task may send."""
    with contextlib.suppress(Exception):
        where.route("**/*", lambda route: route.abort())


def _close_tab(tab, own_context, thread: BrowserThread | None = None, sends: bool = False) -> None:
    popups = thread._tab_popups.pop(tab, []) if thread is not None else []
    places = [own_context] if own_context is not None else [tab, *popups]
    if sends:  # what was said yes to may wait here already: that is judged as ever. Nothing that follows from it, and no other page
        for where in places:
            with contextlib.suppress(Exception):
                where.route("**/*", lambda route: route.abort() if route.request.is_navigation_request() else route.fallback())
        with contextlib.suppress(Exception):
            tab.wait_for_timeout(1)
    for where in places:
        _refuse_the_rest(where)
    if sends:
        with contextlib.suppress(Exception):
            tab.wait_for_timeout(100)  # for what was let go to leave
    for popup in popups:
        try:
            popup.close()
        except Exception:  # noqa: BLE001
            pass
        if thread is not None:
            thread._page_guards.pop(popup, None)
    try:
        tab.close()
    except Exception:  # noqa: BLE001
        pass
    if thread is not None:
        thread._page_guards.pop(tab, None)
        if thread._current_tab is tab:
            thread._current_tab = None
    if own_context is not None:
        try:
            own_context.close()
        except Exception:  # noqa: BLE001
            pass


def _context(browser, web: Web, refused: list | None = None):
    context = browser.new_context(user_agent=_browser_ua(browser), locale="en-GB", viewport={"width": 1280, "height": 1600})
    context.route("**/*", _guard_for(web, refused))
    if not web._approved:
        context.route_web_socket("**/*", lambda ws: None)  # the page talks to nobody
        context.add_init_script(_NO_UNLOAD_SEND_JS)
    return context


def _other_site(request) -> bool:
    try:
        page = urlsplit(request.frame.url).hostname or ""
    except Exception:  # noqa: BLE001 - the frame is gone
        return False
    return bool(page) and registrable(page) != registrable(urlsplit(request.url).hostname or "")


class _Busy(set):
    """Requests under way. One that has been open for ``POLL_S`` is the page listening for news, not loading."""

    POLL_S = 3.0
    SLOW_S = 6.0
    BODY_S = 1.5
    NEXT_PAGE_S = 10.0

    def __init__(self):
        super().__init__()
        self.begun: dict[object, float] = {}
        self.next_page: dict[object, float] = {}  # asked for, and the site has not answered yet
        self.new_page = 0.0  # when the page now open came
        self.again: dict[tuple, int] = {}  # how often the page has asked just this since the last step
        self.answered: dict[object, float] = {}  # the site has begun to answer

    def leaving(self) -> bool:
        """Is another page on its way in place of this one?"""
        now = time.monotonic()
        return any(now - t < self.NEXT_PAGE_S for t in list(self.next_page.values()))

    def add(self, request) -> None:
        super().add(request)
        self.begun[request] = time.monotonic()
        self.again[self._what(request)] = self.again.get(self._what(request), 0) + 1

    @staticmethod
    def _what(request) -> tuple:
        try:
            return request.method, request.url, request.post_data_buffer
        except Exception:  # noqa: BLE001 - the page is gone
            return request.method, request.url, None

    def on_its_way(self, site: str = "") -> bool:
        """The same, before something counts as proof: a slow answer is waited for longer. Not adverts, nor what the page before
        this one asked for. Asked for a third time in the same words, it is the page listening for news; and a page that never reads
        an answer is never told to be done with it, so one that has begun to come has ``BODY_S`` to do so."""
        now = time.monotonic()

        def counts(r, t) -> bool:
            at = urlsplit(r.url)
            return now - t < self.SLOW_S and t >= self.new_page and now - self.answered.get(r, now) < self.BODY_S and self.again.get(self._what(r), 0) < 3 and (
                registrable(at.hostname or "") == site if site else not (_NO_DATA.search(f"{at.hostname}{at.path}") and _other_site(r)))
        return any(counts(r, t) for r, t in list(self.begun.items()))

    def discard(self, request) -> None:
        super().discard(request)
        self.begun.pop(request, None)
        self.answered.pop(request, None)

    def loading(self, site: str = "") -> bool:
        """Is anything still loading, or anything from ``site``?"""
        now = time.monotonic()
        return any(now - t < self.POLL_S and (not site or registrable(urlsplit(r.url).hostname or "") == site)
                   for r, t in list(self.begun.items()))


def _loading(tab) -> _Busy:
    """The data requests a page is still waiting for, kept up to date while it is open."""
    busy = _Busy()

    def begun(request):
        if request.resource_type in ("xhr", "fetch"):
            busy.add(request)
        elif request.resource_type == "document" and request.is_navigation_request() and not _in_frame(request):
            busy.next_page.clear()
            busy.next_page[request] = time.monotonic()

    def ended(request):
        busy.discard(request)
        busy.next_page.pop(request, None)
    tab.on("request", begun)

    def answered(response):
        request = response.request
        if busy.next_page.pop(request, None) is not None:
            busy.new_page = time.monotonic()
        if request in busy.begun:
            busy.answered[request] = time.monotonic()
    tab.on("response", answered)
    tab.on("requestfinished", ended)
    tab.on("requestfailed", ended)
    return busy


def _shown(what: str, text: str) -> bool:
    return squash(what).casefold() in squash(text).casefold()


def _there(tab, what: str) -> bool:
    """Whether the page shows these words now, or a visible element for this CSS selector."""
    if _shown(what, tab.evaluate("() => document.body ? document.body.innerText : ''")):
        return True
    return tab.evaluate("""what => { try { return [...document.querySelectorAll(what)].some(
        e => e.checkVisibility({visibilityProperty: true}) && [...e.getClientRects()].some(r => r.width && r.height)) } catch { return false } }""", what)


def _appears(tab, what: str, most_s: float) -> None:
    """Wait until the page shows these words, or has a visible element for this CSS selector."""
    end = time.monotonic() + most_s
    while not _there(tab, what):
        if time.monotonic() > end:
            raise PageError(f"{what!r} did not show up on {tab.url}")
        tab.wait_for_timeout(100)


def _stays(tab, what: str, most_s: float, busy: set | None = None) -> None:
    """Wait until the page shows ``what`` and still does once its text has stopped changing."""
    end = time.monotonic() + most_s
    while True:
        _appears(tab, what, end - time.monotonic())
        _settle(tab, busy, most_s=max(0.5, min(6.0, end - time.monotonic())))
        if _there(tab, what):
            return
        if time.monotonic() > end:
            raise PageError(f"{what!r} did not stay on {tab.url}")


class _Rest:
    """Has the visible text of a page stopped growing? Asked again and again, at most until ``end``; sooner when the document has
    fully loaded. A page that is still fetching data gets up to 3.5 s for it. ``patient``: nobody looks at it a second time, so while it
    fetches data and its text has grown within 2.5 s, more of it is to come."""

    def __init__(self, busy: set | None = None, quiet_ms: int = 300, most_s: float = 6.0, patient: bool = False):
        self.busy, self.quiet_ms, self.patient, self.started = busy, quiet_ms, patient, time.monotonic()
        self.end, self.last, self.since = self.started + most_s, -1, self.started

    def over(self, tab) -> bool:
        size, loaded = tab.evaluate("() => [document.body ? document.body.innerText.length : 0, "
                                    "document.readyState === 'complete']")
        now = time.monotonic()
        if size != self.last:
            self.last, self.since = size, now
            return False
        if self.busy and (now - self.since < 2.5 if self.patient else now - self.started < 3.5):
            return False
        return size > 200 and (now - self.since) * 1000 >= (self.quiet_ms / 2 if loaded and size > 2000 else self.quiet_ms)


def _settle(tab, busy: set | None = None, quiet_ms: int = 300, most_s: float = 6.0) -> None:
    """Wait until the visible text stops growing, at most ``most_s``."""
    rest = _Rest(busy, quiet_ms, most_s)
    while time.monotonic() < rest.end and not rest.over(tab):
        tab.wait_for_timeout(50)


def _snapshot(tab, asked: str, response=None) -> Page:
    ctype = (response.headers.get("content-type", "") if response else "") or "text/html"
    status = response.status if response else 200
    if response is not None and "html" not in ctype:
        return Page(asked, tab.url, status, ctype, response.text(), rendered=True)
    return Page(asked, tab.url, status, "text/html", tab.content(), rendered=True,
                visible_text=tab.evaluate("() => document.body ? document.body.innerText : ''"))


class BrowserSession:
    """An open browser tab: fill, choose, click, press, wait, then ``page()`` for what it shows now."""

    def __init__(self, web: Web, url: str, settle: bool = True, snapshot: bool = True, *, init_script: str = ""):
        self._web = web
        self._thread = web._browser or BrowserThread.shared(web._choice)
        self._asked = url
        self._closed = False
        self._stuck = False  # the page froze: nothing more is asked of it
        self._touched = False  # whether the program clicked or typed on the page now open
        self._status = 200
        self.refresh = True  # no shortcut until the main response has ruled out a Refresh header
        self.locked = False
        self._tab_state: dict[Any, tuple[int, bool, bool] | None] = {}
        self._refusals: list[str] = []  # sends refused in this tab and not yet reported
        web._sessions.append(self)

        def start(browser):
            self._tab, self._own_context = _open_tab(browser, self._thread, web, self._refusals)
            prev_tab = self._thread._current_tab
            self._thread._current_tab = self._tab
            try:
                if init_script:
                    self._tab.add_init_script(init_script)
                self._busy = _loading(self._tab)
                self._watch_tab(self._tab)
                self._files: list = []  # downloads that the address itself started

                def took(download):
                    self._files.append(download)
                self._tab.on("download", took)
                try:
                    self._response = self._tab.goto(url, wait_until="domcontentloaded", timeout=web._left(25.0) * 1000)
                except Exception as exc:  # noqa: BLE001
                    if "Download is starting" not in str(exc):
                        raise
                    self._response = None
                    for _ in range(300):
                        if self._files:
                            break
                        self._tab.wait_for_timeout(50)
                self._tab.remove_listener("download", took)
                if settle:  # callers that wait for the page their own way skip this
                    _settle(self._tab, self._busy)
                return _snapshot(self._tab, url, self._response) if snapshot else None
            finally:
                self._thread._current_tab = prev_tab
        page = self._run(start)
        if page is not None:
            web._log(page)

    def _run(self, fn, limit: float | None = None):
        if self._stuck:
            raise BrowserStuck("the page stopped reacting")
        try:
            return self._thread.run(fn, timeout=self._web._left(60.0), limit=limit)
        except BrowserStuck:
            self._stuck = True
            raise

    def _record_response(self, page, response) -> None:
        try:
            if response.request.is_navigation_request() and response.frame == page.main_frame and not 300 <= response.status < 400:
                state = (response.status, "refresh" in response.headers,
                         response.status == 401 and bool(response.headers.get("www-authenticate")))
                self._tab_state[page] = state
                if page == self._tab:
                    self._status, self.refresh, self.locked = state
        except Exception:  # noqa: BLE001 - the frame is gone
            pass

    def _watch_tab(self, page) -> None:
        """Keep each tab's main-frame navigation status, refresh header, and HTTP 401 lock up to date."""
        if page in self._tab_state:
            return
        self._tab_state[page] = None  # no response seen on this listener yet
        page.on("response", lambda response, p=page: self._record_response(p, response))

    def _sync_tab(self, page) -> None:
        """Switch the active status/refresh/locked fields to ``page``."""
        self._watch_tab(page)
        state = self._tab_state.get(page)
        if state is None:
            # A popup's initial navigation can finish before Playwright attaches the page listener.
            status = 200
            with contextlib.suppress(Exception):
                got = page.evaluate("() => (performance.getEntriesByType('navigation')[0] || {}).responseStatus || 0")
                if isinstance(got, (int, float)) and got > 0:
                    status = int(got)
            state = (status, True, False)  # its headers were missed: a Refresh has not been ruled out
            self._tab_state[page] = state
        self._status, self.refresh, self.locked = state

    def _locate(self, target: str):
        tab = self._tab
        try:
            found = tab.locator(target)
            if found.count():
                return found.first
        except Exception:  # noqa: BLE001 - not a selector: treat it as visible words below
            pass
        for found in (tab.get_by_role("button", name=target), tab.get_by_role("link", name=target),
                      tab.get_by_label(target), tab.get_by_placeholder(target), tab.get_by_text(target)):
            if found.count():
                return found.first
        raise PageError(f"nothing on {tab.url} matches {target!r}")

    def _act(self, do, acts: bool = True):
        """Do one step and let the page react. From the first step on nothing but a search is sent.

        What is refused before the program has touched the page is the page's own doing and no reason to stop. After
        that it may be the late result of a click, so any later step reports it.
        """
        self._web._acted = True
        self._touched = self._touched or acts

        def work(_browser):
            prev_tab = self._thread._current_tab
            self._thread._current_tab = self._tab
            try:
                do()
                self._tab.wait_for_timeout(120)
                try:
                    self._tab.wait_for_load_state("domcontentloaded", timeout=15000)
                except Exception:  # noqa: BLE001 - a slow page is still readable
                    pass
                _settle(self._tab, self._busy)
            finally:
                self._thread._current_tab = prev_tab
        self._run(work)
        self._refused()
        return self

    def _refused(self) -> None:
        new = self._refusals[:]
        self._refusals.clear()
        if new and self._touched:
            self._web.refused_actions.extend(new)
            raise NeedsApproval(f"this step sends data and needs the user's approval: {new[-1]}")

    def fill(self, target: str, value: str):
        return self._act(lambda: self._locate(target).fill(str(value), timeout=8000))

    def choose(self, target: str, option: str):
        def do():
            box = self._locate(target)
            try:
                box.select_option(label=option, timeout=4000)
            except Exception:  # noqa: BLE001 - the option may be given by its value instead
                box.select_option(value=option, timeout=4000)
        return self._act(do)

    def check(self, target: str, on: bool = True):
        return self._act(lambda: self._locate(target).set_checked(on, timeout=8000))

    def click(self, target: str):
        return self._act(lambda: self._locate(target).click(timeout=8000))

    def press(self, key: str):
        return self._act(lambda: self._tab.keyboard.press(key))

    def scroll(self, times: int = 3):
        def do():
            for _ in range(min(int(times), 40)):
                self._tab.mouse.wheel(0, 4000)
                self._tab.wait_for_timeout(250)
        return self._act(do, acts=False)

    def wait(self, ms: int = 1000):
        return self._act(lambda: self._tab.wait_for_timeout(min(int(ms), 8000)), acts=False)

    def wait_for(self, what: str, ms: int = 10000):
        """Wait until the page shows these words or this selector; fails when it does not."""
        return self._act(lambda: _stays(self._tab, str(what), min(int(ms), 25000) / 1000, self._busy), acts=False)

    def go(self, url: str):
        self._web._allowed(url)
        self._refused()
        self._touched, self._asked = False, url  # a new page: nothing on it has been clicked yet
        return self._act(lambda: self._tab.goto(url, wait_until="domcontentloaded", timeout=25000), acts=False)

    def page(self) -> Page:
        page = self._run(lambda _b: _snapshot(self._tab, self._asked, None))
        page.status = self._status
        self._refused()
        return self._web._log(page)

    def close(self) -> None:
        """Close the tab (keeping the shared warm context alive). Safe to call twice."""
        if not self._closed:
            self._closed = True
            shut = lambda _b: _close_tab(self._tab, self._own_context, self._thread, self._web._approved)  # noqa: E731
            try:
                if self._stuck:
                    self._thread.submit(shut)  # if it ever wakes up
                else:
                    try:
                        # Cleanup must never be skipped when the task deadline has already expired.
                        self._thread.run(shut, timeout=5.0, limit=5.0)
                    except Exception:  # noqa: BLE001
                        self._thread.submit(shut)
            finally:
                self._thread.done()
