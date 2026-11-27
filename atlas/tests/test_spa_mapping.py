"""JavaScript-rendered (SPA) sites get mapped instead of abstaining.

A local HTTP server serves Atlas-owned fixtures (fixtures/spa): a detail page whose h1#title / p#price / specs list /
facts table are drawn by fetch('/api/item/<id>') well after DOMContentLoaded, a search-first app whose only content
is a search form backed by fetch('/api/search?q='), a server-rendered copy of the detail page (the static guard),
and a landing page with nothing usable. Offline: no model call (llm.call raises), no spend.
"""
from __future__ import annotations

import functools
import http.server
import io
import json
import threading
import time
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import Page, sync_playwright

from atlas import automap, llm, mapper, nollm_map, sites, stale, store, verify

FIXTURES = Path(__file__).parent / "fixtures" / "spa"
CATALOG = json.loads((FIXTURES / "catalog.json").read_text(encoding="utf-8"))
API_DELAY_S = 1.2  # the app's data arrives well after domcontentloaded
QUIET = lambda *a, **k: None  # noqa: E731

ITEM_LABEL = {
    "fields": [{"name": "title", "selector": "h1#title", "attr": "text"},
               {"name": "price", "selector": "p#price", "attr": "text"}],
    "lists": [{"name": "specs", "item_selector": "ul.specs > li.spec", "fields": [{"name": "text", "rel": None, "attr": "text"}]}],
    "kv": [{"name": "facts", "selector": "dl.facts"}],
    "connectors": [], "uncertain": []}
# DOM tokens of the rendered detail page; li/dt/dd tokens only exist once the app has drawn the data.
ITEM_TOKENS = ["main#item-app", "article.item-card", "h1#title", "p#price", "ul.specs", "li.spec", "dl.facts",
               "dt.fact-key", "dd.fact-value"]


class SpaHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _json(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlsplit(self.path)
        if u.path.startswith("/api/item/"):
            time.sleep(API_DELAY_S)
            item = CATALOG.get(u.path.rsplit("/", 1)[-1])
            return self._json(item) if item else self.send_error(404)
        if u.path == "/api/search":
            words = (parse_qs(u.query).get("q") or [""])[0].lower().split()
            hits = [{"id": it["id"], "title": it["title"], "price": it["price"]} for it in CATALOG.values()
                    if words and all(w in it["title"].lower() for w in words)]
            return self._json({"query": " ".join(words), "results": hits})
        if u.path.startswith("/item/"):
            self.path = "/item.html"
        return super().do_GET()


@pytest.fixture(scope="module")
def base():
    handler = functools.partial(SpaHandler, directory=str(FIXTURES))
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        yield f"http://127.0.0.1:{server.server_port}"
        server.shutdown()
        worker.join()


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """Store, map exports, crawl cache and auto site configs in tmp_path; any model call fails the test."""
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setattr(store, "EXPORT", tmp_path / "maps")
    monkeypatch.setattr(store, "EXPORT_PRIVATE", tmp_path / "maps_private")
    monkeypatch.setattr(mapper, "DATA", tmp_path)
    monkeypatch.setattr(sites, "_AUTO_DIR", tmp_path / "sites_auto")
    monkeypatch.setattr(automap, "_FAILED", {}, raising=False)

    def no_model(*a, **k):
        raise AssertionError("model call in an offline SPA test")
    monkeypatch.setattr(llm, "call", no_model)
    monkeypatch.setattr(llm, "claude_call", no_model)
    saved = dict(sites.SITES)
    yield tmp_path
    sites.SITES.clear()
    sites.SITES.update(saved)


@pytest.fixture
def waits(monkeypatch):
    """Every page.wait_for_load_state call (verify and stale use the sync Page class)."""
    calls = []
    real = Page.wait_for_load_state

    def spy(self, state=None, **kw):
        calls.append(state)
        return real(self, state, **kw)
    monkeypatch.setattr(Page, "wait_for_load_state", spy)
    return calls


def _template(urls):
    return {"id": "item", "examples": urls, "uncertain": []}


def test_js_rendered_detail_fields_survive_verification(base, waits):
    urls = [f"{base}/item/{i}" for i in ("1", "2", "3")]
    res = verify.verify_template(_template(urls), json.loads(json.dumps(ITEM_LABEL)), [], urls[:1], log=QUIET)
    assert {f["name"]: f["stability"] for f in res["fields"]} == {"title": 1.0, "price": 1.0}, res["notes"]
    assert [(x["name"], x["stability"]) for x in res["lists"]] == [("specs", 1.0)], res["notes"]
    assert [(x["name"], x["stability"]) for x in res["kv"]] == [("facts", 1.0)], res["notes"]
    assert not any("dropped" in n for n in res["notes"])
    assert 1 <= len(waits) <= len(urls) and set(waits) == {"networkidle"}  # at most once per loaded page


def test_verify_static_site_never_waits(base, waits):
    urls = [f"{base}/static_item.html?v={i}" for i in (1, 2, 3)]
    res = verify.verify_template(_template(urls), json.loads(json.dumps(ITEM_LABEL)), [], urls[:1], log=QUIET)
    assert {f["name"]: f["stability"] for f in res["fields"]} == {"title": 1.0, "price": 1.0}
    assert len(res["lists"]) == 1 and len(res["kv"]) == 1
    assert waits == []  # selectors matched at domcontentloaded: no network-idle wait at all


def _stale_template(url, elements=True):
    keep = lambda xs: [{**x, "stability": 1.0} for x in xs] if elements else []  # noqa: E731
    return {"id": "item", "examples": [url], "fingerprint": {"stable_tokens": ITEM_TOKENS},
            "fields": keep(ITEM_LABEL["fields"]), "lists": keep(ITEM_LABEL["lists"]), "kv": keep(ITEM_LABEL["kv"])}


def _check(t):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            return stale.check_template({"site": "spa.test", "templates": [t], "connectors": []}, t, browser.new_page())
        finally:
            browser.close()


def test_stale_js_rendered_template_is_fresh(base, waits):
    r = _check(_stale_template(f"{base}/item/2"))
    assert r["status"] == "fresh" and r["missing"] == [] and r["fingerprint_min"] == 1.0, r
    # No stored elements, so the verdict rests on the DOM fingerprint: the bare app shell must not read as drift.
    r = _check(_stale_template(f"{base}/item/3", elements=False))
    assert r["status"] == "fresh" and r["fingerprint_min"] == 1.0, r
    assert len(waits) == 2  # one wait per loaded page


def test_stale_static_template_never_waits(base, waits):
    r = _check(_stale_template(f"{base}/static_item.html"))
    assert r["status"] == "fresh" and r["fingerprint_min"] == 1.0, r
    assert waits == []


def _map_nollm(site):
    return mapper.map_site(site, model=nollm_map.MODEL_TAG, recrawl=True, labeller=nollm_map.label_templates,
                           actions=nollm_map.site_actions, log=QUIET)


def test_search_first_spa_activates_with_site_action(base, isolated, monkeypatch):
    site = "spa-search.test"
    cfg = {**sites.auto_config(f"{base}/search.html"), "probe_terms": ["blue lamp"], "delay_s": 0.1, "max_pages": 5}
    monkeypatch.setitem(sites.SITES, site, cfg)
    r = _map_nollm(site)
    m = store.get(site)
    assert r["active"] and m and m["version"] == r["version"], r["notes"]
    assert all(not (t["fields"] or t["lists"] or t["kv"]) for t in m["templates"])  # the shell has nothing to verify
    assert m["activation"]["via"] == "site_actions" and m["uncertain"] == [m["activation"]["note"]]
    assert any("site actions only" in n for n in r["notes"])
    kinds = {a["kind"]: a for a in m["site_actions"]}
    assert kinds["form"]["input_selector"] and kinds["form"]["form_selector"]
    js = kinds["http_json"]
    assert js["url_template"] == f"{base}/api/search?q={{query}}" and js["source"] == "submit"
    assert js["items_path"] == "results" and set(js["fields"]) == {"id", "title", "price"}
    assert {why.split(":")[0] for why in m["activation"]["actions"]} == {"form search", f"JSON {js['name']}"}


def test_page_load_json_becomes_a_grounded_http_json_action(monkeypatch):
    item = CATALOG["2"]
    page = {"url": "https://shop.test/item/2", "title": "Green Reading Lamp | Lamp Shop", "forms": [],
            "headings": [{"tag": "h1", "text": "Green Reading Lamp"}], "text_leaves": [{"text": "£18.00"}],
            "item_groups": [], "kv_tables": [],
            "network": [
                {"method": "GET", "url": "https://shop.test/api/item/2", "status": 200, "shape": {k: "str" for k in item}, "sample": item},
                {"method": "GET", "url": "https://shop.test/api/item/3", "status": 200, "shape": {k: "str" for k in item}, "sample": item},
                {"method": "GET", "url": "https://shop.test/api/config", "status": 200, "shape": {"t": "str"}, "sample": {"title": "Green Reading Lamp"}},
                {"method": "GET", "url": "https://cdn.other.test/api/item/2", "status": 200, "shape": {"t": "str"}, "sample": item},
                {"method": "GET", "url": "https://shop.test/api/stock?api_key=abc", "status": 200, "shape": {"t": "str"}, "sample": item},
                {"method": "GET", "url": "https://shop.test/api/promo", "status": 200, "shape": {"b": "str"}, "sample": {"banner": "Winter sale today"}},
                {"method": "POST", "url": "https://shop.test/api/view", "status": 200, "shape": {"t": "str"}, "sample": item},
                {"method": "GET", "url": "https://shop.test/api/item/2.png", "status": 200, "ctype": "image/png"}]}
    crawl = {"pages": [page], "probes": []}
    acts = nollm_map.site_actions(crawl, [], log=QUIET)["actions"]
    assert [a["url_template"] for a in acts] == ["https://shop.test/api/item/{id}"]  # same-site, read-only, rendered, once
    a = acts[0]
    assert a["kind"] == "http_json" and a["source"] == "page_load" and a["rendered"] is True
    assert a["params"] == [{"name": "id", "description": "path id", "default": "2"}] and a["items_path"] is None
    assert mapper.verified_action(a, crawl)
    seen = []

    def fake(req, timeout):
        seen.append(req.full_url)
        return io.BytesIO(json.dumps(item).encode())
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    assert stale.check_endpoints({"site_actions": acts})[0]["status"] == "fresh" and seen == ["https://shop.test/api/item/2"]


def test_automap_crawls_a_later_tasks_start_url(base, isolated):
    site = "spa-automap.test"
    first, later = f"{base}/empty.html", f"{base}/static_item.html"
    m, info = automap.ensure_map(site, first, log=QUIET)
    assert m is None and "no template had anything usable" in info["error"]
    m, info = automap.ensure_map(site, later, log=QUIET)
    assert sites.SITES[site]["seeds"] == [first, later]
    saved = json.loads((isolated / "sites_auto" / f"{site}.json").read_text(encoding="utf-8"))
    assert saved["seeds"] == [first, later]
    crawled = json.loads((isolated / f"crawl_{site}.json").read_text(encoding="utf-8"))
    assert later in {p["url"] for p in crawled["pages"]}
    assert m and info["mapped"], info
    assert any(f["name"] == "title" for t in m["templates"] for f in t["fields"])


def test_automap_seeds_are_capped_deduplicated_and_same_site(isolated):
    site, calls = "cap.test", []
    urls = [f"https://cap.test/p{i}" for i in range(12)]
    for u in urls[:1] + urls + [urls[3] + "#frag", "https://elsewhere.test/x", "ftp://cap.test/y", "https://cap.test/login"]:
        automap.ensure_map(site, u, mapper=lambda s: calls.append(list(sites.SITES[s]["seeds"])) or {"cost": 0.0})
    assert sites.SITES[site]["seeds"] == urls[:automap.MAX_SEEDS] and automap.MAX_SEEDS == 8
    assert len(calls) == automap.MAX_SEEDS  # one crawl per new seed set; full, duplicate or off-site URLs add nothing


def test_automap_does_not_recrawl_same_seeds_after_failure(isolated, monkeypatch):
    site, calls = "fail.test", []

    def failing(s):
        calls.append(tuple(sites.SITES[s]["seeds"]))
        raise RuntimeError("crawl found nothing")
    a, b = "https://fail.test/", "https://fail.test/search"
    m, info = automap.ensure_map(site, a, mapper=failing)
    assert m is None and info["error"].startswith("mapping failed") and len(calls) == 1
    m, info = automap.ensure_map(site, a, mapper=failing)  # same seeds, within ATLAS_AUTOMAP_RETRY_S (900 s default)
    assert m is None and info["cached"] and info["cost"] == 0.0 and len(calls) == 1
    assert "not re-crawled" in info["error"]
    m, info = automap.ensure_map(site, b, mapper=failing)  # a new start URL is a new seed set: retried at once
    assert len(calls) == 2 and calls[-1] == (a, b)
    automap.ensure_map(site, a, mapper=failing)
    assert len(calls) == 2
    monkeypatch.setenv("ATLAS_AUTOMAP_RETRY_S", "0")  # the retry window has passed
    automap.ensure_map(site, a, mapper=failing)
    assert len(calls) == 3


def test_automap_never_maps_a_signed_in_key(isolated):
    called = []
    m, info = automap.ensure_map("shop.test#alex@google", "https://shop.test/", mapper=lambda s: called.append(s))
    assert m is None and not called and "anonymous" in info["error"]
