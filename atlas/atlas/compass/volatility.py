"""Conservative route and live-page policy for read-only navigation hints."""
from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

_SOCIAL = {"facebook.com", "instagram.com", "linkedin.com", "news.ycombinator.com", "reddit.com", "tiktok.com",
           "twitter.com", "x.com", "youtube.com", "bsky.app", "threads.net"}
_HIGH_ROUTE = re.compile(
    r"(?<![a-z0-9])(?:feeds?|social|timeline|for[-_ ]?you|personali[sz]ed|recommendations?|"
    r"trending|search(?:results)?|results?|account|dashboard|profile|inbox|notifications|newsfeed)(?![a-z0-9])"
)
_HIGH_PAGE = re.compile(
    r"\b(?:your (?:feed|timeline|account)|personal(?:is|iz)ed|recommended for|"
    r"search results|results for|sign out|log out|welcome back)\b", re.I
)
_FOR_YOU = re.compile(r"\bfor you\b", re.I)
_PERSONAL = re.compile(
    r"\b(?:recommend\w*|suggest\w*|curated|selected|chosen|picked|tailored|personal\w*|customized|"
    r"based on your|your (?:interests|activity|history|preferences)|just for you)\b", re.I
)


def _manual_sentence(node: str, paragraph: str) -> int:
    """Only count inline, lower-case prose. A label or a recommendation is not prose."""
    if _PERSONAL.search(paragraph):
        return 0
    # Require continuous prose before the phrase and either sentence
    # punctuation or an infinitive clause, never a free-standing label.
    return len(re.findall(r"\b(?:[\w'-]+\s+){5,}for you(?=[.,;:](?:\s|$)|\s+to\s+[a-z]+\b)", node))


def volatility(url: str, visible: str = "") -> str:
    """URL risk is a floor. An unrecognized route is not presumed stable."""
    return _classify(url, visible, 0)


def _classify(url: str, visible: str, manual_sentences: int) -> str:
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").casefold().rstrip(".")
    except ValueError:
        return "high"
    path = unquote(parts.path).casefold()
    text = " ".join(visible.split())
    # The default is still a veto on every occurrence. Only the static manual
    # renderer can establish how many are prose rather than UI or feed labels.
    occurrences = len(_FOR_YOU.findall(text))
    if (not host or parts.scheme not in {"http", "https"} or parts.username is not None
            or parts.query or parts.fragment or "%" in path
            or any(host == site or host.endswith("." + site) for site in _SOCIAL)
            or _HIGH_ROUTE.search(host + "/" + path) or _HIGH_PAGE.search(text)
            or occurrences != manual_sentences):
        return "high"
    if host.startswith("docs.") or re.search(r"/(?:docs|reference|standards|archive)(?:/|$)", path):
        return "low"
    return "medium"


def table_drift(expected: tuple[str, ...], observed: tuple[str, ...] | None, field: str) -> str:
    """Both sets are ordered Chromium columnheader labels at the same route."""
    if not observed or not expected or observed[0] != expected[0] or field not in expected[1:] or field not in observed[1:]:
        return "mismatch"
    return "match" if expected == observed else "partial"
