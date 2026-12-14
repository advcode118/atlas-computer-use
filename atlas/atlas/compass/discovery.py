"""Local demonstrations in explicitly approved, anonymous public directories."""
from __future__ import annotations

import re
import time
from collections import Counter
from typing import Callable
from urllib.parse import urlsplit

from .capabilities import Capability, _bind, resolve_task, task_intent
from .connector import _blocked_control, _blocked_url
from .journeys import (
    Link, PublicVisit, RouteGoal, Visit, _digest, _display, _fetch, _links, _snapshot, _target_heading, opens_documentation,
)
from .pageweb import Web
from .volatility import volatility

ChooseLink = Callable[[str, tuple[str, ...]], int | None]

_DOC_INDEX = re.compile(r"(?:module|library|package|crate|api) (?:index|reference|directory)", re.I)
_DOC_CONTEXT = re.compile(r"\b(?:docs|documentation|manual|user guide|reference guide)\b", re.I)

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


class DiscoveryVisit(PublicVisit):
    """Observe only same-tab document edges. Never copy an agent's browser context."""

    def __init__(self, browser, start: str, task: str, allow_local: bool):
        super().__init__(browser, start, frozenset({start}), allow_local)
        self.start, self.task = start, task
        self._manual = opens_documentation(task)
        self.seen = {start}
        self.current = start
        self.marks: tuple[str, ...] = ()
        self.target: Capability | None = None
        self.alias: Capability | None = None
        self.valid = True
        self.prefix_drift = False
        self.change = None
        self.no_applicable_link = False
        self._menu = self._tab
        self._source = None
        self._start_source = None
        self._fallback_route = None
        self._document = None
        self._cdp = None

    def _native_names(self) -> bool:
        """Prove the entire native link/heading set agrees with the rendered DOM."""
        doc = self._document
        if doc.simple_title is None or len(doc.text) > 32000 or self._tab.url != self.current:
            return False
        try:
            if self._cdp is None:
                self._cdp = self._tab.context.new_cdp_session(self._tab)
            links, titles = [], []
            for node in self._cdp.send("Accessibility.getFullAXTree")["nodes"]:
                role = node["role"]["value"]
                if role not in ("link", "heading") or node.get("ignored"):
                    continue
                props = {p["name"]: p["value"]["value"] for p in node["properties"]}
                name = " ".join(node["name"]["value"].split())
                if role == "link":
                    links.append((props["url"], name))
                elif props["level"] == 1:
                    titles.append(name)
            visible = [(url, " ".join(label.split())) for url, label in doc.anchors]
            title = " ".join(doc.simple_title.split())
            return sorted(links) == sorted(visible) and titles == ([title] if title else [])
        except Exception:
            # Non-Chromium browsers and unsupported AX representations use the
            # original exact Playwright role checks, never DOM-only acceptance.
            return False

    def _public_document(self, tab, web, url, source):
        doc = source and _display(tab, web, url, source, manual=self._manual)
        if doc and not doc.password:
            return doc
        return None

    def _live(self, tab):
        if not self.valid or tab is None or tab.url != self.current:
            return None
        doc = _snapshot(tab, self.current, manual=self._manual)
        return doc if doc and not doc.password else None

    def _other_subjects(self, mark: str) -> bool:
        """A hint for link-only agents, not proof of absence from a site."""
        doc = self._document
        intent = task_intent(self.task, self.start)
        if (not intent or intent[0] == "page" or not 1 <= len(doc.anchors) <= 23
                or not self._native_names()):
            return False
        kind, subject = intent
        goal = Capability(kind, subject, "", "")
        if doc.simple_title and goal.matches_heading(doc.simple_title):
            return False
        labels = set()
        for url, label in doc.anchors:
            if not isinstance(url, str) or not isinstance(label, str) or not public_link(self.start, url):
                return False
            label = " ".join(label.split())
            if (not label or label in labels or goal.label_template(label)
                    or goal.matches_heading(label) or goal.directory_label(label)):
                return False
            labels.add(label)
            cap = _bind(self.start, frozenset({url}), kind, label)
            if not isinstance(cap, Capability) or Link(url, label, (cap.template, "{subject}")).mark != mark:
                return False
        return True

    def _named_manual(self, urls: frozenset[str]) -> Capability | None:
        """An exact menu name can bind one document, never a transferable URL pattern."""
        if not opens_documentation(self.task):
            return None
        intent = task_intent(self.task, self.start)
        if not intent or intent[0] != "docs":
            return None
        subject = intent[1]
        matches = {url for url, text in self._document.anchors
                   if isinstance(text, str) and " ".join(text.split()).casefold() == subject.casefold()}
        if len(matches) != 1 or not matches <= urls:
            return None
        target = next(iter(matches))
        if not (_DOC_CONTEXT.search(self._menu.title()) or _DOC_CONTEXT.search(urlsplit(self.start).path)
                or (urlsplit(self.start).hostname or "").startswith("docs.")):
            # Generated manuals can expose their index and reading order as
            # standard document relations instead of a title suffix.
            relations = self._menu.locator("head link[rel=index], head link[rel=next]").evaluate_all(
                "els => els.map(el => [el.rel, el.href])"
            )
            if {rel for rel, href in relations if public_link(self.start, href)} != {"index", "next"}:
                return None
        # resolve_task also returns None when multiple plausible slots compete.
        # A label must never disambiguate such a collision.
        if any(_bind(self.start, frozenset({href}), "docs", subject) for href in urls if href != target):
            return None
        return Capability("docs", subject, target, "")

    def _edge(self, *, url: str | None = None, mark: str | None = None,
              final: bool = False, repair: bool = False) -> tuple[Link, Capability | None] | None:
        # The script-disabled menu is private to the walker. Use the snapshot
        # already taken at render time; _links still rebinds each live control.
        doc = self._document
        if (not self.valid or not doc or doc.too_many or len(self.marks) >= 4
                or self.target or self._menu.url != self.current):
            return None
        urls = frozenset(href for href, _ in doc.anchors if isinstance(href, str) and public_link(self.start, href))
        cap = resolve_task(self.task, self.start, urls)
        if cap is None and not repair:
            cap = self._named_manual(urls)
        # A page heading may differ from the menu label. Such a demonstration
        # can only replay the exact URL + label, never a parameterized slot.
        alias = cap if isinstance(cap, str) else None
        if isinstance(cap, Capability) and (final or cap.target == url):
            if any(href != cap.target and isinstance(text, str) and cap.label_template(" ".join(text.split()))
                   for href, text in doc.anchors):
                return None
            candidates = frozenset({cap.target})
        elif final and not alias:
            if mark and cap is None and not repair and self.change is None:
                self.no_applicable_link = self._other_subjects(mark)
            return None
        else:
            cap = None
            # Never use the saved URL digest as an address. Rebind it to a live anchor.
            candidates = frozenset(href for href in urls if href == url or (mark and _digest(href) == mark[:64]))
        native = bool(mark and candidates and self._native_names())
        links = _links(self._menu, doc, candidates, self.seen, mark, cap, native_names=native)
        # Repeated controls are one typed edge only when every live binding
        # agrees on URL, slot and label (apart from casing).
        if cap and len(links) > 1 and len({(x.url, x.mark, x.label.casefold()) for x in links}) == 1:
            links = links[:1]
        if len(links) == 1 and native and links[0].mark != mark and repair and not final:
            # One live rename, never a repointed link or a swap of two labels.
            if (links[0].mark[:64] == mark[:64] and not any(
                    isinstance(text, str) and Link("", " ".join(text.split())).mark[64:] == mark[64:]
                    for _, text in doc.anchors)):
                self.change = "renamed"
                return links[0], None
        if len(links) != 1 or (mark and links[0].mark != mark):
            self.prefix_drift = bool(mark and not final)
            return None
        self.alias = cap if cap and not cap.template else None
        if alias and not repair and not any(
                href != links[0].url and isinstance(label, str) and " ".join(label.split()).casefold() == alias.casefold()
                for href, label in doc.anchors):
            self.alias = Capability("page", alias, links[0].url, "")
        elif alias and final and repair:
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
        if request.method != "GET" or not public_link(self.start, request.url):
            self.valid = False
            return route.abort()
        if not self.valid or self.target or not self._document or not self._document.anchors:
            return self._untracked(route)
        try:
            web = Web(self._local, read_only=True, deadline=time.monotonic() + 12)
            if self._menu is self._tab:
                # Chromium suspends the old frame during interception. Render
                # its original bytes only if the agent actually follows a link.
                self._menu = self._tab.context.new_page()
                self._document = self._public_document(self._menu, web, self.current, self._source)
                self._source = None
            edge = self._edge(url=request.url)
        except Exception:
            edge = None
        if not edge:
            return self._untracked(route)
        try:
            source = _fetch(self._tab, web, request.url, {"text/html"})
            self._document = self._public_document(self._menu, web, request.url, source)
            if self._document:
                self._record(*edge)
                return route.fulfill(body=source[0], content_type=source[1], headers={
                    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'none'"
                })
        except Exception:
            pass
        self.valid = False
        route.abort()

    def _untracked(self, route):
        # The caller may serve a public read that cannot be proven as a replay
        # edge. The entire demonstration is then permanently ineligible.
        self.valid = False
        if self._fallback_route is not None:
            return self._fallback_route(route)
        return route.abort()

    def handoff(self, fallback_route=None):
        if self.page is None:
            # Only an explicitly supplied caller policy can take over a failed
            # render. Never treat this tab as evidence or resume learning.
            if fallback_route is None or not self._start_source:
                return False
            self.valid = False
            if self._tab.url != self.start:
                web = Web(self._local, read_only=True, deadline=time.monotonic() + 12)
                if not self._public_document(self._tab, web, self.start, self._start_source):
                    return False
            if self._tab.locator("input[type=password], [autocomplete=current-password], meta[http-equiv=refresh i]").count():
                return False
            self.page = self._tab
            self.current, self.marks = self.start, ()
            self._document = self.target = self.alias = None
        if fallback_route is not None:
            self._fallback_route = fallback_route
            if self.marks:
                # Discard speculative progress, not the tab. Render the anonymous
                # start bytes from this request only, never a stored observation.
                web = Web(self._local, read_only=True, deadline=time.monotonic() + 12)
                self._document = self._public_document(self._tab, web, self.start, self._start_source)
                if not self._document:
                    raise ValueError("Cannot restore public start")
                self._source = self._start_source
                self.marks, self.current, self.seen = (), self.start, {self.start}
                self.target = self.alias = None
                self.no_applicable_link = False
        if fallback_route is not None or (not self.target and self._document and self._document.anchors):
            self._tab.route("**/*", self._navigate)
        return True

    def open(self, url: str):
        if self.page is None or not public_link(self.start, url):
            raise ValueError("Expected a live public link under the approved start directory")
        if url != self.current:
            self.page.goto(url, wait_until="load", timeout=12000)
        return self.page if self._live(self.page) else None

    def destination(self, *, fresh_render: bool = False) -> tuple[RouteGoal, Visit] | None:
        cap = self.target or self.alias
        if not self.valid or not cap or cap.target != self.current or self.page.url != self.current:
            return None
        doc = self._document if fresh_render else self._live(self.page)
        if not doc:
            return None
        if fresh_render and doc.simple_title and self._native_names():
            title = " ".join(doc.simple_title.split())
            if not cap.matches_heading(title):
                return None
        else:
            title = _target_heading(self.page, cap)
        if not title or (cap.kind == "docs" and not cap.template
                         and title.rstrip("\u00b6").strip().casefold() != cap.subject.casefold()):
            return None
        heading_only = cap.kind == "docs" and len(doc.text) > 8000 and opens_documentation(self.task)
        text = title if cap.kind == "release" or heading_only else doc.text
        if not text.strip() or len(text) > 8000:
            return None
        return RouteGoal(self.start, cap.subject, cap), Visit(cap.target, text, heading=title, heading_only=heading_only)

    def _advance(self, web, edge) -> bool:
        source = _fetch(self._tab, web, edge[0].url, {"text/html"})
        if not source:
            return False
        self._document = self._public_document(self._tab, web, edge[0].url, source)
        if not self._document:
            self.valid = False
            self.page = None
            return False
        self._source = source
        self._record(*edge)
        return True

    def plan(self, choose: ChooseLink) -> tuple[RouteGoal, Visit] | None:
        """One optional category choice and an exact live destination, never generated URLs."""
        deadline = time.monotonic() + 12
        web = Web(self._local, read_only=True, deadline=deadline)
        for step in range(2):
            doc = self._document
            if not doc or doc.too_many or self.target or self._menu is not self._tab:
                return None
            menu = [(url, " ".join(label.split())) for url, label in doc.anchors
                    if isinstance(url, str) and isinstance(label, str)
                    and url not in self.seen and public_link(self.start, url)]
            urls = frozenset(url for url, _ in menu)
            cap = resolve_task(self.task, self.start, urls)
            if cap is None:
                cap = self._named_manual(urls)
            if isinstance(cap, Capability):
                selected = cap.target
            elif step:
                return None
            else:
                # Do not ask the model to break a tie, including off-menu names.
                names = Counter(" ".join(text.split()).casefold() for _, text in doc.anchors if isinstance(text, str))
                options = [(url, text) for url, text in menu if 0 < len(text) <= 100
                           and names[text.casefold()] == 1 and not _blocked_control(text)]
                intent = task_intent(self.task, self.start)
                indexes = [url for url, label in options if _DOC_INDEX.fullmatch(label)]
                if (intent and intent[0] == "docs" and len(indexes) == 1
                        and sum(count for name, count in names.items() if _DOC_INDEX.fullmatch(name)) == 1):
                    # This only selects a category. The second hop must bind
                    # the exact subject, and the destination still needs proof.
                    selected = indexes[0]
                else:
                    if not 1 <= len(options) <= 64:
                        return None
                    try:
                        choice = choose(self.task, tuple(label for _, label in options))
                    except Exception:
                        return None
                    if type(choice) is not int or not 0 <= choice < len(options):
                        return None
                    if self._live(self.page) != doc or time.monotonic() >= deadline:
                        return None
                    selected = options[choice][0]
            edge = self._edge(url=selected)
            if not edge or not self._advance(web, edge):
                return None
            match = self.destination(fresh_render=True)
            if match or self.target:
                return match
        return None

    def replay(self, marks: tuple[str, ...], *, repair: bool = False) -> tuple[RouteGoal, Visit] | None:
        web = Web(self._local, read_only=True, deadline=time.monotonic() + 12)
        self._source = _fetch(self._tab, web, self.start, {"text/html"})
        self._start_source = self._source
        self._document = self._public_document(self._tab, web, self.start, self._source)
        if not self._document:
            self.valid = False
            return None
        self.page = self._tab
        for i, mark in enumerate(marks):
            final = i == len(marks) - 1
            edge = None
            if repair and not final and not self.change:
                # Only a currently linked, exact final slot may skip a detour.
                # Never construct a URL from an untrusted subject.
                edge = self._edge(mark=marks[-1], final=True, repair=True)
                if edge:
                    self.change = "shortened"
            if not edge:
                edge = self._edge(mark=mark, final=final, repair=repair and not final and not self.change)
            if not edge or not self._advance(web, edge):
                return None
            if self.target:
                break
        match = self.destination(fresh_render=True)
        if not match and self.target and not self._document.anchors and not self._document.too_many:
            self.no_applicable_link = True
        return match
