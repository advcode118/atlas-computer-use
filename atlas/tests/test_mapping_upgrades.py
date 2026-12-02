"""Offline coverage for generic first-contact mapping structure upgrades."""
from __future__ import annotations

import http.server
import importlib
import json
import threading
import time
import urllib.parse

import pytest

from atlas import automap, cluster, crawl, mapper, nollm_map, siteprobe, store, verify

QUIET = lambda *a, **k: None  # noqa: E731


def test_probe_term_substitution_is_whole_value_or_path_segment_only():
    url, ok = crawl.substitute_probe_term("https://ex.test/search?q=getting+started&x=1", "getting started")
    assert ok and url == "https://ex.test/search?q={query}&x=1"
    url, ok = crawl.substitute_probe_term("https://ex.test/search/getting%20started", "getting started")
    assert ok and url == "https://ex.test/search/{query}"
    _, ok = crawl.substitute_probe_term("https://ex.test/search?q=xxgetting+startedxx", "getting started")
    assert not ok
    _, ok = crawl.substitute_probe_term("https://getting-started.example.test/q", "getting-started")
    assert not ok  # never rewrite a hostname or substring


def test_template_forms_preserves_hidden_inputs_and_action_gets_result_template():
    digest = {"url": "https://shop.test/", "forms": [{
        "sel": "form#search", "method": "get", "action": "/search",
        "inputs": [{"type": "search", "name": "q", "sel": "form#search input#q", "label": "Search"}],
        "hidden": [["locale", "en"], ["view", "full"]], "submit": "button", "submit_text": "Go"}]}
    form, = mapper.template_forms(digest)
    assert form["hidden"] == [["locale", "en"], ["view", "full"]]

    crawl_data = {"pages": [digest], "probes": [{
        "source_page": "https://shop.test/", "form_action": "/search", "form_sel": "form#search",
        "input_sel": "form#search input#q", "term": "lamp", "landed_url": "https://shop.test/search?q=lamp&page=1"}]}
    actions = [{"kind": "form", "source_page": "https://shop.test/", "form_action": "/search",
                "form_selector": "form#search", "input_selector": "form#search input#q"}]
    out = mapper.enrich_site_actions(actions, crawl_data)
    assert out[0]["result_url_template"] == "https://shop.test/search?q={query}&page=1"
    assert out[0]["hidden_inputs"] == [["locale", "en"], ["view", "full"]]


def test_url_param_metadata_is_deterministic_and_conservative():
    t = {"patterns": ["/items/{p}?page={n}"], "regexes": [r"^/items/(?P<p>[^/]+)\?.*$"],
         "examples": ["https://ex.test/items/red-shoes?page=2", "https://ex.test/items/blue-shoes?page=3"]}
    params = {p["slot"]: p for p in mapper.url_param_metadata(t)}
    assert params["p"]["location"] == "path" and params["p"]["type"] == "slug"
    assert params["p"]["example"] == "red-shoes" and params["p"]["derivable"] is True
    assert params["p"]["transform"] == "lowercase_hyphens"
    assert params["n"]["location"] == "query" and params["n"]["type"] == "numeric"
    assert params["n"]["derivable"] is False


def _digest_for_html(html):
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_content(html)
            return page.evaluate(crawl.DIGEST_JS)
        finally:
            browser.close()


def test_digest_semantic_tables_kv_terminal_artifacts_and_pagination():
    html = """<html><head><base href='https://ex.test/'></head><body><main>
      <h1>Inventory listing of useful test fixtures with enough content</h1>
      <table id='stock'><thead><tr><th>Part</th><th>Aisle</th><th>Count</th></tr></thead><tbody>
      <tr><td>Gasket</td><td>A-17</td><td>8</td></tr><tr><td>Washer</td><td>C-12</td><td>24</td></tr>
      <tr><td>Bracket</td><td>B-03</td><td></td></tr></tbody></table>
      <dl id='spec'><div><dt>Material</dt><dd>Steel</dd></div><div><dt>Weight</dt><dd>2kg</dd></div><div><dt>Finish</dt><dd>Zinc</dd></div></dl>
      <table id='facts'><tbody><tr><td>Colour</td><td>Blue</td></tr><tr><td>Width</td><td>4cm</td></tr><tr><td>Depth</td><td>8cm</td></tr></tbody></table>
      <ul><li><a href='/files/stock.zip'>Download archive</a> <span>2026-01-04</span> <span>12 MB</span></li></ul>
      <nav class='pagination'><a rel='next' aria-label='Next page' href='/page/2'>Next</a><a href='/page/3'>3</a></nav>
    </main></body></html>"""
    digest = _digest_for_html(html)
    rows = next(g for g in digest["item_groups"] if g["item_sel"].endswith(" > tr") and g.get("table_headers"))
    assert rows["table_headers"] == ["Part", "Aisle", "Count"]
    assert [(f.get("name"), f.get("column_index"), f.get("header")) for f in rows["fields"][:3]] == [
        ("part", 0, "Part"), ("aisle", 1, "Aisle"), ("count", 2, "Count")]
    kv_rows = [tuple(row) for table in digest["kv_tables"] for row in table["rows"]]
    assert ("Material", "Steel") in kv_rows and ("Colour", "Blue") in kv_rows
    artifact = next(a for a in digest["terminal_artifacts"] if a["url"].endswith("/files/stock.zip"))
    assert artifact["extension"] == "zip" and artifact["date"] == "2026-01-04" and artifact["size"] == "12 MB"
    assert any(h["kind"] == "next" and h["rel"] == "next" and h["suffix"] == "[rel~=next]" for h in digest["pagination"])
    assert any(h["kind"] == "page" and h["numeric"] for h in digest["pagination"])


def _listing_page(url, other, hints):
    return {"url": url, "status": 200, "title": "List", "shape": "list", "skeleton": ["main", "ul.items"],
            "network": [], "forms": [], "headings": [], "text_leaves": [], "kv_tables": [],
            "item_groups": [{"item_sel": "ul.items > li", "count": 3, "sample_text": "one", "second_text": "two",
                             "fields": [{"rel": "a", "tag": "a", "text": "one"}]}],
            "link_groups": [{"sel": "nav.pagination a", "hrefs": [other], "texts": ["2"], "pagination": hints}]}


def test_cluster_and_zero_model_map_expose_next_page_connector():
    urls = ["https://ex.test/list/1", "https://ex.test/list/2"]
    hint = {"kind": "next", "text": "2", "rel": "", "aria": "Next page", "numeric": True,
            "pager": True, "suffix": "[aria-label*=\"next\" i]"}
    pages = [_listing_page(urls[0], urls[1], [hint]), _listing_page(urls[1], urls[0], [hint])]
    template = {"id": "list", "patterns": ["/list/{n}"], "regexes": [r"^/list/(?P<n>\d+)$"],
                "examples": urls, "n_instances": 2, "uncertain": [], "_members": [0, 1]}
    connectors = cluster.build_connectors(pages, [template])
    assert connectors[0]["pagination_kind"] == "next_page"
    assert connectors[0]["pagination"]["evidence"][0]["numeric"] is True

    template = {**template, "fingerprint": {}}
    label = nollm_map.label_template(template, {p["url"]: p for p in pages}, connectors)
    conn, = label["connectors"]
    assert conn["role"] == "next_page" and conn["name"] == "next_page"

    hints = [{"kind": "page", "text": "2", "numeric": True, "href": "https://ex.test/list/2"},
             {"kind": "page", "text": "2", "numeric": True, "href": "https://ex.test/list/2#duplicate"},
             {"kind": "page", "text": "3", "numeric": True, "href": "https://ex.test/list/3"}]
    assert crawl.choose_next_page({"url": "https://ex.test/list/1", "pagination": hints}) == "https://ex.test/list/2"
    assert crawl.choose_next_page({"url": "https://ex.test/list/2", "pagination": hints}) == "https://ex.test/list/3"


def test_post_forms_are_never_probed():
    class Page:
        url = "https://ex.test/"

        def goto(self, *a, **k):
            raise AssertionError("POST forms must never be navigated or submitted")

    digest = {"url": "https://ex.test/", "forms": [{"method": "post", "sel": "form#login", "action": "/login",
              "inputs": [{"type": "text", "name": "q", "sel": "input#q", "visible": True}]}]}
    assert crawl.probe_forms(Page(), None, digest, ["x"], deadline=time.monotonic() + 5) == []


class MappingHandler(http.server.BaseHTTPRequestHandler):
    hits = []

    def log_message(self, *args):
        pass

    def _send(self, body, ctype="text/html"):
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        type(self).hits.append(self.path)
        if self.path == "/robots.txt":
            return self._send("User-agent: *\nDisallow: /private\n", "text/plain")
        if self.path == "/page/2":
            return self._send("<html><body><main><h1>Page two</h1><ul><li>a</li><li>b</li><li>c</li></ul></main></body></html>")
        if self.path == "/regular":
            return self._send("<html><body><main><h1>Regular</h1><p>ordinary content</p></main></body></html>")
        return self._send("""<html><body><main><h1>Root listing with enough content for a digest</h1>
          <nav class='pagination'><a rel='next' href='/page/2'>Next</a></nav>
          <a href='/regular'>Regular</a><a href='/private'>Private</a><a href='/file.zip'>Archive</a>
          </main></body></html>""")


def test_crawl_prioritizes_one_next_link_records_robots_blocks_and_never_crawls_artifacts():
    MappingHandler.hits = []
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), MappingHandler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        root = f"http://127.0.0.1:{server.server_port}/"
        cfg = {"base_url": root, "seeds": [root], "allow": r"^http://127\.0\.0\.1:", "deny": r"(?!)",
               "max_pages": 3, "per_shape": 5, "delay_s": 0.0, "probe_terms": [], "crawl_budget_s": 8.0,
               "min_pages": 1, "settle_ms": 50, "block_media": True}
        try:
            data = crawl.crawl("mapping-upgrades.test", cfg, log=QUIET)
        finally:
            server.shutdown()
            worker.join()
    assert [urllib.parse.urlparse(p["url"]).path for p in data["pages"][:2]] == ["/", "/page/2"]
    assert data["blocks"] == [{"kind": "robots_disallowed", "url": root + "private",
                               "stage": "discovered_link", "evidence": "robots.txt disallow rule"}]
    assert not any(p["url"].endswith("/private") or p["url"].endswith("/file.zip") for p in data["pages"])
    assert not any(path == "/private" or path == "/file.zip" for path in MappingHandler.hits)


def test_deadline_caps_probe_and_verify_and_fast_singleton_does_not_reload(monkeypatch):
    assert 0 < crawl._timeout_ms(30000, time.monotonic() + 0.05) <= 50

    class Page:
        url = "https://ex.test/"
        goto_count = 0

        def goto(self, *a, **k):
            self.goto_count += 1

    form = {"method": "get", "sel": "form#s", "action": "/search",
            "inputs": [{"type": "search", "sel": "input#q", "name": "q", "visible": True}]}
    fake = Page()
    assert crawl.probe_forms(fake, None, {"url": "https://ex.test/", "forms": [form]}, ["x"],
                             deadline=time.monotonic() - 0.01) == []
    assert fake.goto_count == 0

    class NoContextBrowser:
        def new_context(self, **kwargs):
            raise AssertionError("fast singleton verification must not reload the training page")

    label = {"fields": [{"name": "title", "selector": "h1", "attr": "text", "seen": "1/1"}],
             "lists": [], "kv": [], "connectors": [], "uncertain": []}
    res = verify.verify_template({"id": "item", "examples": ["https://ex.test/item/a"], "uncertain": []},
                                 label, [], ["https://ex.test/item/a"], log=QUIET,
                                 browser=NoContextBrowser(), fast=True, max_pages=1)
    assert res["held_out"] is False and res["verified_on"] == 0 and res["browser_verified"] is False
    assert res["fields"][0]["name"] == "title"

    def no_browser_launch():
        raise AssertionError("fast crawl-evidence verification must not even launch a browser")

    monkeypatch.setattr(verify, "sync_playwright", no_browser_launch)
    reused = verify.verify_template({"id": "item", "examples": ["https://ex.test/item/a"], "uncertain": []},
                                    label, [], ["https://ex.test/item/a"], log=QUIET, fast=True, max_pages=1)
    assert reused["verification"] == "crawl_evidence"

    class ContextBrowser:
        def new_context(self, **kwargs):
            raise AssertionError("no verification browser work after budget exhaustion")

    skipped = verify.verify_template({"id": "item", "examples": ["https://ex.test/item/a"], "uncertain": []},
                                     label, [], ["https://ex.test/item/a"], log=QUIET,
                                     browser=ContextBrowser(), deadline=time.monotonic() - 0.01)
    assert skipped["truncated"] == "budget" and skipped["verified_on"] == 0


def test_siteprobe_reads_bounded_body_challenge_and_reports_structured_detail():
    real_probe = importlib.reload(siteprobe)  # undo the offline conftest probe stub for this unit test
    real_probe._CACHE.clear()
    body = "<html><head><title>Normal title</title></head><body>" + "x" * 100 + " Verify you are human</body></html>"
    p = real_probe.probe("https://challenge.test/", fetch=lambda url: (403, body))
    assert p["verdict"] == "bot_challenge"
    assert p["external_detail"]["kind"] == "bot_challenge"
    assert p["external_detail"]["status"] == 403
    assert p["external_detail"]["stage"] == "probe"
    assert "Verify you are human" in p["external_detail"]["evidence"]
    long_body = "<title>Normal</title>" + "x" * real_probe.BODY_LIMIT + "captcha"
    q = real_probe.probe("https://outside-limit.test/", fetch=lambda url: (200, long_body))
    assert q["verdict"] == "ok"


def test_automap_preserves_external_string_and_adds_detail(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None, raising=False)
    monkeypatch.setattr(store, "EXPORT", tmp_path / "maps")
    monkeypatch.setattr(store, "EXPORT_PRIVATE", tmp_path / "maps_private")
    pre = {"url": "https://down.test/", "status": 503, "title": "Unavailable", "error": "",
           "verdict": "site_down", "evidence": "Unavailable"}
    monkeypatch.setattr(siteprobe, "probe", lambda url: pre)
    monkeypatch.setattr(siteprobe, "_CACHE", {})
    m, info = automap.ensure_map("down.test", "https://down.test/", log=QUIET)
    assert m is None and info["external"].startswith("site_down: HTTP 503")
    assert info["external_detail"] == {"kind": "site_down", "status": 503, "url": "https://down.test/",
                                       "stage": "pre_crawl", "evidence": "Unavailable"}
    assert info["blocks"] == []


    monkeypatch.setattr(mapper, "DATA", tmp_path)
    block = {"kind": "robots_disallowed", "url": "https://down.test/private", "stage": "discovered_link",
             "evidence": "robots.txt disallow rule"}
    (tmp_path / "crawl_down.test.json").write_text(json.dumps({"pages": [], "blocks": [block]}), encoding="utf-8")
    m2 = {"site": "down.test", "base_url": "https://down.test/", "templates": [], "pages": [], "links": [],
              "connectors": [], "site_actions": []}
    v = store.save("down.test", m2, None, [], 0.0)
    store.activate("down.test", v)
    got, info2 = automap.ensure_map("down.test", "https://down.test/", log=QUIET)
    assert got and info2["blocks"] == [block]
