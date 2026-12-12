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

from atlas import automap, cluster, crawl, llm, mapper, nollm_map, sites, siteprobe, stale, store, verify
from atlas.crawl import json_shape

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
    seen_cookies = []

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
        type(self).seen_cookies.append(self.headers.get("Cookie"))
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
        if u.path in ("/api/redirect-external", "/api/redirect-credential"):
            target = ("https://evil.test/collect" if u.path.endswith("external")
                      else "/api/search?q=test&api_key=abc")
            self.send_response(302)
            self.send_header("Location", target)
            self.end_headers()
            return
        if u.path in ("/nav_search.html", "/result.html"):
            body = (b'<html><body><form method="get" action="/result.html">'
                    b'<input type="search" name="q"><button>Search</button></form></body></html>'
                    if u.path == "/nav_search.html" else b"<html><body><h1>Results</h1></body></html>")
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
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


def _check(t, connectors=None):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            return stale.check_template({"site": "spa.test", "templates": [t], "connectors": connectors or []},
                                        t, browser.new_page())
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
                {"method": "GET", "url": "https://shop.test/api/item/2", "status": 200, "shape": json_shape(item), "sample": item},
                {"method": "GET", "url": "https://shop.test/api/item/3", "status": 200, "shape": json_shape(item), "sample": item},
                {"method": "GET", "url": "https://shop.test/api/config", "status": 200, "shape": {"t": "str"}, "sample": {"title": "Green Reading Lamp"}},
                {"method": "GET", "url": "https://cdn.other.test/api/item/2", "status": 200, "shape": {"t": "str"}, "sample": item},
                {"method": "GET", "url": "https://shop.test/api/stock?api_key=abc", "status": 200, "shape": {"t": "str"}, "sample": item},
                {"method": "GET", "url": "https://shop.test/api/promo", "status": 200, "shape": {"b": "str"}, "sample": {"banner": "Winter sale today"}},
                {"method": "POST", "url": "https://shop.test/api/view", "status": 200, "shape": {"t": "str"}, "sample": item},
                {"method": "GET", "url": "https://shop.test/api/item/2.png", "status": 200, "ctype": "image/png"}]}
    crawl = {"site": "shop.test", "pages": [page], "probes": []}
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
    def open_endpoint(self, req, data=None, timeout=None):
        return fake(req, timeout)
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", open_endpoint)
    assert stale.check_endpoints({"site_actions": acts})[0]["status"] == "fresh" and seen == ["https://shop.test/api/item/2"]


def test_automap_crawls_a_later_tasks_start_url(base, isolated, monkeypatch):
    site = "spa-automap.test"
    first, later = f"{base}/empty.html", f"{base}/static_item.html"
    monkeypatch.setitem(sites.SITES, site, sites.auto_config(first))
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
    rejected_before_cap = ["https://elsewhere.test/x", "https://other.cap.test/x", "ftp://cap.test/y",
                           "https://cap.test/login"]
    for u in [urls[0], *rejected_before_cap] + urls + [urls[3] + "#frag"]:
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


def test_automap_ignores_ambient_storage_state(base, isolated, monkeypatch, tmp_path):
    """Finding 1: an anonymous automap must not inherit cookies from ATLAS_STORAGE_STATE in crawl or verification."""
    SpaHandler.seen_cookies.clear()
    state = tmp_path / "storage-state.json"
    state.write_text(json.dumps({"cookies": [{"name": "atlas_session", "value": "secret", "url": "http://127.0.0.1",
                                              "expires": -1, "httpOnly": False, "secure": False, "sameSite": "Lax"}],
                                 "origins": []}), encoding="utf-8")
    monkeypatch.setenv("ATLAS_STORAGE_STATE", str(state))
    start = f"{base}/static_item.html"
    monkeypatch.setitem(sites.SITES, "ambient-storage.test", sites.auto_config(start))
    m, info = automap.ensure_map("ambient-storage.test", start, log=QUIET)
    assert m and info["mapped"], info
    assert not any(SpaHandler.seen_cookies)


def test_verified_form_action_requires_matching_same_site_get():
    """Finding 2: a third-party analytics POST (or GET), or a same-site POST, is not form verification evidence."""
    action = {"kind": "form", "name": "search", "form_selector": "form#search", "input_selector": "input#q",
              "source_page": "https://shop.test/", "form_action": "/search"}
    probe = {"form_sel": "form#search", "input_sel": "input#q", "source_page": "https://shop.test/",
             "form_action": "/search", "term": "lamp", "landed_url": "https://shop.test/search",
             "typing_requests": [], "submit_requests": [
                 {"method": "POST", "url": "https://analytics.other.test/collect?q=lamp", "status": 200},
                 {"method": "GET", "url": "https://analytics.other.test/collect?q=lamp", "status": 200},
                 {"method": "POST", "url": "https://shop.test/search?q=lamp", "status": 200}]}
    crawl = {"site": "shop.test", "pages": [{"url": "https://shop.test/"}], "probes": [probe]}
    assert mapper.verified_action(action, crawl) is None
    probe["submit_requests"].append({"method": "GET", "url": "https://shop.test/search?q=lamp", "status": 200})
    assert mapper.verified_action(action, crawl)
    wrong_input = {**action, "input_selector": "input#other"}
    assert mapper.verified_action(wrong_input, crawl) is None


def test_verified_json_action_requires_grounded_crawl_observation():
    """Finding 2: JSON actions need the same-site GET JSON crawl observation matching template and shape."""
    shape = {"results": [{"title": "str"}]}
    action = {"kind": "http_json", "name": "json_search", "url_template": "https://shop.test/api/search?q={query}",
              "endpoint_shape": shape, "source": "submit"}
    probe = {"term": "lamp", "typing_requests": [], "submit_requests": []}
    crawl = {"site": "shop.test", "pages": [{"url": "https://shop.test/", "network": []}], "probes": [probe]}
    assert mapper.verified_action(action, crawl) is None
    probe["submit_requests"].extend([
        {"method": "POST", "url": "https://shop.test/api/search?q=lamp", "status": 200, "shape": shape},
        {"method": "GET", "url": "https://other.test/api/search?q=lamp", "status": 200, "shape": shape},
        {"method": "GET", "url": "https://shop.test/api/search?q=lamp", "status": 200, "shape": {"other": "str"}}])
    assert mapper.verified_action(action, crawl) is None
    probe["submit_requests"].append({"method": "GET", "url": "https://shop.test/api/search?q=lamp", "status": 200,
                                     "shape": shape})
    assert mapper.verified_action(action, crawl)

    item_shape = {"title": "str", "price": "str"}
    page_action = {"kind": "http_json", "name": "json_item", "url_template": "https://shop.test/api/item/{id}",
                   "endpoint_shape": item_shape, "source": "page_load", "rendered": True}
    assert mapper.verified_action(page_action, crawl) is None
    crawl["pages"][0]["network"].append({"method": "GET", "url": "https://shop.test/api/item/2", "status": 200,
                                         "shape": item_shape})
    assert mapper.verified_action(page_action, crawl)


def test_read_only_eligibility_shared_by_extraction_and_stale_replay(monkeypatch):
    """Finding 3: one helper rejects non-GETs, credential-like params/values and mutation verbs everywhere."""
    assert nollm_map.read_only_eligible("GET", "https://shop.test/api/items?q=lamp")
    assert not nollm_map.read_only_eligible("POST", "https://shop.test/api/items")
    assert not nollm_map.read_only_eligible("GET", "https://shop.test/api/items?api_key=abc")
    assert not nollm_map.read_only_eligible("GET", "https://shop.test/api/items?x=Bearer%20abc")
    assert not nollm_map.read_only_eligible("GET", "https://shop.test/api/items?action=delete")
    assert not nollm_map.read_only_eligible("GET", "https://shop.test/api/items?delete=1")
    assert not nollm_map.read_only_eligible("GET", "https://shop.test/api/items/delete")

    sample = {"results": [{"title": "Blue Ceramic Lamp"}]}
    shape = {"results": [{"title": "str"}]}
    bad_probe_reqs = [
        {"method": "GET", "url": "https://shop.test/api/search?q=lamp&action=delete", "status": 200,
         "shape": shape, "sample": sample},
        {"method": "GET", "url": "https://shop.test/api/search?q=lamp&api_key=abc", "status": 200,
         "shape": shape, "sample": sample},
        {"method": "POST", "url": "https://shop.test/api/search?q=lamp", "status": 200,
         "shape": shape, "sample": sample}]
    crawl = {"pages": [{"url": "https://shop.test/", "forms": [], "network": []}],
             "probes": [{"term": "lamp", "typing_requests": [], "submit_requests": bad_probe_reqs}]}
    assert nollm_map.site_actions(crawl, [], log=QUIET)["actions"] == []

    item = {"title": "Blue Ceramic Lamp", "price": "£20.00"}
    page = {"url": "https://shop.test/item/1", "title": "Blue Ceramic Lamp", "forms": [],
            "headings": [{"tag": "h1", "text": "Blue Ceramic Lamp"}], "text_leaves": [{"text": "£20.00"}],
            "item_groups": [], "kv_tables": [],
            "network": [{"method": "GET", "url": "https://shop.test/api/item/1?action=delete", "status": 200,
                         "shape": {"title": "str"}, "sample": item}]}
    assert nollm_map.site_actions({"pages": [page], "probes": []}, [], log=QUIET)["actions"] == []

    calls = []
    monkeypatch.setattr(urllib.request.OpenerDirector, "open",
                        lambda self, req, data=None, timeout=None: calls.append(req.full_url))
    rows = stale.check_endpoints({"site_actions": [
        {"kind": "http_json", "name": "mutation", "url_template": "https://shop.test/api/items?action=delete",
         "endpoint_shape": {}},
        {"kind": "http_json", "name": "credential", "url_template": "https://shop.test/api/items?api_key=abc",
         "endpoint_shape": {}}]})
    assert [r["status"] for r in rows] == ["blocked", "blocked"] and calls == []


def test_automap_cross_tenant_seed_rejected_and_canonical_probe(isolated, monkeypatch):
    """Finding 4: shared-hosting neighbours are not seeds, and a rejected URL is never probed."""
    site, canonical = "tenant-one.herokuapp.com", "https://tenant-one.herokuapp.com/"
    cfg = sites.auto_config(canonical)
    monkeypatch.setitem(sites.SITES, site, cfg)
    bad_cfg, changed = automap.with_seed(cfg, "https://tenant-two.herokuapp.com/x")
    assert not changed and bad_cfg["seeds"] == [canonical]
    probes = []

    def fake_probe(url, timeout=10.0, fetch=None):
        probes.append(url)
        return {"url": url, "status": 200, "title": "", "verdict": "ok", "error": ""}
    monkeypatch.setattr(siteprobe, "probe", fake_probe)
    automap.ensure_map(site, "https://tenant-two.herokuapp.com/x", mapper=lambda s: {"cost": 0.0})
    assert probes == [canonical]
    www_cfg, www_changed = automap.with_seed(cfg, "https://www.tenant-one.herokuapp.com/inside")
    assert www_changed and www_cfg["seeds"][-1] == "https://www.tenant-one.herokuapp.com/inside"


def test_probe_term_substitution_never_touches_host_or_partial_values():
    """Finding 5: only whole query values or exact path segments become {query}; scheme/host are immutable."""
    url = "https://lamp.example.test/search/lamp?q=lamp&x=prelamp&empty="
    templated, changed = nollm_map._substitute_probe_term(url, "lamp")
    assert changed
    assert templated == "https://lamp.example.test/search/{query}?q={query}&x=prelamp&empty="
    host_only, changed = nollm_map._substitute_probe_term("https://lamp.example.test/search?q=other", "lamp")
    assert not changed and host_only == "https://lamp.example.test/search?q=other"


def test_site_actions_scans_get_forms_on_all_crawled_pages():
    """Finding 6: a search form first seen on a later seed/page is still extracted."""
    form = {"sel": "form#late-search", "method": "get", "action": "/results",
            "inputs": [{"type": "search", "sel": "input#q", "name": "q"}]}
    crawl = {"pages": [{"url": "https://shop.test/", "forms": [], "network": []},
                       {"url": "https://shop.test/search", "forms": [form], "network": []}], "probes": []}
    acts = nollm_map.site_actions(crawl, [], log=QUIET)["actions"]
    assert len(acts) == 1 and acts[0]["kind"] == "form" and acts[0]["form_selector"] == "form#late-search"


def test_with_seed_preserves_hash_spa_routes_but_dedupes_noise_fragments():
    """Finding 6: #/route and #!route are distinct SPA seeds; ordinary fragments are noise."""
    cfg = sites.auto_config("https://spa.test/")
    cfg, changed = automap.with_seed(cfg, "https://spa.test/#/results")
    assert changed and cfg["seeds"][-1] == "https://spa.test/#/results"
    same, changed = automap.with_seed(cfg, "https://spa.test/#/results")
    assert not changed and same["seeds"] == cfg["seeds"]
    noise, changed = automap.with_seed(cfg, "https://spa.test/#section")
    assert not changed and noise["seeds"] == cfg["seeds"]
    bang, changed = automap.with_seed(cfg, "https://spa.test/#!inbox")
    assert changed and bang["seeds"][-1] == "https://spa.test/#!inbox"


def test_nested_json_envelope_values_ground_page_load_action():
    """Finding 7: scalar values in a standard {'results': [...]} envelope are visible at depth 3-4."""
    sample = {"results": [{"title": "Blue Ceramic Lamp", "price": "£31.00"}]}
    page = {"url": "https://shop.test/items", "title": "Blue Ceramic Lamp", "forms": [],
            "headings": [{"tag": "h1", "text": "Blue Ceramic Lamp"}], "text_leaves": [{"text": "£31.00"}],
            "item_groups": [], "kv_tables": [],
            "network": [{"method": "GET", "url": "https://shop.test/api/items", "status": 200,
                         "shape": {"results": [{"title": "str", "price": "str"}]}, "sample": sample}]}
    acts = nollm_map.site_actions({"pages": [page], "probes": []}, [], log=QUIET)["actions"]
    assert len(acts) == 1 and acts[0]["items_path"] == "results" and acts[0]["source"] == "page_load"
    assert set(acts[0]["fields"]) == {"title", "price"}


def test_stale_static_optional_selector_does_not_trigger_networkidle(base, waits):
    """Finding 8: a legitimately absent optional selector on a static page must not cause a fallback wait."""
    t = _stale_template(f"{base}/static_item.html")
    t["fields"].append({"name": "sale_badge", "selector": ".sale-badge", "attr": "text", "stability": 0.5})
    r = _check(t)
    assert r["status"] == "fresh" and any("sale_badge" in x for x in r["missing_optional"]), r
    assert waits == []


def test_verify_static_optional_selector_does_not_trigger_networkidle(base, waits):
    """Finding 8: verification checks required selectors first and never waits just for an optional/instance-specific one."""
    label = json.loads(json.dumps(ITEM_LABEL))
    label["fields"].append({"name": "sale_badge", "selector": ".sale-badge", "attr": "text", "seen": "1/2"})
    urls = [f"{base}/static_item.html?v=optional{i}" for i in (1, 2)]
    res = verify.verify_template(_template(urls), label, [], urls[:1], log=QUIET)
    assert {f["name"] for f in res["fields"]} == {"title", "price"}
    assert any("sale_badge dropped" in n for n in res["notes"])
    assert waits == []


def test_automap_failure_cache_prunes_expired_and_success_clears_site(isolated):
    """Finding 9: expired failure rows are pruned, and success clears every failure row for that site only."""
    site, other = "cache-clear.test", "other-cache.test"

    def failing(s):
        raise RuntimeError("nothing usable")
    automap.ensure_map(site, "https://cache-clear.test/a", mapper=failing)
    automap.ensure_map(site, "https://cache-clear.test/b", mapper=failing)
    automap.ensure_map(other, "https://other-cache.test/", mapper=failing)
    assert len([k for k in automap._FAILED if k[0] == site]) == 2
    other_keys = {k for k in automap._FAILED if k[0] == other}
    assert other_keys
    expired_key = ("expired.test", ("https://expired.test/",))
    automap._FAILED[expired_key] = (time.time() - 10000, {"error": "old"})

    def success(s):
        m = {"schema": "atlas/0.1", "site": s, "base_url": f"https://{s}/", "created_at": store.now(),
             "templates": [], "connectors": [], "site_actions": [], "pages": [], "links": []}
        v = store.save(s, m, None, [], 0.0)
        store.activate(s, v, reason="test")
        return {"cost": 0.0}
    m, info = automap.ensure_map(site, "https://cache-clear.test/c", mapper=success)
    assert m and info["mapped"]
    assert not [k for k in automap._FAILED if k[0] == site]
    assert expired_key not in automap._FAILED
    assert {k for k in automap._FAILED if k[0] == other} == other_keys


def test_keyword_query_param_is_read_only_eligible():
    """Round 2 finding 7: ordinary search keywords are not credentials."""
    assert nollm_map.read_only_eligible("GET", "https://shop.test/api/search?keyword=lamp")
    assert nollm_map.read_only_eligible("GET", "https://shop.test/api/search?keywords=lamp+brass")
    assert not nollm_map.read_only_eligible("GET", "https://shop.test/api/search?api_key=abc")
    assert not nollm_map.read_only_eligible("GET", "https://shop.test/api/search?key=abc")
    assert not nollm_map.read_only_eligible("GET", "https://shop.test/api/search?x-csrf-token=abc")


def test_form_landing_url_without_observed_get_is_not_verified():
    """Round 2 finding 1: landed_url alone is not evidence of a successful GET navigation/request."""
    action = {"kind": "form", "name": "search", "form_selector": "form#search", "input_selector": "input#q",
              "source_page": "https://shop.test/", "form_action": "/search"}
    probe = {"form_sel": "form#search", "input_sel": "input#q", "source_page": "https://shop.test/",
             "form_action": "/search", "term": "lamp",
             "landed_url": "https://shop.test/search?q=lamp", "typing_requests": [], "submit_requests": [],
             "document_requests": []}
    crawl = {"site": "shop.test", "pages": [{"url": "https://shop.test/"}], "probes": [probe]}
    assert mapper.verified_action(action, crawl) is None
    probe["document_requests"] = [{"method": "GET", "url": "https://shop.test/search?q=lamp", "status": 200}]
    assert mapper.verified_action(action, crawl)


def test_external_or_subdomain_probe_landing_is_not_same_site_evidence():
    """Round 2 finding 2: crawled destination hosts do not widen the configured exact-host boundary."""
    action = {"kind": "form", "name": "search", "form_selector": "form#search", "input_selector": "input#q",
              "source_page": "https://shop.test/", "form_action": "/search"}
    for host in ("evil.test", "other.shop.test"):
        probe = {"form_sel": "form#search", "input_sel": "input#q", "source_page": "https://shop.test/",
                 "form_action": "/search", "term": "lamp",
                 "landed_url": f"https://{host}/search?q=lamp", "typing_requests": [], "submit_requests": [],
                 "document_requests": [{"method": "GET", "url": f"https://{host}/search?q=lamp", "status": 200}]}
        crawl = {"site": "shop.test",
                 "pages": [{"url": "https://shop.test/"}, {"url": f"https://{host}/search?q=lamp"}],
                 "probes": [probe]}
        assert mapper.verified_action(action, crawl) is None
    probe = {"form_sel": "form#search", "input_sel": "input#q", "source_page": "https://shop.test/",
             "form_action": "/search", "term": "lamp",
             "landed_url": "https://www.shop.test/search?q=lamp", "typing_requests": [], "submit_requests": [],
             "document_requests": [{"method": "GET", "url": "https://www.shop.test/search?q=lamp", "status": 200}]}
    crawl = {"site": "shop.test", "pages": [{"url": "https://shop.test/"}], "probes": [probe]}
    assert mapper.verified_action(action, crawl)  # the www. alias is the one permitted spelling difference


def test_stale_redirect_to_disallowed_url_is_rejected(base):
    """Round 2 finding 3: every redirect hop is checked before urllib follows it."""
    shape = {"results": [{"title": "str"}]}
    actions = [
        {"kind": "http_json", "name": "external_redirect", "url_template": f"{base}/api/redirect-external?q={{query}}",
         "endpoint_shape": shape},
        {"kind": "http_json", "name": "credential_redirect", "url_template": f"{base}/api/redirect-credential?q={{query}}",
         "endpoint_shape": shape}]
    rows = stale.check_endpoints({"base_url": base + "/", "site_actions": actions})
    assert [r["status"] for r in rows] == ["blocked", "blocked"], rows
    assert all("redirect target" in r["error"] for r in rows)
    assert all("api_key" not in r["error"] and "q=test" not in r["error"] for r in rows)


def test_first_contact_out_of_scope_start_url_is_never_probed(isolated, monkeypatch):
    """Round 2 finding 4: first contact falls back to the configured site root, not the rejected start URL."""
    probes = []

    def fake_probe(url, timeout=10.0, fetch=None):
        probes.append(url)
        return {"url": url, "status": 200, "title": "", "verdict": "ok", "error": ""}
    monkeypatch.setattr(siteprobe, "probe", fake_probe)
    site = "tenant-one.herokuapp.com"
    automap.ensure_map(site, "https://tenant-two.herokuapp.com/x", mapper=lambda s: {"cost": 0.0})
    assert probes == ["https://tenant-one.herokuapp.com/"]
    assert sites.SITES[site]["seeds"] == ["https://tenant-one.herokuapp.com/"]


def test_hash_spa_seed_is_a_distinct_crawled_page(base, isolated):
    """Round 2 finding 5: #/catalog survives canonicalization instead of deduping into /."""
    root, hashed = base + "/", base + "/#/catalog"
    cfg = {**sites.auto_config(root), "seeds": [root, hashed], "max_pages": 2, "per_shape": 10,
           "probe_terms": [], "delay_s": 0.05}
    data = crawl.crawl("hash-spa.test", cfg, log=QUIET)
    urls = {p["url"] for p in data["pages"]}
    assert root in urls and hashed in urls, urls


def test_robots_disallow_skips_appended_seed_but_not_root_seed(isolated):
    """Round 2 finding 4: appended start-url seeds obey robots.txt before they are visited."""
    class RobotsHandler(SpaHandler):
        def do_GET(self):
            if urlsplit(self.path).path == "/robots.txt":
                body = b"User-agent: *\nDisallow: /static_item.html\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            super().do_GET()

    handler = functools.partial(RobotsHandler, directory=str(FIXTURES))
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            root = f"http://127.0.0.1:{server.server_port}"
            first, appended = root + "/empty.html", root + "/static_item.html"
            cfg = {**sites.auto_config(first), "seeds": [first, appended], "max_pages": 4, "per_shape": 10,
                   "probe_terms": [], "delay_s": 0.05}
            data = crawl.crawl("robots-seed.test", cfg, log=QUIET)
        finally:
            server.shutdown()
            worker.join()
    urls = {p["url"] for p in data["pages"]}
    assert first in urls and appended not in urls, urls


def test_verify_static_optional_connector_does_not_trigger_networkidle(base, waits):
    """Round 2 finding 6: a connector present on only some crawled instances is optional settle evidence."""
    label = json.loads(json.dumps(ITEM_LABEL))
    label["connectors"] = [{"id": "C1", "name": "to_catalog", "role": "navigate"}]
    connector = {"id": "C1", "from": "item", "to": "catalog", "link_sel": "a.optional-catalog", "presence": 0.5}
    urls = [f"{base}/static_item.html?v=conn{i}" for i in (1, 2)]
    res = verify.verify_template(_template(urls), label, [connector], urls[:1], log=QUIET)
    assert res["connectors"][0]["verified_presence"] == 0.0
    assert waits == []


def test_stale_static_optional_connector_does_not_trigger_networkidle(base, waits):
    """Round 2 finding 6: staleness does not wait for a connector that was optional in the crawl."""
    t = _stale_template(f"{base}/static_item.html")
    connector = {"id": "C1", "from": "item", "to": "item", "link_sel": "a.optional-catalog", "presence": 0.5,
                 "verified_presence": 1.0, "labelled": True, "role": "navigate"}
    r = _check(t, [connector])
    assert r["status"] == "fresh", r
    assert waits == []


def test_get_form_probe_records_successful_document_navigation(base, isolated):
    """Round 2 finding 1: a plain GET form navigation is observed as a document request, not inferred."""
    start = base + "/nav_search.html"
    cfg = {**sites.auto_config(start), "probe_terms": ["lamp"], "max_pages": 3, "per_shape": 10, "delay_s": 0.05}
    data = crawl.crawl("nav-search.test", cfg, log=QUIET)
    assert data["probes"], data
    probe = data["probes"][0]
    assert probe["landed_url"].startswith(base + "/result.html")
    assert any(r["method"] == "GET" and r["status"] == 200 and r["url"].startswith(base + "/result.html")
               for r in probe["document_requests"]), probe


def test_compound_credential_query_params_are_rejected():
    """Round 3: camelCase and compound credential names are blocked without blocking search keywords."""
    keys = ["accessToken", "sessionId", "clientSecret", "authorization", "auth", "token", "secret", "session",
            "password", "passwd", "pwd", "cookie", "jwt", "bearer", "oauth", "credential", "csrf", "xsrf",
            "apikey", "apiKey", "api_key", "access_key", "private_key", "key"]
    for key in keys:
        assert not nollm_map.read_only_eligible("GET", f"https://shop.test/api/search?{key}=abc"), key
    assert nollm_map.read_only_eligible("GET", "https://shop.test/api/search?keyword=lamp")
    assert nollm_map.read_only_eligible("GET", "https://shop.test/api/search?keywords=lamp+brass")


def test_sibling_host_json_endpoints_are_not_extracted_or_replayed(monkeypatch):
    """Round 3: exact host/www. alias only; a sibling subdomain is neither mapped nor replayed."""
    item = {"title": "Blue Ceramic Lamp", "price": "£20.00"}
    page = {"url": "https://shop.test/item/1", "title": "Blue Ceramic Lamp", "forms": [],
            "headings": [{"tag": "h1", "text": "Blue Ceramic Lamp"}], "text_leaves": [{"text": "£20.00"}],
            "item_groups": [], "kv_tables": [],
            "network": [
                {"method": "GET", "url": "https://api.shop.test/api/item/2", "status": 200,
                 "shape": {"title": "str"}, "sample": item},
                {"method": "GET", "url": "https://www.shop.test/api/item/2", "status": 200,
                 "shape": {"title": "str"}, "sample": item}]}
    acts = nollm_map.site_actions({"site": "shop.test", "pages": [page], "probes": []}, [], log=QUIET)["actions"]
    assert [a["url_template"] for a in acts] == ["https://www.shop.test/api/item/{id}"]
    calls = []
    monkeypatch.setattr(urllib.request.OpenerDirector, "open",
                        lambda self, req, data=None, timeout=None: calls.append(req.full_url))
    rows = stale.check_endpoints({"base_url": "https://shop.test/", "site_actions": [
        {"kind": "http_json", "name": "sibling", "url_template": "https://api.shop.test/api/item/2",
         "endpoint_shape": {"title": "str"}}]})
    assert rows[0]["status"] == "blocked" and "off the configured site" in rows[0]["error"] and calls == []


def test_appended_seed_is_not_siteprobed_before_crawl_robots_check(isolated, monkeypatch):
    """Round 3: automap pre-probes only the canonical root seed, never a newly appended start URL."""
    site, root, appended = "probe-seed.test", "https://probe-seed.test/", "https://probe-seed.test/disallowed"
    monkeypatch.setitem(sites.SITES, site, sites.auto_config(root))
    probes = []

    def fake_probe(url, timeout=10.0, fetch=None):
        probes.append(url)
        return {"url": url, "status": 200, "title": "", "verdict": "ok", "error": ""}
    monkeypatch.setattr(siteprobe, "probe", fake_probe)
    automap.ensure_map(site, appended, mapper=lambda s: {"cost": 0.0})
    assert probes == [root]
    assert sites.SITES[site]["seeds"][-1] == appended


def test_products_probe_does_not_verify_an_articles_form():
    """Round 3: form evidence must come from the same source page/action/selectors tuple."""
    action = {"kind": "form", "name": "search", "form_selector": "form#search", "input_selector": "input#q",
              "source_page": "https://shop.test/articles", "form_action": "/search"}
    probe = {"form_sel": "form#search", "input_sel": "input#q", "source_page": "https://shop.test/products",
             "form_action": "/search", "term": "lamp", "typing_requests": [], "submit_requests": [],
             "document_requests": [{"method": "GET", "url": "https://shop.test/search?q=lamp", "status": 200}]}
    crawl_data = {"site": "shop.test", "pages": [], "probes": [probe]}
    assert mapper.verified_action(action, crawl_data) is None
    probe["source_page"] = "https://shop.test/articles"
    assert mapper.verified_action(action, crawl_data)


def test_hash_spa_links_are_extracted_and_clustered(base):
    """Round 3: meaningful hash routes survive link extraction and become distinct URL patterns."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.goto(base + "/empty.html", wait_until="domcontentloaded")
            page.set_content('<a href="/#/catalog">Catalog</a><a href="/#!/about">About</a><a href="#section">Section</a>')
            digest = page.evaluate(crawl.DIGEST_JS)
        finally:
            browser.close()
    hrefs = [h for g in digest["link_groups"] for h in g["hrefs"]]
    assert base + "/#/catalog" in hrefs and base + "/#!/about" in hrefs
    assert not any(h.endswith("#section") for h in hrefs)

    def hash_page(route, token):
        return {"url": f"https://spa.test/{route}", "status": 200, "shape": route, "skeleton": ["main", token],
                "network": [], "link_groups": []}
    built = cluster.build({"site": "spa.test", "pages": [hash_page("#/catalog", "catalog"), hash_page("#/about", "about")]})
    patterns = [p for t in built["templates"] for p in t["patterns"]]
    assert "/#/catalog" in patterns and "/#/about" in patterns


def test_stale_connector_with_low_verified_presence_does_not_wait(base, waits):
    """Round 3: crawl presence and verified presence both decide whether a connector is required."""
    t = _stale_template(f"{base}/static_item.html")
    connector = {"id": "C1", "from": "item", "to": "item", "link_sel": "a.optional-catalog", "presence": 1.0,
                 "verified_presence": 0.5, "labelled": True, "role": "navigate"}
    r = _check(t, [connector])
    assert r["status"] == "fresh", r
    assert waits == []
