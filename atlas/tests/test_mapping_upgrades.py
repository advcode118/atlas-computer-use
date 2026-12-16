"""Offline coverage for generic first-contact mapping structure upgrades."""
from __future__ import annotations

import http.server
import importlib
import json
import threading
import time
import urllib.parse

import pytest

from atlas import automap, cluster, crawl, mapper, nollm_map, siteprobe, sites, store, verify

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

    targeted, ok = crawl.substitute_probe_term("https://ex.test/search?q=lamp&page=lamp&locale=lamp", "lamp",
                                               input_name="q")
    assert ok and targeted == "https://ex.test/search?q={query}&page=lamp&locale=lamp"
    untargeted, ok = crawl.substitute_probe_term("https://ex.test/search?page=lamp", "lamp", input_name="q")
    assert not ok and untargeted.endswith("page=lamp")
    plus_path, ok = crawl.substitute_probe_term("https://ex.test/search/getting+started", "getting started")
    assert not ok and plus_path.endswith("getting+started")  # '+' is literal in a URL path
    plus_literal, ok = crawl.substitute_probe_term("https://ex.test/search/getting+started", "getting+started")
    assert ok and plus_literal == "https://ex.test/search/{query}"


def test_template_forms_preserves_hidden_inputs_and_action_gets_result_template():
    digest = {"url": "https://shop.test/", "forms": [{
        "sel": "form#search", "method": "get", "action": "/search",
        "inputs": [{"type": "search", "name": "q", "sel": "form#search input#q", "label": "Search"}],
        "hidden": [["locale", "en"], ["view", "full"]], "submit": "button", "submit_text": "Go"}]}
    form, = mapper.template_forms(digest)
    assert form["hidden"] == [["locale", "en"], ["view", "full"]]

    crawl_data = {"site": "shop.test", "base_url": "https://shop.test/", "pages": [digest], "probes": [{
        "source_page": "https://shop.test/", "form_action": "/search", "form_sel": "form#search",
        "input_sel": "form#search input#q", "input_name": "q", "term": "lamp",
        "landed_url": "https://shop.test/search?q=lamp&page=1",
        "landing_method": "GET", "landing_status": 200, "landing_content_type": "text/html",
        "landing_same_host": True, "landing_in_scope": True, "landing_html": True,
        "landing_robots_allowed": True, "landing_ok": True,
        "submit_documents": [{"method": "GET", "url": "https://shop.test/search?q=lamp&page=1",
                              "status": 200, "ctype": "text/html"}]}]}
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
    assert artifact["ext"] == "zip" and artifact["date"] == "2026-01-04" and artifact["size"] == "12 MB"
    assert any(h["kind"] == "next" and h["rel"] == "next" and h["suffix"] == "[rel~=next]" for h in digest["pagination"])
    assert any(h["kind"] == "page" and h["numeric"] for h in digest["pagination"])


def test_digest_hidden_values_pagination_attributes_and_download_artifacts_are_conservative():
    long_value = "x" * 121
    html = f"""<html><head><base href='https://ex.test/'></head><body><main>
      <h1>Forms and downloads with enough text to be the page main content</h1>
      <form id='search' method='get' action='/search'>
        <input type='search' name='q' aria-label='Search'>
        <input type='hidden' name='locale' value='en'>
        <input type='hidden' name='view' value='{long_value}'>
        <input type='hidden' name='csrf_token' value='secret-value'>
        <input type='hidden' name='user_email' value='person@example.test'>
        <button>Search</button>
      </form>
      <form id='save' method='post' action='/save'>
        <input type='text' name='title' aria-label='Title'>
        <input type='hidden' name='layout' value='post-secret'>
        <button>Save</button>
      </form>
      <nav class='pagination'><a title='Next page' href='/page/2'>Next</a></nav>
      <a href='/download?id=42' download>Download dataset</a>
    </main></body></html>"""
    digest = _digest_for_html(html)
    get_form = next(f for f in digest["forms"] if f["method"] == "get")
    post_form = next(f for f in digest["forms"] if f["method"] == "post")
    assert get_form["hidden"] == [["locale", "en"], ["view"]]
    assert post_form["hidden"] == [["layout"]]
    assert "secret-value" not in json.dumps(digest) and "person@example.test" not in json.dumps(digest)
    template_get = next(f for f in mapper.template_forms(digest) if f["method"] == "get")
    template_post = next(f for f in mapper.template_forms(digest) if f["method"] == "post")
    assert template_get["hidden"] == [["locale", "en"], ["view"]]
    assert template_post["hidden"] == [["layout"]]

    hint = next(h for h in digest["pagination"] if h["kind"] == "next")
    assert hint["suffix"] == '[title="Next page"]'
    artifact = next(a for a in digest["terminal_artifacts"] if a["url"].endswith("/download?id=42"))
    assert artifact["text"] == "Download dataset" and artifact["ext"] == ""
    group = next(g for g in digest["link_groups"] if any(h.endswith("/download?id=42") for h in g["hrefs"]))
    assert any(group["downloads"])


def test_mapper_publishes_form_result_templates_only_for_checked_html_get_landings():
    digest = {"url": "https://shop.test/", "forms": [{
        "sel": "form#search", "method": "get", "action": "/search",
        "inputs": [{"type": "search", "name": "q", "sel": "input#q", "label": "Search"}]}]}
    base_probe = {"source_page": "https://shop.test/", "form_action": "/search", "form_sel": "form#search",
                  "input_sel": "input#q", "input_name": "q", "term": "lamp",
                  "landed_url": "https://shop.test/search?q=lamp",
                  "landing_method": "GET", "landing_status": 200, "landing_content_type": "text/html",
                  "landing_same_host": True, "landing_in_scope": True, "landing_html": True,
                  "landing_robots_allowed": True, "landing_ok": True,
                  "submit_documents": [{"method": "GET", "url": "https://shop.test/search?q=lamp",
                                        "status": 200, "ctype": "text/html"}]}

    def templates_for(**overrides):
        probe = {**base_probe, **overrides}
        return mapper.probe_result_templates({"site": "shop.test", "base_url": "https://shop.test/",
                                              "pages": [digest], "probes": [probe]})

    assert list(templates_for().values()) == ["https://shop.test/search?q={query}"]
    bad_cases = [
        {"landing_status": 404}, {"landing_content_type": "application/pdf", "landing_html": False},
        {"landing_method": "POST"}, {"landing_robots_allowed": False}, {"landing_robots_allowed": None},
        {"landed_url": "https://evil.test/search?q=lamp", "landing_same_host": False,
         "landing_in_scope": False},
        {"landing_in_scope": False}, {"landing_ok": False}, {"landing_html": False},
    ]
    for overrides in bad_cases:
        assert templates_for(**overrides) == {}, overrides


def test_terminal_artifact_metadata_is_preserved_on_the_durable_map():
    page = {"url": "https://ex.test/", "status": 200, "title": "Files", "headings": [],
            "terminal_artifacts": [{"url": "https://ex.test/download?id=42", "text": "Dataset", "ext": "",
                                     "date": "2026-01-04", "size": "12 MB"}]}
    crawl_data = {"site": "ex.test", "pages": [page], "terminal_artifacts": page["terminal_artifacts"]}
    cfg = {"allow": r"^https://ex\.test/", "deny": r"(?!)"}
    pages, _links = mapper.page_index(crawl_data, cfg, [])
    assert pages[0]["terminal_artifacts"][0]["ext"] == ""
    assert pages[0]["terminal_artifacts"][0]["size"] == "12 MB"
    durable = mapper.terminal_artifact_index(crawl_data)
    assert durable[0]["url"] == "https://ex.test/download?id=42"
    assert durable[0]["text"] == "Dataset" and durable[0]["date"] == "2026-01-04"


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
    last_page_hints = [{"kind": "page", "text": "1", "numeric": True, "href": "https://ex.test/list/1"},
                       {"kind": "page", "text": "2", "numeric": True, "href": "https://ex.test/list/2"}]
    assert crawl.choose_next_page({"url": "https://ex.test/list/2", "pagination": last_page_hints}) is None


def test_post_forms_are_never_probed():
    class Page:
        url = "https://ex.test/"

        def goto(self, *a, **k):
            raise AssertionError("POST forms must never be navigated or submitted")

    digest = {"url": "https://ex.test/", "forms": [{"method": "post", "sel": "form#login", "action": "/login",
              "inputs": [{"type": "text", "name": "q", "sel": "input#q", "visible": True}]}]}
    assert crawl.probe_forms(Page(), None, digest, ["x"], deadline=time.monotonic() + 5) == []

    offsite = {"url": "https://ex.test/", "forms": [{"method": "get", "sel": "form#search", "action": "https://evil.test/search",
              "inputs": [{"type": "search", "name": "q", "sel": "input#q", "visible": True}]}]}
    page = Page()
    assert crawl.probe_forms(page, None, offsite, ["x"], deadline=time.monotonic() + 5) == []

    same_site = {"url": "https://ex.test/", "forms": [{"method": "get", "sel": "form#search", "action": "/search",
                "inputs": [{"type": "search", "name": "q", "sel": "input#q", "visible": True}]}]}
    assert crawl.probe_forms(page, None, same_site, ["x"], deadline=time.monotonic() + 5,
                             action_allowed=lambda url: False) == []


class MappingHandler(http.server.BaseHTTPRequestHandler):
    hits = []

    def log_message(self, *args):
        pass

    def _send(self, body, ctype="text/html", headers=None):
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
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
        if self.path == "/attachment":
            return self._send("%PDF-1.4 fixture", "application/pdf",
                              {"Content-Disposition": "attachment; filename=report.pdf"})
        return self._send("""<html><body><main><h1>Root listing with enough content for a digest</h1>
          <nav class='pagination'><a rel='next' href='/page/2'>Next</a></nav>
          <a href='/regular'>Regular</a><a href='/private'>Private</a><a href='/file.zip'>Archive</a>
          <a href='/attachment'>Attachment</a><a href='/download' download>Extensionless download</a>
          </main></body></html>""")


def test_crawl_prioritizes_one_next_link_records_robots_blocks_and_never_crawls_artifacts():
    MappingHandler.hits = []
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), MappingHandler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        root = f"http://127.0.0.1:{server.server_port}/"
        cfg = {"base_url": root, "seeds": [root], "allow": r"^http://127\.0\.0\.1:", "deny": r"(?!)",
               "max_pages": 5, "per_shape": 5, "delay_s": 0.0, "probe_terms": [], "crawl_budget_s": 8.0,
               "min_pages": 1, "settle_ms": 50, "block_media": True}
        try:
            data = crawl.crawl("mapping-upgrades.test", cfg, log=QUIET)
        finally:
            server.shutdown()
            worker.join()
    assert [urllib.parse.urlparse(p["url"]).path for p in data["pages"][:2]] == ["/", "/page/2"]
    assert data["blocks"] == [{"kind": "robots_disallowed", "url": root + "private",
                               "stage": "discovered_link", "evidence": "robots.txt disallow rule"}]
    assert not any(p["url"].endswith("/private") or p["url"].endswith("/file.zip") or p["url"].endswith("/attachment")
                   for p in data["pages"])
    assert not any(path == "/private" or path == "/file.zip" or path == "/download" for path in MappingHandler.hits)
    assert "/attachment" in MappingHandler.hits  # followed once, then recorded as an artifact rather than a page
    artifact = next(a for a in data["terminal_artifacts"] if a["url"].endswith("/attachment"))
    assert artifact["ext"] == "pdf" and artifact["filename"] == "report.pdf"
    assert any(a["url"].endswith("/download") and a["text"] == "Extensionless download"
               for a in data["terminal_artifacts"])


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
    assert res["held_out"] == 0 and res["verified_on"] == 0 and res["browser_verified"] is False
    assert res["evidence_only"] is True
    assert res["fields"][0]["name"] == "title" and res["fields"][0]["stability"] == 0.0
    assert res["fields"][0]["unverified"] is True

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
    assert skipped["held_out"] == 0


def test_crawl_evidence_singleton_uses_positive_exact_digest_evidence():
    digest = {"url": "https://ex.test/item/a",
              "text_leaves": [{"sel": "h1", "text": "A real title"}],
              "item_groups": [{"item_sel": "ul.results > li", "count": 3}],
              "kv_tables": [{"sel": "dl.facts", "rows": [["Colour", "Blue"]]}]}
    label = {"fields": [
        {"name": "title", "selector": "h1", "attr": "text", "seen": "1/1"},
        {"name": "subtitle", "selector": "h2", "attr": "text", "seen": "1/1"},
        {"name": "malformed", "selector": "p.note", "attr": "text", "seen": "not-a-fraction"}],
        "lists": [{"name": "results", "item_selector": "ul.results > li", "item_sel": "ul.results > li", "seen": "1/1"}],
        "kv": [{"key": "colour", "selector": "dl.facts", "key_selector": "dt", "value_selector": "dd", "seen": "1/1"}],
        "connectors": [], "uncertain": []}
    res = verify.verify_template({"id": "item", "examples": [digest["url"]], "uncertain": []},
                                 label, [], [digest["url"]], log=QUIET, browser=object(), fast=True, max_pages=1,
                                 pages_by_url={digest["url"]: digest})
    by_name = {f["name"]: f for f in res["fields"]}
    assert by_name["title"]["stability"] == 1.0 and "unverified" not in by_name["title"]
    assert by_name["subtitle"]["stability"] == 0.0 and by_name["subtitle"]["unverified"] is True
    assert by_name["malformed"]["stability"] == 0.0 and by_name["malformed"]["unverified"] is True
    assert res["lists"][0]["stability"] == 1.0
    assert res["kv"][0]["stability"] == 1.0
    assert res["held_out"] == 0 and res["evidence_only"] is True


def test_held_out_counts_successfully_loaded_unseen_pages_not_scheduled_urls():
    loaded = []

    class FakePage:
        def goto(self, url, **kwargs):
            if "unseen-bad" in url:
                raise RuntimeError("offline load failure")
            loaded.append(url)

        def wait_for_timeout(self, ms):
            pass

    class FakeContext:
        def new_page(self):
            return FakePage()

        def on(self, *args, **kwargs):
            pass

        def close(self):
            pass

    class FakeBrowser:
        def new_context(self, **kwargs):
            return FakeContext()

    seen = "https://ex.test/item/seen"
    good = "https://ex.test/item/unseen-good"
    bad = "https://ex.test/item/unseen-bad"
    template = {"id": "item", "examples": [seen, good, bad], "uncertain": []}
    label = {"fields": [], "lists": [], "kv": [], "connectors": [], "uncertain": []}
    res = verify.verify_template(template, label, [], [seen], log=QUIET, browser=FakeBrowser(),
                                 fast=True, max_pages=3, settle_ms=0)
    assert set(loaded) == {good, seen}  # the bad page never reaches goto success
    assert res["verified_on"] == 2
    assert res["held_out"] == 1
    assert any("could not load" in note for note in res["notes"])


def _one_page_crawl(site):
    url = f"https://{site}/alpha"
    page = {"url": url, "status": 200, "title": "Alpha", "shape": "alpha", "skeleton": ["main", "h1"],
            "network": [], "link_groups": [], "forms": [], "headings": [{"tag": "h1", "text": "Alpha"}],
            "text_leaves": [{"sel": "h1", "text": "Alpha"}], "item_groups": [], "kv_tables": [],
            "buttons": [], "terminal_artifacts": []}
    return {"site": site, "base_url": f"https://{site}/", "pages": [page], "probes": [], "errors": [],
            "terminal_artifacts": []}


def _empty_labeller(todo, pages_by_url, connectors, model, log):
    return {t["id"]: {"label": {"name": t["id"], "purpose": "test", "fields": [], "lists": [], "kv": [],
                                "connectors": [], "uncertain": [], "url_params": []},
                      "usd": 0.0, "rejected": [], "latency_s": 0.0} for t in todo}


def _empty_actions(crawl_data, templates, model, log):
    return {"actions": [], "usd": 0.0, "rejected": []}


def test_fast_map_singleton_verification_is_lazy_and_launches_no_chromium(tmp_path, monkeypatch):
    site = "lazy-map.test"
    monkeypatch.setitem(sites.SITES, site, sites.auto_config(f"https://{site}/"))
    monkeypatch.setattr(mapper, "DATA", tmp_path)

    def no_playwright():
        raise AssertionError("all templates are crawl-evidence singletons; Chromium must stay unlaunched")

    monkeypatch.setattr(mapper, "sync_playwright", no_playwright)
    out = mapper.map_site(site, crawl_data=_one_page_crawl(site), labeller=_empty_labeller,
                          actions=_empty_actions, log=QUIET, fast=True,
                          crawl_cfg={"verify_max_pages": 1, "verify_settle_ms": 10, "verify_block_media": True})
    template = out["map"]["templates"][0]
    assert template["verification"] == "crawl_evidence"
    assert template["evidence_only"] is True and template["browser_verified"] is False
    assert template["verified_on"] == 0
    assert template["held_out"] == 0


def test_mapping_deadline_skips_remaining_model_stages_and_browser_verification(tmp_path, monkeypatch):
    site = "deadline-map.test"
    monkeypatch.setitem(sites.SITES, site, sites.auto_config(f"https://{site}/"))
    monkeypatch.setattr(mapper, "DATA", tmp_path)

    def no_labeller(*args, **kwargs):
        raise AssertionError("labeller must not run after the end-to-end deadline")

    def no_actions(*args, **kwargs):
        raise AssertionError("site-action generation must not run after the end-to-end deadline")

    def no_playwright():
        raise AssertionError("Chromium must not launch after the end-to-end deadline")

    monkeypatch.setattr(mapper, "sync_playwright", no_playwright)
    expired = time.monotonic() - 0.01
    out = mapper.map_site(site, crawl_data=_one_page_crawl(site), labeller=no_labeller, actions=no_actions,
                          log=QUIET, fast=True, mapping_deadline=expired,
                          crawl_cfg={"verify_max_pages": 1, "verify_settle_ms": 10, "verify_block_media": True})
    template = out["map"]["templates"][0]
    assert template["verified_on"] == 0 and template["held_out"] == 0
    assert template["truncated"] == "budget"
    assert out["map"]["site_actions"] == []
    assert any("budget exhausted" in note for note in out["notes"])


def test_siteprobe_reads_bounded_body_challenge_and_reports_structured_detail():
    real_probe = importlib.reload(siteprobe)  # undo the offline conftest probe stub for this unit test
    real_probe._CACHE.clear()
    canonical = "<html><head><title>Access Denied</title></head><body>Request blocked</body></html>"
    p = real_probe.probe("https://challenge.test/", fetch=lambda url: (403, canonical))
    assert p["verdict"] == "bot_challenge"
    assert p["external_detail"]["kind"] == "bot_challenge"
    assert p["external_detail"]["status"] == 403
    assert p["external_detail"]["stage"] == "probe"
    assert "Access Denied" in p["external_detail"]["evidence"]

    body_only = "<html><head><title>Normal title</title></head><body>" + "x" * 100 + " Verify you are human</body></html>"
    refused = real_probe.probe("https://body-only.test/", fetch=lambda url: (403, body_only))
    assert refused["verdict"] == "refused"

    article = ("<html><head><title>Bot mitigation documentation</title></head><body><article>"
               + ("This guide explains CAPTCHA, Cloudflare, reCAPTCHA, hCaptcha and Turnstile. " * 100)
               + "</article></body></html>")
    ok = real_probe.probe("https://docs.test/captcha-guide", fetch=lambda url: (200, article))
    assert ok["verdict"] == "ok"

    short_prose = ("<html><head><title>Integration notes</title></head><body><p>Configure g-recaptcha, "
                   "h-captcha or turnstile in your own form.</p></body></html>")
    prose = real_probe.probe("https://docs.test/short-captcha-notes", fetch=lambda url: (200, short_prose))
    assert prose["verdict"] == "ok"

    technical = "<html><head><title>Loading</title></head><body><div class='cf-turnstile'></div></body></html>"
    interstitial = real_probe.probe("https://turnstile.test/", fetch=lambda url: (200, technical))
    assert interstitial["verdict"] == "bot_challenge"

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
