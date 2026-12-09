"""Regression coverage for the pure-Python static automap bootstrap path."""
from __future__ import annotations

import re
import time
from html.parser import HTMLParser
from html.parser import HTMLParser

import httpx

from atlas import automap, siteprobe

_REAL_PROBE = siteprobe.probe


class _ReferenceHTMLParser(automap._StaticHTMLParser):
    def updatepos(self, i, j):
        return HTMLParser.updatepos(self, i, j)

    def parse_starttag(self, i):
        return HTMLParser.parse_starttag(self, i)

    def parse_endtag(self, i):
        return HTMLParser.parse_endtag(self, i)


def _tree(node):
    return (node.tag, node.attrs, node.text_parts, [_tree(child) for child in node.children])


def _find(node, tag):
    if node.tag == tag:
        return node
    return next((found for child in node.children if (found := _find(child, tag)) is not None), None)


def test_fast_static_parser_matches_stdlib_parser_on_edge_cases():
    cases = [
        '<tr><td>x</td></tr>', '<a href="a>b">x</a>', '<custom-tag>x</custom-tag>',
        '<script>if(a<b)x()</script><p>z</p>', '<plaintext><b>x</b>',
        '<br/><img src=x>', '</><p>x</p>', '<x=foo>y</x=foo>',
        '<a href="unterminated>', '<div><span>x</div>y', '&amp;<p title="&amp;">x</p>',
    ]
    for body in cases:
        fast = automap._StaticHTMLParser()
        fast.feed(body)
        fast.close()
        reference = _ReferenceHTMLParser()
        reference.feed(body)
        reference.close()
        assert _tree(fast.root) == _tree(reference.root)


def test_fast_static_parser_supports_python_311_htmlparser_internals(monkeypatch):
    body = ("<html><head><title>Example &amp; Title</title></head><body><div>"
            "<p>Ordinary &amp; text</p>"
            "<script><b>raw</b> &amp; script</script>"
            "<style><b>raw</b> &amp; style</style>"
            "<textarea>alpha &amp; beta</textarea>"
            "</div></body></html>")
    normal = automap._StaticHTMLParser()
    normal.feed(body)
    normal.close()

    def py311_set_cdata_mode(self, elem):
        self.cdata_elem = elem.lower()
        self.interesting = re.compile(r"</\s*%s\s*>" % self.cdata_elem, re.I)

    monkeypatch.setattr(HTMLParser, "set_cdata_mode", py311_set_cdata_mode)
    monkeypatch.delattr(HTMLParser, "RCDATA_CONTENT_ELEMENTS", raising=False)
    simulated = automap._StaticHTMLParser()
    if hasattr(simulated, "scripting"):
        delattr(simulated, "scripting")
    simulated.feed(body)
    simulated.close()

    assert _tree(simulated.root) == _tree(normal.root)
    script = _find(simulated.root, "script")
    style = _find(simulated.root, "style")
    textarea = _find(simulated.root, "textarea")
    title = _find(simulated.root, "title")
    assert script is not None and "".join(script.text_parts) == "<b>raw</b> &amp; script"
    assert style is not None and "".join(style.text_parts) == "<b>raw</b> &amp; style"
    assert textarea is not None and "".join(textarea.text_parts) == "alpha & beta"
    assert title is not None and "".join(title.text_parts) == "Example & Title"


def test_html_bootstrap_page_250kb_3000_link_directory_stays_fast():
    rows = "".join(
        f'<tr><td><a href="pkg-{i}.tar.gz">pkg-{i}.tar.gz</a></td><td>2026-01-01</td><td>1K</td></tr>'
        for i in range(3000)
    )
    body = ("<!doctype html><html><head><title>Index of /releases</title></head><body>"
            "<main><h1>Index of /releases</h1><table>" + rows + "</table>"
            "<p>Static release directory with checksums and archive links.</p>"
            "</main></body></html>")
    assert len(body) >= 250_000

    page = None
    why = ""
    elapsed = plain_parse = float("inf")
    for _ in range(5):
        start = time.perf_counter()
        page, why = automap._html_bootstrap_page(
            body, "https://example.test/releases/", "https://example.test/releases/", "text/html")
        elapsed = min(elapsed, time.perf_counter() - start)
        start = time.perf_counter()
        HTMLParser().feed(body)
        plain_parse = min(plain_parse, time.perf_counter() - start)

    assert why == ""
    assert page is not None
    assert len(page["links"]) == 120
    assert len(page["terminal_artifacts"]) == 120
    assert page["links"][0]["href"] == "https://example.test/releases/pkg-0.tar.gz"
    assert page["title"] == "Index of /releases"
    assert page["tables"] and page["item_groups"]
    # Normally about 2.3x one bare parse; rescanning the document per link costs far more. A slow CI machine
    # slows both, so the fixed limit only has to hold on a fast one.
    assert elapsed < max(0.15, 4 * plain_parse)


def test_html_bootstrap_redacts_sensitive_values():
    body = """<html><body><main><form action="/login" method="post">
      <input type="hidden" name="csrf_token" value="secret-hidden">
      <input type="hidden" name="page" value="2">
      <label for="u">User</label><input id="u" name="u" value="alice">
      <input type="password" name="password" value="secret-password">
      <input type="submit" value="Sign in">
    </form><p>Visible account sign in form with enough static text to digest.</p></main></body></html>"""

    page, why = automap._html_bootstrap_page(
        body, "https://example.test/login", "https://example.test/login", "text/html")

    assert why == "" and page is not None
    form = page["forms"][0]
    assert [item[0] for item in form["hidden"]] == ["page"]
    password = next(item for item in form["inputs"] if item["type"] == "password")
    assert password["value"] == ""


def test_siteprobe_streams_and_bounds_large_text_bodies(monkeypatch):
    monkeypatch.setattr(siteprobe, "PROBE_BODY_MAX_CHARS", 100)
    siteprobe._CACHE.clear()
    chunk_count = 0

    class StreamResponse:
        status_code = 200
        headers = {"content-type": "text/plain; charset=utf-8"}
        encoding = "utf-8"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_bytes(self):
            nonlocal chunk_count
            for _ in range(100):
                chunk_count += 1
                yield b"x" * 100

    class StreamClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def stream(self, method, url):
            assert method == "GET"
            return StreamResponse()

    monkeypatch.setattr(httpx, "Client", StreamClient)
    out = _REAL_PROBE("https://bounded.test/large.txt")

    assert out["status"] == 200
    assert len(out["body_text"]) == 100
    assert chunk_count == 4
    siteprobe._CACHE.clear()
