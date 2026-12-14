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
# A literal title has the same length bound as a visible menu label. Keep its
# punctuation for exact matching; never parse it into a URL or an action.
_OPEN_MANUAL = re.compile(
    r"(?:please )?open (?:the )?(?:documentation|docs|manual) for "
    r"([^\W_][\w .,'\u2019&()!\u2013\u2014-]{0,99})", re.I
)
_QUALIFIER = r"(?:latest|current|newest)(?: stable)?"
_RELEASE = rf"(?:(?:{_QUALIFIER}|stable) )?(?:version|release)s?"
_FAMILIES = {
    "release": {"package", "packages", "project", "projects", "releases"},
    "docs": {"doc", "docs", "documentation", "manual", "reference", "library", "std", "guide"},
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
    return re.sub(r"[-_. ]+", "-", text.casefold()).strip("-")


def _clean_heading(text: str) -> str:
    return re.sub(r"\s*¶$", "", " ".join(text.split())).strip()


def opens_documentation(task: str) -> bool:
    """Only explicit navigation to a named manual can use heading-only proof."""
    return bool(_OPEN_MANUAL.fullmatch(" ".join(task.split())))


def _match_segment(segment: str, subject: str) -> str | None:
    """Match a complete URL path segment (exact, .html/.htm, _{id}, or prefix_{subject}.html)."""
    if not segment:
        return None
    target = _slug(subject)
    if _slug(segment) == target:
        return "{subject}"
    ext_match = re.fullmatch(r"(.+?)(\.html?)", segment, re.I)
    if ext_match:
        stem, ext = ext_match[1], ext_match[2].lower()
        if _slug(stem) == target:
            return "{subject}" + ext
        pref = re.fullmatch(r"([a-z]+)_(.+)", stem, re.I)
        if pref and _slug(pref[2]) == target:
            return f"{pref[1].lower()}_{{subject}}{ext}"
    id_match = re.fullmatch(r"(.+?)_(\d+)", segment)
    if id_match and _slug(id_match[1]) == target:
        return "{subject}_{id}"
    return None


@dataclass(frozen=True)
class Capability:
    kind: str
    subject: str
    target: str
    template: str

    def is_sibling(self, url: str) -> bool:
        path = urlsplit(url).path.split("/")
        tmpl = self.template.split("/")
        if len(path) != len(tmpl):
            return False
        for seg, part in zip(path, tmpl, strict=True):
            if "{subject}" in part:
                if not seg:
                    return False
                if part in ("{subject}.html", "{subject}.htm") and seg.casefold() in ("index.html", "index.htm"):
                    if self.subject.casefold() != "index":
                        return False
                pattern = re.escape(part).replace(r"\{subject\}", r"[^/]+").replace(r"\{id\}", r"\d+")
                if not re.fullmatch(pattern, seg, re.I):
                    return False
            elif seg != part:
                return False
        return True

    def matches_heading(self, label: str) -> bool:
        if self.kind == "release":
            version = re.fullmatch(r"(.+) v?\d+(?:\.\d+){1,3}", label, re.I)
            if not version:
                return False
            label = version[1]
            return _slug(label) == _slug(self.subject)
        cleaned = _clean_heading(label)
        if self.kind == "docs":
            # A literal title can itself end in "Reference" or "Documentation".
            if cleaned.casefold() == self.subject.casefold():
                return True
            cleaned = re.sub(r" (?:documentation|docs|manual|reference)$", "", cleaned, flags=re.I)
            cleaned = re.sub(r"^(?:module|crate|package) ", "", cleaned, flags=re.I)
            sep = re.match(r"^(.+?)\s+[—–-]\s+.+$", cleaned)
            if sep and _slug(sep[1]) == _slug(self.subject):
                return True
        return _slug(cleaned) == _slug(self.subject)

    def label_template(self, label: str) -> str | None:
        # Only substitute the complete entity. In particular, never transfer
        # a binding from 'foo' to 'foo-bar' or from a price to a product.
        cleaned = _clean_heading(label)
        if _slug(cleaned) == _slug(self.subject):
            return "{subject}"
        for suffix in (" documentation", " docs", " manual", " releases", " package", " details"):
            if cleaned.casefold().endswith(suffix) and _slug(cleaned[:-len(suffix)]) == _slug(self.subject):
                return "{subject}" + suffix
        if self.kind == "docs":
            sep = re.match(r"^(.+?)\s+([—–-])\s+.+$", cleaned)
            if sep and _slug(sep[1]) == _slug(self.subject):
                return f"{{subject}} {sep[2]} *"
        return None

    def directory_label(self, label: str) -> bool:
        """A category noun can guide discovery, but can never identify the destination."""
        words = re.findall(r"[a-z]+", label.casefold())
        return bool(words and words[-1] in _FAMILIES.get(self.kind, ()))


def _path_stems(path: str) -> set[str]:
    stems = set()
    for seg in path.split("/"):
        if not seg:
            continue
        low = seg.casefold()
        stems.add(low)
        if low.endswith((".html", ".htm")):
            stems.add(low.rsplit(".", 1)[0])
    return stems


def _bind(start: str, urls: frozenset[str], kind: str, subject: str) -> Capability | str | None:
    start_parts = urlsplit(start)
    origin = start_parts[:2]
    site_tokens = set((start_parts.hostname or "").casefold().split(".")) | _path_stems(start_parts.path)
    direct_candidates = []
    context_candidates = []
    family_words = _FAMILIES.get(kind, set())
    for url in urls:
        parts = urlsplit(url)
        if parts[:2] != origin or volatility(url) == "high" or _blocked_url(url):
            continue
        segments = parts.path.split("/")
        matched = [(i, slot) for i, seg in enumerate(segments) if (slot := _match_segment(seg, subject))]
        if len(matched) != 1:
            continue
        idx, slot = matched[0]
        template_segments = list(segments)
        template_segments[idx] = slot
        cap = Capability(kind, subject, url, "/".join(template_segments))
        if kind == "page":
            direct_candidates.append(cap)
        elif family_words.intersection(_path_stems(parts.path)):
            direct_candidates.append(cap)
        elif family_words.intersection(site_tokens):
            context_candidates.append(cap)
    candidates = direct_candidates or context_candidates
    if kind == "page" and len(candidates) > 1:
        # A linked directory index is not in competition with its own
        # descendants. Never choose between independent matching branches.
        indexes = [c for c in candidates if c.template.endswith("/{subject}/")]
        if len(indexes) == 1 and all(c.target.startswith(indexes[0].target) for c in candidates):
            candidates = indexes
    if len(candidates) > 1:
        return None
    if kind == "page":
        # Infer an unnamed slot only if another approved page has the same shape.
        if not candidates or not any(url != candidates[0].target and urlsplit(url)[:2] == origin
                                     and volatility(url) != "high" and not _blocked_url(url)
                                     and candidates[0].is_sibling(url) for url in urls):
            return subject
    return candidates[0] if candidates else None


def task_intent(task: str, start: str) -> tuple[str, str] | None:
    """Parse the requested family and subject independently of any known URLs."""
    if not 1 <= len(task) <= 500 or external_commit_intent(task):
        return None
    text = " ".join(task.split()).rstrip("?.")
    if manual := _OPEN_MANUAL.fullmatch(text):
        return "docs", manual[1]
    goal = _PREFIX.sub("", text, count=1)
    if goal.casefold().endswith(" on pypi"):
        if urlsplit(start).hostname != "pypi.org":
            return None
        goal = goal[:-8]
    for kind, pattern in _INTENTS:
        match = re.fullmatch(pattern, goal, re.I | re.ASCII)
        if match:
            return kind, match[1]
    if re.match(r"^(?:please )?(?:open|visit|go to|read) ", text, re.I) and 1 <= len(goal) <= 100:
        return "page", goal
    return None


def resolve_task(task: str, start: str, urls: frozenset[str]) -> Capability | str | None:
    """A typed destination, an explicit page heading, or no confident match."""
    intent = task_intent(task, start)
    return _bind(start, urls, *intent) if intent else None
