"""Offline regression tests for crawl probe timing, redirect scope checks, and automap seed identity."""
from __future__ import annotations

import http.server
import threading
import time

import pytest

from atlas import automap, crawl, mapper, sites, siteprobe, store

REAL_SITEPROBE_PROBE = siteprobe.probe

QUIET = lambda *a, **k: None  # noqa: E731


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


def test_fast_crawl_config_uses_near_zero_configurable_probe_waits(monkeypatch):
    for name in ("ATLAS_FAST_PROBE_FOCUS_WAIT_MS", "ATLAS_FAST_PROBE_TYPING_DELAY_MS",
                 "ATLAS_FAST_PROBE_TYPING_WAIT_MS", "ATLAS_FAST_PROBE_SUBMIT_WAIT_MS"):
        monkeypatch.delenv(name, raising=False)
    fast = automap.fast_crawl_config({"max_pages": 60, "per_shape": 10, "delay_s": 0.7, "probe_terms": ["x"]})
    assert fast["probe_focus_wait_ms"] == 25
    assert fast["probe_typing_delay_ms"] == 5
    assert fast["probe_typing_wait_ms"] == 100
    assert fast["probe_submit_wait_ms"] == 100

    monkeypatch.setenv("ATLAS_FAST_PROBE_FOCUS_WAIT_MS", "0")
    monkeypatch.setenv("ATLAS_FAST_PROBE_TYPING_DELAY_MS", "1")
    monkeypatch.setenv("ATLAS_FAST_PROBE_TYPING_WAIT_MS", "2")
    monkeypatch.setenv("ATLAS_FAST_PROBE_SUBMIT_WAIT_MS", "3")
    fast = automap.fast_crawl_config({"probe_terms": []})
    assert fast["probe_focus_wait_ms"] == 0
    assert fast["probe_typing_delay_ms"] == 1
    assert fast["probe_typing_wait_ms"] == 2
    assert fast["probe_submit_wait_ms"] == 3


class ProbeKeyboard:
    def __init__(self):
        self.type_delays = []

    def type(self, term, delay=0):
        self.type_delays.append(delay)

    def press(self, key):
        pass


class ProbePage:
    def __init__(self, url):
        self.url = url
        self.keyboard = ProbeKeyboard()
        self.goto_count = 0
        self.waits = []

    def goto(self, *a, **k):
        self.goto_count += 1

    def click(self, *a, **k):
        pass

    def wait_for_timeout(self, ms):
        self.waits.append(ms)

    def wait_for_load_state(self, *a, **k):
        pass

    def evaluate(self, *a, **k):
        return "input#q"


class EmptyRecorder:
    def drain(self):
        return []

    def drain_documents(self):
        return []


def _probe_form_digest(url="https://shop.test/"):
    form = {"method": "get", "sel": "form#search", "action": "/search",
            "inputs": [{"type": "search", "sel": "input#q", "name": "q", "visible": True}]}
    return {"url": url, "forms": [form]}


def test_probe_waits_are_configurable_and_the_open_source_page_is_not_reloaded():
    page = ProbePage("https://shop.test/")
    probes = crawl.probe_forms(page, EmptyRecorder(), _probe_form_digest(), ["lamp"],
                               focus_wait_ms=3, typing_delay_ms=7, typing_wait_ms=11, submit_wait_ms=13)
    assert len(probes) == 1
    assert page.goto_count == 0
    assert page.waits == [3, 11, 13]
    assert page.keyboard.type_delays == [7]

    other_page = ProbePage("https://shop.test/other")
    crawl.probe_forms(other_page, EmptyRecorder(), _probe_form_digest(), ["lamp"],
                      focus_wait_ms=0, typing_delay_ms=0, typing_wait_ms=0, submit_wait_ms=0)
    assert other_page.goto_count == 1
    assert other_page.waits == []
    assert other_page.keyboard.type_delays == [0]


def test_open_landing_digest_requires_exact_canonical_url_equality():
    class LandingPage:
        def __init__(self, url):
            self.url = url

        def evaluate(self, *a, **k):
            return {"url": self.url, "title": "Results", "forms": [], "link_groups": []}

    landed = "https://shop.test/search?q=lamp"
    digest = crawl._digest_open_landing(LandingPage(landed), landed, 200, "text/html", [], time.perf_counter())
    assert digest is not None and digest["url"] == landed
    redirected = crawl._digest_open_landing(LandingPage("https://shop.test/login"), landed, 200,
                                            "text/html", [], time.perf_counter())
    assert redirected is None


def test_seed_url_canonicalizes_case_default_ports_root_and_fragments():
    assert automap._seed_url("HTTPS://Example.test:443") == "https://example.test/"
    assert automap._seed_url("http://Example.test:80") == "http://example.test/"
    assert automap._seed_url("https://example.test:444/") == "https://example.test:444/"
    assert automap._seed_url("https://example.test/a?x=1#section") == "https://example.test/a?x=1"
    assert automap._seed_url("https://example.test/#/spa-route") == "https://example.test/#/spa-route"
    assert automap._seed_url("https://example.test/#!inbox") == "https://example.test/#!inbox"
    assert automap._seed_url("https://example.test") == "https://example.test/"
    assert automap._match_url_key("HTTPS://EXAMPLE.TEST:443/#fragment") == "https://example.test/"
    assert automap._match_url_key("HTTPS://EXAMPLE.TEST:443/#/fragment") == "https://example.test/#/fragment"


def test_with_seed_deduplicates_normalized_identity():
    cfg = sites.auto_config("https://Example.test")
    cfg["seeds"] = ["https://Example.test:443"]
    same, changed = automap.with_seed(cfg, "https://example.test/#ordinary-fragment")
    assert not changed and same is cfg

    spa, changed = automap.with_seed(cfg, "HTTPS://EXAMPLE.TEST:443/#/spa-route")
    assert changed
    assert spa["seeds"] == ["https://example.test/", "https://example.test/#/spa-route"]
    same, changed = automap.with_seed(spa, "https://example.test/#/spa-route")
    assert not changed and same is spa

    bang, changed = automap.with_seed(spa, "https://example.test/#!inbox")
    assert changed
    assert bang["seeds"][-1] == "https://example.test/#!inbox"

    added, changed = automap.with_seed(cfg, "https://EXAMPLE.test:443/inbox?x=1#frag")
    assert changed
    assert added["seeds"] == ["https://example.test/", "https://example.test/inbox?x=1"]


def test_automap_crawl_blocks_use_windows_safe_site_filenames(isolated):
    import json

    site = "127.0.0.1:8080"
    block = {"kind": "robots_disallowed", "url": "http://127.0.0.1:8080/private",
             "stage": "discovered_link", "evidence": "robots.txt disallow rule"}
    (isolated / f"crawl_{sites.safe_site_filename(site)}.json").write_text(
        json.dumps({"pages": [], "blocks": [block]}), encoding="utf-8")
    assert automap._crawl_blocks(site) == [block]


def test_failed_seed_cache_uses_normalized_seed_identity(isolated, monkeypatch):
    monkeypatch.setattr(siteprobe, "probe", lambda url, timeout=10.0, fetch=None:
                        {"url": url, "status": 200, "title": "", "verdict": "ok", "error": ""})
    calls = []

    def failing(site):
        calls.append(tuple(sites.SITES[site]["seeds"]))
        raise RuntimeError("crawl found nothing")

    m, info = automap.ensure_map("seedcache.example", "https://seedcache.example", mapper=failing)
    assert m is None and info["error"].startswith("mapping failed") and len(calls) == 1
    assert calls[0] == ("https://seedcache.example/",)

    m, cached = automap.ensure_map("seedcache.example", "HTTPS://SEEDCACHE.EXAMPLE:443/#fragment", mapper=failing)
    assert m is None and cached["cached"] is True and len(calls) == 1

    m, info = automap.ensure_map("seedcache.example", "https://seedcache.example/search#fragment", mapper=failing)
    assert m is None and len(calls) == 2
    assert calls[-1] == ("https://seedcache.example/", "https://seedcache.example/search")

    m, cached = automap.ensure_map("seedcache.example", "HTTPS://SEEDCACHE.EXAMPLE:443/search#other", mapper=failing)
    assert m is None and cached["cached"] is True and len(calls) == 2


class SearchProbeHandler(http.server.BaseHTTPRequestHandler):
    hits = []

    def log_message(self, *args):
        pass

    def _send(self, body, ctype="text/html", status=200, headers=None):
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        type(self).hits.append(self.path)
        if self.path == "/robots.txt":
            return self._send("User-agent: *\nAllow: /\n", "text/plain")
        if self.path.startswith("/search"):
            return self._send("<html><body><h1>Results</h1><p>lamp</p></body></html>")
        return self._send("""<html><body><h1>Root</h1>
            <form method="get" action="/search"><input type="search" name="q"><button>Search</button></form>
            </body></html>""")


def test_probe_landing_is_cold_refetched_without_reloading_the_open_source_page():
    SearchProbeHandler.hits = []
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), SearchProbeHandler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        root = f"http://127.0.0.1:{server.server_port}/"
        cfg = {"base_url": root, "seeds": [root], "allow": r"^http://127\.0\.0\.1:", "deny": r"(?!)",
               "max_pages": 4, "per_shape": 4, "delay_s": 0.0, "probe_terms": ["lamp"],
               "crawl_budget_s": 8.0, "min_pages": 1, "settle_ms": 50, "block_media": True,
               "probe_focus_wait_ms": 0, "probe_typing_delay_ms": 0,
               "probe_typing_wait_ms": 0, "probe_submit_wait_ms": 0}
        try:
            data = crawl.crawl("direct-probe-landing.test", cfg, log=QUIET)
        finally:
            server.shutdown()
            worker.join()

    document_hits = [path for path in SearchProbeHandler.hits if path not in ("/robots.txt", "/favicon.ico")]
    assert document_hits == ["/", "/search?q=lamp", "/search?q=lamp"]
    assert len(data["pages"]) == 2
    probe = data["probes"][0]
    assert "_landing_digest" not in probe
    assert probe["landing_ok"] is True and probe["landing_method"] == "GET"
    assert probe["landing_in_scope"] is True and probe["landing_robots_allowed"] is True
    assert probe["result_url_template"].endswith("/search?q={query}")
    landing = next(p for p in data["pages"] if p.get("via_probe") == "lamp")
    assert landing["url"].endswith("/search?q=lamp")
    assert landing["status"] == 200 and landing["content_type"] == "text/html"
    assert landing["headings"][0]["text"] == "Results"
    assert any(leaf["text"] == "lamp" for leaf in landing["text_leaves"])
    assert landing["result_url_template"].endswith("/search?q={query}")


class CookieGatedSearchHandler(SearchProbeHandler):
    def do_GET(self):
        type(self).hits.append(self.path)
        if self.path == "/robots.txt":
            return self._send("User-agent: *\nAllow: /\n", "text/plain")
        if self.path.startswith("/search"):
            if "session=yes" in (self.headers.get("Cookie") or ""):
                return self._send("<html><body><h1>Results</h1><p>lamp</p></body></html>")
            return self._send("<html><body><h1>Sign in</h1></body></html>", status=403)
        return self._send("""<html><body><h1>Root</h1>
            <form method="get" action="/search"><input type="search" name="q"><button>Search</button></form>
            </body></html>""", headers={"Set-Cookie": "session=yes; Path=/"})


def test_cookie_gated_probe_landing_fails_cold_verification_and_is_not_published():
    CookieGatedSearchHandler.hits = []
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), CookieGatedSearchHandler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        root = f"http://127.0.0.1:{server.server_port}/"
        cfg = {"base_url": root, "seeds": [root], "allow": r"^http://127\.0\.0\.1:", "deny": r"(?!)",
               "max_pages": 4, "per_shape": 4, "delay_s": 0.0, "probe_terms": ["lamp"],
               "crawl_budget_s": 8.0, "min_pages": 1, "settle_ms": 50, "block_media": True,
               "probe_focus_wait_ms": 0, "probe_typing_delay_ms": 0,
               "probe_typing_wait_ms": 0, "probe_submit_wait_ms": 0}
        try:
            data = crawl.crawl("cookie-gated-probe.test", cfg, log=QUIET)
        finally:
            server.shutdown()
            worker.join()

    document_hits = [path for path in CookieGatedSearchHandler.hits if path not in ("/robots.txt", "/favicon.ico")]
    assert document_hits == ["/", "/search?q=lamp", "/search?q=lamp"]
    probe = data["probes"][0]
    assert probe["landing_status"] == 403
    assert probe["landing_ok"] is False
    assert "result_url_template" not in probe
    assert not any(p.get("result_url_template") for p in data["pages"])


class DeniedFormActionHandler(SearchProbeHandler):
    def do_GET(self):
        type(self).hits.append(self.path)
        if self.path == "/robots.txt":
            return self._send("User-agent: *\nAllow: /\n", "text/plain")
        if self.path.startswith("/denied-search"):
            return self._send("<html><body><h1>Denied results</h1></body></html>")
        return self._send("""<html><body><h1>Root</h1>
            <form method="get" action="/denied-search"><input type="search" name="q"></form>
            </body></html>""")


def test_out_of_scope_form_action_is_rejected_before_probing_or_submitting():
    DeniedFormActionHandler.hits = []
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), DeniedFormActionHandler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        root = f"http://127.0.0.1:{server.server_port}/"
        cfg = {"base_url": root, "seeds": [root], "allow": r"^http://127\.0\.0\.1:", "deny": r"/denied-search",
               "max_pages": 2, "per_shape": 2, "delay_s": 0.0, "probe_terms": ["lamp"],
               "crawl_budget_s": 5.0, "min_pages": 1, "settle_ms": 50, "block_media": True,
               "probe_focus_wait_ms": 0, "probe_typing_delay_ms": 0,
               "probe_typing_wait_ms": 0, "probe_submit_wait_ms": 0}
        try:
            data = crawl.crawl("denied-form-action.test", cfg, log=QUIET)
        finally:
            server.shutdown()
            worker.join()

    assert data["probes"] == []
    assert {b["kind"] for b in data["blocks"]} == {"out_of_scope_form_action"}
    assert not any(path.startswith("/denied-search") for path in DeniedFormActionHandler.hits)


class ColdRedirectSearchHandler(SearchProbeHandler):
    def do_GET(self):
        type(self).hits.append(self.path)
        if self.path == "/robots.txt":
            return self._send("User-agent: *\nAllow: /\n", "text/plain")
        if self.path.startswith("/denied"):
            return self._send("<html><body><h1>Denied</h1></body></html>")
        if self.path.startswith("/search"):
            if "session=yes" in (self.headers.get("Cookie") or ""):
                return self._send("<html><body><h1>Results</h1><p>lamp</p></body></html>")
            self.send_response(302)
            self.send_header("Location", "/denied")
            self.end_headers()
            return
        return self._send("""<html><body><h1>Root</h1>
            <form method="get" action="/search"><input type="search" name="q"></form>
            </body></html>""", headers={"Set-Cookie": "session=yes; Path=/"})


def test_cold_probe_final_url_is_rechecked_before_the_digest_is_appended():
    ColdRedirectSearchHandler.hits = []
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), ColdRedirectSearchHandler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        root = f"http://127.0.0.1:{server.server_port}/"
        cfg = {"base_url": root, "seeds": [root], "allow": r"^http://127\.0\.0\.1:", "deny": r"/denied",
               "max_pages": 4, "per_shape": 4, "delay_s": 0.0, "probe_terms": ["lamp"],
               "crawl_budget_s": 8.0, "min_pages": 1, "settle_ms": 50, "block_media": True,
               "probe_focus_wait_ms": 0, "probe_typing_delay_ms": 0,
               "probe_typing_wait_ms": 0, "probe_submit_wait_ms": 0}
        try:
            data = crawl.crawl("cold-probe-redirect.test", cfg, log=QUIET)
        finally:
            server.shutdown()
            worker.join()

    document_hits = [path for path in ColdRedirectSearchHandler.hits if path not in ("/robots.txt", "/favicon.ico")]
    assert document_hits == ["/", "/search?q=lamp", "/search?q=lamp"]
    assert "/denied" not in ColdRedirectSearchHandler.hits
    probe = data["probes"][0]
    assert probe["landing_ok"] is False and "result_url_template" not in probe
    assert not any(p.get("via_probe") for p in data["pages"])
    assert any(b["kind"] == "out_of_scope_redirect" and b["stage"] == "redirect_hop" for b in data["blocks"])


class RedirectScopeHandler(http.server.BaseHTTPRequestHandler):
    hits = []
    peer = ""

    def log_message(self, *args):
        pass

    def _send(self, body, ctype="text/html"):
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _redirect(self, target):
        self.send_response(302)
        self.send_header("Location", target)
        self.end_headers()

    def do_GET(self):
        type(self).hits.append(self.path)
        if self.path == "/robots.txt":
            return self._send("User-agent: *\nDisallow: /private\n", "text/plain")
        if self.path == "/to-private":
            return self._redirect("/private")
        if self.path == "/to-denied":
            return self._redirect("/denied")
        if self.path == "/to-offsite":
            return self._redirect(type(self).peer + "/offsite")
        if self.path == "/private":
            return self._send("<html><body><h1>Private</h1><a href='/leak-private'>leak</a></body></html>")
        if self.path == "/denied":
            return self._send("<html><body><h1>Denied</h1><a href='/leak-denied'>leak</a></body></html>")
        return self._send("<html><body><h1>Root</h1></body></html>")


class OffsiteHandler(http.server.BaseHTTPRequestHandler):
    hits = []
    main = ""

    def log_message(self, *args):
        pass

    def do_GET(self):
        type(self).hits.append(self.path)
        body = ("<html><body><h1>Offsite</h1><a href='" + type(self).main + "leak-offsite'>leak</a></body></html>").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def test_redirected_final_urls_are_rechecked_against_robots_scope_and_host():
    RedirectScopeHandler.hits = []
    OffsiteHandler.hits = []
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), RedirectScopeHandler) as server:
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), OffsiteHandler) as peer_server:
            workers = []
            for srv in (server, peer_server):
                worker = threading.Thread(target=srv.serve_forever, daemon=True)
                worker.start()
                workers.append(worker)
            root = f"http://127.0.0.1:{server.server_port}/"
            peer = f"http://127.0.0.1:{peer_server.server_port}"
            RedirectScopeHandler.peer = peer
            OffsiteHandler.main = root
            cfg = {"base_url": root, "seeds": [root + "to-private", root + "to-denied", root + "to-offsite"],
                   "allow": r"^http://127\.0\.0\.1:", "deny": r"/denied",
                   "max_pages": 5, "per_shape": 5, "delay_s": 0.0, "probe_terms": [],
                   "crawl_budget_s": 10.0, "min_pages": 1, "settle_ms": 50, "block_media": True}
            try:
                data = crawl.crawl("redirect-scope.test", cfg, log=QUIET)
            finally:
                for srv in (server, peer_server):
                    srv.shutdown()
                for worker in workers:
                    worker.join()

    assert data["pages"] == []
    blocks = {(b["kind"], b["stage"]) for b in data["blocks"]}
    assert ("robots_disallowed", "redirect_hop") in blocks
    assert ("out_of_scope_redirect", "redirect_hop") in blocks
    assert ("offsite_redirect", "redirect_hop") in blocks
    assert not any("/leak" in path for path in RedirectScopeHandler.hits)
    assert "/private" not in RedirectScopeHandler.hits
    assert "/denied" not in RedirectScopeHandler.hits
    assert "/offsite" not in OffsiteHandler.hits


class RedirectBounceHandler(RedirectScopeHandler):
    def do_GET(self):
        type(self).hits.append(self.path)
        if self.path == "/robots.txt":
            return self._send("User-agent: *\nDisallow: /forbidden-hop\n", "text/plain")
        if self.path == "/start-bounce":
            return self._redirect("/forbidden-hop")
        if self.path == "/forbidden-hop":
            return self._redirect("/allowed-final")
        if self.path == "/allowed-final":
            return self._send("<html><body><h1>Allowed final</h1></body></html>")
        return self._send("<html><body><h1>Root</h1></body></html>")


def _bounce_crawl(server, monkeypatch=None):
    if monkeypatch is not None:
        monkeypatch.setattr(crawl, "DocumentNavigationGuard", lambda page, check: None)
    root = f"http://127.0.0.1:{server.server_port}/"
    cfg = {"base_url": root, "seeds": [root + "start-bounce"], "allow": r"^http://127\.0\.0\.1:",
           "deny": r"(?!)", "max_pages": 3, "per_shape": 3, "delay_s": 0.0, "probe_terms": [],
           "crawl_budget_s": 6.0, "min_pages": 1, "settle_ms": 50, "block_media": True}
    return crawl.crawl("redirect-bounce.test", cfg, log=QUIET)


def test_disallowed_intermediate_redirect_hop_is_never_fetched_even_when_final_is_allowed():
    RedirectBounceHandler.hits = []
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), RedirectBounceHandler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            data = _bounce_crawl(server)
        finally:
            server.shutdown()
            worker.join()

    assert data["pages"] == []
    assert "/start-bounce" in RedirectBounceHandler.hits
    assert "/forbidden-hop" not in RedirectBounceHandler.hits
    assert "/allowed-final" not in RedirectBounceHandler.hits
    assert any(b["kind"] == "robots_disallowed" and b["stage"] == "redirect_hop"
               and b["url"].endswith("/forbidden-hop") for b in data["blocks"])


def test_redirect_chain_postcheck_catches_a_disallowed_intermediate_hop(monkeypatch):
    RedirectBounceHandler.hits = []
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), RedirectBounceHandler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            data = _bounce_crawl(server, monkeypatch)
        finally:
            server.shutdown()
            worker.join()

    assert data["pages"] == []
    assert "/forbidden-hop" in RedirectBounceHandler.hits  # no guard in this fallback-only arm
    assert "/allowed-final" in RedirectBounceHandler.hits
    assert any(b["kind"] == "robots_disallowed" and b["stage"] == "redirected_final_url"
               and b["url"].endswith("/forbidden-hop")
               and "intermediate redirect hop" in b["evidence"] for b in data["blocks"])


class MetaRedirectHandler(RedirectScopeHandler):
    target = ""

    def do_GET(self):
        type(self).hits.append(self.path)
        if self.path == "/robots.txt":
            return self._send("User-agent: *\nAllow: /\n", "text/plain")
        body = ("<html><head><meta http-equiv='refresh' content='0;url=" + type(self).target
                + "'></head><body><h1>Meta</h1></body></html>")
        return self._send(body)


def test_client_side_meta_navigation_to_an_offsite_url_is_blocked_before_fetch():
    MetaRedirectHandler.hits = []
    OffsiteHandler.hits = []
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), MetaRedirectHandler) as server:
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), OffsiteHandler) as peer_server:
            workers = []
            for srv in (server, peer_server):
                worker = threading.Thread(target=srv.serve_forever, daemon=True)
                worker.start()
                workers.append(worker)
            root = f"http://127.0.0.1:{server.server_port}/"
            MetaRedirectHandler.target = f"http://127.0.0.1:{peer_server.server_port}/offsite"
            cfg = {"base_url": root, "seeds": [root], "allow": r"^http://127\.0\.0\.1:", "deny": r"(?!)",
                   "max_pages": 2, "per_shape": 2, "delay_s": 0.0, "probe_terms": [],
                   "crawl_budget_s": 5.0, "min_pages": 1, "settle_ms": 400, "block_media": True}
            try:
                data = crawl.crawl("meta-redirect-scope.test", cfg, log=QUIET)
            finally:
                for srv in (server, peer_server):
                    srv.shutdown()
                for worker in workers:
                    worker.join()

    assert not any(p.get("url", "").endswith("/offsite") for p in data["pages"])
    assert OffsiteHandler.hits == []
    assert any(b["kind"] == "offsite_redirect" and b["stage"] == "document_navigation"
               and b["url"].endswith("/offsite") for b in data["blocks"])


class NavigationDelayHandler(http.server.BaseHTTPRequestHandler):
    hits = []
    sleep_s = 0.8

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
            return self._send("User-agent: *\nAllow: /\n", "text/plain")
        if self.path == "/slow":
            time.sleep(type(self).sleep_s)
            return self._send("<html><body><h1>Slow</h1></body></html>")
        if self.path == "/third":
            return self._send("<html><body><h1>Third</h1></body></html>")
        return self._send("<html><body><h1>Root</h1><a href='/slow'>slow</a><a href='/third'>third</a></body></html>")


def test_crawl_delay_is_spaced_from_navigation_start_not_completion(monkeypatch):
    delay = 0.8
    monkeypatch.setattr(crawl.Robots, "delay", lambda self, url: delay)
    NavigationDelayHandler.hits = []
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), NavigationDelayHandler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        root = f"http://127.0.0.1:{server.server_port}/"
        cfg = {"base_url": root, "seeds": [root], "allow": r"^http://127\.0\.0\.1:", "deny": r"(?!)",
               "max_pages": 3, "per_shape": 5, "delay_s": 0.0, "probe_terms": [],
               "crawl_budget_s": 10.0, "min_pages": 1, "settle_ms": 50, "block_media": True}
        try:
            data = crawl.crawl("navigation-start-delay.test", cfg, log=QUIET)
        finally:
            server.shutdown()
            worker.join()

    hits = [(at, path) for at, path in NavigationDelayHandler.hits if path not in ("/robots.txt", "/favicon.ico")]
    assert [path for _, path in hits] == ["/", "/slow", "/third"]
    second_gap = hits[2][0] - hits[1][0]
    assert second_gap >= delay - 0.05
    assert second_gap < delay + 0.55
    assert len(data["pages"]) == 3


def test_siteprobe_stops_before_fetching_a_redirect_target_outside_the_operator_envelope():
    RedirectScopeHandler.hits = []
    OffsiteHandler.hits = []
    siteprobe._CACHE.clear()
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), RedirectScopeHandler) as server:
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), OffsiteHandler) as peer_server:
            workers = []
            for srv in (server, peer_server):
                worker = threading.Thread(target=srv.serve_forever, daemon=True)
                worker.start()
                workers.append(worker)
            root = f"http://127.0.0.1:{server.server_port}/"
            peer = f"http://127.0.0.1:{peer_server.server_port}"
            RedirectScopeHandler.peer = peer
            try:
                result = REAL_SITEPROBE_PROBE(root + "to-offsite", allowed_hosts=(f"127.0.0.1:{server.server_port}",))
            finally:
                for srv in (server, peer_server):
                    srv.shutdown()
                for worker in workers:
                    worker.join()

    assert RedirectScopeHandler.hits == ["/to-offsite"]
    assert OffsiteHandler.hits == []
    assert result["status"] == 302
    assert result["verdict"] == "refused"
    assert result["policy_blocked"] is True
    assert result["blocked_redirect"] == peer + "/offsite"
    assert "outside the allowed host scope" in result["error"]


def test_automap_exact_envelope_selects_the_canonical_seed_and_threads_crawl_cfg(isolated, monkeypatch):
    probe_calls = []
    map_calls = []

    def ok_probe(url, timeout=10.0, fetch=None, allowed_hosts=None):
        probe_calls.append((url, allowed_hosts))
        return {"url": url, "status": 200, "title": "", "verdict": "ok", "error": ""}

    def fake_map_site(site, model, log, labeller, actions, recrawl, anonymous, **kwargs):
        map_calls.append((site, kwargs))
        return {"cost": 0.0}

    monkeypatch.setattr(siteprobe, "probe", ok_probe)
    monkeypatch.setattr(mapper, "map_site", fake_map_site)
    m, info = automap.ensure_map(
        "www.example.test", "http://example.test/start", log=QUIET,
        allowed_hosts=["www.example.test"],
    )

    assert m is None
    assert probe_calls == [("http://www.example.test/", ("www.example.test",))]
    assert len(map_calls) == 1
    crawl_cfg = map_calls[0][1]["crawl_cfg"]
    assert crawl_cfg["allowed_hosts"] == ("www.example.test",)
    assert crawl_cfg["seeds"] == ["http://www.example.test/"]
    assert not any("example.test/start" in seed for seed in crawl_cfg["seeds"])
    assert info["operator_blocked_seeds"] == ["http://example.test/start"]
    assert not info.get("denied")


def test_document_navigation_guard_strict_mode_fails_closed_when_cdp_interception_is_missing():
    class NoCdpPage:
        url = "about:blank"
        context = object()

        def route(self, *args, **kwargs):
            pass

    with pytest.raises(RuntimeError, match="navigation guard"):
        crawl.DocumentNavigationGuard(NoCdpPage(), lambda *args: False, strict=True)

    fallback = crawl.DocumentNavigationGuard(NoCdpPage(), lambda *args: False)
    assert fallback.route_enabled is True
    assert fallback.cdp_enabled is False


def test_crawl_operator_envelope_filters_an_exact_host_seed_before_robots_or_browser_fetch():
    SearchProbeHandler.hits = []
    OffsiteHandler.hits = []
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), SearchProbeHandler) as server:
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), OffsiteHandler) as peer_server:
            workers = []
            for srv in (server, peer_server):
                worker = threading.Thread(target=srv.serve_forever, daemon=True)
                worker.start()
                workers.append(worker)
            root = f"http://127.0.0.1:{server.server_port}/"
            peer = f"http://127.0.0.1:{peer_server.server_port}/"
            cfg = {"base_url": root, "seeds": [root, peer], "allow": r"^http://127\.0\.0\.1:", "deny": r"(?!)",
                   "max_pages": 2, "per_shape": 2, "delay_s": 0.0, "probe_terms": [],
                   "crawl_budget_s": 5.0, "min_pages": 1, "settle_ms": 50, "block_media": True,
                   "allowed_hosts": (f"127.0.0.1:{server.server_port}",)}
            try:
                data = crawl.crawl("operator-seed-scope.test", cfg, log=QUIET)
            finally:
                for srv in (server, peer_server):
                    srv.shutdown()
                for worker in workers:
                    worker.join()

    assert data["pages"]
    assert OffsiteHandler.hits == []
    assert any(block["kind"] == "outside_operator_host_scope" and block["stage"] == "crawl_seed"
               and block["url"] == peer for block in data["blocks"])
    assert all(not page["url"].startswith(peer) for page in data["pages"])


def test_operator_host_matching_is_exact_and_never_widens_www_or_bare_spellings():
    envelope = ("www.example.test",)
    assert siteprobe.host_allowed("https://www.example.test/", envelope)
    assert not siteprobe.host_allowed("https://example.test/", envelope)
    assert not siteprobe.host_allowed("https://www.example.test:444/", envelope)
    wildcard = ("*.example.test",)
    assert siteprobe.host_allowed("https://api.example.test/", wildcard)
    assert not siteprobe.host_allowed("https://example.test/", wildcard)
    assert not siteprobe.host_allowed("https://otherexample.test/", wildcard)


def test_crawl_strict_operator_envelope_blocks_a_redirect_hop_before_the_target_fetch():
    RedirectScopeHandler.hits = []
    OffsiteHandler.hits = []
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), RedirectScopeHandler) as server:
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), OffsiteHandler) as peer_server:
            workers = []
            for srv in (server, peer_server):
                worker = threading.Thread(target=srv.serve_forever, daemon=True)
                worker.start()
                workers.append(worker)
            root = f"http://127.0.0.1:{server.server_port}/"
            peer = f"http://127.0.0.1:{peer_server.server_port}"
            RedirectScopeHandler.peer = peer
            cfg = {"base_url": root, "seeds": [root + "to-offsite"], "allow": r"^http://127\.0\.0\.1:",
                   "deny": r"(?!)", "max_pages": 2, "per_shape": 2, "delay_s": 0.0, "probe_terms": [],
                   "crawl_budget_s": 5.0, "min_pages": 1, "settle_ms": 50, "block_media": True}
            try:
                data = crawl.crawl("operator-redirect-scope.test", cfg, log=QUIET,
                                   allowed_hosts=(f"127.0.0.1:{server.server_port}",))
            finally:
                for srv in (server, peer_server):
                    srv.shutdown()
                for worker in workers:
                    worker.join()

    assert data["pages"] == []
    assert "/to-offsite" in RedirectScopeHandler.hits
    assert OffsiteHandler.hits == []
    assert any(block["kind"] == "outside_operator_host_scope" and block["stage"] == "redirect_hop"
               and block["url"] == peer + "/offsite" for block in data["blocks"])


class RobotsRedirectScopeHandler(RedirectScopeHandler):
    def do_GET(self):
        type(self).hits.append(self.path)
        if self.path == "/robots.txt":
            return self._redirect(type(self).peer + "/robots.txt")
        return self._send("<html><body><h1>Root</h1></body></html>")


def test_crawl_operator_envelope_blocks_a_robots_redirect_before_the_target_fetch():
    RobotsRedirectScopeHandler.hits = []
    OffsiteHandler.hits = []
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), RobotsRedirectScopeHandler) as server:
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), OffsiteHandler) as peer_server:
            workers = []
            for srv in (server, peer_server):
                worker = threading.Thread(target=srv.serve_forever, daemon=True)
                worker.start()
                workers.append(worker)
            root = f"http://127.0.0.1:{server.server_port}/"
            RobotsRedirectScopeHandler.peer = f"http://127.0.0.1:{peer_server.server_port}"
            cfg = {"base_url": root, "seeds": [root], "allow": r"^http://127\.0\.0\.1:", "deny": r"(?!)",
                   "max_pages": 1, "per_shape": 1, "delay_s": 0.0, "probe_terms": [],
                   "crawl_budget_s": 5.0, "min_pages": 1, "settle_ms": 50, "block_media": True}
            try:
                crawl.crawl("operator-robots-redirect.test", cfg, log=QUIET,
                            allowed_hosts=(f"127.0.0.1:{server.server_port}",))
            finally:
                for srv in (server, peer_server):
                    srv.shutdown()
                for worker in workers:
                    worker.join()

    assert "/robots.txt" in RobotsRedirectScopeHandler.hits
    assert OffsiteHandler.hits == []
