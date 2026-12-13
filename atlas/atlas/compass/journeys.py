"""Read-only public journeys. The operator supplies routes, never the MCP client."""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from .connector import _blocked_control, _blocked_url
from .pageweb import BrowserThread, Web
from .volatility import volatility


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
        ready.wait_for(state="visible", timeout=web._left(3) * 1000)
        snapshot = page.content()
        page.wait_for_timeout(200)
        if (failed or page.url != url or len(context.pages) != 1 or not ready.is_visible()
                or page.locator('[aria-busy=true], [aria-modal=true], dialog[open], iframe, meta[http-equiv=refresh i]').count()
                or len(snapshot) > 2_000_000 or snapshot != page.content()):
            return None
        return snapshot.encode(), page.locator("body").inner_text(timeout=web._left(12) * 1000)
    finally:
        context.close()


def _document(tab, web: Web, url: str, dynamic: DynamicPage | None = None) -> str | None:
    source = _fetch(tab, web, url, {"text/html"})
    if source is None:
        return None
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
                      headers={"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})

    tab.route("**/*", document, times=1)
    tab.goto(url, wait_until="load", timeout=web._left(12) * 1000)
    if tab.url != url:
        return None
    # Adjacent inline controls can turn "Your feed" into "Your feedBrowse"
    # in innerText. Use node boundaries for the veto, not for the observation.
    sample = tab.evaluate("""() => {
        if (!document.body || document.querySelector(
            'meta[http-equiv=refresh i], [role=feed], [role=search], search, iframe')) return null;
        const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
        const parts = [];
        while (walker.nextNode()) parts.push(walker.currentNode.data);
        return [document.title, document.body.innerText, parts.join(' ')];
    }""")
    if not sample or volatility(url, "\n".join(sample)) == "high":
        return None
    text = sample[1]
    if dynamic:
        ready = tab.get_by_role("heading", name=dynamic.ready_heading, exact=True)
        if text != live_text or ready.count() != 1 or not ready.is_visible():
            return None
    return text


def _step(tab, web: Web, journey: Journey, index: int, dynamic: DynamicPage | None = None) -> tuple[int, str] | None:
    text = _document(tab, web, journey.routes[index], dynamic)
    if text is None:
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
    return choice, text if last else ""


_spare = threading.local()


def _blank_page(browser):
    context = browser.new_context(java_script_enabled=False, service_workers="block")
    try:
        context.route("**/*", lambda route: route.abort())
        return context.new_page()
    except Exception:
        context.close()
        raise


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

    @property
    def key(self) -> str:
        return _digest(json.dumps(["guided-v1", self.start, self.heading]))


@dataclass(frozen=True)
class Link:
    url: str
    label: str

    @property
    def mark(self) -> str:
        return _digest(self.url) + _digest("link\0" + self.label)


def _links(tab, urls: frozenset[str], seen: set[str], expected: str | None) -> list[Link]:
    # Batch the menu read. Recheck a shortlisted link against the complete
    # accessibility role, including duplicates outside the allowed URL list.
    candidates = tab.get_by_role("link").evaluate_all("""links => links.length > 100 ? [] : links
        .filter(el => el.matches('a[href]:not([download])') &&
            el.getBoundingClientRect().width > 0 && el.getBoundingClientRect().height > 0 &&
            el.checkVisibility({opacityProperty: true, visibilityProperty: true}))
        .map(el => [el.href, el.innerText])""")
    links = []
    for url, text in candidates:
        label = " ".join(text.split())
        if not label or len(label) > 100 or url not in urls or url in seen:
            continue
        link = Link(url, label)
        if expected and link.mark[:64] != expected[:64] and link.mark[64:] != expected[64:]:
            continue
        if (urlsplit(url)[:2] != urlsplit(tab.url)[:2]
                or volatility(url) == "high" or _blocked_url(url) or _blocked_control(label)):
            continue
        named = tab.get_by_role("link", name=label, exact=True)
        if named.evaluate_all("els => els.length === 1 ? [els[0].href, els[0].innerText] : null") == [url, text]:
            links.append(link)
    return links


@dataclass(frozen=True)
class Visit:
    url: str
    text: str | None = None
    links: tuple[Link, ...] = ()
    changed: int | None = None


def trace_route(route: RouteGoal, marks: tuple[str, ...], urls: frozenset[str], *, allow_local: bool,
                dynamic: dict[str, DynamicPage] | None = None) -> Visit | None:
    """Reopen the whole prefix, including the link just chosen, before going any further."""
    def inspect(tab, web):
        url = route.start
        seen = set()
        for i in range(len(marks) + 1):
            seen.add(url)
            text = _document(tab, web, url, (dynamic or {}).get(url))
            if text is None:
                return None
            headings = tab.get_by_role("heading", name=route.heading, exact=True).evaluate_all(
                """els => els.map(el => el.getBoundingClientRect().width > 0 && el.getBoundingClientRect().height > 0 &&
                    el.checkVisibility({opacityProperty: true, visibilityProperty: true}) ? el.innerText : '')"""
            )
            if headings:
                if i != len(marks) or len(headings) != 1 or " ".join(headings[0].split()) != route.heading:
                    return None
                return Visit(url, text)
            if i == 4 or tab.locator("a").count() > 100:
                return None
            links = _links(tab, urls, seen, marks[i] if i < len(marks) else None)
            if i == len(marks):
                return Visit(url, links=tuple(links))
            matched = [link for link in links if link.mark == marks[i]]
            if len(matched) != 1:
                # An agent may confirm one renamed link to the same target.
                # Never repoint an existing label to a new destination.
                same = [link for link in links if link.mark[:64] == marks[i][:64]]
                if len(same) == 1 and not any(link.mark[64:] == marks[i][64:] for link in links):
                    return Visit(url, links=tuple(same), changed=i)
                return None
            url = matched[0].url
        return None

    return _browse(route.start, allow_local, inspect)
