"""Bind a read-only request to a single live destination, never to an answer."""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from .connector import _blocked_url
from .safety import external_commit_intent
from .volatility import volatility

_PACKAGE = r"[a-z0-9](?:[a-z0-9._-]{0,78}[a-z0-9])?"
_SUBJECT = r"[a-z0-9][a-z0-9 _.-]{0,78}[a-z0-9]|[a-z0-9]"
_QUALIFIER = r"(?:latest|current|newest)(?: stable)?"
_RELEASE = rf"(?:(?:{_QUALIFIER}|stable) )?(?:version|release)s?"
_FAMILIES = {
    "release": {"package", "packages", "project", "projects", "releases"},
    "docs": {"docs", "documentation", "manual", "reference"},
    "product": {"product", "products", "items", "item", "catalog", "catalogue"},
}
_PREFIX = re.compile(r"^(?:please )?(?:find|show(?: me)?|get|look up|open|read|visit|go to|what is|what's|which is) (?:the )?", re.I)
_INTENTS = (
    ("release", rf"{_RELEASE} (?:of|for) ({_PACKAGE})"),
    ("release", rf"{_QUALIFIER} ({_PACKAGE}) (?:version|release)"),
    ("release", rf"({_PACKAGE})(?:'s)? {_RELEASE}"),
    ("docs", rf"(?:documentation|docs|manual) for ({_SUBJECT})"),
    ("docs", rf"({_SUBJECT}) (?:documentation|docs|manual)"),
    ("product", rf"(?:product|item)(?: page)? (?:for )?({_SUBJECT})"),
    ("product", rf"({_SUBJECT}) (?:product|item) page"),
)


def _slug(text: str) -> str:
    return re.sub(r"[-_. ]+", "-", text.casefold())


@dataclass(frozen=True)
class Capability:
    kind: str
    subject: str
    target: str
    template: str

    def is_sibling(self, url: str) -> bool:
        path = urlsplit(url).path.split("/")
        slot = self.template.split("/").index("{subject}")
        if len(path) <= slot or not path[slot]:
            return False
        path[slot] = "{subject}"
        return "/".join(path) == self.template

    def matches_heading(self, label: str) -> bool:
        if self.kind == "release":
            version = re.fullmatch(r"(.+) v?\d+(?:\.\d+){1,3}", label, re.I)
            if not version:
                return False
            label = version[1]
        elif self.kind == "docs":
            label = re.sub(r" (?:documentation|docs|manual)$", "", label, flags=re.I)
        return _slug(label) == _slug(self.subject)

    def label_template(self, label: str) -> str | None:
        # Only substitute the complete entity. In particular, never transfer
        # a binding from 'foo' to 'foo-bar' or from a price to a product.
        if _slug(label) == _slug(self.subject):
            return "{subject}"
        for suffix in (" documentation", " docs", " manual", " releases", " package", " details"):
            if label.casefold().endswith(suffix) and _slug(label[:-len(suffix)]) == _slug(self.subject):
                return "{subject}" + suffix
        return None

    def directory_label(self, label: str) -> bool:
        """A category noun can guide discovery, but can never identify the destination."""
        words = re.findall(r"[a-z]+", label.casefold())
        return bool(words and words[-1] in _FAMILIES.get(self.kind, ()))


def _bind(start: str, urls: frozenset[str], kind: str, subject: str) -> Capability | str | None:
    origin = urlsplit(start)[:2]
    candidates = []
    for url in urls:
        parts = urlsplit(url)
        if parts[:2] != origin or volatility(url) == "high" or _blocked_url(url):
            continue
        segments = parts.path.split("/")
        slots = [i for i, segment in enumerate(segments) if _slug(segment) == _slug(subject)]
        if len(slots) != 1:
            continue
        segments[slots[0]] = "{subject}"
        if kind != "page" and not _FAMILIES[kind].intersection(segments):
            continue
        candidates.append(Capability(kind, subject, url, "/".join(segments)))
    if len(candidates) > 1:
        return None
    if kind == "page":
        # Infer an unnamed slot only if another approved page has the same shape.
        if not candidates or not any(url != candidates[0].target and urlsplit(url)[:2] == origin
                                     and volatility(url) != "high" and not _blocked_url(url)
                                     and candidates[0].is_sibling(url) for url in urls):
            return subject
    return candidates[0] if candidates else None


def resolve_task(task: str, start: str, urls: frozenset[str]) -> Capability | str | None:
    """A typed destination, an explicit page heading, or no confident match."""
    if not 1 <= len(task) <= 500 or external_commit_intent(task):
        return None
    text = " ".join(task.split()).rstrip("?.")
    goal = _PREFIX.sub("", text, count=1)
    if goal.casefold().endswith(" on pypi"):
        if urlsplit(start).hostname != "pypi.org":
            return None
        goal = goal[:-8]
    for kind, pattern in _INTENTS:
        match = re.fullmatch(pattern, goal, re.I | re.ASCII)
        if match:
            return _bind(start, urls, kind, match[1])
    if re.match(r"^(?:please )?(?:open|visit|go to|read) ", text, re.I) and 1 <= len(goal) <= 100:
        return _bind(start, urls, "page", goal)
    return None
