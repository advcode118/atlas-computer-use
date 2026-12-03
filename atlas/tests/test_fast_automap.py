"""Fast first-contact automap: tight derived crawl config, robots-compliant early exit, and one shared
verification browser. Offline; model calls are neither needed nor made."""
from __future__ import annotations

import http.server
import json
import threading
import time
import urllib.parse
from types import SimpleNamespace

import pytest
from playwright.sync_api import sync_playwright

from atlas import automap, cluster, crawl, mapper, nollm_map, sites, store, verify

QUIET = lambda *a, **k: None  # noqa: E731


@pytest.fixture(autouse=True)
def _restore_cluster_base_host():
    saved = cluster.BASE_HOST
    yield
    cluster.BASE_HOST = saved


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None, raising=False)
    monkeypatch.setattr(store, "EXPORT", tmp_path / "maps")
    monkeypatch.setattr(store, "EXPORT_PRIVATE", tmp_path / "maps_private")
    monkeypatch.setattr(mapper, "DATA", tmp_path)
    monkeypatch.setattr(sites, "_AUTO_DIR", tmp_path / "sites_auto")
    monkeypatch.setattr(automap, "_FAILED", {}, raising=False)
    saved = dict(sites.SITES)
    yield tmp_path
    sites.SITES.clear()
    sites.SITES.update(saved)


def test_fast_crawl_config_tightens_without_mutating_the_saved_config(monkeypatch):
    monkeypatch.delenv("ATLAS_FAST_MAX_PAGES", raising=False)
    monkeypatch.delenv("ATLAS_FAST_CRAWL_BUDGET_S", raising=False)
    cfg = {"max_pages": 60, "per_shape": 10, "delay_s": 0.7, "probe_terms": ["one", "two", "three"],
           "custom": "kept"}
    fast = automap.fast_crawl_config(cfg)
    assert fast["max_pages"] == 3 and fast["per_shape"] == 2 and fast["crawl_budget_s"] == 5.0
    assert fast["min_pages"] == 1 and fast["delay_s"] == 0.15 and fast["settle_ms"] == 800
    assert fast["block_media"] is True and fast["probe_terms"] == ["one"]
    assert fast["probe_typing_wait_ms"] == 100 and fast["probe_submit_wait_ms"] == 100
    assert fast["verify_max_pages"] == 1 and fast["verify_settle_ms"] == 900
    assert fast["verify_block_media"] is True and fast["custom"] == "kept"
    assert cfg == {"max_pages": 60, "per_shape": 10, "delay_s": 0.7,
                   "probe_terms": ["one", "two", "three"], "custom": "kept"}

    monkeypatch.setenv("ATLAS_FAST_MAX_PAGES", "2")
    monkeypatch.setenv("ATLAS_FAST_CRAWL_BUDGET_S", "4.5")
    fast = automap.fast_crawl_config(cfg)
    assert fast["max_pages"] == 2 and fast["crawl_budget_s"] == 4.5


def _activate_empty_map(site):
    m = {"schema": "atlas/0.1", "site": site, "base_url": f"https://{site}/", "created_at": store.now(),
         "templates": [], "connectors": [], "site_actions": [], "pages": [], "links": []}
    v = store.save(site, m, None, [], 0.0)
    store.activate(site, v, reason="test")
    return {"cost": 0.0, "active": True}


def test_ensure_map_passes_fast_options_and_marks_an_active_fast_map(isolated, monkeypatch):
    monkeypatch.setenv("ATLAS_AUTOMAP_FAST", "1")
    monkeypatch.setattr(store, "reindex", lambda *a: None)
    captured = {}

    def fake_map_site(site, **kwargs):
        captured.update(kwargs)
        return _activate_empty_map(site)

    monkeypatch.setattr(mapper, "map_site", fake_map_site)
    m, info = automap.ensure_map("fast-options.test", "https://fast-options.test/start", log=QUIET)
    assert m and info["mapped"] and info["fast"] is True
    assert captured["fast"] is True
    fast_cfg = captured["crawl_cfg"]
    # Concrete non-root start_url caps fallback browser crawl to max_pages=1 so verify skips a 2nd Chromium launch.
    assert fast_cfg["max_pages"] == 1 and fast_cfg["crawl_budget_s"] == 5.0
    assert fast_cfg["probe_terms"] == []
    # Root start_url retains the multi-page fast crawl configuration.
    captured.clear()
    m_root, info_root = automap.ensure_map("fast-root.test", "https://fast-root.test/", log=QUIET)
    assert m_root and info_root["mapped"] and info_root["fast"] is True
    root_cfg = captured["crawl_cfg"]
    assert root_cfg["max_pages"] == 3 and root_cfg["crawl_budget_s"] == 5.0
    assert root_cfg["probe_terms"] == ["getting started"]
    saved_cfg = sites.SITES["fast-options.test"]
    assert saved_cfg["max_pages"] == 60 and saved_cfg["per_shape"] == 10
    assert saved_cfg["probe_terms"] == sites.GENERIC_PROBE_TERMS
    saved = json.loads((isolated / "sites_auto" / "fast-options.test.json").read_text(encoding="utf-8"))
    assert saved["max_pages"] == 60 and "crawl_budget_s" not in saved


def test_force_remaps_an_active_site_and_reuses_it_without_force(isolated, monkeypatch):
    monkeypatch.setattr(store, "reindex", lambda *a: None)
    calls = []

    def fake_map_site(site, **kwargs):
        calls.append(site)
        return _activate_empty_map(site)

    monkeypatch.setattr(mapper, "map_site", fake_map_site)
    first, first_info = automap.ensure_map("force-refresh.test", "https://force-refresh.test/", log=QUIET)
    assert first and first_info["mapped"]
    first_version = first["version"]
    assert calls == ["force-refresh.test"]

    reused, reused_info = automap.ensure_map("force-refresh.test", "https://force-refresh.test/", log=QUIET)
    assert reused and reused["version"] == first_version
    assert calls == ["force-refresh.test"]

    refreshed, info = automap.ensure_map("force-refresh.test", "https://force-refresh.test/", log=QUIET, force=True)
    assert refreshed and refreshed["version"] > first_version
    assert calls == ["force-refresh.test", "force-refresh.test"]
    assert info["forced"] is True
    assert info["previous_map_version"] == first_version
    assert info["new_active_map"] is True


def test_ensure_map_drops_fast_kwargs_for_a_legacy_fixed_signature_map_site(isolated, monkeypatch):
    monkeypatch.setenv("ATLAS_AUTOMAP_FAST", "1")
    calls = []

    def legacy_map_site(site, model, log, labeller, actions, recrawl, anonymous):
        calls.append((site, model, recrawl, anonymous))
        return {"cost": 0.0}

    monkeypatch.setattr(mapper, "map_site", legacy_map_site)
    m, info = automap.ensure_map("legacy-mapper.test", "https://legacy-mapper.test/", log=QUIET)
    assert m is None and calls == [("legacy-mapper.test", nollm_map.MODEL_TAG, True, True)]
    assert "no template had anything usable" in info["error"]


def test_no_usable_templates_is_a_soft_reachable_signal_and_survives_failure_cache(isolated):
    calls = []

    def empty_mapper(site):
        calls.append(site)
        (mapper.DATA / f"crawl_{site}.json").write_text(
            json.dumps({"site": site, "pages": [{"url": f"https://{site}/api", "status": 200, "title": ""}]}),
            encoding="utf-8",
        )
        return {"cost": 0.0}

    m, info = automap.ensure_map("untemplated.test", "https://untemplated.test/api", mapper=empty_mapper)
    assert m is None
    assert info["error"] == "mapped, but no template had anything usable (map kept as candidate)"
    assert info["no_usable_templates"] is True and not info["external"]

    m, cached = automap.ensure_map("untemplated.test", "https://untemplated.test/api", mapper=empty_mapper)
    assert m is None and cached["cached"] is True
    assert cached["no_usable_templates"] is True
    assert len(calls) == 1

    def not_found_mapper(site):
        (mapper.DATA / f"crawl_{site}.json").write_text(
            json.dumps({"site": site, "pages": [{"url": f"https://{site}/missing", "status": 404, "title": "Not Found"}]}),
            encoding="utf-8",
        )
        return {"cost": 0.0}

    m3, info3 = automap.ensure_map("missing404.test", "https://missing404.test/missing", mapper=not_found_mapper)
    assert m3 is None and not info3.get("no_usable_templates")

    m4, info4 = automap.ensure_map("emptycrawl.test", "https://emptycrawl.test/", mapper=lambda site: {"cost": 0.0})
    assert m4 is None and not info4.get("no_usable_templates")


def test_verify_template_reuses_a_supplied_browser_and_honours_fast_limits(monkeypatch):
    def no_launch():
        raise AssertionError("verify_template launched a browser despite being given one")

    monkeypatch.setattr(verify, "sync_playwright", no_launch)
    label = {"fields": [{"name": "title", "selector": "h1", "attr": "text"}], "lists": [], "kv": [],
             "connectors": [], "uncertain": []}
    urls = ["data:text/html," + urllib.parse.quote(f"<html><body><h1>Item {i}</h1></body></html>")
            for i in range(3)]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            res = verify.verify_template({"id": "item", "examples": urls, "uncertain": []}, label, [], urls[:1],
                                         log=QUIET, browser=browser, max_pages=1, settle_ms=100,
                                         block_media=True)
            assert res["verified_on"] == 1 and res["fields"][0]["stability"] == 1.0
            assert browser.is_connected()
        finally:
            browser.close()


def test_probe_forms_uses_the_configurable_fast_waits():
    waits = []

    class Keyboard:
        def type(self, term, delay=0):
            pass

        def press(self, key):
            pass

    class Page:
        url = "https://shop.test/search"
        keyboard = Keyboard()

        def goto(self, *a, **k):
            pass

        def click(self, *a, **k):
            pass

        def wait_for_timeout(self, ms):
            waits.append(ms)

        def wait_for_load_state(self, *a, **k):
            pass

        def evaluate(self, *a, **k):
            return "input#q"

    class Rec:
        def drain(self):
            return []

        def drain_documents(self):
            return []

    form = {"method": "get", "sel": "form#search", "action": "/search",
            "inputs": [{"type": "search", "sel": "input#q", "name": "q", "visible": True}]}
    digest = {"url": "https://shop.test/", "forms": [form]}
    probes = crawl.probe_forms(Page(), Rec(), digest, ["lamp"], typing_wait_ms=100, submit_wait_ms=100)
    assert len(probes) == 1 and waits == [600, 100, 100]


def test_install_block_media_aborts_only_heavyweight_resources():
    captured = {}

    class Route:
        def __init__(self, kind):
            self.request = SimpleNamespace(resource_type=kind)
            self.result = None

        def abort(self):
            self.result = "abort"

        def continue_(self):
            self.result = "continue"

    class Ctx:
        def route(self, pattern, handler):
            captured["pattern"] = pattern
            captured["handler"] = handler

    crawl.install_block_media(Ctx())
    assert captured["pattern"] == "**/*"
    for kind in ("image", "media", "font"):
        route = Route(kind)
        captured["handler"](route)
        assert route.result == "abort"
    for kind in ("document", "stylesheet", "script", "xhr", "fetch"):
        route = Route(kind)
        captured["handler"](route)
        assert route.result == "continue"


def _page(url, *tokens):
    return {"url": url, "status": 200, "shape": urllib.parse.urlsplit(url).path.strip("/") or "root",
            "skeleton": list(tokens), "network": [], "link_groups": [], "forms": [], "headings": []}


def _crawl_data(site):
    return {"site": site, "pages": [_page(f"https://{site}/alpha", "main", "alpha"),
                                    _page(f"https://{site}/beta", "section", "beta")], "probes": []}


def _labeller(todo, pages_by_url, connectors, model, log):
    return {t["id"]: {"label": {"name": t["id"], "purpose": "test", "fields": [], "lists": [], "kv": [],
                                "connectors": [], "uncertain": [], "url_params": []},
                      "usd": 0.0, "rejected": []} for t in todo}


def _actions(crawl_data, templates, model, log):
    return {"actions": [], "usd": 0.0, "rejected": []}


def test_fast_map_verifies_templates_sequentially_on_one_shared_browser(isolated, monkeypatch):
    site = "fast-map.test"
    monkeypatch.setitem(sites.SITES, site, sites.auto_config(f"https://{site}/"))
    launches, closed, verify_calls = [], [], []

    class FakeBrowser:
        def close(self):
            closed.append(True)

    shared_browser = FakeBrowser()

    class FakeChromium:
        def launch(self, headless=True):
            launches.append(headless)
            return shared_browser

    class FakePlaywright:
        chromium = FakeChromium()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_verify(t, label, connectors, shown, log=print, anonymous=False, browser=None, max_pages=8,
                    settle_ms=4000, block_media=False, delay_s=0.0, delays_by_origin=None):
        verify_calls.append({"id": t["id"], "browser": browser, "max_pages": max_pages,
                             "settle_ms": settle_ms, "block_media": block_media, "delay_s": delay_s,
                             "delays_by_origin": delays_by_origin})
        return {"fields": [], "lists": [], "kv": [], "connectors": [], "notes": [], "verified_on": 0, "held_out": 0}

    def no_threadpool(*a, **k):
        raise AssertionError("fast verification must not use the template ThreadPoolExecutor")

    monkeypatch.setattr(mapper, "sync_playwright", lambda: FakePlaywright())
    monkeypatch.setattr(mapper, "ThreadPoolExecutor", no_threadpool)
    monkeypatch.setattr(verify, "verify_template", fake_verify)
    delays = {f"https://{site}": 0.01}
    crawl_data = {**_crawl_data(site), "robot_delay_s": 0.01, "robot_delays_by_origin": delays,
                  "last_navigation_monotonic": time.monotonic() - 1.0}
    mapper.map_site(site, crawl_data=crawl_data, labeller=_labeller, actions=_actions, log=QUIET,
                    fast=True, crawl_cfg={"verify_max_pages": 2, "verify_settle_ms": 1500,
                                          "verify_block_media": True})
    assert launches == [True] and closed == [True]
    assert len(verify_calls) == 2
    assert all(c["browser"] is shared_browser for c in verify_calls)
    assert [(c["max_pages"], c["settle_ms"], c["block_media"]) for c in verify_calls] == [(2, 1500, True)] * 2
    assert [c["delay_s"] for c in verify_calls] == [0.01, 0.01]
    assert [c["delays_by_origin"] for c in verify_calls] == [delays, delays]


def test_full_map_keeps_the_legacy_verify_call_signature(isolated, monkeypatch):
    site = "full-map-verify.test"
    monkeypatch.setitem(sites.SITES, site, sites.auto_config(f"https://{site}/"))
    calls = []

    def legacy_verify(t, label, connectors, shown, log=print, anonymous=False):
        calls.append(t["id"])
        return {"fields": [], "lists": [], "kv": [], "connectors": [], "notes": [], "verified_on": 0, "held_out": 0}

    monkeypatch.setattr(verify, "verify_template", legacy_verify)
    mapper.map_site(site, crawl_data=_crawl_data(site), labeller=_labeller, actions=_actions, log=QUIET, fast=False)
    assert len(calls) == 2


def test_full_map_passes_mandatory_host_envelope_to_held_out_verify(isolated, monkeypatch):
    site = "scoped-verify.test"
    monkeypatch.setitem(sites.SITES, site, sites.auto_config(f"https://{site}/"))
    seen = []

    def capture(*args, allowed_hosts, **kwargs):
        seen.append(allowed_hosts)
        return {"fields": [], "lists": [], "kv": [], "connectors": [], "notes": [], "verified_on": 0, "held_out": 0}

    monkeypatch.setattr(verify, "verify_template", capture)
    mapper.map_site(site, crawl_data=_crawl_data(site), labeller=_labeller, actions=_actions, log=QUIET,
                    fast=False, crawl_cfg={"allowed_hosts": [site]})
    assert seen == [(site,), (site,)]


def test_fast_map_accepts_a_legacy_fixed_signature_verify_double_without_launching(isolated, monkeypatch):
    site = "legacy-verify.test"
    monkeypatch.setitem(sites.SITES, site, sites.auto_config(f"https://{site}/"))
    calls = []

    def legacy_verify(t, label, connectors, shown, log=print, anonymous=False):
        calls.append(t["id"])
        return {"fields": [], "lists": [], "kv": [], "connectors": [], "notes": [], "verified_on": 0, "held_out": 0}

    def no_playwright():
        raise AssertionError("a fixed-signature verify double cannot use the shared browser")

    monkeypatch.setattr(mapper, "sync_playwright", no_playwright)
    monkeypatch.setattr(verify, "verify_template", legacy_verify)
    mapper.map_site(site, crawl_data=_crawl_data(site), labeller=_labeller, actions=_actions, log=QUIET, fast=True)
    assert len(calls) == 2


class CrawlDelayHandler(http.server.BaseHTTPRequestHandler):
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
            return self._send("User-agent: *\nCrawl-delay: 30\n", "text/plain")
        if self.path == "/other":
            return self._send("<html><body><h1>Other</h1></body></html>")
        return self._send('<html><body><h1>Root</h1><a href="/other">Other</a></body></html>')


@pytest.fixture
def crawl_delay_site():
    CrawlDelayHandler.hits = []
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), CrawlDelayHandler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        yield f"http://127.0.0.1:{server.server_port}"
        server.shutdown()
        worker.join()


def test_large_robots_crawl_delay_still_maps_the_root_without_a_trailing_wait(crawl_delay_site):
    root = crawl_delay_site + "/"
    cfg = {"base_url": root, "seeds": [root], "allow": "^" + crawl_delay_site.replace(".", r"\.") + "/",
           "deny": r"(?!)", "max_pages": 5, "per_shape": 2, "delay_s": 0.15, "probe_terms": [],
           "crawl_budget_s": 2.0, "min_pages": 1, "settle_ms": 100, "block_media": True}
    t0 = time.perf_counter()
    data = crawl.crawl("crawl-delay.test", cfg, log=QUIET)
    elapsed = time.perf_counter() - t0
    assert [p["url"] for p in data["pages"]] == [root]
    assert elapsed < 10.0  # Crawl-delay is 30 s: no second request is made, so no trailing sleep is needed.
    assert not any(hit.startswith("/other") for hit in CrawlDelayHandler.hits)


class SearchCrawlDelayHandler(http.server.BaseHTTPRequestHandler):
    hits = []
    robots_body = "User-agent: *\nAllow: /\n"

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
        type(self).hits.append((time.monotonic(), self.path))
        if self.path == "/robots.txt":
            return self._send(self.robots_body, "text/plain")
        if self.path.startswith("/search"):
            return self._send("<html><body><h1>Results</h1><p>lamp</p></body></html>")
        return self._send("""<html><body><h1>Root</h1>
            <form method="get" action="/search"><input type="search" name="q"></form>
            </body></html>""")


def test_search_probe_and_landing_never_violate_robots_crawl_delay(monkeypatch):
    delay = 0.25
    monkeypatch.setattr(crawl.Robots, "delay", lambda self, url: delay)
    SearchCrawlDelayHandler.hits = []
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), SearchCrawlDelayHandler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        root = f"http://127.0.0.1:{server.server_port}/"
        cfg = {"base_url": root, "seeds": [root], "allow": r"^http://127\.0\.0\.1:", "deny": r"(?!)",
               "max_pages": 3, "per_shape": 2, "delay_s": 0.05, "probe_terms": ["lamp"],
               "crawl_budget_s": 8.0, "min_pages": 1, "settle_ms": 100, "block_media": True,
               "probe_typing_wait_ms": 50, "probe_submit_wait_ms": 50}
        try:
            data = crawl.crawl("search-delay.test", cfg, log=QUIET)
        finally:
            server.shutdown()
            worker.join()
    document_hits = [(at, path) for at, path in SearchCrawlDelayHandler.hits if path != "/robots.txt"]
    assert data["robot_delay_s"] == delay
    assert data["probes"] and len(data["probes"]) == 1
    assert sum(1 for p in data["pages"] if p.get("via_probe")) == 1
    assert [path for _, path in document_hits] == ["/", "/search?q=lamp", "/search?q=lamp"]
    # root, submit landing, fresh-context probe-landing verification; the already-open source page is not reloaded
    gaps = [b[0] - a[0] for a, b in zip(document_hits, document_hits[1:])]
    assert all(gap >= delay - 0.03 for gap in gaps)


def test_crawl_delay_exceeding_budget_skips_probe_submit_instead_of_breaking_the_fast_budget():
    class EightSecondDelay(SearchCrawlDelayHandler):
        hits = []
        robots_body = "User-agent: *\nCrawl-delay: 8\n"

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), EightSecondDelay) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        root = f"http://127.0.0.1:{server.server_port}/"
        cfg = {"base_url": root, "seeds": [root], "allow": r"^http://127\.0\.0\.1:", "deny": r"(?!)",
               "max_pages": 3, "per_shape": 2, "delay_s": 0.05, "probe_terms": ["q"],
               "crawl_budget_s": 7.0, "min_pages": 1, "settle_ms": 100, "block_media": True,
               "probe_typing_wait_ms": 50, "probe_submit_wait_ms": 50}
        try:
            data = crawl.crawl("five-second-delay.test", cfg, log=QUIET)
        finally:
            server.shutdown()
            worker.join()
    hits = [(at, path) for at, path in EightSecondDelay.hits if path != "/robots.txt"]
    assert data["robot_delay_s"] == 8
    assert data["probes"] == []  # the submit would have required another 8 s inside the fast crawl budget
    assert [path for _, path in hits] == ["/"]  # the already-open source page is not reloaded
    assert not any(path.startswith("/search") for _, path in hits)


def test_verify_template_respects_crawl_delay_and_fast_mode_verifies_at_most_one_page(monkeypatch):
    label = {"fields": [{"name": "title", "selector": "h1", "attr": "text"}], "lists": [], "kv": [],
             "connectors": [], "uncertain": []}
    urls = ["data:text/html," + urllib.parse.quote(f"<html><body><h1>Item {i}</h1></body></html>")
            for i in range(2)]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            start = time.monotonic()
            res = verify.verify_template({"id": "item", "examples": urls, "uncertain": []}, label, [], urls[:1],
                                         log=QUIET, browser=browser, max_pages=2, settle_ms=50,
                                         block_media=True, delay_s=0.2)
            assert res["verified_on"] == 2
            assert time.monotonic() - start >= 0.17
            limited = verify.verify_template({"id": "item", "examples": urls, "uncertain": []}, label, [], urls[:1],
                                             log=QUIET, browser=browser, max_pages=2, settle_ms=50,
                                             block_media=True, delay_s=2.5)
            assert limited["verified_on"] == 1
        finally:
            browser.close()


@pytest.fixture
def two_origin_servers():
    class OriginHandler(http.server.BaseHTTPRequestHandler):
        delay = 0.0
        hits = []
        peer = ""
        label = "origin"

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
            cls = type(self)
            cls.hits.append((time.monotonic(), self.path))
            if self.path == "/robots.txt":
                return self._send(f"User-agent: *\nCrawl-delay: {cls.delay}\n", "text/plain")
            if self.path == "/":
                body = f"<html><h1>{cls.label} root</h1><a href='{cls.peer}/one'>peer one</a><a href='/two'>two</a></html>"
            elif self.path == "/one":
                body = f"<html><h1>{cls.label} one</h1><a href='/two'>two</a></html>"
            else:
                body = f"<html><h1>{cls.label} two</h1></html>"
            return self._send(body)

    class OriginA(OriginHandler):
        delay = 2
        hits = []
        label = "alpha"

    class OriginB(OriginHandler):
        delay = 1
        hits = []
        label = "beta"

    server_a = http.server.ThreadingHTTPServer(("127.0.0.1", 0), OriginA)
    server_b = http.server.ThreadingHTTPServer(("127.0.0.1", 0), OriginB)
    workers = []
    for server in (server_a, server_b):
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        workers.append(worker)
    root_a = f"http://127.0.0.1:{server_a.server_port}"
    root_b = f"http://127.0.0.1:{server_b.server_port}"
    OriginA.peer = root_b
    try:
        yield {"a": (root_a, OriginA), "b": (root_b, OriginB)}
    finally:
        for server in (server_a, server_b):
            server.shutdown()
            server.server_close()
        for worker in workers:
            worker.join(timeout=2)


def test_crawl_enforces_each_origins_own_robots_crawl_delay(two_origin_servers):
    root_a, handler_a = two_origin_servers["a"]
    root_b, handler_b = two_origin_servers["b"]
    cfg = {"base_url": root_a + "/", "seeds": [root_a + "/"], "allow": r"^http://127\.0\.0\.1:",
           "deny": r"(?!)", "max_pages": 4, "per_shape": 5, "delay_s": 0.01, "probe_terms": [],
           "crawl_budget_s": 8.0, "min_pages": 1, "settle_ms": 80, "block_media": True}

    data = crawl.crawl("two-origins.test", cfg, log=QUIET)

    a_hits = [(at, path) for at, path in handler_a.hits if path != "/robots.txt"]
    b_hits = [(at, path) for at, path in handler_b.hits if path != "/robots.txt"]
    assert len(a_hits) == len(b_hits) == 2
    assert a_hits[1][0] - a_hits[0][0] >= 1.97, (a_hits, b_hits)
    assert b_hits[1][0] - b_hits[0][0] >= 0.97
    combined = sorted([(at, "a", path) for at, path in a_hits] + [(at, "b", path) for at, path in b_hits])
    first_b = next(i for i, hit in enumerate(combined) if hit[1] == "b")
    assert combined[first_b][0] - combined[first_b - 1][0] < 1.75  # not gated on alpha's 2 s delay
    assert data["robot_delays_by_origin"][root_a] == 2
    assert data["robot_delays_by_origin"][root_b] == 1
    assert data["robot_delay_s"] == 2
    assert len(data["pages"]) == 4


def test_verify_template_enforces_each_origins_own_delay(two_origin_servers):
    root_a, handler_a = two_origin_servers["a"]
    root_b, handler_b = two_origin_servers["b"]
    label = {"fields": [{"name": "title", "selector": "h1", "attr": "text"}], "lists": [], "kv": [],
             "connectors": [], "uncertain": []}
    urls = [root_a + "/one", root_b + "/one", root_b + "/two", root_a + "/two"]
    delays = {root_a: 1.0, root_b: 0.15}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            res = verify.verify_template({"id": "item", "examples": urls, "uncertain": []}, label, [], urls[:1],
                                         log=QUIET, browser=browser, max_pages=4, settle_ms=50,
                                         block_media=True, delay_s=0.0, delays_by_origin=delays)
        finally:
            browser.close()

    assert res["verified_on"] == 4
    a_hits = [(at, path) for at, path in handler_a.hits if path != "/robots.txt"]
    b_hits = [(at, path) for at, path in handler_b.hits if path != "/robots.txt"]
    assert len(a_hits) == len(b_hits) == 2
    assert a_hits[1][0] - a_hits[0][0] >= 0.97
    assert 0.12 <= b_hits[1][0] - b_hits[0][0] < 0.75
    assert b_hits[0][0] - a_hits[0][0] < 0.75  # beta starts without waiting for alpha's 1 s delay
