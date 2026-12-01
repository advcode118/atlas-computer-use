"""Shared read-only live I/O for the compass_heldout_v1 verifiers.

Every task page is fetched with HTTP GET (or rendered in headless Chromium with
all non-GET requests aborted) only after its origin's robots.txt allows it.
robots.txt is fail-closed: 200 is parsed, 404/410 means "no rules", and any
other status (403, 429, 5xx, ...) or a network error fails the check. Only task
paths are robots-checked; third-party assets a rendered page loads itself (CDN
scripts and styles) are not task paths.
"""
from __future__ import annotations

import html as htmllib
import re
import urllib.robotparser
from urllib.parse import urlsplit

import httpx

UA = "Mozilla/5.0 CompassHeldoutVerification/1.0"
client = httpx.Client(timeout=30, follow_redirects=True, headers={"User-Agent": UA})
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
            raise AssertionError(f"robots fail-closed: {origin}/robots.txt fetch error {exc!r}") from exc
        rp = urllib.robotparser.RobotFileParser()
        if r.status_code == 200:
            rp.parse(r.text.splitlines())
            robots_log[origin] = "robots.txt 200, rules parsed"
        elif r.status_code in (404, 410):
            rp.allow_all = True
            robots_log[origin] = f"robots.txt {r.status_code}, no rules published"
        else:
            raise AssertionError(f"robots fail-closed: {origin}/robots.txt returned {r.status_code}")
        _robots[origin] = rp
    if not _robots[origin].can_fetch(UA, url):
        raise AssertionError(f"robots disallow {url}")


def get_html(url: str) -> str:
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


def render_datatable_pages(url: str) -> tuple[list[list[list[str]]], list[str]]:
    """Render a client-side DataTable and walk its pagination read-only.

    Returns (rows per page, body text per page). Clicks only client-side
    pagination links; every non-GET request is aborted.
    """
    robots_allow(url)
    from playwright.sync_api import sync_playwright

    pages: list[list[list[str]]] = []
    bodies: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(user_agent=UA)
        page.route("**/*", lambda route: route.abort() if route.request.method != "GET" else route.continue_())
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_selector("#demo tr", timeout=15000)
        labels = [x.strip() for x in page.locator(".dataTables_paginate a").all_inner_texts()]
        numbers = [x for x in labels if x.isdigit()]
        for n in numbers:
            if n != numbers[0]:
                page.locator(".dataTables_paginate a", has_text=n).first.evaluate("(el) => el.click()")
                page.wait_for_function(
                    "(n) => { const a = document.querySelector('.dataTables_paginate .paginate_button.current, .dataTables_paginate .active a, .dataTables_paginate .active'); return a && a.textContent.trim() === n; }",
                    arg=n, timeout=10000)
                page.wait_for_timeout(300)
            pages.append([r.split("\t") for r in page.locator("#demo tr").all_inner_texts()])
            bodies.append(page.inner_text("body"))
        browser.close()
    return pages, bodies
