"""Read-only public journeys. The operator supplies routes, never the MCP client."""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from .capabilities import Capability, opens_documentation as opens_documentation
from .connector import _blocked_control, _blocked_url
from .pageweb import BrowserThread, Web, public_addresses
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


def _snapshot(tab, url: str, *, manual: bool = False) -> _Document | None:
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


def _links(tab, doc: _Document, urls: frozenset[str], seen: set[str], expected: str | None,
           capability: Capability | None = None, *, native_names: bool = False,
           allow_same_url: bool = False) -> list[Link]:
    # The document snapshot only shortlists candidates. Rebind each exact
    # name against the complete accessibility role, including off-catalog links.
    links = []
    dedup: set[tuple[str, str]] = set()
    for url, text in doc.anchors:
        if not isinstance(url, str) or not isinstance(text, str):
            continue
        label = " ".join(text.split())
        if not label or len(label) > 100 or url not in urls or url in seen or (url, label) in dedup:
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
        if native_names:
            matches = [href for href, text in doc.anchors if " ".join(text.split()) == label]
            if matches == [url] or ((capability is not None or allow_same_url) and set(matches) == {url}):
                links.append(link)
            continue
        named = tab.get_by_role("link", name=label, exact=True)
        # Allow repeated visible links (e.g. navbar + sidebar/footer) for typed capabilities
        # and verified lookup navigation ONLY when every visible match is a regular link with
        # the exact same visible text and exact same destination URL (conflicting URLs still fail).
        binding = named.evaluate_all("""(els, {allowSameUrl, wantLabel}) => {
            const visible = els.filter(el => {
                const box = el.getBoundingClientRect();
                return box.width > 0 && box.height > 0 &&
                    el.checkVisibility({opacityProperty: true, visibilityProperty: true});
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
    urls: frozenset[str],
    seen: set[str],
    expected: str | None,
    collect_links: bool,
) -> tuple[_Document, list[Link]] | None:
    """Render one lookup-navigation page with faithful external stylesheet loading.

    Fails closed if the document fails, redirects, is personalized/volatile, or if ANY
    requested stylesheet fails to return HTTP 200 text/css and finish transfer.
    """
    web._allowed(url)
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    is_local = allow_local and host in {"127.0.0.1", "localhost"}
    if not is_local and parts.scheme != "https":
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
            req = route.request
            rurl = req.url
            rparts = urlsplit(rurl)
            if req.method != "GET":
                return route.abort()
            if req.resource_type == "document":
                if rurl == url:
                    return route.continue_()
                return route.abort()
            if req.resource_type == "stylesheet":
                rid = root_req_id(req)
                ss_req_ids.add(rid)
                rhost = (rparts.hostname or "").lower()
                if rparts.scheme in ("http", "https") and rhost:
                    if is_local and rparts[:2] == origin:
                        return route.continue_()
                    try:
                        if rparts.scheme == "https":
                            public_addresses(rhost)
                            return route.continue_()
                    except Exception:
                        pass
                ss_failed_ids.add(rid)
                return route.abort()
            if req.resource_type == "font" and rparts[:2] == origin:
                return route.continue_()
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
        if response is None:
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
        doc = _snapshot(tab, url)
        if doc is None or doc.password:
            return None
        links: list[Link] = []
        if collect_links and not doc.too_many:
            links = _links(tab, doc, urls, seen, expected, allow_same_url=True)
        return doc, links
    finally:
        try:
            context.close()
        except Exception:
            pass


def walk_lookup_route(
    start: str,
    marks: tuple[str, ...],
    urls: frozenset[str],
    *,
    allow_local: bool,
    dynamic: dict[str, DynamicPage] | None = None,
    siblings: bool = False,
    verify_destination_links: bool = False,
) -> LookupVisit | None:
    """Reopen and live-verify every link hop from ``start`` along ``marks`` for a table lookup.

    Each menu page is rendered with faithful external stylesheet loading (failing closed on
    any stylesheet failure) so link visibility and accessibility match the site's actual
    styled presentation. Never stores or jumps to a raw destination URL.
    """
    if len(marks) > 4:
        return None
    local = allow_local and urlsplit(start).hostname in {"127.0.0.1", "localhost"}
    web = Web(start if local else "", read_only=True, deadline=time.monotonic() + min(24, 12 + 4 * len(marks)))

    def run_on_browser(browser):
        url = start
        seen: set[str] = set()
        parent: tuple[Link, ...] = ()
        parent_url = ""
        for i, expected in enumerate(marks):
            if dynamic and url in dynamic:
                return None
            seen.add(url)
            step_res = _styled_lookup_visit(
                browser, web, url, allow_local=allow_local, urls=urls, seen=seen,
                expected=None if siblings and i == len(marks) - 1 else expected,
                collect_links=True,
            )
            if step_res is None:
                return None
            doc, links = step_res
            if doc.too_many:
                return None
            matched = [link for link in links if link.mark == expected]
            if len(matched) != 1:
                same = [link for link in links if link.mark[:64] == expected[:64]]
                if len(same) == 1 and not any(link.mark[64:] == expected[64:] for link in links):
                    return LookupVisit(url, links=tuple(same), changed=i)
                return LookupVisit(url, mismatch=True)
            parent, parent_url = tuple(links), url
            url = matched[0].url
        if marks and not verify_destination_links:
            if url not in urls or url in seen or volatility(url) == "high" or _blocked_url(url):
                return LookupVisit(url, mismatch=True)
            return LookupVisit(url, parent=parent, parent_url=parent_url)
        if dynamic and url in dynamic:
            return None
        seen.add(url)
        final_res = _styled_lookup_visit(
            browser, web, url, allow_local=allow_local, urls=urls, seen=seen,
            expected=None, collect_links=len(marks) < 4,
        )
        if final_res is None:
            return None
        doc, links = final_res
        return LookupVisit(url, has_table=doc.has_table, links=tuple(links), parent=parent, parent_url=parent_url)

    thread = BrowserThread.shared()
    try:
        future = thread.submit(run_on_browser)
        future.add_done_callback(lambda _: thread.done())
        return future.result(timeout=web._left(12))
    except Exception:
        return None
