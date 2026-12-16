"""The web layer behind the code pilot: open pages fast, read them as data, never submit anything unapproved.

``Web.get`` opens a page with a plain GET and falls back to a real Chromium when the page needs one (script-built
pages, refused plain requests). Every page that was really opened is kept in ``Web.opened``; receipts come only from
there. ``Web.browser`` gives an interactive session for search boxes, filters and pagination. Requests that could
commit something (form posts and the like) are stopped unless the caller approved commits.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import http.cookiejar
import ipaddress
import queue
import re
import socket
import threading
import time
from concurrent.futures import Future
from urllib.parse import urljoin, urlsplit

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
_STATISTICS = re.compile(r"/(?:g/)?(?:collect|beacon|telemetry|analytics|track(?:ing)?|metrics|rum|pixel|logs?|stats?|events?)"
                         r"(?:[/.]|$)|/cdn-cgi/", re.I)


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
_STRICT_PUBLIC_CLIENT: httpx.Client | None = None
_STRICT_LOCAL_CLIENT: httpx.Client | None = None
_CLIENT_LOCK = threading.Lock()
_CACHE_LOCK = threading.Lock()


class _RejectAllCookiesPolicy(http.cookiejar.DefaultCookiePolicy):
    """Cookie policy that unconditionally rejects storing or sending any cookie."""

    def set_ok(self, cookie, request) -> bool:
        return False

    def return_ok(self, cookie, request) -> bool:
        return False

    def domain_return_ok(self, domain, request) -> bool:
        return False

    def path_return_ok(self, path, request) -> bool:
        return False


class _NoCookieAuthTransport(httpx.BaseTransport):
    """Transport wrapper ensuring no cookie or credential header is ever transmitted."""

    def __init__(self, inner: httpx.BaseTransport):
        self._inner = inner

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        for hdr in ("cookie", "authorization", "proxy-authorization"):
            if hdr in request.headers:
                raise PageError(f"Disallowed credential header in strict public fetch: {hdr}")
        return self._inner.handle_request(request)

    def close(self) -> None:
        self._inner.close()


def _strict_public_client() -> httpx.Client:
    """Connection-bound public-only httpx client: no redirects, no cookies, no env credentials."""
    global _STRICT_PUBLIC_CLIENT
    with _CLIENT_LOCK:
        if _STRICT_PUBLIC_CLIENT is None:
            transport = httpx.HTTPTransport(http2=True)
            transport._pool = httpcore.ConnectionPool(
                ssl_context=httpx.create_ssl_context(), http2=True, max_connections=64, max_keepalive_connections=16,
                keepalive_expiry=5.0, network_backend=_PublicOnly())
            _STRICT_PUBLIC_CLIENT = httpx.Client(
                transport=_NoCookieAuthTransport(transport),
                cookies=http.cookiejar.CookieJar(policy=_RejectAllCookiesPolicy()),
                trust_env=False,
                follow_redirects=False,
                timeout=httpx.Timeout(12.0, connect=5.0),
                headers={"User-Agent": UA, "Accept-Language": "en-GB,en;q=0.9"})
        return _STRICT_PUBLIC_CLIENT


def _strict_local_client() -> httpx.Client:
    """Loopback-only strict httpx client for opt-in local test fixtures: no redirects/cookies/env creds."""
    global _STRICT_LOCAL_CLIENT
    with _CLIENT_LOCK:
        if _STRICT_LOCAL_CLIENT is None:
            transport = httpx.HTTPTransport(http2=False)
            _STRICT_LOCAL_CLIENT = httpx.Client(
                transport=_NoCookieAuthTransport(transport),
                cookies=http.cookiejar.CookieJar(policy=_RejectAllCookiesPolicy()),
                trust_env=False,
                follow_redirects=False,
                timeout=httpx.Timeout(12.0, connect=5.0),
                headers={"User-Agent": UA, "Accept-Language": "en-GB,en;q=0.9"})
        return _STRICT_LOCAL_CLIENT


def _validate_public_https_hop(url: str, *, allow_local: bool = False) -> tuple[str, bool]:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.username or parts.password:
        raise PageError("Credentials are not allowed in public fetch URLs")
    is_local = allow_local and host in {"127.0.0.1", "localhost"}
    if is_local:
        if parts.scheme not in {"http", "https"} or not host:
            raise PageError(f"Disallowed local URL in strict fetch: {url[:200]}")
        return url, True
    if parts.scheme != "https" or not host or parts.port not in (None, 443):
        raise PageError(f"Non-HTTPS or disallowed port in public fetch: {url[:200]}")
    return url, False


class ByteBudget:
    """Thread-safe aggregate decoded byte budget shared across concurrent screening fetches."""

    def __init__(self, limit_bytes: int):
        self.limit_bytes = int(limit_bytes)
        self.used_bytes = 0
        self._lock = threading.Lock()

    def consume(self, n: int) -> bool:
        with self._lock:
            if self.used_bytes + n > self.limit_bytes:
                return False
            self.used_bytes += n
            return True


class _AsyncPublicOnly(httpcore.AsyncNetworkBackend):
    """Async connection-bound public-IPv4 network backend for thread-safe multiplexed HTTP/2."""

    def __init__(self):
        self._real = httpcore.AnyIOBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        found = public_addresses(host, port, False)[:3]
        for address in found[:-1]:
            try:
                return await self._real.connect_tcp(address, port, timeout, None, socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout):
                continue
        return await self._real.connect_tcp(found[-1], port, timeout, None, socket_options)

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise PageError("local sockets are not opened")

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


class _AsyncNoCookieAuthTransport(httpx.AsyncBaseTransport):
    """Async transport wrapper ensuring no cookie or credential header is ever transmitted."""

    def __init__(self, inner: httpx.AsyncBaseTransport):
        self._inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        for hdr in ("cookie", "authorization", "proxy-authorization"):
            if hdr in request.headers:
                raise PageError(f"Disallowed credential header in strict public fetch: {hdr}")
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()


async def _fetch_screen_batch_coro(
    urls: list[str],
    *,
    allow_local: bool,
    max_bytes: int,
    deadline: float,
    accept: str,
    byte_budget: ByteBudget | None,
    max_concurrency: int,
) -> dict[str, tuple[int, dict[str, str], bytes, str, bool] | Exception]:
    use_local = allow_local and all((urlsplit(u).hostname or "").lower() in {"127.0.0.1", "localhost"} for u in urls)
    if use_local:
        inner = httpx.AsyncHTTPTransport(http2=False)
    else:
        inner = httpx.AsyncHTTPTransport(http2=True)
        inner._pool = httpcore.AsyncConnectionPool(
            ssl_context=httpx.create_ssl_context(),
            http2=True,
            max_connections=16,
            max_keepalive_connections=16,
            keepalive_expiry=15.0,
            network_backend=_AsyncPublicOnly(),
        )
    sem = asyncio.Semaphore(max(1, int(max_concurrency)))
    out: dict[str, tuple[int, dict[str, str], bytes, str, bool] | Exception] = {}

    async with httpx.AsyncClient(
        transport=_AsyncNoCookieAuthTransport(inner),
        cookies=http.cookiejar.CookieJar(policy=_RejectAllCookiesPolicy()),
        trust_env=False,
        follow_redirects=False,
        headers={"User-Agent": UA, "Accept-Language": "en-GB,en;q=0.9", "Accept": accept},
    ) as client:
        async def _one(u: str) -> None:
            async with sem:
                try:
                    current, is_loc = _validate_public_https_hop(u, allow_local=allow_local)
                    if is_loc != use_local:
                        raise PageError("Mixed public/local URL in screening batch")
                    rem = deadline - time.monotonic()
                    if rem <= 0.05:
                        raise PageError("Public fetch deadline exceeded")
                    eff = max(0.05, rem)
                    async with client.stream(
                        "GET",
                        current,
                        timeout=httpx.Timeout(eff, connect=min(5.0, eff)),
                    ) as resp:
                        status = resp.status_code
                        if status in (301, 302, 303, 307, 308):
                            clean_hdrs = {
                                k.lower(): v for k, v in resp.headers.items()
                                if k.lower() not in {"content-encoding", "transfer-encoding", "content-length", "set-cookie"}
                            }
                            out[u] = (status, clean_hdrs, b"", current, True)
                            return
                        chunks: list[bytes] = []
                        total = 0
                        async for chunk in resp.aiter_bytes():
                            if time.monotonic() >= deadline:
                                raise PageError("Public fetch deadline exceeded during body stream")
                            if not chunk:
                                continue
                            total += len(chunk)
                            if total > max_bytes:
                                raise PageError(f"Public response exceeded {max_bytes} bytes")
                            if byte_budget is not None and not byte_budget.consume(len(chunk)):
                                raise PageError(f"Aggregate screen budget exceeded {byte_budget.limit_bytes} bytes")
                            chunks.append(chunk)
                        clean_hdrs = {
                            k.lower(): v for k, v in resp.headers.items()
                            if k.lower() not in {"content-encoding", "transfer-encoding", "content-length", "set-cookie"}
                        }
                        out[u] = (status, clean_hdrs, b"".join(chunks), current, False)
                except Exception as exc:
                    out[u] = exc

        tasks = [asyncio.create_task(_one(u)) for u in urls]
        wait_s = max(0.0, deadline - time.monotonic())
        done, pending = await asyncio.wait(tasks, timeout=wait_s)
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        for u in urls:
            if u not in out:
                out[u] = PageError("Public fetch deadline exceeded")
    return out


def fetch_public_screen_batch(
    urls: list[str],
    *,
    allow_local: bool = False,
    max_bytes: int = 2_000_000,
    deadline: float,
    accept: str = "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
    byte_budget: ByteBudget | None = None,
    max_concurrency: int = 6,
) -> dict[str, tuple[int, dict[str, str], bytes, str, bool] | Exception]:
    """Fetch a batch of URLs over thread-safe single-loop multiplexed HTTP/2 (public) or HTTP/1.1 (local)."""
    if not urls:
        return {}

    def _run():
        coro = _fetch_screen_batch_coro(
            urls,
            allow_local=allow_local,
            max_bytes=max_bytes,
            deadline=deadline,
            accept=accept,
            byte_budget=byte_budget,
            max_concurrency=max_concurrency,
        )
        try:
            with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
                return runner.run(coro)
        except BaseException:
            coro.close()
            raise

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return _run()
    # If invoked inside an active event loop, isolate asyncio.run on a short-lived worker thread.
    res_box: list = []
    err_box: list[BaseException] = []

    def _runner():
        try:
            res_box.append(_run())
        except BaseException as exc:  # noqa: BLE001
            err_box.append(exc)

    th = threading.Thread(target=_runner, daemon=True)
    th.start()
    th.join(timeout=max(0.5, (deadline - time.monotonic()) + 1.0))
    if err_box:
        raise err_box[0]
    if res_box:
        return res_box[0]
    return {u: PageError("Public fetch deadline exceeded") for u in urls}


@contextmanager
def strict_screen_client(*, allow_local: bool = False):
    """Batch-local strict HTTP/2 (public) or HTTP/1.1 (local) client: no cookies, no redirects, no env creds.

    A fresh client per screening batch eliminates stale keepalive HTTP/2 socket resets and
    cross-request connection state while preserving full intra-batch HTTP/2 multiplexing speed.
    """
    if allow_local:
        transport = httpx.HTTPTransport(http2=False)
    else:
        transport = httpx.HTTPTransport(http2=True)
        transport._pool = httpcore.ConnectionPool(
            ssl_context=httpx.create_ssl_context(), http2=True, max_connections=16, max_keepalive_connections=16,
            keepalive_expiry=15.0, network_backend=_PublicOnly())
    client = httpx.Client(
        transport=_NoCookieAuthTransport(transport),
        cookies=http.cookiejar.CookieJar(policy=_RejectAllCookiesPolicy()),
        trust_env=False,
        follow_redirects=False,
        timeout=httpx.Timeout(12.0, connect=5.0),
        headers={"User-Agent": UA, "Accept-Language": "en-GB,en;q=0.9"},
    )
    try:
        yield client
    finally:
        client.close()


def fetch_public_only(
    url: str,
    *,
    allow_redirects: bool = False,
    allow_local: bool = False,
    max_redirects: int = 3,
    max_bytes: int = 4_000_000,
    timeout_s: float = 10.0,
    deadline: float | None = None,
    accept: str | None = None,
    byte_budget: ByteBudget | None = None,
    client_override: httpx.Client | None = None,
) -> tuple[int, dict[str, str], bytes, str, bool]:
    """Fetch a public HTTPS URL through connection-bound ``_PublicOnly`` TCP enforcement.

    Returns ``(status_code, clean_headers, body_bytes, final_url, redirected)``.
    Every connection and every redirect hop is validated against public IPv4 addresses
    inside ``_PublicOnly.connect_tcp`` (never allowing private/loopback/DNS-rebind targets).
    Never stores or sends cookies or environment credentials.
    """
    current, is_local = _validate_public_https_hop(url, allow_local=allow_local)
    client = client_override if client_override is not None else (_strict_local_client() if is_local else _strict_public_client())
    prev_named = getattr(_NAMED, "hosts", frozenset())
    _NAMED.hosts = frozenset()
    redirected = False
    headers_req = {"Accept": accept} if accept else None
    try:
        for _hop in range(max_redirects + 1):
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0.05:
                    raise PageError("Public fetch deadline exceeded")
                eff_timeout = min(float(timeout_s), rem)
            else:
                eff_timeout = float(timeout_s)
            eff_timeout = max(0.05, eff_timeout)
            with client.stream(
                "GET",
                current,
                headers=headers_req,
                timeout=httpx.Timeout(eff_timeout, connect=min(5.0, eff_timeout)),
            ) as resp:
                status = resp.status_code
                if status in (301, 302, 303, 307, 308):
                    loc = resp.headers.get("location")
                    if not allow_redirects or not loc or _hop >= max_redirects:
                        clean_hdrs = {
                            k.lower(): v for k, v in resp.headers.items()
                            if k.lower() not in {"content-encoding", "transfer-encoding", "content-length", "set-cookie"}
                        }
                        return status, clean_hdrs, b"", current, True
                    current, next_local = _validate_public_https_hop(
                        urljoin(current, loc.strip()), allow_local=allow_local,
                    )
                    if next_local != is_local:
                        raise PageError("Cross-boundary redirect between public and local addresses refused")
                    redirected = True
                    continue
                chunks: list[bytes] = []
                total = 0
                for chunk in resp.iter_bytes():
                    if deadline is not None and time.monotonic() >= deadline:
                        raise PageError("Public fetch deadline exceeded during body stream")
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > max_bytes:
                        raise PageError(f"Public response exceeded {max_bytes} bytes")
                    if byte_budget is not None and not byte_budget.consume(len(chunk)):
                        raise PageError(f"Aggregate screen budget exceeded {byte_budget.limit_bytes} bytes")
                    chunks.append(chunk)
                clean_hdrs = {
                    k.lower(): v for k, v in resp.headers.items()
                    if k.lower() not in {"content-encoding", "transfer-encoding", "content-length", "set-cookie"}
                }
                return status, clean_hdrs, b"".join(chunks), current, redirected
        raise PageError("Too many redirects in public fetch")
    finally:
        _NAMED.hosts = prev_named


class BrowserThread:
    """One Chromium owned by one thread; other threads hand it work. A few are shared so pages open side by side."""

    SHARED = 3
    _pool: list[BrowserThread] = []
    _pool_lock = threading.Lock()

    @classmethod
    def shared(cls) -> BrowserThread:
        """The least busy shared browser."""
        with cls._pool_lock:
            cls._pool = [b for b in cls._pool if b._thread.is_alive()]
            free = next((b for b in cls._pool if b.load == 0), None)
            if free is None and len(cls._pool) < cls.SHARED:
                free = cls()
                cls._pool.append(free)
            chosen = free or min(cls._pool, key=lambda b: b.load)
            chosen.load += 1  # given back when the work it was asked for is done
            return chosen

    @classmethod
    def warm_up(cls) -> None:
        """Start the shared browsers ahead of the first page that needs one."""
        for browser in [cls.shared() for _ in range(cls.SHARED)]:
            browser.submit(lambda _b: None).add_done_callback(lambda _f, b=browser: b.done())

    def done(self) -> None:
        with self._pool_lock:
            self.load = max(0, self.load - 1)

    def __init__(self):
        self.load = 0
        self._jobs: queue.Queue = queue.Queue()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="atlas-pilot-browser")
        self._thread.start()

    def _loop(self) -> None:
        from playwright.sync_api import sync_playwright  # noqa: PLC0415
        with sync_playwright() as pw:
            browser = None
            while True:
                fn, future = self._jobs.get()
                try:
                    if browser is None or not browser.is_connected():
                        browser = pw.chromium.launch(headless=True)
                    future.set_result(fn(browser))
                except BaseException as exc:  # noqa: BLE001 - handed to the waiting caller
                    future.set_exception(exc)
                finally:
                    # A pooled browser may idle indefinitely after a private visit.
                    del fn, future

    def run(self, fn, timeout: float = 60.0):
        return self.submit(fn).result(timeout=timeout)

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
                 cache: dict | None = None, browser: BrowserThread | None = None, needs_browser=(), read_only: bool = False):
        self._needs_browser = set(needs_browser)  # addresses known to open only in a real browser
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
        self._sessions: list[BrowserSession] = []

    def _left(self, want: float) -> float:
        if self._deadline is None:
            return want
        left = self._deadline - time.monotonic()
        if left <= 0.2:
            raise TimeoutError("out of time")
        return min(want, left)

    def _allowed(self, url: str) -> None:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if parts.scheme not in ("http", "https") or not host:
            raise PageError(f"not a web address: {url[:200]}")
        if parts.username or parts.password:
            raise PageError("addresses with credentials are not opened")
        if host not in self._named and host not in self._public:
            public_addresses(host)  # never reach into the caller's own network unless the goal names it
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
        # A page that is already open is still evidence. Starting a new fetch is not.
        if not mine and future.done():
            page = future.result()
        else:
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
            opened = self._rendered(url, wait_for)
        except Exception as exc:
            if plain is not None and not wait_for and not _challenge_page(plain):
                return plain
            if plain is not None and _challenge_page(plain):
                raise PageError(f"{url} is a browser challenge, not the page") from exc
            raise PageError(f"could not open {url}: {problem or exc}") from exc
        if _challenge_page(opened):
            raise PageError(f"{url} is a browser challenge, not the page")
        return opened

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
        thread = self._browser or BrowserThread.shared()

        def work(browser) -> Page:
            context = _context(browser, self)
            try:
                tab = context.new_page()
                busy = _loading(tab)
                response = tab.goto(url, wait_until="domcontentloaded", timeout=self._left(25.0) * 1000)
                if wait_for:
                    _stays(tab, wait_for, self._left(20.0), busy)
                else:
                    _settle(tab, busy)
                return _snapshot(tab, url, response)
            finally:
                context.close()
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


def _challenge_page(page: Page) -> bool:
    """The page itself is a browser check. An article that only mentions one is still the article."""
    if not page.is_html:
        return False
    text = page.text
    if len(text) >= 3000 or not _CHALLENGE.search(page.title + text[:500]):
        return False
    # The title is the check ("Just a moment..."), or the page has almost no text of its own.
    return bool(_CHALLENGE.match(page.title.lstrip())) or len(text) < 600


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


def _context(browser, web: Web, refused: list | None = None):
    context = browser.new_context(user_agent=_browser_ua(browser), locale="en-GB", viewport={"width": 1280, "height": 1600})

    def guard(route):
        request = route.request
        if request.resource_type in ("image", "media", "font", "ping", "beacon"):
            return route.abort()
        if request.url.startswith(("http:", "https:")):
            try:
                web._allowed(request.url)
            except PageError:
                return route.abort()
        if request.method.upper() not in ("GET", "HEAD", "OPTIONS") and not web._approved:
            path = urlsplit(request.url).path
            # A page's own background calls while it loads are part of opening it. Once the program has clicked or
            # typed, sending anything but a search is the user's decision. A visitor counter is never sent, including
            # while the page is still loading, and dropping it is not worth stopping for.
            if not request.is_navigation_request() and _STATISTICS.search(path) and not _SEARCHY.search(path):
                return route.abort()
            if web._read_only or ((web._acted or request.is_navigation_request()) and not _SEARCHY.search(path)):
                # Nothing is sent either way. A page reporting to another site, or its visitor counter, is dropped quietly.
                if request.is_navigation_request() or not (_STATISTICS.search(path) or _other_site(request)):
                    for log in (web.blocked, refused):
                        if log is not None:
                            log.append(f"{request.method} {request.url[:300]}")
                return route.abort()
        return route.continue_()

    context.route("**/*", guard)
    if not web._approved:
        context.route_web_socket("**/*", lambda ws: None)  # the page talks to nobody
    return context


def _other_site(request) -> bool:
    try:
        page = urlsplit(request.frame.url).hostname or ""
    except Exception:  # noqa: BLE001 - the frame is gone
        return False
    return bool(page) and registrable(page) != registrable(urlsplit(request.url).hostname or "")


def _loading(tab) -> set:
    """The data requests a page is still waiting for, kept up to date while it is open."""
    busy: set = set()

    def begun(request):
        if request.resource_type in ("xhr", "fetch"):
            busy.add(request)
    tab.on("request", begun)
    tab.on("requestfinished", lambda request: busy.discard(request))
    tab.on("requestfailed", lambda request: busy.discard(request))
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


# A whole line, or one tab-separated cell, that is only a stand-in. A later script often replaces it.
# A real zero is not included: waiting would let a live counter overwrite a true 0.
# An ellipsis is three dots or the ellipsis character. A single period is a sentence, not a placeholder.
_PLACEHOLDER_LINE = re.compile(
    r"(?:loading(?:\.{3}|\u2026+)?|please wait(?:\.{3}|\u2026+)?|(?:\u2026+|\.{3})|[-–—]|n/a)",
    re.I)


def _placeholder_line(text: str) -> bool:
    """Whether a whole line, or one tab-separated cell, is only a placeholder.

    Chromium's visible text joins table cells with tabs, so a dash in a cell is
    ``Label\\t—`` rather than a line of its own.
    """
    for line in (text or "").splitlines():
        for cell in line.split("\t"):
            if _PLACEHOLDER_LINE.fullmatch(cell.strip()):
                return True
    return False


def _settle(tab, busy: set | None = None, quiet_ms: int = 300, most_s: float = 6.0) -> None:
    """Wait until the visible text stops changing, at most ``most_s``.

    A page that is still fetching data gets up to 3.5 s for it. A long page whose text already
    contains a placeholder line is held for up to 2 s so a same-length swap (a dash becoming a
    value, "Loading" becoming a word of the same size) is what gets read. A placeholder that
    never changes is kept.
    """
    started = time.monotonic()
    end, last, since = started + most_s, None, started
    while time.monotonic() < end:
        size, loaded, sample = tab.evaluate(
            "() => { const text = document.body ? document.body.innerText : ''; "
            "return [text.length, document.readyState === 'complete', text.length > 100000 ? '' : text]; }")
        now = time.monotonic()
        hold = _placeholder_line(sample if isinstance(sample, str) else "")
        signature = (size, hold)
        if signature != last:
            last, since = signature, now
        elif busy and now - started < 3.5:
            pass
        elif hold and now - started < min(most_s, 2.0):
            pass
        elif size > 200 and (now - since) * 1000 >= (quiet_ms / 2 if loaded and size > 2000 else quiet_ms):
            return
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

    def __init__(self, web: Web, url: str):
        self._web = web
        self._thread = web._browser or BrowserThread.shared()
        self._asked = url
        self._closed = False
        self._touched = False  # whether the program clicked or typed on the page now open
        self._status = 200
        self._refusals: list[str] = []  # sends refused in this tab and not yet reported
        web._sessions.append(self)

        def start(browser):
            self._context = _context(browser, web, self._refusals)
            self._tab = self._context.new_page()
            self._busy = _loading(self._tab)
            self._tab.on("response", self._arrived)
            self._response = self._tab.goto(url, wait_until="domcontentloaded", timeout=web._left(25.0) * 1000)
            _settle(self._tab, self._busy)
            return _snapshot(self._tab, url, self._response)
        web._log(self._run(start))

    def _run(self, fn):
        return self._thread.run(fn, timeout=self._web._left(60.0))

    def _arrived(self, response) -> None:
        """Keep the answer the page now open came with, so ``page()`` tells a 404 from a real page."""
        try:
            if response.request.is_navigation_request() and response.frame == self._tab.main_frame and not 300 <= response.status < 400:
                self._status = response.status
        except Exception:  # noqa: BLE001 - the frame is gone
            pass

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
        if acts and self._web._read_only:
            raise NeedsApproval("this question may ask for something that needs the user's approval, so pages can only be read")
        self._web._acted = True
        self._touched = self._touched or acts

        def work(_browser):
            do()
            self._tab.wait_for_timeout(120)
            try:
                self._tab.wait_for_load_state("domcontentloaded", timeout=15000)
            except Exception:  # noqa: BLE001 - a slow page is still readable
                pass
            _settle(self._tab, self._busy)
        self._run(work)
        self._refused()
        return self

    def _refused(self) -> None:
        new = self._refusals[:]
        self._refusals.clear()
        if new and self._touched:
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
        """Close the tab. Safe to call twice."""
        if not self._closed:
            self._closed = True
            try:
                self._run(lambda _b: self._context.close())
            finally:
                self._thread.done()
