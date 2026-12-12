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
    r"\b(?:for you|your (?:feed|timeline|account)|personal(?:is|iz)ed|recommended for|"
    r"search results|results for|sign out|log out|welcome back)\b", re.I
)


def volatility(url: str, visible: str = "") -> str:
    """URL risk is a floor. An unrecognized route is not presumed stable."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").casefold().rstrip(".")
    except ValueError:
        return "high"
    path = unquote(parts.path).casefold()
    if (not host or parts.scheme not in {"http", "https"} or parts.username is not None
            or parts.query or parts.fragment or "%" in path
            or any(host == site or host.endswith("." + site) for site in _SOCIAL)
            or _HIGH_ROUTE.search(host + "/" + path) or _HIGH_PAGE.search(" ".join(visible.split()))):
        return "high"
    if host.startswith("docs.") or re.search(r"/(?:docs|reference|standards|archive)(?:/|$)", path):
        return "low"
    return "medium"


def table_drift(expected: tuple[str, ...], observed: tuple[str, ...] | None, field: str) -> str:
    """Both sets are ordered Chromium columnheader labels at the same route."""
    if not observed or not expected or observed[0] != expected[0] or field not in expected[1:] or field not in observed[1:]:
        return "mismatch"
    return "match" if expected == observed else "partial"
