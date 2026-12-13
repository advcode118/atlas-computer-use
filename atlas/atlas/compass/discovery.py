"""Local demonstrations in explicitly approved, anonymous public directories."""
from __future__ import annotations

import re
import time
from urllib.parse import urlsplit

from .capabilities import Capability, resolve_task
from .connector import _blocked_url
from .journeys import (
    Link, PublicVisit, RouteGoal, Visit, _digest, _display, _fetch, _links, _snapshot, _target_heading,
)
from .pageweb import Web
from .volatility import volatility

_PRIVATE_OR_ACTION = re.compile(
    r"(?:^|[./_-])(?:admin|api|auth|login|logout|sign[-_]?in|sign[-_]?out|register|users?|private|"
    r"session|token|settings|billing|orders?|receipts?|subscribe|unsubscribe|add|remove|delete|"
    r"password|secret|keys?|oauth|activate|verify|invite|accept|reject|join|leave|purchase|checkout|cart|"
    r"edit|update|create|confirm|cancel|reset|save|send|submit|download)(?:$|[./_-])", re.I
)


def public_link(root: str, url: str) -> bool:
    if not url.startswith(root) or len(url) > 512 or volatility(url) == "high" or _blocked_url(url):
        return False
    parts = urlsplit(url)
    return (parts[:2] == urlsplit(root)[:2] and bool(re.fullmatch(r"/(?:[\w.-]+/)*[\w.-]*", parts.path, re.ASCII))
            and not {"..", "."}.intersection(parts.path.split("/")) and not _PRIVATE_OR_ACTION.search(parts.path)
            and "?" not in url and "#" not in url)


def _public_document(tab, web, url, source):
    doc = source and _display(tab, web, url, source)
    if doc and not tab.locator('input[type=password], [autocomplete=current-password]').count():
        return doc
    return None


class DiscoveryVisit(PublicVisit):
    """Observe only same-tab document edges. Never copy an agent's browser context."""

    def __init__(self, browser, start: str, task: str, allow_local: bool):
        super().__init__(browser, start, frozenset({start}), allow_local)
        self.start, self.task = start, task
        self.seen = {start}
        self.current = start
        self.marks: tuple[str, ...] = ()
        self.target: Capability | None = None
        self.valid = True
        self.prefix_drift = False
        self._menu = self._tab
        self._source = None
        self._document = None

    def _live(self, tab):
        if not self.valid or tab is None or tab.url != self.current:
            return None
        if tab.locator('input[type=password], [autocomplete=current-password]').count():
            return None
        return _snapshot(tab, self.current)

    def _edge(self, *, url: str | None = None, mark: str | None = None,
              final: bool = False) -> tuple[Link, Capability | None] | None:
        # The script-disabled menu is private to the walker. Use the snapshot
        # already taken at render time; _links still rebinds each live control.
        doc = self._document
        if (not self.valid or not doc or doc.too_many or len(self.marks) >= 4
                or self.target or self._menu.url != self.current):
            return None
        urls = frozenset(href for href, _ in doc.anchors if isinstance(href, str) and public_link(self.start, href))
        cap = resolve_task(self.task, self.start, urls)
        if isinstance(cap, Capability) and (final or cap.target == url):
            if any(href != cap.target and isinstance(text, str) and cap.label_template(" ".join(text.split()))
                   for href, text in doc.anchors):
                return None
            candidates = frozenset({cap.target})
        elif final:
            return None
        else:
            cap = None
            # Never use the saved URL digest as an address. Rebind it to a live anchor.
            candidates = frozenset(href for href in urls if href == url or (mark and _digest(href) == mark[:64]))
        links = _links(self._menu, doc, candidates, self.seen, mark, cap)
        if len(links) != 1 or (mark and links[0].mark != mark):
            self.prefix_drift = bool(mark and not final)
            return None
        return links[0], cap

    def _record(self, link: Link, target: Capability | None):
        self.seen.add(link.url)
        self.current = link.url
        self.marks += (link.mark,)
        self.target = target

    def _navigate(self, route):
        request = route.request
        if request.resource_type != "document" or request.frame != self._tab.main_frame:
            return route.abort()
        try:
            web = Web(self._local, read_only=True, deadline=time.monotonic() + 12)
            if self._menu is self._tab:
                # Chromium suspends the old frame during interception. Render
                # its original bytes only if the agent actually follows a link.
                self._menu = self._tab.context.new_page()
                self._document = _public_document(self._menu, web, self.current, self._source)
                self._source = None
            edge = self._edge(url=request.url) if request.method == "GET" else None
            if edge:
                source = _fetch(self._tab, web, request.url, {"text/html"})
                self._document = _public_document(self._menu, web, request.url, source)
                if self._document:
                    self._record(*edge)
                    return route.fulfill(body=source[0], content_type=source[1], headers={
                        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'none'"
                    })
        except Exception:
            pass
        self.valid = False
        route.abort()

    def handoff(self):
        # No further edge can be taken after reaching a target or a dead end.
        # Keep the context's default deny-all route in place for these reads.
        if not self.target and self._document and self._document.anchors:
            self._tab.route("**/*", self._navigate)

    def open(self, url: str):
        if self.page is None or not public_link(self.start, url):
            raise ValueError("Expected a live public link under the approved start directory")
        if url != self.current:
            self.page.goto(url, wait_until="load", timeout=12000)
        return self.page if self._live(self.page) else None

    def destination(self) -> tuple[RouteGoal, Visit] | None:
        cap = self.target
        if not cap or cap.target != self.current or not (doc := self._live(self.page)):
            return None
        title = _target_heading(self.page, cap)
        if not title:
            return None
        text = title if cap.kind == "release" else doc.text
        if not text.strip() or len(text) > 8000:
            return None
        return RouteGoal(self.start, cap.subject, cap), Visit(cap.target, text, heading=title)

    def replay(self, marks: tuple[str, ...]) -> tuple[RouteGoal, Visit] | None:
        web = Web(self._local, read_only=True, deadline=time.monotonic() + 12)
        self._source = _fetch(self._tab, web, self.start, {"text/html"})
        self._document = _public_document(self._tab, web, self.start, self._source)
        if not self._document:
            self.valid = False
            return None
        self.page = self._tab
        for i, mark in enumerate(marks):
            edge = self._edge(mark=mark, final=i == len(marks) - 1)
            if not edge:
                return None
            source = _fetch(self._tab, web, edge[0].url, {"text/html"})
            if not source:
                return None
            self._document = _public_document(self._tab, web, edge[0].url, source)
            if not self._document:
                self.valid = False
                self.page = None
                return None
            self._source = source
            self._record(*edge)
        return self.destination()
