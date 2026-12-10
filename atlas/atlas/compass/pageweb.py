"""The web layer behind the code pilot: open pages fast, read them as data, never submit anything unapproved.

``Web.get`` opens a page with a plain GET and falls back to a real Chromium when the page needs one (script-built
pages, refused plain requests). Every page that was really opened is kept in ``Web.opened``; receipts come only from
there. ``Web.browser`` gives an interactive session for search boxes, filters and pagination. Requests that could
commit something (form posts and the like) are stopped unless the caller approved commits.
"""
from __future__ import annotations

import csv as _csv
import io
import ipaddress
import json
import queue
import re
import socket
import threading
import time
from concurrent.futures import Future
from urllib.parse import parse_qsl, urljoin, urlsplit

import httpx
import lxml.html
from bs4 import BeautifulSoup

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")
MAX_BYTES = 30_000_000
_SKIP = {"script", "style", "noscript", "template", "svg", "head", "iframe", "object"}
_BLOCK = {"address", "article", "aside", "blockquote", "br", "caption", "dd", "details", "dialog", "div", "dl", "dt",
          "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr",
          "li", "main", "nav", "ol", "option", "p", "section", "summary", "table", "tbody", "tfoot", "thead", "tr",
          "ul"}
_CHALLENGE = re.compile(r"just a moment|verify you are human|checking your browser|cf-chl|enable javascript", re.I)
_SEARCHY = re.compile(r"search|query|graphql|filter|suggest|autocomplete|lookup|find|results|algolia", re.I)


class PageError(RuntimeError):
    """A page could not be opened; the message says why."""


class NeedsApproval(RuntimeError):
    """The page tried to send something that needs the caller's approval."""


def squash(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _text_of(root, tables: bool = True) -> str:
    out: list[str] = []

    def walk(node, pre: bool) -> None:
        tag = node.tag if isinstance(node.tag, str) else None
        if tag is None or tag in _SKIP:
            return
        style = (node.get("style") or "").replace(" ", "").lower()
        if node.get("hidden") is not None or "display:none" in style:
            return
        block = tag in _BLOCK
        pre = pre or tag in ("pre", "textarea")
        if block:
            out.append("\n")
        if node.text:
            out.append(node.text if pre else re.sub(r"\s+", " ", node.text))
        for child in node:
            walk(child, pre)
            if child.tail:
                out.append(child.tail if pre else re.sub(r"\s+", " ", child.tail))
        if tables and tag in ("td", "th"):
            out.append(" | ")
        if block:
            out.append("\n")

    walk(root, False)
    lines = [line.rstrip() if line.startswith("  ") else line.strip() for line in "".join(out).split("\n")]
    lines = [re.sub(r"( \|)+$", "", line).rstrip() for line in lines]
    return "\n".join(line for line in lines if line.strip(" |"))


class Table:
    """One HTML table with row and column spans filled in. ``header`` is a list, ``rows`` are lists of cell text."""

    def __init__(self, node):
        caption = node.find(".//caption")
        self.caption = squash(caption.text_content()) if caption is not None else ""
        grid: list[list[str]] = []
        heads: list[bool] = []
        carry: dict[int, tuple[int, str]] = {}
        for tr in node.iter("tr"):
            owner = next((a for a in tr.iterancestors("table")), None)
            if owner is not node:
                continue
            row: list[str] = []
            cells = [c for c in tr if c.tag in ("td", "th")]
            col = 0

            def fill() -> None:
                nonlocal col
                while col in carry:
                    left, value = carry[col]
                    row.append(value)
                    if left <= 1:
                        del carry[col]
                    else:
                        carry[col] = (left - 1, value)
                    col += 1

            for cell in cells:
                fill()
                value = squash(_text_of(cell, tables=False))
                for _ in range(max(1, min(_int(cell.get("colspan")), 200))):
                    row.append(value)
                    span = min(_int(cell.get("rowspan")), 2000)
                    if span > 1:
                        carry[col] = (span - 1, value)
                    col += 1
            fill()
            if row:
                grid.append(row)
                heads.append(bool(cells) and all(c.tag == "th" for c in cells))
        self.grid = grid
        first = next((i for i, h in enumerate(heads) if h), 0)
        self.header = grid[first] if grid else []
        self.rows = [r for i, r in enumerate(grid) if i != first and not (i < first) and not heads[i]]

    def dicts(self) -> list[dict[str, str]]:
        names: list[str] = []
        for i, name in enumerate(self.header):
            names.append(name if name and name not in names else f"{name or 'col'}_{i}")
        return [dict(zip(names, row)) for row in self.rows]

    def __repr__(self) -> str:
        return f"Table(caption={self.caption!r}, header={self.header!r}, {len(self.rows)} rows)"


def _int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 1


class Page:
    """One opened page: ``url`` (final), ``status``, ``title``, ``text``, ``html``, ``tables``, ``links``, ``soup``."""

    def __init__(self, asked: str, url: str, status: int, content_type: str, body: str, *, rendered: bool = False,
                 visible_text: str | None = None, hops: list[str] | None = None):
        self.asked, self.url, self.status, self.content_type = asked, url, status, content_type.lower()
        self.html, self.rendered, self.hops = body, rendered, hops or []
        self._visible = visible_text
        self._cache: dict[str, object] = {}
        self._lock = threading.RLock()

    def _memo(self, key: str, make):
        with self._lock:
            if key not in self._cache:
                self._cache[key] = make()
            return self._cache[key]

    @property
    def is_html(self) -> bool:
        return "html" in self.content_type or (not self.content_type and "<html" in self.html[:2000].lower())

    @property
    def _root(self):
        def make():
            raw = self.html.encode("utf-8", "replace")
            if not raw.strip():
                return lxml.html.fromstring("<html><body></body></html>")
            return lxml.html.document_fromstring(raw, parser=lxml.html.HTMLParser(encoding="utf-8", huge_tree=True))
        return self._memo("root", make)

    @property
    def title(self) -> str:
        if not self.is_html:
            return ""
        return self._memo("title", lambda: squash(self._root.findtext(".//title") or ""))

    @property
    def text(self) -> str:
        if not self.is_html:
            return self.html
        if self._visible is not None:
            return self._visible
        return self._memo("text", lambda: _text_of(next(iter(self._root.iter("body")), self._root)))

    @property
    def lines(self) -> list[str]:
        return self.text.splitlines()

    @property
    def soup(self) -> BeautifulSoup:
        return self._memo("soup", lambda: BeautifulSoup(self.html, "lxml"))

    def select(self, css: str):
        return self.soup.select(css)

    @property
    def tables(self) -> list[Table]:
        if not self.is_html:
            return []
        return self._memo("tables", lambda: [t for t in (Table(n) for n in self._root.iter("table")) if t.grid])

    @property
    def links(self) -> list[tuple[str, str]]:
        if not self.is_html:
            return []

        def make():
            base = next((b.get("href") for b in self._root.iter("base") if b.get("href")), None)
            root = urljoin(self.url, base) if base else self.url
            found = []
            for a in self._root.iter("a"):
                href = (a.get("href") or "").strip()
                if href and not href.lower().startswith(("javascript:", "mailto:", "tel:")):
                    try:
                        found.append((squash(a.text_content()), urljoin(root, href)))
                    except ValueError:
                        continue
            return found
        return self._memo("links", make)

    def json(self):
        return json.loads(self.html)

    def ld_json(self) -> list:
        found = []
        for node in self._root.iter("script"):
            if "ld+json" in (node.get("type") or ""):
                try:
                    found.append(json.loads(node.text or ""))
                except ValueError:
                    continue
        return found

    @property
    def evidence(self) -> str:
        """What the page holds for a reader or a program: title, visible text and embedded structured data."""
        data = [json.dumps(d, ensure_ascii=False) for d in self.ld_json()] if self.is_html else []
        return "\n".join([self.title, self.text, *data]).strip()

    def csv(self, delimiter: str = ",") -> list[dict[str, str]]:
        return list(_csv.DictReader(io.StringIO(self.html.lstrip("﻿")), delimiter=delimiter))

    def csv_rows(self, delimiter: str = ",") -> list[list[str]]:
        return list(_csv.reader(io.StringIO(self.html.lstrip("﻿")), delimiter=delimiter))

    def find(self, pattern: str, before: int = 150, after: int = 400, limit: int = 5) -> list[str]:
        return _around(self.text, pattern, before, after, limit)

    def find_html(self, pattern: str, before: int = 300, after: int = 700, limit: int = 3) -> list[str]:
        return _around(self.html, pattern, before, after, limit)

    def __repr__(self) -> str:
        return f"Page({self.url!r}, status={self.status}, title={self.title!r}, {len(self.text)} chars of text)"


def _around(text: str, pattern: str, before: int, after: int, limit: int) -> list[str]:
    try:
        rx = re.compile(pattern, re.I)
    except re.error:
        rx = re.compile(re.escape(pattern), re.I)
    found, last = [], -1
    for m in rx.finditer(text):
        if m.start() < last:
            continue
        last = m.end() + after
        found.append(text[max(0, m.start() - before):last])
        if len(found) >= limit:
            break
    return found


def _http_client() -> httpx.Client:
    global _CLIENT
    with _CLIENT_LOCK:
        if _CLIENT is None:
            _CLIENT = httpx.Client(
                # IPv4 only: a site with a dead IPv6 route costs 20 s per first connection. The browser covers the rest.
                transport=httpx.HTTPTransport(
                    http2=True, local_address="0.0.0.0",
                    limits=httpx.Limits(max_connections=64, max_keepalive_connections=64, keepalive_expiry=120.0)),
                follow_redirects=True, timeout=httpx.Timeout(25.0, connect=6.0),
                headers={"User-Agent": UA, "Accept-Language": "en-GB,en;q=0.9",
                         "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"})
        return _CLIENT


_CLIENT: httpx.Client | None = None
_CLIENT_LOCK = threading.Lock()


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
                 cache: dict | None = None, browser: BrowserThread | None = None, needs_browser=()):
        self._needs_browser = set(needs_browser)  # addresses known to open only in a real browser
        self._goal, self._approved = goal, bool(commit_approved)
        self._deadline = deadline
        self._cache: dict[str, Future] = {} if cache is None else cache
        self._cache_lock = threading.Lock()
        self._browser = browser
        self.opened: list[Page] = []
        self._log_lock = threading.Lock()
        self.blocked: list[str] = []
        self._typed: list[str] = []  # what programs typed into pages; used to spot it being sent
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
        if host not in self._goal.lower():  # never reach into the caller's own network unless the goal names it
            try:
                for info in socket.getaddrinfo(host, None):
                    if not ipaddress.ip_address(info[4][0].split("%")[0]).is_global:
                        raise PageError(f"{host} is not a public address")
            except OSError as exc:
                raise PageError(f"{host} does not resolve: {exc}") from exc

    def _log(self, page: Page) -> Page:
        with self._log_lock:
            if page not in self.opened:
                self.opened.append(page)
        return page

    def get(self, url: str, render: bool = False) -> Page:
        """Open ``url`` and return its Page. ``render=True`` forces a real browser."""
        url = str(url).strip()
        if not re.match(r"https?://", url, re.I):
            url = "https://" + url.lstrip("/")
        url = url.split("#", 1)[0]
        self._allowed(url)
        render = render or url in self._needs_browser
        key = ("r:" if render else "") + url
        with self._cache_lock:
            future = self._cache.get(key)
            mine = future is None
            if mine:
                future = self._cache[key] = Future()
        if mine:
            try:
                page = self._open(url, render)
                if page.rendered and not render:
                    with self._cache_lock:
                        self._cache.setdefault("r:" + url, future)
                future.set_result(page)
            except BaseException as exc:  # noqa: BLE001 - every waiter sees the same failure
                with self._cache_lock:
                    self._cache.pop(key, None)
                future.set_exception(exc)
        page = future.result(timeout=self._left(60.0))
        return self._log(page)

    def get_many(self, urls) -> list[Page]:
        """Open several addresses at the same time, in order. A failure raises for the first failing one."""
        urls = [str(u) for u in urls][:200]
        results: list = [None] * len(urls)
        gate = threading.Semaphore(12)

        def one(i: int, u: str) -> None:
            with gate:
                try:
                    results[i] = self.get(u)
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

    def _open(self, url: str, render: bool) -> Page:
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
            if plain is not None and not _needs_browser(plain):
                return plain
        try:
            return self._rendered(url)
        except Exception as exc:
            if plain is not None:
                return plain
            raise PageError(f"could not open {url}: {problem or exc}") from exc

    def _plain(self, url: str) -> Page:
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

    def _rendered(self, url: str) -> Page:
        thread = self._browser or BrowserThread.shared()

        def work(browser) -> Page:
            context = _context(browser, self)
            try:
                tab = context.new_page()
                response = tab.goto(url, wait_until="domcontentloaded", timeout=self._left(25.0) * 1000)
                _settle(tab)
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


def _needs_browser(page: Page) -> bool:
    if page.status in (401, 403, 405, 406, 429, 503):
        return True
    if not page.is_html:
        return False
    text = page.text
    return (len(text) < 600 and "<script" in page.html.lower()) or (len(text) < 3000
                                                                   and bool(_CHALLENGE.search(page.title + text[:500])))


def _context(browser, web: Web):
    context = browser.new_context(user_agent=UA, locale="en-GB", viewport={"width": 1280, "height": 1600})

    def guard(route):
        request = route.request
        if request.resource_type in ("image", "media", "font"):
            return route.abort()
        if request.method.upper() not in ("GET", "HEAD", "OPTIONS") and not web._approved:
            sent = " ".join(v for _, v in parse_qsl(request.post_data or "")) or (request.post_data or "")
            carries = any(value and value in sent for value in web._typed)
            if (request.is_navigation_request() or carries) and not _SEARCHY.search(request.url):
                web.blocked.append(f"{request.method} {request.url[:300]}")
                return route.abort()
        return route.continue_()

    context.route("**/*", guard)
    return context


def _settle(tab, quiet_ms: int = 300, most_s: float = 6.0) -> None:
    """Wait until the visible text stops growing, at most ``most_s``; less when the document has fully loaded."""
    end, last, since = time.monotonic() + most_s, -1, time.monotonic()
    while time.monotonic() < end:
        size, loaded = tab.evaluate("() => [document.body ? document.body.innerText.length : 0, "
                                    "document.readyState === 'complete']")
        now = time.monotonic()
        if size != last:
            last, since = size, now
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
        web._sessions.append(self)

        def start(browser):
            self._context = _context(browser, web)
            self._tab = self._context.new_page()
            self._response = self._tab.goto(url, wait_until="domcontentloaded", timeout=web._left(25.0) * 1000)
            _settle(self._tab)
            return _snapshot(self._tab, url, self._response)
        web._log(self._run(start))

    def _run(self, fn):
        return self._thread.run(fn, timeout=self._web._left(60.0))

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

    def _act(self, do):
        before = len(self._web.blocked)

        def work(_browser):
            do()
            self._tab.wait_for_timeout(120)
            try:
                self._tab.wait_for_load_state("domcontentloaded", timeout=15000)
            except Exception:  # noqa: BLE001 - a slow page is still readable
                pass
            _settle(self._tab)
        self._run(work)
        if len(self._web.blocked) > before:
            raise NeedsApproval(f"this step sends data and needs the user's approval: {self._web.blocked[-1]}")
        return self

    def fill(self, target: str, value: str):
        self._web._typed.append(str(value))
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
        return self._act(do)

    def wait(self, ms: int = 1000):
        return self._act(lambda: self._tab.wait_for_timeout(min(int(ms), 8000)))

    def go(self, url: str):
        self._web._allowed(url)
        return self._act(lambda: self._tab.goto(url, wait_until="domcontentloaded", timeout=25000))

    def page(self) -> Page:
        return self._web._log(self._run(lambda _b: _snapshot(self._tab, self._asked, None)))

    def close(self) -> None:
        """Close the tab. Safe to call twice."""
        if not self._closed:
            self._closed = True
            try:
                self._run(lambda _b: self._context.close())
            finally:
                self._thread.done()
