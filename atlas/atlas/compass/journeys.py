"""Read-only public journeys. The operator supplies routes, never the MCP client."""
from __future__ import annotations

import hashlib
import json
import re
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


def _step(tab, web: Web, journey: Journey, index: int) -> tuple[int, str] | None:
    url = journey.routes[index]
    web._allowed(url)
    # Fetch only the approved document. Render the response offline, without
    # forwarding cookies, redirects, background requests or page scripts.
    response = tab.context.request.get(url, max_redirects=0, timeout=web._left(12) * 1000)
    try:
        mime = response.headers.get("content-type", "")
        if (response.status != 200 or response.url != url or "refresh" in response.headers
                or mime.split(";")[0].strip().lower() != "text/html"):
            return None
        body = response.body()
        if len(body) > 2_000_000:
            return None
    finally:
        response.dispose()
        tab.context.clear_cookies()

    def document(route):
        if route.request.url != url or route.request.resource_type != "document":
            return route.abort()
        route.fulfill(body=body, content_type=mime,
                      headers={"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})

    tab.route("**/*", document, times=1)
    tab.goto(url, wait_until="load", timeout=web._left(12) * 1000)
    if tab.url != url or tab.locator('meta[http-equiv=refresh i], [role=feed], [role=search], search, iframe').count():
        return None
    text = tab.locator("body").inner_text(timeout=web._left(12) * 1000)
    if volatility(url, tab.title() + "\n" + text) == "high":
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


def walk(journey: Journey, prior: tuple[int, ...] | None, *,
         allow_local: bool = False) -> tuple[tuple[int, ...], str | None] | None:
    """Return only approved label indices and the last observation. Stop at the first changed step."""
    if prior is not None and len(prior) != len(journey.routes):
        return None
    first = journey.routes[0]
    local = allow_local and urlsplit(first).hostname in {"127.0.0.1", "localhost"}
    web = Web(first if local else "", read_only=True, deadline=time.monotonic() + 12)

    def visit(browser):
        context = browser.new_context(java_script_enabled=False, service_workers="block")
        try:
            context.route("**/*", lambda route: route.abort())
            tab = context.new_page()
            choices = []
            for i in range(len(journey.routes)):
                step = _step(tab, web, journey, i)
                if step is None:
                    return None
                choice, text = step
                choices.append(choice)
                if prior is not None and choice != prior[i]:
                    return (*choices, *prior[i + 1:]), None
            return tuple(choices), text
        finally:
            context.close()

    thread = BrowserThread.shared()
    try:
        future = thread.submit(visit)
        future.add_done_callback(lambda _: thread.done())
        return future.result(timeout=web._left(12))
    except Exception:
        return None
