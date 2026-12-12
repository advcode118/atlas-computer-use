"""Shared read-only live I/O for the compass_heldout_v2 verifiers.

Every task page is fetched with HTTP GET only after its origin's robots.txt
allows it. robots.txt is fail-closed: 200 is parsed, 404/410 means "no rules",
and any other status or a network error fails the check. No verifier in this
suite renders pages, submits forms, or makes an LLM/API call.
"""

from __future__ import annotations

import html as htmllib
import re
import urllib.robotparser
from urllib.parse import urlsplit

import httpx

UA = "CompassHeldoutV2Verification/1.0 (read-only; contact: verification@localhost.invalid)"
client = httpx.Client(timeout=40, follow_redirects=True, headers={"User-Agent": UA})
robots_log: dict[str, str] = {}
_robots: dict[str, urllib.robotparser.RobotFileParser] = {}
_html: dict[str, str] = {}
_text: dict[str, str] = {}


def robots_allow(url: str) -> None:
    parts = urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"
    if origin not in _robots:
        try:
            r = client.get(origin + "/robots.txt")
        except httpx.HTTPError as exc:
            raise AssertionError(
                f"robots fail-closed: {origin}/robots.txt fetch error {exc!r}"
            ) from exc
        rp = urllib.robotparser.RobotFileParser()
        if r.status_code == 200:
            rp.parse(r.text.splitlines())
            robots_log[origin] = "robots.txt 200, rules parsed"
        elif r.status_code in (404, 410):
            rp.allow_all = True
            robots_log[origin] = f"robots.txt {r.status_code}, no rules published"
        else:
            raise AssertionError(
                f"robots fail-closed: {origin}/robots.txt returned {r.status_code}"
            )
        _robots[origin] = rp
    if not _robots[origin].can_fetch(UA, url):
        raise AssertionError(f"robots disallow {url}")


def get_html(url: str) -> str:
    """GET a URL once and return decoded text; despite the name, plain text is fine."""
    if url not in _html:
        robots_allow(url)
        r = client.get(url)
        if r.status_code != 200:
            raise AssertionError(f"{url} returned {r.status_code}")
        if str(r.url) != url:
            robots_allow(str(r.url))
        _html[url] = r.text
    return _html[url]


def visible_text(raw: str) -> str:
    raw = re.sub(r"<script\b[^>]*>.*?</script\s*>", " ", raw, flags=re.S | re.I)
    raw = re.sub(r"<style\b[^>]*>.*?</style\s*>", " ", raw, flags=re.S | re.I)
    return htmllib.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw))).strip()


def text(url: str) -> str:
    if url not in _text:
        _text[url] = visible_text(get_html(url))
    return _text[url]
