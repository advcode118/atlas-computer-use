"""Read-only public journeys. The operator supplies routes, never the MCP client."""
from __future__ import annotations

import hashlib
import html
import json
import re
import threading
import time
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urldefrag, urljoin, urlsplit

from .capabilities import Capability, opens_documentation as opens_documentation
from .connector import _blocked_control, _blocked_url
from .pageweb import BrowserThread, ByteBudget, Web, fetch_public_only, fetch_public_screen_batch
from .volatility import _classify, _manual_sentence, volatility


@dataclass(frozen=True)
class Journey:
    routes: tuple[str, ...]
    labels: tuple[tuple[str, ...], ...]

    @property
    def key(self) -> str:
        # Label indices have meaning only within this exact operator approval.
        return hashlib.sha256(json.dumps([self.routes, self.labels]).encode()).hexdigest()


def parse_journeys(raw: str, urls: frozenset[str]) -> dict[str, Journey]:
    specs = json.loads(raw)
    if not isinstance(specs, dict):
        raise ValueError("COMPASS_JOURNEYS must map names to steps")
    journeys = {}
    for name, steps in specs.items():
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name) or not isinstance(steps, list) or not 2 <= len(steps) <= 5:
            raise ValueError("Expected a short journey name and two to five steps")
        routes, labels = [], []
        for i, step in enumerate(steps):
            role = "heading" if i == len(steps) - 1 else "link"
            if not isinstance(step, dict) or set(step) != {"url", role}:
                raise ValueError("Specify a URL and link labels, ending with heading labels")
            url, names = step["url"], step[role]
            if (not isinstance(url, str) or url not in urls or url in routes or _blocked_url(url)
                    or volatility(url) == "high" or (routes and urlsplit(url)[:2] != urlsplit(routes[0])[:2])):
                raise ValueError("Journey pages must be distinct stable catalog URLs on one origin")
            if (not isinstance(names, list) or not 1 <= len(names) <= 4
                    or any(not isinstance(s, str) or not 1 <= len(s) <= 100 or " ".join(s.split()) != s
                           or (role == "link" and _blocked_control(s)) for s in names)
                    or len({s.casefold() for s in names}) != len(names)):
                raise ValueError("Expected distinct approved landmark labels")
            routes.append(url)
            labels.append(tuple(names))
        journeys[name] = Journey(tuple(routes), tuple(labels))
    return journeys


@dataclass(frozen=True)
class DynamicPage:
    ready_heading: str
    resources: tuple[str, ...]


def parse_dynamic_pages(raw: str, urls: frozenset[str]) -> dict[str, DynamicPage]:
    specs = json.loads(raw)
    if not isinstance(specs, dict):
        raise ValueError("COMPASS_DYNAMIC_PAGES must map catalog URLs to render settings")
    pages = {}
    for url, spec in specs.items():
        if (url not in urls or volatility(url) == "high" or _blocked_url(url) or not isinstance(spec, dict)
                or set(spec) != {"ready_heading", "resources"}):
            raise ValueError("Expected a stable catalog URL with ready_heading and resources")
        heading, assets = spec["ready_heading"], spec["resources"]
        if (not isinstance(heading, str) or not 1 <= len(heading) <= 100 or " ".join(heading.split()) != heading
                or not isinstance(assets, list) or len(assets) > 12):
            raise ValueError("Expected an exact readiness heading and up to twelve resources")
        for asset in assets:
            if (not isinstance(asset, str) or len(asset) > 512 or asset == url or _blocked_url(asset)
                    or urlsplit(url)[:2] != urlsplit(asset)[:2] or volatility(asset) == "high"):
                raise ValueError("Approve exact, same-origin static script or JSON URLs")
        pages[url] = DynamicPage(heading, tuple(dict.fromkeys(assets)))
    return pages


def _fetch(tab, web: Web, url: str, types: set[str]) -> tuple[bytes, str] | None:
    web._allowed(url)
    response = tab.context.request.get(url, max_redirects=0, timeout=web._left(12) * 1000)
    try:
        mime = response.headers.get("content-type", "")
        if (response.status != 200 or response.url != url or "refresh" in response.headers
                or mime.split(";")[0].strip().lower() not in types):
            return None
        body = response.body()
        return (body, mime) if len(body) <= 2_000_000 else None
    finally:
        response.dispose()
        tab.context.clear_cookies()


def _render(tab, web: Web, url: str, source: tuple[bytes, str], spec: DynamicPage) -> tuple[bytes, str] | None:
    # Fetch the finite operator-declared inputs before running any script.
    # The disposable JS context can only read these bytes, never request more.
    assets = {}
    for address in spec.resources:
        data = _fetch(tab, web, address, {"application/javascript", "text/javascript", "application/json"})
        if data is None:
            return None
        assets[address] = data
    context = tab.context.browser.new_context(offline=True, service_workers="block", accept_downloads=False)
    try:
        page = context.new_page()
        failed = []
        document_sent = False

        def serve(route):
            nonlocal document_sent
            req = route.request
            if not document_sent and req.resource_type == "document" and req.url == url and req.method == "GET":
                document_sent = True
                return route.fulfill(body=source[0], content_type=source[1], headers={
                    "Content-Security-Policy": "default-src 'none'; script-src 'self' 'unsafe-inline'; "
                                               "connect-src 'self'; style-src 'unsafe-inline'; form-action 'none'; base-uri 'none'"
                })
            if req.method == "GET" and req.url in assets and req.resource_type in {"script", "fetch", "xhr"}:
                body, mime = assets[req.url]
                return route.fulfill(body=body, content_type=mime)
            failed.append(req.resource_type)
            return route.abort()

        context.route("**/*", serve)
        context.route_web_socket("**/*", lambda ws: ws.close())
        page.on("pageerror", lambda _: failed.append("error"))
        page.goto(url, wait_until="load", timeout=web._left(12) * 1000)
        ready = page.get_by_role("heading", name=spec.ready_heading, exact=True)
        # Wake on a rendered frame instead of locator backoff. The actual
        # accessibility and visibility checks still happen on both documents.
        page.wait_for_function("""name => [...document.querySelectorAll('h1,h2,h3,h4,h5,h6,[role]')]
            .some(el => el.innerText?.trim().split(/\\s+/).join(' ') === name && el.getClientRects().length)""",
            arg=spec.ready_heading, timeout=web._left(3) * 1000)
        if not ready.is_visible() or ready.inner_text().split() != spec.ready_heading.split():
            return None
        snapshot = page.content()
        page.wait_for_timeout(200)
        if (failed or page.url != url or len(context.pages) != 1 or not ready.is_visible()
                or page.locator('[aria-busy=true], [aria-modal=true], dialog[open], iframe, meta[http-equiv=refresh i]').count()
                or len(snapshot) > 2_000_000 or snapshot != page.content()):
            return None
        return snapshot.encode(), page.locator("body").inner_text(timeout=web._left(12) * 1000)
    finally:
        context.close()


@dataclass(frozen=True)
class _Document:
    text: str
    anchors: list[tuple[str, str]]
    possible_heading: bool
    too_many: bool
    password: bool = False
    simple_title: str | None = None
    has_table: bool = False


def _document(tab, web: Web, url: str, dynamic: DynamicPage | None = None) -> _Document | None:
    source = _fetch(tab, web, url, {"text/html"})
    if source is None:
        return None
    return _display(tab, web, url, source, dynamic)


def _display(tab, web: Web, url: str, source: tuple[bytes, str], dynamic: DynamicPage | None = None, *,
             manual: bool = False) -> _Document | None:
    body, mime = source
    if dynamic:
        rendered = _render(tab, web, url, source, dynamic)
        if rendered is None:
            return None
        body, live_text = rendered
        mime = "text/html; charset=utf-8"

    # Resolve landmarks only in a script-disabled document. Do not follow
    # links or expose content if serialization changed the rendered page.
    def document(route):
        if route.request.url != url or route.request.resource_type != "document":
            return route.abort()
        route.fulfill(body=body, content_type=mime,
                      headers={"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'none'"})

    tab.route("**/*", document, times=1)
    tab.goto(url, wait_until="load", timeout=web._left(12) * 1000)
    if tab.url != url:
        return None
    doc = _snapshot(tab, url, manual=manual and not dynamic)
    if doc and dynamic:
        ready = tab.get_by_role("heading", name=dynamic.ready_heading, exact=True)
        if doc.text != live_text or ready.count() != 1 or not ready.is_visible():
            return None
    return doc


def _snapshot(tab, url: str, *, manual: bool = False, use_live_personalization: bool = False) -> _Document | None:
    # Adjacent inline controls can turn "Your feed" into "Your feedBrowse"
    # in innerText. Use rendered text-node boundaries for the veto, skipping
    # script/style/noscript/template elements that never render as page text.
    sample = tab.evaluate("""() => {
        if (!document.body || document.querySelector('meta[http-equiv=refresh i], [role=feed]')) return null;
        if ([...document.querySelectorAll('iframe')].some(el =>
            el.hasAttribute('srcdoc') || (el.src && el.src !== 'about:blank'))) return null;
        const skip = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE']);
        const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
        const parts = [];
        while (walker.nextNode()) {
            let p = walker.currentNode.parentElement, ignored = false;
            while (p) {
                if (skip.has(p.tagName)) { ignored = true; break; }
                p = p.parentElement;
            }
            if (!ignored) parts.push(walker.currentNode.data);
        }
        const allAnchors = document.querySelectorAll('a[href]:not([download])');
        const tooMany = allAnchors.length > 5000;
        // Off-catalog labels still matter for ambiguity checks; never follow them.
        const anchors = tooMany ? [] : [...allAnchors]
            .filter(el => el.getBoundingClientRect().width > 0 && el.getBoundingClientRect().height > 0 &&
                el.checkVisibility({opacityProperty: true, visibilityProperty: true}))
            .map(el => [el.href, el.innerText]);
        const possibleHeading = !!document.querySelector('h1,h2,h3,h4,h5,h6,[role]');
        const password = !!document.querySelector('input[type=password], [autocomplete=current-password]');
        // Only plain native controls can be cross-checked in one Chromium AX read.
        // null means use the full per-control checks; '' means no primary heading.
        let simpleTitle = null;
        if (document.body.childElementCount <= 100 && document.getElementsByTagName('*').length <= 250 &&
            !document.querySelector('[role], [aria-label], [aria-labelledby], [aria-hidden], [aria-level], ' +
                '[inert], [hidden], template, svg, iframe, a[download]') &&
            anchors.length === allAnchors.length && [...allAnchors].every(a => !a.childElementCount)) {
            const titles = document.querySelectorAll('h1');
            if (!titles.length) simpleTitle = '';
            else if (titles.length === 1) {
                const h = titles[0], box = h.getBoundingClientRect();
                if (!h.childElementCount && !h.closest('aside,nav') && box.width > 0 && box.height > 0 &&
                    h.checkVisibility({opacityProperty: true, visibilityProperty: true})) simpleTitle = h.innerText;
            }
        }
        const hasTable = !!document.querySelector('table');
        return [[document.title, document.body.innerText, parts.join(' ')], anchors, possibleHeading, tooMany,
            password, simpleTitle, hasTable];
    }""")
    if not sample:
        return None
    title, rendered, nodes = sample[0]
    prose = 0
    if (manual and re.search(r"\b(?:documentation|manual|user guide)\b", title, re.I)
            and "for you" in rendered and tab.get_by_role("heading", level=1).count() == 1):
        # Count only continuous sentence text in a manual paragraph. A separate
        # label, hidden node, control, heading or split phrase cannot qualify.
        paragraphs = tab.evaluate("""() => {
            const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
            const matches = [];
            while (walker.nextNode()) {
                const node = walker.currentNode, el = node.parentElement;
                if (!node.data.includes('for you') || el.localName !== 'p' ||
                    el.closest('aside,nav,header,footer,form,button,a,[aria-label],[role]:not([role=main])') ||
                    !el.checkVisibility({opacityProperty: true, visibilityProperty: true})) continue;
                if (matches.length >= 8) return [];
                matches.push([node.data, el.textContent]);
            }
            return matches;
        }""")
        prose = sum(_manual_sentence(node, paragraph) for node, paragraph in paragraphs)
    if use_live_personalization:
        if volatility(url) == "high":
            return None
        from .native_lookup import _is_live_page_personalized
        if _is_live_page_personalized(tab):
            return None
        return _Document(sample[0][1], *sample[1:])
    if (_classify(url, "\n".join(sample[0]), 2 * prose) == "high"
            or (prose and (_classify(url, rendered, prose) == "high" or _classify(url, nodes, prose) == "high"))):
        return None
    return _Document(sample[0][1], *sample[1:])


def _step(tab, web: Web, journey: Journey, index: int, dynamic: DynamicPage | None = None) -> tuple[int, str] | None:
    doc = _document(tab, web, journey.routes[index], dynamic)
    if doc is None:
        return None
    last = index == len(journey.routes) - 1
    role = "heading" if last else "link"
    matches = [(i, el) for i, label in enumerate(journey.labels[index])
               for el in tab.get_by_role(role, name=label, exact=True).all()]
    if len(matches) != 1:
        return None
    choice, element = matches[0]
    if not element.is_visible() or " ".join(element.inner_text().split()) != journey.labels[index][choice]:
        return None
    if not last:
        target = element.evaluate("""el => el.matches('a[href]:not([download])') ? el.href : null""")
        if target != journey.routes[index + 1]:
            return None
    return choice, doc.text if last else ""


_spare = threading.local()


def _blank_page(browser):
    context = browser.new_context(java_script_enabled=False, service_workers="block")
    try:
        context.route("**/*", lambda route: route.abort())
        return context.new_page()
    except Exception:
        context.close()
        raise


class PublicVisit:
    """One anonymous, disposable tab on a caller's synchronous Playwright browser."""

    def __init__(self, browser, start: str, urls: frozenset[str], allow_local: bool):
        self._tab = _blank_page(browser)
        self._origin = urlsplit(start)[:2]
        self._urls = urls
        self._local = start if allow_local and urlsplit(start).hostname in {"localhost", "127.0.0.1"} else ""
        self.page = None

    def walk(self, inspect):
        self.page = None
        try:
            result = inspect(self._tab, Web(self._local, read_only=True, deadline=time.monotonic() + 12))
            if result and self._tab.url == result.url:
                self.page = self._tab
            return result
        except Exception:
            return None

    def open(self, url: str):
        """Continue in the same tab. Direct browser requests remain blocked."""
        if (url not in self._urls or urlsplit(url)[:2] != self._origin
                or volatility(url) == "high" or _blocked_url(url)):
            raise ValueError("Expected a stable approved same-origin URL")
        if self.page is not None and self.page.url == url:
            return self.page
        self.page = None
        web = Web(self._local, read_only=True, deadline=time.monotonic() + 12)
        if _document(self._tab, web, url) is None:
            return None
        self.page = self._tab
        return self.page

    def close(self):
        self._tab.context.close()


def _prepare(browser):
    # One unused about:blank per browser worker. No URL, tenant, or visitor
    # state enters the spare. A checked-out context is always destroyed.
    tab = getattr(_spare, "tab", None)
    if tab is None or tab.context.browser is not browser or tab.is_closed():
        _spare.tab = _blank_page(browser)


def _browse(first: str, allow_local: bool, inspect):
    local = allow_local and urlsplit(first).hostname in {"127.0.0.1", "localhost"}
    web = Web(first if local else "", read_only=True, deadline=time.monotonic() + 12)

    def visit(browser):
        _prepare(browser)
        tab, _spare.tab = _spare.tab, None
        try:
            return inspect(tab, web)
        finally:
            tab.context.close()

    def completed(_):
        thread.done()
        thread.submit(_prepare)

    thread = BrowserThread.shared()
    try:
        future = thread.submit(visit)
        future.add_done_callback(completed)
        return future.result(timeout=web._left(12))
    except Exception:
        return None


def walk(journey: Journey, prior: tuple[int, ...] | None, *,
         allow_local: bool = False, dynamic: dict[str, DynamicPage] | None = None) -> tuple[tuple[int, ...], str | None] | None:
    """Return only approved label indices and the last observation. Stop at the first changed step."""
    if prior is not None and len(prior) != len(journey.routes):
        return None

    def inspect(tab, web):
        choices = []
        for i in range(len(journey.routes)):
            step = _step(tab, web, journey, i, (dynamic or {}).get(journey.routes[i]))
            if step is None:
                return None
            choice, text = step
            choices.append(choice)
            if prior is not None and choice != prior[i]:
                return (*choices, *prior[i + 1:]), None
        return tuple(choices), text

    return _browse(journey.routes[0], allow_local, inspect)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


@dataclass(frozen=True)
class RouteGoal:
    start: str
    heading: str
    capability: Capability | None = None

    @property
    def key(self) -> str:
        if self.capability:
            return _digest(json.dumps(["capability-v1", self.start, self.capability.kind, self.capability.template]))
        return _digest(json.dumps(["guided-v1", self.start, self.heading]))


@dataclass(frozen=True)
class Link:
    url: str
    label: str
    slot: tuple[str, str] | None = None

    @property
    def mark(self) -> str:
        if self.slot:
            return _digest("slot\0" + self.slot[0]) + _digest("link\0" + self.slot[1])
        return _digest(self.url) + _digest("link\0" + self.label)


@dataclass(frozen=True)
class LookupScope:
    """Request-scoped URL authorization policy for verified lookup navigation.

    When ``exact_urls`` is supplied, preserves exact operator allowlist semantics.
    When ``exact_urls`` is ``None``, authorizes only organic same-origin subtree
    edges via ``discovery.public_link()`` derived from ``start_url``.
    """

    start_url: str
    exact_urls: frozenset[str] | None = None
    allow_local: bool = False

    @property
    def dir_root(self) -> str:
        parts = urlsplit(self.start_url)
        path = parts.path or "/"
        if not path.endswith("/"):
            last_seg = path.rsplit("/", 1)[-1]
            if "." in last_seg:
                path = path.rsplit("/", 1)[0] + "/"
            else:
                path = path + "/"
        return f"{parts.scheme}://{parts.netloc}{path}"

    def allows(self, url: str) -> bool:
        if not isinstance(url, str) or not url or len(url) > 512:
            return False
        if self.exact_urls is not None:
            return (
                url in self.exact_urls
                and not _blocked_url(url)
                and volatility(url) != "high"
            )
        parts = urlsplit(url)
        start_parts = urlsplit(self.start_url)
        if parts.username or parts.password or parts.query or parts.fragment:
            return False
        if parts[:2] != start_parts[:2]:
            return False
        host = (parts.hostname or "").lower()
        is_local = host in {"127.0.0.1", "localhost"}
        if is_local:
            if not self.allow_local or parts.scheme not in {"http", "https"}:
                return False
        else:
            if parts.scheme != "https" or parts.port not in (None, 443):
                return False
        if _blocked_url(url) or volatility(url) == "high":
            return False
        if url == self.start_url:
            return True
        from .discovery import public_link
        return public_link(self.dir_root, url)


def _url_in_scope(url: str, urls: frozenset[str] | LookupScope) -> bool:
    if isinstance(urls, LookupScope):
        return urls.allows(url)
    return url in urls


def _links(tab, doc: _Document, urls: frozenset[str] | LookupScope, seen: set[str], expected: str | None,
           capability: Capability | None = None, *, native_names: bool = False,
           allow_same_url: bool = False, batch_discovery: bool = False,
           verify_mark: str | None = None) -> list[Link]:
    # The document snapshot only shortlists candidates. Rebind each exact
    # name against the complete accessibility role, including off-catalog links.
    candidates: list[tuple[str, str, Link]] = []
    dedup: set[tuple[str, str]] = set()
    for url, text in doc.anchors:
        if not isinstance(url, str) or not isinstance(text, str):
            continue
        label = " ".join(text.split())
        if not label or len(label) > 100 or not _url_in_scope(url, urls) or url in seen or (url, label) in dedup:
            continue
        dedup.add((url, label))
        link = Link(url, label)
        if capability and url == capability.target:
            template = capability.label_template(label)
            if not template:
                continue
            # Exact manual aliases have no slot. Keep both concrete digests.
            if capability.template:
                link = Link(url, label, (capability.template, template))
        elif capability and (capability.is_sibling(url) or capability.label_template(label)):
            continue
        if expected and link.mark[:64] != expected[:64] and link.mark[64:] != expected[64:]:
            continue
        if (urlsplit(url)[:2] != urlsplit(tab.url)[:2]
                or volatility(url) == "high" or _blocked_url(url) or _blocked_control(label)):
            continue
        candidates.append((url, label, link))

    if not candidates:
        return []

    links: list[Link] = []
    if native_names:
        for url, label, link in candidates:
            matches = [href for href, text in doc.anchors if " ".join(text.split()) == label]
            if matches == [url] or ((capability is not None or allow_same_url) and set(matches) == {url}):
                links.append(link)
        return links

    batch_valid: dict[str, str] | None = None
    if batch_discovery and expected is None and capability is None:
        batch_valid = tab.evaluate("""(allowSameUrl) => {
            const docW = Math.max(document.documentElement ? document.documentElement.scrollWidth : 0, window.innerWidth || 0);
            const isReachableVisible = (el) => {
                const box = el.getBoundingClientRect();
                if (box.width <= 0 || box.height <= 0) return false;
                if (!el.checkVisibility({opacityProperty: true, visibilityProperty: true})) return false;
                const cs = getComputedStyle(el);
                if (cs.clip === 'rect(0px, 0px, 0px, 0px)' || cs.clipPath === 'inset(100%)') return false;
                if (box.right <= 0 || box.left >= docW + 2 || (box.bottom + (window.scrollY || 0)) <= 0) return false;
                let cur = el.parentElement;
                while (cur && cur !== document.documentElement) {
                    const pcs = getComputedStyle(cur);
                    const ox = pcs.overflowX || pcs.overflow;
                    const oy = pcs.overflowY || pcs.overflow;
                    if (ox === 'hidden' || ox === 'clip' || oy === 'hidden' || oy === 'clip') {
                        const ab = cur.getBoundingClientRect();
                        if (ab.width <= 1 || ab.height <= 1) return false;
                        if ((ox === 'hidden' || ox === 'clip') && (box.right <= ab.left || box.left >= ab.right)) return false;
                        if ((oy === 'hidden' || oy === 'clip') && (box.bottom <= ab.top || box.top >= ab.bottom)) return false;
                    }
                    cur = cur.parentElement;
                }
                return true;
            };
            const squash = s => String(s || '').trim().replace(/\\s+/g, ' ');
            const pageBase = location.href.split('#')[0];
            const groups = new Map();
            const addClaim = (lbl, entry) => {
                if (!lbl) return;
                let arr = groups.get(lbl);
                if (!arr) { arr = []; groups.set(lbl, arr); }
                arr.push(entry);
            };
            for (const el of document.querySelectorAll('a[href]:not([download]), [role="link"]')) {
                if (!isReachableVisible(el)) continue;
                const isAnchor = el.matches('a[href]:not([download])');
                const href = isAnchor ? el.href : null;
                // Ignore same-page #fragment TOC jumps when resolving cross-page navigation links.
                if (allowSameUrl && isAnchor && href && el.hash && href.split('#')[0] === pageBase) continue;
                const inner = squash(el.innerText);
                const ariaLbl = squash(el.getAttribute('aria-label'));
                let labelledBy = '';
                const lbIds = (el.getAttribute('aria-labelledby') || '').trim().split(/\\s+/).filter(Boolean);
                if (lbIds.length) {
                    labelledBy = squash(lbIds.map(id => {
                        const t = document.getElementById(id);
                        return t ? t.innerText : '';
                    }).join(' '));
                }
                const accName = labelledBy || ariaLbl || inner;
                const entry = {isAnchor, href, inner, accName};
                addClaim(accName, entry);
                if (inner && inner !== accName) addClaim(inner, entry);
            }
            const out = {};
            for (const [lbl, entries] of groups.entries()) {
                if (!allowSameUrl && entries.length !== 1) continue;
                const hrefs = new Set();
                let ok = true;
                let exactInner = false;
                for (const e of entries) {
                    if (!e.isAnchor || !e.href) { ok = false; break; }
                    hrefs.add(e.href);
                    if (e.inner === lbl) {
                        exactInner = true;
                    } else if (e.inner !== '') {
                        ok = false; break;
                    }
                }
                if (ok && exactInner && hrefs.size === 1) {
                    out[lbl] = [...hrefs][0];
                }
            }
            return out;
        }""", allow_same_url)

    for url, label, link in candidates:
        need_exact_aria = (
            batch_valid is None
            or (verify_mark is not None and (link.mark == verify_mark or link.mark[:64] == verify_mark[:64]))
        )
        if not need_exact_aria:
            if batch_valid.get(label) == url:
                links.append(link)
            continue
        named = tab.get_by_role("link", name=label, exact=True)
        # Allow repeated visible links (e.g. navbar + sidebar/footer) for typed capabilities
        # and verified lookup navigation ONLY when every visible match is a regular link with
        # the exact same visible text and exact same destination URL (conflicting URLs still fail).
        binding = named.evaluate_all("""(els, {allowSameUrl, wantLabel}) => {
            const docW = Math.max(document.documentElement ? document.documentElement.scrollWidth : 0, window.innerWidth || 0);
            const isReachableVisible = (el) => {
                const box = el.getBoundingClientRect();
                if (box.width <= 0 || box.height <= 0) return false;
                if (!el.checkVisibility({opacityProperty: true, visibilityProperty: true})) return false;
                const cs = getComputedStyle(el);
                if (cs.clip === 'rect(0px, 0px, 0px, 0px)' || cs.clipPath === 'inset(100%)') return false;
                // Reject off-canvas horizontal/negative-top traps while preserving scrollable below-fold content.
                if (box.right <= 0 || box.left >= docW + 2 || (box.bottom + (window.scrollY || 0)) <= 0) return false;
                let cur = el.parentElement;
                while (cur && cur !== document.documentElement) {
                    const pcs = getComputedStyle(cur);
                    const ox = pcs.overflowX || pcs.overflow;
                    const oy = pcs.overflowY || pcs.overflow;
                    if (ox === 'hidden' || ox === 'clip' || oy === 'hidden' || oy === 'clip') {
                        const ab = cur.getBoundingClientRect();
                        if (ab.width <= 1 || ab.height <= 1) return false;
                        if ((ox === 'hidden' || ox === 'clip') && (box.right <= ab.left || box.left >= ab.right)) return false;
                        if ((oy === 'hidden' || oy === 'clip') && (box.bottom <= ab.top || box.top >= ab.bottom)) return false;
                    }
                    cur = cur.parentElement;
                }
                return true;
            };
            const pageBase = location.href.split('#')[0];
            const visible = els.filter(el => {
                if (!isReachableVisible(el)) return false;
                if (allowSameUrl && el.matches('a[href]:not([download])') && el.hash && el.href.split('#')[0] === pageBase) {
                    return false;
                }
                return true;
            });
            if (!visible.length || (!allowSameUrl && visible.length !== 1)) return null;
            const hrefs = new Set();
            let matchedLabel = null;
            for (const el of visible) {
                if (!el.matches('a[href]:not([download])')) return null;
                hrefs.add(el.href);
                const text = el.innerText.trim().replace(/\\s+/g, ' ');
                if (text === wantLabel) {
                    matchedLabel = text;
                } else if (text !== '') {
                    return null;
                }
            }
            if (hrefs.size !== 1 || matchedLabel === null) return null;
            return [visible[0].href, matchedLabel];
        }""", {"allowSameUrl": capability is not None or allow_same_url, "wantLabel": label})
        if binding == [url, label]:
            links.append(link)
    return links


@dataclass(frozen=True)
class Visit:
    url: str
    text: str | None = None
    links: tuple[Link, ...] = ()
    changed: int | None = None
    extra: tuple[str, ...] = ()
    parent: tuple[Link, ...] = ()
    parent_url: str = ""
    replaced: bool = False
    heading: str = ""
    mismatch: bool = False
    heading_only: bool = False


@dataclass(frozen=True)
class LookupVisit:
    url: str
    has_table: bool = False
    links: tuple[Link, ...] = ()
    changed: int | None = None
    parent: tuple[Link, ...] = ()
    parent_url: str = ""
    replaced: bool = False
    mismatch: bool = False
    hop_siblings: tuple[tuple[str, tuple[Link, ...], dict[str, str]], ...] = ()
    hop_has_table: tuple[tuple[str, bool], ...] = ()
    start_same_origin_scripts: tuple[str, ...] | None = None


def _next_link(links: list[Link], heading: str) -> Link | None:
    """Shortlist a route, not an answer. Never break a tie by DOM order."""
    if len(links) == 1:
        return links[0]
    words = set(re.findall(r"[^\W\d_]{4,}", heading.casefold()))
    ranked = []
    for link in links:
        if link.label == heading:
            return link
        overlap = words.intersection(re.findall(r"[^\W\d_]+", link.label.casefold()))
        if overlap:
            ranked.append((sum(map(len, overlap)), link))
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    if ranked and (len(ranked) == 1 or ranked[0][0] > ranked[1][0]):
        return ranked[0][1]
    return None


def _target_heading(tab, capability: Capability) -> str | None:
    # Match both the visible heading and its accessible name. A product in
    # a sidebar or a changing version string alone cannot establish identity.
    titles = tab.get_by_role("heading", level=1).evaluate_all(
        """els => els.map(el => {
            const visible = node => node.checkVisibility({opacityProperty:true, visibilityProperty:true}) &&
                node.getBoundingClientRect().width > 0 && node.getBoundingClientRect().height > 0;
            if (!visible(el) || el.closest('aside,nav,[role=complementary],[role=navigation]')) return '';
            if ([...el.querySelectorAll('*')].some(n => n.textContent.trim() && !visible(n))) return '';
            return el.innerText;
        })"""
    )
    if len(titles) != 1:
        return None
    title = " ".join(titles[0].split())
    if (not title or not capability.matches_heading(title)
            or tab.get_by_role("heading", name=title, exact=True, level=1).count() != 1):
        return None
    return title


def trace_route(route: RouteGoal, marks: tuple[str, ...], urls: frozenset[str], *, allow_local: bool,
                dynamic: dict[str, DynamicPage] | None = None, discover: bool = False,
                siblings: bool = False, backup: str | None = None, local: PublicVisit | None = None) -> Visit | None:
    """Reopen the whole prefix, including the link just chosen, before going any further."""
    def inspect(tab, web):
        url = route.start
        seen = set()
        extra = []
        parent = ()
        parent_url = ""
        replaced = False
        i = 0
        path = list(marks)
        while i <= 4:
            seen.add(url)
            doc = _document(tab, web, url, (dynamic or {}).get(url))
            if doc is None:
                return None
            cap = route.capability
            if cap and url == cap.target:
                title = _target_heading(tab, cap)
                if not title or i < len(marks):
                    return Visit(url, mismatch=True)
                # The requested release evidence is the complete live project
                # heading, not a truncated README or a verified version answer.
                evidence = title if cap.kind == "release" else doc.text
                if not evidence.strip():
                    return None
                return Visit(url, evidence, extra=tuple(extra), replaced=replaced, heading=title)
            headings = tab.get_by_role("heading", name=route.heading, exact=True).evaluate_all(
                """els => els.map(el => el.getBoundingClientRect().width > 0 && el.getBoundingClientRect().height > 0 &&
                    el.checkVisibility({opacityProperty: true, visibilityProperty: true}) ? el.innerText : '')"""
            ) if doc.possible_heading and not cap else []
            if headings:
                if i < len(marks) or len(headings) != 1 or " ".join(headings[0].split()) != route.heading:
                    return None
                return Visit(url, doc.text, extra=tuple(extra), replaced=replaced)
            if i == 4 or doc.too_many:
                return None
            expected = path[i] if i < len(path) else None
            # A guided choice may need the other live siblings if it ends at
            # a dead end. Saved paths still bind only their own landmark.
            links = _links(tab, doc, urls, seen, None if siblings and i == len(marks) - 1 else expected, cap)
            if cap and any(href == cap.target for href, _ in doc.anchors):
                targets = [link for link in links if link.slot]
                conflict = any(href != cap.target and isinstance(label, str) and cap.label_template(" ".join(label.split()))
                               for href, label in doc.anchors)
                if len(targets) != 1 or conflict:
                    return Visit(url, mismatch=True)
                if expected is None:
                    links = targets
            if expected is None:
                chosen = _next_link(links, route.heading) if discover else None
                if discover and not chosen and cap and not any(link.slot for link in links):
                    directories = [link for link in links if cap.directory_label(link.label)]
                    # A unique live index of the approved document's directory
                    # is a stronger hint than two equally plausible "reference" labels.
                    parent_url_hint = cap.target.rpartition("/")[0] + "/"
                    indexes = [link for link in links if cap.kind == "docs" and link.url in
                               (parent_url_hint, parent_url_hint + "index.html", parent_url_hint + "index.htm")]
                    if len(indexes) == 1:
                        chosen = indexes[0]
                    elif not indexes and len(directories) == 1:
                        chosen = directories[0]
                if not chosen:
                    if backup and not replaced and not links and not extra and i == len(marks):
                        # Only after a stable dead end. Reopen the parent and
                        # rebind the caller's exact second choice before use.
                        if not any(link.mark == backup and link.url != url for link in parent):
                            return None
                        replaced = True
                        path[-1] = backup
                        url = parent_url
                        i -= 1
                        continue
                    return Visit(url, links=tuple(links), extra=tuple(extra), parent=parent, parent_url=parent_url,
                                 replaced=replaced)
                extra.append(chosen.mark)
                parent, parent_url = tuple(links), url
                url = chosen.url
                i += 1
                continue
            matched = [link for link in links if link.mark == expected]
            if len(matched) != 1:
                if replaced:
                    return None
                # An agent may confirm one renamed link to the same target.
                # Never repoint an existing label to a new destination.
                same = [link for link in links if link.mark[:64] == marks[i][:64]]
                if len(same) == 1 and not any(link.mark[64:] == marks[i][64:] for link in links):
                    return Visit(url, links=tuple(same), changed=i)
                return Visit(url, mismatch=True) if cap else None
            parent, parent_url = tuple(links), url
            url = matched[0].url
            i += 1
        return None

    return local.walk(inspect) if local else _browse(route.start, allow_local, inspect)


def _styled_lookup_visit(
    browser,
    web: Web,
    url: str,
    *,
    allow_local: bool,
    urls: frozenset[str] | LookupScope,
    seen: set[str],
    expected: str | None,
    collect_links: bool,
    schema_hint_pair: tuple[str, str] | None = None,
    verify_mark: str | None = None,
    screen_query: tuple[str, str, str] | None = None,
) -> tuple[_Document, list[Link], bool, dict[str, str], tuple[str, ...] | None, HtmlScreenResult | None] | None:
    """Render one lookup-navigation page with faithful external stylesheet loading.

    For public HTTPS pages, routes document, stylesheet, and same-origin font fetches
    through connection-bound ``fetch_public_only()`` (``_PublicOnly``) so Chromium never
    opens direct public sockets or bypasses public-address/redirect enforcement.
    Fails closed if the document fails, redirects, is personalized/volatile, or if ANY
    requested stylesheet fails to return HTTP 200 text/css and finish transfer.
    """
    web._allowed(url)
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    is_local = allow_local and host in {"127.0.0.1", "localhost"}
    if not is_local and (parts.scheme != "https" or parts.port not in (None, 443)):
        return None
    origin = parts[:2]

    context = browser.new_context(
        viewport={"width": 1280, "height": 900},
        java_script_enabled=False,
        service_workers="block",
        accept_downloads=False,
    )
    ss_req_ids: set[int] = set()
    ss_loaded_req_by_root: dict[int, int] = {}
    ss_finished_req_ids: set[int] = set()
    ss_failed_ids: set[int] = set()
    doc_redirected = False

    def root_req_id(req) -> int:
        cur = req
        while getattr(cur, "redirected_from", None) is not None:
            cur = cur.redirected_from
        return id(cur)

    def stylesheet_transfer_complete() -> bool:
        if ss_failed_ids:
            return False
        for rid in ss_req_ids:
            final_req_id = ss_loaded_req_by_root.get(rid)
            if final_req_id is None or final_req_id not in ss_finished_req_ids:
                return False
        return True

    try:
        def route_handler(route):
            nonlocal doc_redirected
            req = route.request
            rurl = req.url
            rparts = urlsplit(rurl)
            if req.method != "GET":
                return route.abort()
            if req.resource_type == "document":
                if rurl != url:
                    return route.abort()
                if is_local:
                    return route.continue_()
                try:
                    status, hdrs, body, final_u, redir = fetch_public_only(
                        rurl, allow_redirects=False, max_bytes=2_000_000, timeout_s=web._left(10),
                        accept="text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
                    )
                    if redir or final_u != url or status != 200:
                        doc_redirected = True
                        return route.abort()
                    return route.fulfill(status=status, headers=hdrs, body=body)
                except Exception:
                    return route.abort()
            if req.resource_type == "stylesheet":
                rid = root_req_id(req)
                ss_req_ids.add(rid)
                rhost = (rparts.hostname or "").lower()
                if rparts.scheme in ("http", "https") and rhost:
                    if is_local:
                        if rparts[:2] == origin:
                            return route.continue_()
                    elif rparts.scheme == "https" and rparts.port in (None, 443):
                        try:
                            status, hdrs, body, _final_u, _redir = fetch_public_only(
                                rurl, allow_redirects=True, max_redirects=3,
                                max_bytes=2_000_000, timeout_s=web._left(8),
                                accept="text/css,*/*;q=0.1",
                            )
                            rmime = hdrs.get("content-type", "").split(";")[0].strip().lower()
                            if status == 200 and rmime == "text/css":
                                return route.fulfill(status=status, headers=hdrs, body=body)
                        except Exception:
                            pass
                ss_failed_ids.add(rid)
                return route.abort()
            return route.abort()

        context.route("**/*", route_handler)
        context.route_web_socket("**/*", lambda ws: ws.close())
        tab = context.new_page()

        def on_response(resp):
            req = resp.request
            if req.resource_type == "stylesheet":
                rid = root_req_id(req)
                ss_req_ids.add(rid)
                rmime = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                if resp.status == 200 and rmime == "text/css":
                    ss_loaded_req_by_root[rid] = id(req)
                elif resp.status >= 400 or (200 <= resp.status < 300 and rmime != "text/css"):
                    ss_failed_ids.add(rid)

        def on_finished(req):
            if req.resource_type == "stylesheet":
                ss_finished_req_ids.add(id(req))

        def on_failed(req):
            if req.resource_type == "stylesheet":
                rid = root_req_id(req)
                ss_req_ids.add(rid)
                ss_failed_ids.add(rid)

        tab.on("response", on_response)
        tab.on("requestfinished", on_finished)
        tab.on("requestfailed", on_failed)

        response = tab.goto(url, wait_until="load", timeout=web._left(12) * 1000)
        if response is None or doc_redirected:
            return None
        mime = response.headers.get("content-type", "").split(";")[0].strip().lower()
        try:
            body = response.body()
        except Exception:
            return None
        if (response.status != 200 or response.request.redirected_from is not None
                or "refresh" in response.headers or response.url != url or tab.url != url
                or mime != "text/html" or not body or len(body) > 2_000_000):
            return None
        # Bounded wait (up to 500ms) for Playwright's requestfinished queue to drain
        # already-200 stylesheet transfers without relaxing failure checks.
        for _ in range(10):
            if ss_failed_ids or stylesheet_transfer_complete():
                break
            tab.wait_for_timeout(50)
        if not stylesheet_transfer_complete():
            return None
        doc = _snapshot(tab, url, use_live_personalization=True)
        if doc is None or doc.password:
            return None
        links: list[Link] = []
        link_headings: dict[str, str] = {}
        if collect_links and not doc.too_many:
            links = _links(
                tab, doc, urls, seen, expected, allow_same_url=True,
                batch_discovery=(expected is None), verify_mark=verify_mark,
            )
            if links:
                link_headings = tab.evaluate("""() => {
                    const out = {};
                    for (const a of document.querySelectorAll('a[href]:not([download])')) {
                        const href = a.href;
                        if (!href) continue;
                        const box = a.getBoundingClientRect();
                        if (box.width <= 0 || box.height <= 0 ||
                            !a.checkVisibility({opacityProperty: true, visibilityProperty: true})) continue;
                        const container = a.closest('nav, section, aside, article, main');
                        let heading = '';
                        if (container) {
                            const aria = container.getAttribute('aria-label') || '';
                            const h = container.querySelector('h1, h2, h3, h4');
                            heading = (aria || (h ? h.innerText : '') || '').replace(/\\s+/g, ' ').trim().slice(0, 80);
                        }
                        if (heading) {
                            if (!out[href]) {
                                out[href] = heading;
                            } else if (!out[href].includes(heading) && out[href].length < 160) {
                                out[href] = (out[href] + ' ' + heading).slice(0, 160);
                            }
                        }
                    }
                    return out;
                }""") or {}
        schema_hint = False
        if doc.has_table and schema_hint_pair is not None:
            want_k, want_f = schema_hint_pair[0].casefold(), schema_hint_pair[1].casefold()
            schema_hint = bool(tab.evaluate("""([wk, wf]) => {
                const sq = s => String(s || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                for (const t of document.querySelectorAll('table')) {
                    const rows = [...t.querySelectorAll('tr')].filter(r => r.closest('table') === t).slice(0, 5);
                    const lbls = new Set();
                    for (const r of rows) {
                        for (const c of r.children) {
                            if (c.tagName === 'TH' || c.tagName === 'TD') {
                                const v = sq(c.innerText);
                                if (v) lbls.add(v);
                            }
                        }
                    }
                    if (lbls.has(wk) && lbls.has(wf)) return true;
                }
                return false;
            }""", [want_k, want_f]))
        resp_hdrs = {k.lower(): v for k, v in response.headers.items()}
        screen_res: HtmlScreenResult | None = None
        if screen_query is not None:
            sq_field, sq_key, sq_value = screen_query
            screen_res = classify_screened_html(
                url,
                status=200,
                headers=resp_hdrs,
                body=body,
                redirected=False,
                scope=urls,
                known_urls=seen,
                field=sq_field,
                key=sq_key,
                value=sq_value,
            )
            same_origin_scripts = screen_res.same_origin_scripts if screen_res.ok else None
        else:
            same_origin_scripts = extract_same_origin_scripts(url, body, resp_hdrs.get("content-type") or "")
        return doc, links, schema_hint, link_headings, same_origin_scripts, screen_res
    finally:
        try:
            context.close()
        except Exception:
            pass


_RANK_STOP_WORDS = frozenset({
    "the", "for", "and", "with", "from", "what", "where", "that", "this",
    "are", "was", "has", "have", "page", "site", "info", "more", "view", "see",
})
_INFORMATIVE_NAV_TOKENS = frozenset({
    "doc", "docs", "documentation", "reference", "catalog", "catalogue",
    "price", "pricing", "plan", "plans", "limit", "limits", "rate", "rates",
    "release", "releases", "guide", "manual", "spec", "specs", "specification",
    "type", "types", "list", "index", "overview", "status", "table", "tables",
    "feature", "features", "model", "models", "product", "products", "service",
    "services", "directive", "directives", "filter", "filters", "option",
    "options", "parameter", "parameters", "config", "configuration", "syntax",
    "operator", "operators", "command", "commands", "extractor", "extractors",
    "version", "versions", "matrix", "tier", "tiers", "quota", "quotas",
})
_GENERIC_PENALTY_TOKENS = frozenset({
    "about", "blog", "news", "contact", "career", "careers", "job", "jobs",
    "privacy", "term", "terms", "legal", "press", "company", "team", "community",
    "event", "events", "home", "back", "changelog", "sponsor", "sponsors",
})


def _stem_token(tok: str) -> str:
    if len(tok) >= 5 and tok.endswith("ies"):
        return tok[:-3] + "y"
    if len(tok) >= 5 and tok.endswith("es") and not tok.endswith(("ees", "ies")):
        return tok[:-2]
    if len(tok) >= 4 and tok.endswith("s") and not tok.endswith("ss"):
        return tok[:-1]
    return tok


def _tokenize_rank(text: str) -> set[str]:
    raw = re.findall(r"[a-z0-9]+", (text or "").casefold())
    out: set[str] = set()
    for w in raw:
        if len(w) < 3 or w in _RANK_STOP_WORDS:
            continue
        out.add(w)
        out.add(_stem_token(w))
    return out


_HISTORICAL_PATH_RE = re.compile(
    r"(?:^|(?<=/))(?:archives?|legacy|deprecated|historical|old|v\d+(?:\.\d+)+)(?=/|$|\.)",
    re.I,
)
_HISTORICAL_LABEL_TOKENS = frozenset({"archive", "archives", "legacy", "deprecated", "historical"})
_CHARSET_RE = re.compile(r"charset\s*=\s*[\"']?([a-zA-Z0-9._-]+)", re.I)
_META_CHARSET_RE = re.compile(rb"<meta[^>]+charset\s*=\s*[\"']?([a-zA-Z0-9._-]+)", re.I)
_INLINE_TABLE_JS_RE = re.compile(
    r"(?:<table\b|<tr\b|<td\b|<th\b|"
    r"createElement\s*\(\s*['\"](?:table|tr|td|th|thead|tbody)['\"]|"
    r"insertRow\s*\(|insertCell\s*\(|"
    r"role\s*=\s*['\"](?:table|grid|treegrid)['\"])",
    re.I,
)
_DOM_INJECT_JS_RE = re.compile(
    r"\b(?:innerHTML|outerHTML|insertAdjacentHTML|appendChild|replaceChildren|document\.write)\b",
    re.I,
)
_PAREN_UNIT_RE = re.compile(r"\s*\([^)]{1,40}\)\s*")


_TAG_ATTRS_PAT = r"""(?:[^>"']|"[^"]*"|'[^']*')*"""
_META_TAG_RE = re.compile(rf"<meta\b({_TAG_ATTRS_PAT})>", re.I | re.S)
_TABLE_PRESENT_RE = re.compile(
    r"<table\b|(?<=[\s/])role\s*=\s*(?:\"|\')?(?:table|grid|treegrid)\b",
    re.I,
)
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_BASE_TAG_RE = re.compile(rf"<base\b({_TAG_ATTRS_PAT})>", re.I | re.S)
_COMMENT_OR_SCRIPT_RE = re.compile(
    rf"<!--.*?-->|<script\b({_TAG_ATTRS_PAT})>(.*?)</script\s*>",
    re.I | re.S,
)
_HTML_ATTR_TOKEN_RE = re.compile(
    r"""([^\s"'<>/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?""",
    re.S,
)
_EXEC_JS_TYPES = frozenset({
    "", "module",
    "text/javascript", "application/javascript",
    "text/ecmascript", "application/ecmascript",
    "application/x-javascript", "text/x-javascript",
    "text/x-ecmascript", "text/jscript", "text/livescript",
})
_ALLOWED_JS_RESPONSE_MIMES = frozenset({
    "application/javascript",
    "text/javascript",
    "application/ecmascript",
    "text/ecmascript",
    "application/x-javascript",
    "text/x-javascript",
    "text/x-ecmascript",
})
_ANCHOR_TAG_RE = re.compile(
    rf"<!--.*?-->|<a\b({_TAG_ATTRS_PAT})>([^<]*(?:<(?!/?a\b)[^<]*)*)",
    re.I | re.S,
)
_BLOCK_TAG_SUB_RE = re.compile(
    r"</?(?:br|div|p|li|tr|td|th|h[1-6]|section|article|header|footer|nav|aside)\b[^>]*>",
    re.I,
)
_STRIP_NONVIS_RE = re.compile(r"<(?:script|style|head|noscript|template)\b[^>]*>.*?</(?:script|style|head|noscript|template)>", re.I | re.S)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_BLOCK_BREAK_TAGS = frozenset({"br", "div", "p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr"})
_NON_RENDERED_CELL_TAGS = frozenset({"script", "style", "template", "noscript"})


@dataclass(frozen=True)
class LinkRank:
    """Split deterministic link ranking components: ordering only, never pruning or uniqueness."""

    affinity: float
    nav_priority: float
    historical_penalty: int
    schema_affinity: float = 0.0
    value_affinity: float = 0.0

    def sort_key(self, depth: int, dom_index: int) -> tuple[int, int, float, float, int]:
        return (depth, self.historical_penalty, -self.affinity, -self.nav_priority, dom_index)


def rank_lookup_link(
    link: Link,
    *,
    field: str,
    key: str,
    value: str = "",
    heading: str = "",
) -> LinkRank:
    """Compute independent query-affinity, generic nav priority, and historical-path penalty."""
    field_toks = _tokenize_rank(field)
    key_toks = _tokenize_rank(key)
    raw_value_toks = _tokenize_rank(value)
    # Exclude tokens that are simply substrings of the site's own hostname (e.g. `cue` on `cuelang.org`)
    # so entity extensions/brand words do not falsely give value affinity to every page on the site.
    host_stem = (urlsplit(link.url).hostname or "").casefold().rsplit(".", 1)[0]
    value_toks = {t for t in raw_value_toks if not (host_stem and len(t) >= 3 and t in host_stem)}
    query_toks = field_toks | key_toks | raw_value_toks

    label_toks = _tokenize_rank(link.label)
    path = urlsplit(link.url).path or ""
    path_toks = _tokenize_rank(path)
    heading_toks = _tokenize_rank(heading)

    schema_affinity = 0.0
    schema_affinity += 4.0 * len(label_toks & field_toks) + 3.0 * len(path_toks & field_toks) + 1.5 * len(heading_toks & field_toks)
    schema_affinity += 3.0 * len(label_toks & key_toks) + 2.0 * len(path_toks & key_toks) + 1.0 * len(heading_toks & key_toks)
    value_affinity = 1.0 * len(label_toks & value_toks) + 0.5 * len(path_toks & value_toks)
    affinity = schema_affinity + value_affinity

    info_hits = len((label_toks | path_toks) & _INFORMATIVE_NAV_TOKENS)
    nav_priority = min(2.0, 1.0 * info_hits)
    if (label_toks & _GENERIC_PENALTY_TOKENS) and not (label_toks & query_toks):
        nav_priority -= 2.0

    # Demote archive, legacy, and versioned paths unless the query explicitly requests them.
    hist_hits: set[str] = set()
    for m in _HISTORICAL_PATH_RE.finditer(path):
        hist_hits |= _tokenize_rank(m.group(0))
    hist_hits |= (label_toks & _HISTORICAL_LABEL_TOKENS)
    has_hist = bool(_HISTORICAL_PATH_RE.search(path) or (label_toks & _HISTORICAL_LABEL_TOKENS))
    query_raw_low = f"{field} {key} {value}".casefold()
    explicit_hist = bool(hist_hits & query_toks) or any(
        m.group(0).strip("/.").casefold() in query_raw_low for m in _HISTORICAL_PATH_RE.finditer(path)
    )
    historical_penalty = 1 if (has_hist and not explicit_hist) else 0

    return LinkRank(
        affinity=round(affinity, 3),
        nav_priority=round(nav_priority, 3),
        historical_penalty=historical_penalty,
        schema_affinity=round(schema_affinity, 3),
        value_affinity=round(value_affinity, 3),
    )


def score_lookup_link(
    link: Link,
    *,
    field: str,
    key: str,
    value: str = "",
    heading: str = "",
) -> float:
    """Deterministic, zero-model ranking score for autonomous lookup link exploration.

    Ranking determines inspection order only — never what to believe or persist.
    """
    r = rank_lookup_link(link, field=field, key=key, value=value, heading=heading)
    return round(r.affinity + r.nav_priority, 3)


@dataclass(frozen=True)
class HtmlScreenResult:
    """Result of fast public-only static HTML screening for one in-scope URL.

    Never certifies answers or authorizes fetching child edges directly; only schedules
    full Chromium verification (`native_lookup`) and styled parent hub rendering.
    """

    url: str
    ok: bool
    unresolved_reason: str | None = None
    has_table: bool = False
    table_candidate: bool = False
    schema_hint: bool = False
    possible_dynamic_table: bool = False
    has_novel_children: bool = False
    has_relevant_novel_child: bool = False
    child_url_count: int = 0
    same_origin_scripts: tuple[str, ...] = ()


@dataclass(frozen=True)
class ScriptScreenResult:
    """Request-local classification of one shared same-origin executable script."""

    url: str
    ok: bool
    triggers_dynamic: bool = False
    unresolved_reason: str | None = None


def _norm_hdr(text: str) -> str:
    return " ".join((text or "").split()).casefold()


def _hdr_matches_target(cell_norm: str, target_norm: str, target_toks: set[str]) -> bool:
    if not cell_norm or not target_norm:
        return False
    if cell_norm == target_norm:
        return True
    stripped = " ".join(_PAREN_UNIT_RE.sub(" ", cell_norm).split())
    if stripped == target_norm:
        return True
    if target_norm in cell_norm or (stripped and target_norm in stripped):
        return True
    if target_toks:
        cell_toks = _tokenize_rank(cell_norm)
        if target_toks.issubset(cell_toks):
            return True
    return False


_VOID_HTML_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})


class _ScreenHTMLParser(HTMLParser):
    """Single-pass stdlib HTML screener for tables, scripts, meta-refresh, and static anchors."""

    def __init__(self, base_url: str, scope: frozenset[str] | LookupScope, known_urls: set[str]):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.scope = scope
        self.known_urls = known_urls
        self.meta_refresh = False
        self.script_count = 0
        self.inline_scripts: list[str] = []
        self.visible_text_len = 0
        self.novel_children: set[str] = set()
        self.tables: list[dict] = []  # {"header_cells": list[str], "row_count": int}

        self._in_script = False
        self._script_is_inline = False
        self._script_buf: list[str] = []
        self._in_style_or_head = 0
        self._in_body = False
        self._table_stack: list[dict] = []
        self._in_thead_depth = 0
        self._row_depth = 0
        self._row_cells: list[str] = []
        self._cell_depth = 0
        self._cell_buf: list[str] = []
        self._tag_depth = 0

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t == "meta" and attr_map.get("http-equiv", "").strip().lower() == "refresh":
            self.meta_refresh = True
        elif t == "a":
            href = attr_map.get("href", "").strip()
            if href and not href.startswith(("#", "javascript:", "mailto:", "tel:")):
                abs_u = urldefrag(urljoin(self.base_url, href))[0]
                if abs_u != self.base_url and abs_u not in self.known_urls and _url_in_scope(abs_u, self.scope):
                    self.novel_children.add(abs_u)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in _VOID_HTML_TAGS:
            self.handle_startendtag(tag, attrs)
            return
        self._tag_depth += 1
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        role = attr_map.get("role", "").strip().lower()

        if t == "body":
            self._in_body = True
        elif t in ("style", "head", "noscript", "template"):
            self._in_style_or_head += 1

        if t == "meta":
            if attr_map.get("http-equiv", "").strip().lower() == "refresh":
                self.meta_refresh = True
            return

        if t == "script":
            self.script_count += 1
            self._in_script = True
            stype = attr_map.get("type", "").strip().lower()
            is_data_script = stype in ("application/ld+json", "application/json", "importmap")
            self._script_is_inline = (not attr_map.get("src")) and (not is_data_script)
            self._script_buf = []
            return

        if t == "a":
            href = attr_map.get("href", "").strip()
            if href and not href.startswith(("#", "javascript:", "mailto:", "tel:")):
                abs_u = urldefrag(urljoin(self.base_url, href))[0]
                if abs_u != self.base_url and abs_u not in self.known_urls and _url_in_scope(abs_u, self.scope):
                    self.novel_children.add(abs_u)

        if t == "table" or role in ("table", "grid", "treegrid"):
            tbl = {"header_cells": [], "row_count": 0, "depth": self._tag_depth, "nonempty_rows": 0}
            self.tables.append(tbl)
            self._table_stack.append(tbl)
            return

        if self._table_stack:
            if t == "thead":
                self._in_thead_depth += 1
            elif (t == "tr" or role == "row") and self._row_depth == 0:
                self._row_depth = self._tag_depth
                self._row_cells = []
            elif (t in ("th", "td") or role in ("columnheader", "rowheader", "cell", "gridcell")) and self._row_depth > 0 and self._cell_depth == 0:
                self._cell_depth = self._tag_depth
                self._cell_buf = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "script" and self._in_script:
            if self._script_is_inline and self._script_buf:
                self.inline_scripts.append("".join(self._script_buf))
            self._in_script = False
            self._script_buf = []
        elif t in ("style", "head", "noscript", "template") and self._in_style_or_head > 0:
            self._in_style_or_head -= 1
        elif t == "body":
            self._in_body = False

        if self._table_stack:
            if self._cell_depth > 0 and (t in ("th", "td") or self._tag_depth <= self._cell_depth):
                self._row_cells.append(_norm_hdr("".join(self._cell_buf)))
                self._cell_depth = 0
                self._cell_buf = []
            if self._row_depth > 0 and (t == "tr" or self._tag_depth <= self._row_depth):
                tbl = self._table_stack[-1]
                tbl["row_count"] += 1
                nonempty = [c for c in self._row_cells if c]
                if nonempty:
                    if self._in_thead_depth > 0 or tbl["nonempty_rows"] < 5:
                        tbl["header_cells"].extend(nonempty)
                    tbl["nonempty_rows"] += 1
                self._row_depth = 0
                self._row_cells = []
            if t == "thead" and self._in_thead_depth > 0:
                self._in_thead_depth -= 1
            if t == "table" or self._tag_depth <= self._table_stack[-1]["depth"]:
                self._table_stack.pop()
                self._row_depth = 0
                self._cell_depth = 0
        self._tag_depth = max(0, self._tag_depth - 1)

    def handle_data(self, data: str) -> None:
        if not data:
            return
        if self._in_script:
            if self._script_is_inline:
                self._script_buf.append(data)
            return
        if self._cell_depth > 0:
            self._cell_buf.append(data)
        if self._in_body and self._in_style_or_head == 0:
            s = data.strip()
            if s:
                self.visible_text_len += len(s) + 1


def _normalized_origin(url: str) -> tuple[str, str, int] | None:
    """Return normalized ``(scheme, lower_host, effective_port)`` for HTTP(S) URLs."""
    sp = urlsplit(url)
    scheme = (sp.scheme or "").lower()
    if scheme not in ("http", "https"):
        return None
    host = (sp.hostname or "").lower()
    if not host:
        return None
    try:
        port = sp.port
    except ValueError:
        return None
    if port is None:
        port = 443 if scheme == "https" else 80
    return (scheme, host, port)


def _parse_html_attrs(attr_str: str) -> dict[str, str]:
    """Parse HTML tag attributes into a lowercased dict (first occurrence wins; never confuses data-*)."""
    attrs: dict[str, str] = {}
    for m in _HTML_ATTR_TOKEN_RE.finditer(attr_str or ""):
        name = m.group(1).lower()
        if name in attrs:
            continue
        val = (
            m.group(2) if m.group(2) is not None
            else (m.group(3) if m.group(3) is not None else (m.group(4) if m.group(4) is not None else ""))
        )
        attrs[name] = html.unescape(val)
    return attrs


def _has_meta_refresh(html_text: str) -> bool:
    if "<meta" not in html_text.lower():
        return False
    cleaned = _HTML_COMMENT_RE.sub("", html_text)
    for m in _META_TAG_RE.finditer(cleaned):
        attrs = _parse_html_attrs(m.group(1))
        if (attrs.get("http-equiv") or "").strip().lower() == "refresh":
            return True
    return False


def _decode_html_strict(body: bytes, content_type: str) -> str | None:
    """Decode HTML bytes strictly without silent corruption; fail closed if declared charset fails."""
    m = _CHARSET_RE.search(content_type or "")
    if m:
        declared = m.group(1).strip()
        try:
            return body.decode(declared, errors="strict")
        except (UnicodeDecodeError, LookupError):
            return None
    if body.startswith(b"\xef\xbb\xbf"):
        try:
            return body.decode("utf-8-sig", errors="strict")
        except UnicodeDecodeError:
            return None
    m_meta = _META_CHARSET_RE.search(body[:4096])
    if m_meta:
        try:
            meta_enc = m_meta.group(1).decode("ascii").strip()
            return body.decode(meta_enc, errors="strict")
        except (UnicodeDecodeError, LookupError):
            return None
    try:
        return body.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return None


def _decode_script_strict(body: bytes, content_type: str) -> str | None:
    """Decode JavaScript bytes strictly; fail closed if a declared charset is invalid or fails."""
    m = _CHARSET_RE.search(content_type or "")
    if m:
        declared = m.group(1).strip()
        try:
            return body.decode(declared, errors="strict")
        except (UnicodeDecodeError, LookupError):
            return None
    if body.startswith(b"\xef\xbb\xbf"):
        try:
            return body.decode("utf-8-sig", errors="strict")
        except UnicodeDecodeError:
            return None
    try:
        return body.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return None


def _effective_base_url(doc_url: str, html_text: str) -> str:
    """Resolve the document's effective base URL from the first non-commented <base href>."""
    if "<base" not in html_text.lower():
        return doc_url
    cleaned = _HTML_COMMENT_RE.sub("", html_text)
    for m in _BASE_TAG_RE.finditer(cleaned):
        attrs = _parse_html_attrs(m.group(1))
        raw_href = (attrs.get("href") or "").strip()
        if not raw_href:
            continue
        resolved = urljoin(doc_url, raw_href)
        if _normalized_origin(resolved) is not None:
            return resolved
        return doc_url
    return doc_url


def _is_executable_script_attrs(attrs: dict[str, str]) -> bool:
    if "type" not in attrs:
        return True
    raw_t = (attrs.get("type") or "").split(";", 1)[0].strip().lower()
    return raw_t in _EXEC_JS_TYPES or raw_t.startswith("text/javascript")


def _extract_scripts_from_text(
    doc_url: str, html_text: str,
) -> tuple[tuple[str, ...], list[str], bool, int]:
    """Return ``(same_origin_scripts, inline_scripts, has_non_http_exec_src, exec_script_count)``.

    Resolves external ``<script src>`` URLs against the effective ``<base href>``,
    preserving query strings and stripping fragments, using normalized origins and real attributes.
    """
    base_url = _effective_base_url(doc_url, html_text)
    doc_origin = _normalized_origin(doc_url)
    same_origin: list[str] = []
    seen_scripts: set[str] = set()
    inline_scripts: list[str] = []
    has_non_http_exec_src = False
    exec_script_count = 0

    for sm in _COMMENT_OR_SCRIPT_RE.finditer(html_text):
        attrs_s = sm.group(1)
        if attrs_s is None:
            continue
        attrs = _parse_html_attrs(attrs_s)
        if not _is_executable_script_attrs(attrs):
            continue
        exec_script_count += 1
        if "src" in attrs:
            raw_src = (attrs.get("src") or "").strip()
            if not raw_src:
                continue
            if raw_src.lower().startswith(("data:", "blob:", "javascript:")):
                has_non_http_exec_src = True
                continue
            abs_u = urldefrag(urljoin(base_url, raw_src))[0]
            if doc_origin is not None and _normalized_origin(abs_u) == doc_origin:
                if abs_u not in seen_scripts:
                    seen_scripts.add(abs_u)
                    same_origin.append(abs_u)
        else:
            body_s = sm.group(2) or ""
            if body_s.strip():
                inline_scripts.append(body_s)

    return tuple(same_origin), inline_scripts, has_non_http_exec_src, exec_script_count


def extract_same_origin_scripts(doc_url: str, body: bytes, content_type: str) -> tuple[str, ...] | None:
    """Extract deduplicated same-origin executable script URLs from a raw HTML document body."""
    text = _decode_html_strict(body, content_type)
    if text is None:
        return None
    same_origin, _inline, _non_http, _cnt = _extract_scripts_from_text(doc_url, text)
    return same_origin


def _script_has_query_literal(
    js_text: str, *, field_norm: str, key_norm: str, val_norm: str,
) -> bool:
    jl = js_text.casefold()
    for term in (field_norm, key_norm, val_norm):
        if not term:
            continue
        if len(term) >= 3:
            if term in jl:
                return True
        elif re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", jl):
            return True
    return False


def _cell_inline_text(el) -> str:
    """Extract cell text preserving inline boundaries while ignoring non-rendered comments/PIs."""
    parts: list[str] = []

    def _walk(node) -> None:
        raw_tag = getattr(node, "tag", None)
        if not isinstance(raw_tag, str):
            # Comment, ProcessingInstruction, or Entity node: skip its body (caller preserves ch.tail).
            return
        tag = raw_tag.lower()
        if tag in _NON_RENDERED_CELL_TAGS:
            return
        is_blk = tag in _BLOCK_BREAK_TAGS
        if is_blk and parts:
            parts.append(" ")
        if node.text:
            parts.append(node.text)
        for ch in node:
            _walk(ch)
            if ch.tail:
                parts.append(ch.tail)
        if is_blk and parts:
            parts.append(" ")

    _walk(el)
    return "".join(parts)


def _extract_tables_header_bands(text: str) -> list[list[str]] | None:
    """Extract normalized header-band cell texts for every <table>/ARIA table using C libxml2 (lxml) with fallback."""
    try:
        import lxml.html as _lxml_html  # noqa: PLC0415

        doc = _lxml_html.fromstring(text)
        tables_out: list[list[str]] = []
        tbl_xpath = (
            "self::table | self::*[@role='table' or @role='grid' or @role='treegrid']"
            " | .//table | .//*[@role='table' or @role='grid' or @role='treegrid']"
        )
        for tbl in doc.xpath(tbl_xpath):
            hcells: list[str] = []
            # All <thead> rows
            thead_rows = tbl.xpath(".//thead//tr")
            thead_set = set(thead_rows)
            for tr in thead_rows:
                for c in tr.xpath("./th | ./td | .//*[@role='columnheader' or @role='rowheader' or @role='cell' or @role='gridcell']"):
                    v = _norm_hdr(_cell_inline_text(c))
                    if v:
                        hcells.append(v)
            # Plus first 5 nonempty rows (th and td, or ARIA row/cells)
            nonempty_seen = 0
            for tr in tbl.xpath(".//tr | .//*[@role='row']"):
                if tr in thead_set:
                    continue
                row_vals = [
                    _norm_hdr(_cell_inline_text(c))
                    for c in tr.xpath("./th | ./td | .//*[@role='columnheader' or @role='rowheader' or @role='cell' or @role='gridcell']")
                ]
                row_vals = [v for v in row_vals if v]
                if row_vals:
                    hcells.extend(row_vals)
                    nonempty_seen += 1
                    if nonempty_seen >= 5:
                        break
            tables_out.append(hcells)
        return tables_out
    except Exception:
        return None


def classify_screened_html(
    url: str,
    *,
    status: int,
    headers: dict[str, str],
    body: bytes,
    redirected: bool,
    scope: frozenset[str] | LookupScope,
    known_urls: set[str],
    field: str,
    key: str,
    value: str = "",
) -> HtmlScreenResult:
    """Classify one fetched public HTML document for table candidacy, scripts, and child-nav potential."""
    if redirected or status != 200:
        return HtmlScreenResult(url=url, ok=False, unresolved_reason=f"http_{status}_or_redirect")
    if "refresh" in headers:
        return HtmlScreenResult(url=url, ok=False, unresolved_reason="http_refresh")
    ctype = (headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if ctype not in ("text/html", "application/xhtml+xml"):
        return HtmlScreenResult(url=url, ok=False, unresolved_reason=f"non_html_{ctype or 'missing'}")
    if not body:
        return HtmlScreenResult(url=url, ok=False, unresolved_reason="empty_body")
    text = _decode_html_strict(body, headers.get("content-type") or "")
    if text is None:
        return HtmlScreenResult(url=url, ok=False, unresolved_reason="uncertain_encoding")

    if _has_meta_refresh(text):
        return HtmlScreenResult(url=url, ok=False, unresolved_reason="meta_refresh")

    field_norm = _norm_hdr(field)
    key_norm = _norm_hdr(key)
    val_norm = _norm_hdr(value)
    field_toks = _tokenize_rank(field)
    key_toks = _tokenize_rank(key)

    # 1. Fast table check: C regex pre-check, then libxml2 (lxml.html) or stdlib fallback ONLY when tables exist.
    has_table = False
    table_candidate = False
    schema_hint = False
    if _TABLE_PRESENT_RE.search(text):
        tbands = _extract_tables_header_bands(text)
        if tbands is None:
            parser = _ScreenHTMLParser(url, scope, known_urls)
            try:
                parser.feed(text)
                parser.close()
            except Exception:
                return HtmlScreenResult(url=url, ok=False, unresolved_reason="html_parse_error")
            tbands = [tbl["header_cells"] for tbl in parser.tables]
        has_table = bool(tbands)
        for hcells in tbands:
            if not hcells:
                # Empty or malformed static <table> (e.g. JS-populated mount point): conservatively verify.
                table_candidate = True
                continue
            f_hit = any(_hdr_matches_target(c, field_norm, field_toks) for c in hcells) if field_norm else True
            k_hit = any(_hdr_matches_target(c, key_norm, key_toks) for c in hcells) if key_norm else True
            # When `key` is explicit, native_lookup requires BOTH `field` and `key` in the table's header band.
            if f_hit and k_hit:
                table_candidate = True
                schema_hint = True

    # 2. Script / SPA-shell extraction & inline dynamic classification.
    same_origin_scripts, inline_scripts, has_non_http_exec_src, exec_script_count = _extract_scripts_from_text(url, text)
    possible_dynamic_table = has_non_http_exec_src

    if exec_script_count > 0 and not possible_dynamic_table:
        # Check empty / near-empty SPA shell waiting for JS hydration.
        stripped_text = _HTML_TAG_RE.sub(" ", _STRIP_NONVIS_RE.sub(" ", text))
        vis_len = len(" ".join(stripped_text.split()))
        if vis_len < 200 and not has_table:
            possible_dynamic_table = True
        elif inline_scripts:
            joined_inline = "\n".join(inline_scripts)
            if _INLINE_TABLE_JS_RE.search(joined_inline):
                possible_dynamic_table = True
            elif _DOM_INJECT_JS_RE.search(joined_inline) and _script_has_query_literal(
                joined_inline, field_norm=field_norm, key_norm=key_norm, val_norm=val_norm,
            ):
                possible_dynamic_table = True

    # 3. Novel in-scope child-anchor detection with static child-affinity evidence (never fetch authority).
    #    Continue scanning anchors until finding a relevant novel child or exhausting all anchors.
    base_url = _effective_base_url(url, text)
    has_novel = False
    has_relevant_novel_child = False
    novel_urls: set[str] = set()
    for am in _ANCHOR_TAG_RE.finditer(text):
        attrs_s = am.group(1)
        if attrs_s is None:
            continue
        attrs = _parse_html_attrs(attrs_s)
        href = (attrs.get("href") or "").strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        abs_u = urldefrag(urljoin(base_url, href))[0]
        if abs_u != url and abs_u not in known_urls and _url_in_scope(abs_u, scope):
            has_novel = True
            novel_urls.add(abs_u)
            if not has_relevant_novel_child:
                inner = _HTML_COMMENT_RE.sub("", am.group(2) or "")
                lbl_spaced = " ".join(html.unescape(_HTML_TAG_RE.sub(" ", inner)).split())
                if "<" in inner:
                    lbl_inline = " ".join(html.unescape(_HTML_TAG_RE.sub("", _BLOCK_TAG_SUB_RE.sub(" ", inner))).split())
                    combined_lbl = f"{lbl_spaced} {lbl_inline}" if lbl_inline and lbl_inline != lbl_spaced else lbl_spaced
                else:
                    combined_lbl = lbl_spaced
                r = rank_lookup_link(Link(abs_u, combined_lbl), field=field, key=key, value=value)
                if r.schema_affinity > 0.0 or r.value_affinity > 0.0:
                    has_relevant_novel_child = True
                    break

    return HtmlScreenResult(
        url=url,
        ok=True,
        unresolved_reason=None,
        has_table=has_table,
        table_candidate=table_candidate,
        schema_hint=schema_hint,
        possible_dynamic_table=possible_dynamic_table,
        has_novel_children=has_novel,
        has_relevant_novel_child=has_relevant_novel_child,
        child_url_count=len(novel_urls),
        same_origin_scripts=same_origin_scripts,
    )


def screen_lookup_urls(
    urls: list[str],
    scope: frozenset[str] | LookupScope,
    known_urls: set[str],
    *,
    field: str,
    key: str,
    value: str = "",
    allow_local: bool = False,
    deadline: float,
    byte_budget: ByteBudget,
    max_workers: int = 6,
    max_doc_bytes: int = 2_000_000,
) -> dict[str, HtmlScreenResult]:
    """Screen a bounded batch of in-scope URLs in parallel over strict public-only HTTP."""
    if not urls:
        return {}
    out: dict[str, HtmlScreenResult] = {}
    rem_start = deadline - time.monotonic()
    if rem_start <= 0.05:
        return {u: HtmlScreenResult(url=u, ok=False, unresolved_reason="deadline_exceeded") for u in urls}

    in_scope: list[str] = []
    for u in urls:
        if not _url_in_scope(u, scope):
            out[u] = HtmlScreenResult(url=u, ok=False, unresolved_reason="out_of_scope")
        else:
            in_scope.append(u)
    if not in_scope:
        return out

    fetched = fetch_public_screen_batch(
        in_scope,
        allow_local=allow_local,
        max_bytes=max_doc_bytes,
        deadline=deadline,
        accept="text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
        byte_budget=byte_budget,
        max_concurrency=max_workers,
    )
    for u in in_scope:
        if time.monotonic() >= deadline:
            out[u] = HtmlScreenResult(url=u, ok=False, unresolved_reason="deadline_exceeded")
            continue
        item = fetched.get(u)
        if item is None:
            out[u] = HtmlScreenResult(url=u, ok=False, unresolved_reason="deadline_exceeded")
        elif isinstance(item, Exception):
            msg = str(item)
            if "deadline" in msg.lower():
                out[u] = HtmlScreenResult(url=u, ok=False, unresolved_reason="deadline_exceeded")
            else:
                out[u] = HtmlScreenResult(url=u, ok=False, unresolved_reason=f"fetch_error:{type(item).__name__}")
        else:
            st, hdrs, body, _final_u, redir = item
            out[u] = classify_screened_html(
                u,
                status=st,
                headers=hdrs,
                body=body,
                redirected=redir,
                scope=scope,
                known_urls=known_urls,
                field=field,
                key=key,
                value=value,
            )
    return out


def screen_shared_scripts(
    script_urls: list[str],
    *,
    origin: tuple[str, str, int] | tuple[str, str] | None,
    field: str,
    key: str,
    value: str = "",
    allow_local: bool = False,
    deadline: float,
    byte_budget: ByteBudget,
    max_workers: int = 6,
    max_doc_bytes: int = 2_000_000,
) -> dict[str, ScriptScreenResult]:
    """Fetch and classify deduplicated shared same-origin scripts under the bounded contract.

    Escalates any script with explicit table construction (`_INLINE_TABLE_JS_RE`, without
    requiring query literals) OR DOM injection (`_DOM_INJECT_JS_RE`) with normalized query
    literals (`field`, `key`, `value`). Fails closed (`ok=False`) on any HTTP/redirect/MIME/
    decode/size/budget/deadline error. Never certifies answers.
    """
    if not script_urls:
        return {}
    out: dict[str, ScriptScreenResult] = {}
    if deadline - time.monotonic() <= 0.05:
        return {u: ScriptScreenResult(url=u, ok=False, unresolved_reason="script_deadline_exceeded") for u in script_urls}

    norm_origin: tuple[str, str, int] | None
    if origin is None:
        norm_origin = None
    elif len(origin) == 3:
        norm_origin = (origin[0].lower(), origin[1].lower(), int(origin[2]))
    else:
        norm_origin = _normalized_origin(f"{origin[0]}://{origin[1]}/")

    valid_urls: list[str] = []
    for u in script_urls:
        u_orig = _normalized_origin(u)
        if u_orig is None or norm_origin is None or u_orig != norm_origin:
            out[u] = ScriptScreenResult(url=u, ok=False, unresolved_reason="script_out_of_origin")
            continue
        is_local = allow_local and u_orig[1] in {"127.0.0.1", "localhost"}
        if not is_local and (u_orig[0] != "https" or u_orig[2] != 443):
            out[u] = ScriptScreenResult(url=u, ok=False, unresolved_reason="script_out_of_origin")
        else:
            valid_urls.append(u)
    if not valid_urls:
        return out

    fetched = fetch_public_screen_batch(
        valid_urls,
        allow_local=allow_local,
        max_bytes=max_doc_bytes,
        deadline=deadline,
        accept="application/javascript,text/javascript,*/*;q=0.1",
        byte_budget=byte_budget,
        max_concurrency=max_workers,
    )
    field_norm = _norm_hdr(field)
    key_norm = _norm_hdr(key)
    val_norm = _norm_hdr(value)
    for u in valid_urls:
        if time.monotonic() >= deadline:
            out[u] = ScriptScreenResult(url=u, ok=False, unresolved_reason="script_deadline_exceeded")
            continue
        item = fetched.get(u)
        if item is None:
            out[u] = ScriptScreenResult(url=u, ok=False, unresolved_reason="script_deadline_exceeded")
            continue
        if isinstance(item, Exception):
            msg = str(item)
            if "deadline" in msg.lower():
                out[u] = ScriptScreenResult(url=u, ok=False, unresolved_reason="script_deadline_exceeded")
            else:
                out[u] = ScriptScreenResult(url=u, ok=False, unresolved_reason=f"script_fetch_error:{type(item).__name__}")
            continue
        st, hdrs, body, _final_u, redir = item
        if redir or st != 200:
            out[u] = ScriptScreenResult(url=u, ok=False, unresolved_reason=f"script_http_{st}_or_redirect")
            continue
        ctype = (hdrs.get("content-type") or "").split(";", 1)[0].strip().lower()
        if ctype not in _ALLOWED_JS_RESPONSE_MIMES:
            out[u] = ScriptScreenResult(url=u, ok=False, unresolved_reason=f"script_unexpected_mime:{ctype or 'missing'}")
            continue
        js_text = _decode_script_strict(body, hdrs.get("content-type") or "")
        if js_text is None:
            out[u] = ScriptScreenResult(url=u, ok=False, unresolved_reason="script_uncertain_encoding")
            continue
        triggers = False
        if _INLINE_TABLE_JS_RE.search(js_text):
            triggers = True
        elif _DOM_INJECT_JS_RE.search(js_text) and _script_has_query_literal(
            js_text, field_norm=field_norm, key_norm=key_norm, val_norm=val_norm,
        ):
            triggers = True
        out[u] = ScriptScreenResult(url=u, ok=True, triggers_dynamic=triggers, unresolved_reason=None)
    return out


@dataclass(frozen=True)
class LookupPageProbe:
    """Transient request-local observation of one page during bounded autonomous exploration."""

    url: str
    has_table: bool
    schema_hint: bool
    links: tuple[Link, ...]
    link_headings: dict[str, str]
    same_origin_scripts: tuple[str, ...] | None = ()
    screen: HtmlScreenResult | None = None


def probe_lookup_page(
    url: str,
    scope: frozenset[str] | LookupScope,
    seen: set[str],
    *,
    field: str,
    key: str,
    value: str = "",
    allow_local: bool,
    dynamic: dict[str, DynamicPage] | None = None,
    deadline: float | None = None,
) -> LookupPageProbe | None:
    """Inspect a single in-scope page once (no prefix re-walk) during autonomous lookup exploration."""
    if not _url_in_scope(url, scope) or (dynamic and url in dynamic):
        return None
    local = allow_local and urlsplit(url).hostname in {"127.0.0.1", "localhost"}
    eff_deadline = deadline if deadline is not None else time.monotonic() + 10.0
    if eff_deadline - time.monotonic() <= 0.25:
        return None
    web = Web(url if local else "", read_only=True, deadline=eff_deadline)

    def run_on_browser(browser):
        step_res = _styled_lookup_visit(
            browser, web, url, allow_local=allow_local, urls=scope,
            seen=seen | {url}, expected=None, collect_links=True,
            schema_hint_pair=(key, field),
            screen_query=(field, key, value),
        )
        if step_res is None:
            return None
        doc, links, schema_hint, link_headings, same_origin_scripts, screen_res = step_res
        if doc.too_many:
            return None
        return LookupPageProbe(
            url=url,
            has_table=doc.has_table,
            schema_hint=schema_hint,
            links=tuple(links),
            link_headings=link_headings,
            same_origin_scripts=same_origin_scripts,
            screen=screen_res,
        )

    thread = BrowserThread.shared()
    try:
        future = thread.submit(run_on_browser)
        future.add_done_callback(lambda _: thread.done())
        return future.result(timeout=max(0.5, web._left(10.0)))
    except Exception:
        return None


def walk_lookup_route(
    start: str,
    marks: tuple[str, ...],
    urls: frozenset[str] | LookupScope,
    *,
    allow_local: bool,
    dynamic: dict[str, DynamicPage] | None = None,
    siblings: bool = False,
    verify_destination_links: bool = False,
    collect_all_siblings: bool = False,
    deadline: float | None = None,
) -> LookupVisit | None:
    """Reopen and live-verify every link hop from ``start`` along ``marks`` for a table lookup.

    Each menu page is rendered with faithful external stylesheet loading (failing closed on
    any stylesheet failure) so link visibility and accessibility match the site's actual
    styled presentation. Never stores or jumps to a raw destination URL.
    """
    if len(marks) > 4:
        return None
    local = allow_local and urlsplit(start).hostname in {"127.0.0.1", "localhost"}
    default_dl = time.monotonic() + min(24, 12 + 4 * len(marks))
    eff_deadline = min(deadline, default_dl) if deadline is not None else default_dl
    if eff_deadline - time.monotonic() <= 0.25:
        return None
    web = Web(start if local else "", read_only=True, deadline=eff_deadline)

    def run_on_browser(browser):
        url = start
        seen: set[str] = set()
        parent: tuple[Link, ...] = ()
        parent_url = ""
        hop_siblings: list[tuple[str, tuple[Link, ...], dict[str, str]]] = []
        hop_has_table: list[tuple[str, bool]] = []
        start_same_origin_scripts: tuple[str, ...] | None = None
        for i, expected in enumerate(marks):
            if dynamic and url in dynamic:
                return None
            seen.add(url)
            step_res = _styled_lookup_visit(
                browser, web, url, allow_local=allow_local, urls=urls, seen=seen,
                expected=None if (collect_all_siblings or (siblings and i == len(marks) - 1)) else expected,
                collect_links=True,
                verify_mark=expected,
            )
            if step_res is None:
                return None
            doc, links, _hint, hdgs, step_scripts, _step_screen = step_res
            if i == 0:
                start_same_origin_scripts = step_scripts
            hop_has_table.append((url, doc.has_table))
            if doc.too_many:
                return None
            matched = [link for link in links if link.mark == expected]
            if len(matched) != 1:
                same = [link for link in links if link.mark[:64] == expected[:64]]
                if len(same) == 1 and not any(link.mark[64:] == expected[64:] for link in links):
                    return LookupVisit(url, links=tuple(same), changed=i)
                return LookupVisit(url, mismatch=True)
            if collect_all_siblings:
                others = tuple(link for link in links if link.mark != expected)
                hop_siblings.append((url, others, hdgs))
            parent, parent_url = tuple(links), url
            url = matched[0].url
        if marks and not verify_destination_links:
            if not _url_in_scope(url, urls) or url in seen or volatility(url) == "high" or _blocked_url(url):
                return LookupVisit(url, mismatch=True)
            return LookupVisit(
                url, parent=parent, parent_url=parent_url,
                hop_siblings=tuple(hop_siblings),
                hop_has_table=tuple(hop_has_table),
                start_same_origin_scripts=start_same_origin_scripts,
            )
        if dynamic and url in dynamic:
            return None
        seen.add(url)
        final_res = _styled_lookup_visit(
            browser, web, url, allow_local=allow_local, urls=urls, seen=seen,
            expected=None, collect_links=len(marks) < 4,
        )
        if final_res is None:
            return None
        doc, links, _hint, _hdgs, final_scripts, _final_screen = final_res
        if not marks:
            start_same_origin_scripts = final_scripts
        return LookupVisit(
            url, has_table=doc.has_table, links=tuple(links), parent=parent,
            parent_url=parent_url, hop_siblings=tuple(hop_siblings),
            hop_has_table=tuple(hop_has_table),
            start_same_origin_scripts=start_same_origin_scripts,
        )

    thread = BrowserThread.shared()
    try:
        future = thread.submit(run_on_browser)
        future.add_done_callback(lambda _: thread.done())
        return future.result(timeout=web._left(12))
    except Exception:
        return None
