"""Regression tests for strict public www./apex aliasing and static single-page bootstrap."""
from __future__ import annotations

import json
import time

import pytest

from atlas import automap, crawl, mapper as mapper_mod, runtime, sandbox_proxy, sites, siteprobe, store
from atlas.compass.safety import Budgets, GrantedScope, check_scope

QUIET = lambda *a, **k: None  # noqa: E731


def test_public_twin_helper_excludes_ips_loopback_single_labels_and_local_names():
    assert sandbox_proxy.www_apex_twin("unicode.org") == "www.unicode.org"
    assert sandbox_proxy.www_apex_twin("www.unicode.org") == "unicode.org"
    for host in ("127.0.0.1", "www.127.0.0.1", "localhost", "www.localhost", "intranet",
                 "foo.local", "www.foo.local", "*.unicode.org",
                 "home.arpa", "router.home.arpa", "127.1", "10.1", "0x7f.1", "foo.internal"):
        assert sandbox_proxy.www_apex_twin(host) == ""


def test_public_www_grant_allows_only_the_exact_apex_twin():
    scope = GrantedScope(hosts=frozenset({"www.unicode.org"}))
    assert check_scope({"start_url": "https://unicode.org/Public/Blocks.txt"}, scope) is None
    assert check_scope({"start_url": "https://www.unicode.org/Public/Blocks.txt"}, scope) is None
    assert check_scope({"start_url": "https://admin.unicode.org/"}, scope) is not None
    assert check_scope({"start_url": "https://api.unicode.org/"}, scope) is not None
    assert check_scope({"start_url": "https://evilunicode.org/"}, scope) is not None
    assert check_scope({"start_url": "https://evil-unicode.org/"}, scope) is not None
    assert check_scope({"start_url": "https://unicode.org:8443/Public/Blocks.txt"}, scope) is not None


def test_public_apex_grant_allows_its_exact_www_twin_on_the_same_port():
    scope = GrantedScope(hosts=frozenset({"unicode.org"}))
    assert check_scope({"start_url": "https://unicode.org/Public/Blocks.txt"}, scope) is None
    assert check_scope({"start_url": "https://www.unicode.org/Public/Blocks.txt"}, scope) is None
    assert check_scope({"start_url": "https://unicode.org:8443/Public/Blocks.txt"}, scope) is not None

    non_default = GrantedScope(hosts=frozenset({"www.unicode.org:8443"}))
    assert check_scope({"start_url": "https://unicode.org:8443/Public/Blocks.txt"}, non_default) is None
    assert check_scope({"start_url": "https://unicode.org/Public/Blocks.txt"}, non_default) is not None


def test_reserved_test_host_scope_keeps_legacy_fixture_behavior():
    scoped_port = GrantedScope(hosts=frozenset({"WWW.Upper-Service.TEST:8080"}))
    assert check_scope({"start_url": "http://app.upper-service.test:8080/x"}, scoped_port) is None
    assert check_scope({"start_url": "http://app.upper-service.test:8081/x"}, scoped_port) is not None


def test_special_use_internal_www_grant_never_widens_to_siblings():
    scope = GrantedScope(hosts=frozenset({"www.service.internal"}))
    assert check_scope({"start_url": "https://www.service.internal/ok"}, scope) is None
    assert check_scope({"start_url": "https://service.internal/"}, scope) is not None
    assert check_scope({"start_url": "https://api.service.internal/"}, scope) is not None
    local_scope = GrantedScope(hosts=frozenset({"www.printer.local"}))
    assert check_scope({"start_url": "http://admin.printer.local/"}, local_scope) is not None


def test_runtime_public_origin_expands_twin_and_default_web_ports_only():
    # Derived from start_url/key (no explicit operator cap): expands public twin + 80/443.
    origins, loopbacks = runtime._egress_policy_for_script(
        "unused.py", None, {}, None, start_url="https://unicode.org/Public/Blocks.txt")
    assert set(origins) == {
        ("unicode.org", 443), ("www.unicode.org", 443),
        ("unicode.org", 80), ("www.unicode.org", 80),
    }
    assert loopbacks == set()

    origins, loopbacks = runtime._egress_policy_for_script(
        "unused.py", None, {}, None, start_url="https://unicode.org:8443/Public/Blocks.txt")
    assert set(origins) == {("unicode.org", 8443), ("www.unicode.org", 8443)}
    assert loopbacks == set()

    # Explicit operator allowed_hosts cap stays exact and never widens to the unlisted twin.
    explicit, loopbacks = runtime._egress_policy_for_script(
        "unused.py", "www.unicode.org", {}, ["https://www.unicode.org/Public/Blocks.txt"])
    assert explicit == [("www.unicode.org", 443)]
    assert loopbacks == set()


def test_runtime_loopback_origins_remain_exact_port_and_never_get_www_aliases():
    origins, loopbacks = runtime._egress_policy_for_script(
        "unused.py", None, {}, ["http://127.0.0.1:54321/fixture"])
    assert origins == [("127.0.0.1", 54321)]
    assert loopbacks == {("127.0.0.1", 54321)}
    assert all(not host.startswith("www.") for host, _port in origins)

    origins, loopbacks = runtime._egress_policy_for_script(
        "unused.py", None, {}, None, start_url="https://localhost:8443/start")
    assert origins == [("localhost", 8443)]
    assert loopbacks == {("localhost", 8443)}


def test_sandbox_proxy_enforces_expanded_twin_origins_without_subdomain_widening():
    proxy = sandbox_proxy.EgressProxy()
    try:
        proxy.set_allowed_hosts([
            ("unicode.org", 443), ("www.unicode.org", 443),
            ("unicode.org", 80), ("www.unicode.org", 80),
        ])
        assert proxy._allowed("unicode.org", 443)
        assert proxy._allowed("www.unicode.org", 443)
        assert proxy._allowed("unicode.org", 80)
        assert proxy._allowed("www.unicode.org", 80)
        assert not proxy._allowed("admin.unicode.org", 443)
        assert not proxy._allowed("api.unicode.org", 443)
        assert not proxy._allowed("evilunicode.org", 443)
        assert not proxy._allowed("unicode.org", 8443)
    finally:
        proxy.stop()


def test_operator_envelope_expansion_is_exact_public_twin_only():
    assert crawl.expand_allowed_host_aliases(["www.unicode.org"]) == ("unicode.org", "www.unicode.org")
    assert crawl.expand_allowed_host_aliases(["unicode.org:8443"]) == ("unicode.org:8443", "www.unicode.org:8443")
    assert crawl.expand_allowed_host_aliases(["*.unicode.org"]) == ("*.unicode.org",)
    assert crawl.expand_allowed_host_aliases(["127.0.0.1:54321"]) == ("127.0.0.1:54321",)
    assert crawl.expand_allowed_host_aliases(["www.upper-service.test"]) == ("www.upper-service.test",)


def test_worker_pool_and_compass_parallel_defaults_scale_to_six_with_env_override(monkeypatch):
    monkeypatch.delenv("ATLAS_WORKERS", raising=False)
    monkeypatch.setattr(runtime.os, "cpu_count", lambda: 16)
    assert runtime._Pool()._limit() == 6
    monkeypatch.setenv("ATLAS_WORKERS", "2")
    assert runtime._Pool()._limit() == 2
    assert Budgets().max_parallel == 6


def test_inline_static_seed_exception_preserves_sensitive_and_custom_denies():
    url = "https://static.example.com/data.json"
    cfg = sites.auto_config(url)
    assert automap._seed_in_scope(cfg, url)
    assert not automap._seed_in_scope(cfg, "https://static.example.com/admin/data.json")
    custom = dict(cfg, deny=r"\.json(?:[?#]|$)")
    assert not automap._seed_in_scope(custom, url)


@pytest.mark.parametrize(("ctype", "path", "body", "needle"), [
    ("text/plain", "/Public/Blocks.txt", "0000..007F; Basic Latin\n" + "unicode block data " * 8, "Basic Latin"),
    ("application/json", "/data.json", json.dumps({"items": [{"name": "alpha", "value": 1}]}) + "\n", "alpha"),
    ("text/csv", "/data.csv", "name,value\nalpha,1\nbeta,2\n", "alpha"),
    ("application/xhtml+xml", "/page.xhtml",
     "<html xmlns='http://www.w3.org/1999/xhtml'><head><title>XHTML facts</title></head><body><main>"
     "<h1>XHTML facts</h1><p>" + "well formed static content " * 8 + "</p></main></body></html>", "XHTML facts"),
    ("text/html", "/gnu/",
     "<html><head><title>Index of /gnu</title></head><body><h1>Index of /gnu</h1>"
     "<ul><li><a href='alpha/'>alpha/</a></li><li><a href='beta/'>beta/</a></li></ul>"
     "<p>Apache directory listing static content</p></body></html>", "Index of /gnu"),
])
def test_single_page_bootstrap_accepts_static_text_xhtml_json_csv_and_directory_pages(ctype, path, body, needle):
    url = "https://static.example.com" + path
    cfg = sites.auto_config(url)
    probe = {"url": url, "final_url": url, "status": 200, "verdict": "ok", "error": "",
             "body_text": body, "content_type": ctype}
    start = time.perf_counter()
    payload, why = automap._single_page_bootstrap("static.example.com", cfg, probe, url, None, None)
    elapsed = time.perf_counter() - start
    assert payload is not None, why
    assert elapsed < 0.1
    assert payload["bootstrap"] == "single_page_http"
    assert payload["crawl_audit"] == {"complete": True, "total_requests": 1, "write_requests": 0}
    assert len(payload["pages"]) == 1
    page = payload["pages"][0]
    assert page["url"] == url and page["final_url"] == url and page["status"] == 200
    assert page["content_type"] == ctype
    assert needle in page["text_preview"]


def test_single_page_bootstrap_rejects_a_challenge_even_if_probe_metadata_says_ok():
    url = "https://static.example.com/challenge"
    cfg = sites.auto_config(url)
    body = ("<html><head><title>Just a moment...</title><script src='https://challenges.cloudflare.com/x'></script>"
            "</head><body>Checking your browser</body></html>")
    probe = {"url": url, "final_url": url, "status": 200, "verdict": "ok", "error": "",
             "title": "Just a moment...", "body_text": body, "content_type": "text/html"}
    payload, why = automap._single_page_bootstrap("static.example.com", cfg, probe, url, None, None)
    assert payload is None
    assert why == "challenge or interstitial page"


@pytest.fixture
def isolated_automap(tmp_path, monkeypatch):
    monkeypatch.setattr(mapper_mod, "DATA", tmp_path)
    monkeypatch.setattr(sites, "_AUTO_DIR", tmp_path / "sites_auto")
    monkeypatch.setattr(automap, "_FAILED", {}, raising=False)
    siteprobe._CACHE.clear()
    saved = dict(sites.SITES)
    yield tmp_path
    sites.SITES.clear()
    sites.SITES.update(saved)
    siteprobe._CACHE.clear()


def test_json_bootstrap_end_to_end_is_readonly_clean_and_launches_no_browser(isolated_automap, monkeypatch):
    site = "json-static.test"
    url = f"https://{site}/data.json"
    body = json.dumps({"items": [{"name": "alpha", "value": 1}], "note": "static json evidence"})
    probe_urls = []

    def fake_probe(probe_url, **kwargs):
        probe_urls.append(probe_url)
        return {"url": probe_url, "final_url": probe_url, "status": 200, "verdict": "ok", "error": "",
                "body_text": body, "content_type": "application/json"}

    def no_browser(*args, **kwargs):
        raise AssertionError("browser launched on the static JSON bootstrap path")

    monkeypatch.setattr(siteprobe, "probe", fake_probe)
    monkeypatch.setattr(automap._crawl.Robots, "allowed", lambda self, probe_url: True)
    monkeypatch.setattr(automap._crawl.Robots, "delay", lambda self, probe_url: 0.0)
    monkeypatch.setattr(mapper_mod, "sync_playwright", no_browser)
    monkeypatch.setattr(crawl, "sync_playwright", no_browser)

    m, info = automap.ensure_map(site, url, log=QUIET)
    assert m is not None and info["mapped"] is True
    assert probe_urls == [url]
    assert info["fast_bootstrap"] == "single_page_http"
    assert info["readonly_audit_clean"] is True
    crawl_doc = json.loads((isolated_automap / f"crawl_{sites.safe_site_filename(site)}.json").read_text(encoding="utf-8"))
    assert crawl_doc["crawl_audit"] == {"complete": True, "total_requests": 1, "write_requests": 0}
    assert crawl_doc["pages"][0]["content_type"] == "application/json"


def test_automap_allows_public_twin_by_default_and_keeps_explicit_operator_cap_exact(isolated_automap, monkeypatch):
    seen = []
    html = "<html><body><main><h1>Static</h1><p>" + "visible static text " * 12 + "</p></main></body></html>"

    def fake_probe(url, **kwargs):
        seen.append((url, kwargs.get("allowed_hosts")))
        return {"url": url, "final_url": url, "status": 200, "verdict": "ok", "error": "",
                "body_text": html, "content_type": "text/html",
                "redirect_chain": ["https://www.unicode.org/Public/Blocks.txt"]}

    def fake_mapper(site):
        version = store.save(site, {"schema": "atlas/0.1", "site": site, "base_url": f"https://{site}/",
                                    "created_at": store.now(), "templates": [], "connectors": [],
                                    "site_actions": [], "pages": [], "links": []}, None, [], 0.0)
        store.activate(site, version, reason="test")
        return {"cost": 0.0, "verify_audit": {"complete": True, "write_requests": 0, "clean": True}}

    monkeypatch.setattr(siteprobe, "probe", fake_probe)
    monkeypatch.setattr(automap._crawl.Robots, "allowed", lambda self, url: True)
    monkeypatch.setattr(automap._crawl.Robots, "delay", lambda self, url: 0.0)
    # Explicit operator cap must stay exact (never silently expanded to apex twin).
    m_denied, info_denied = automap.ensure_map(
        "www.unicode.org", "https://unicode.org/Public/Blocks.txt",
        mapper=fake_mapper, log=QUIET, allowed_hosts=["www.unicode.org"],
    )
    assert m_denied is None or info_denied.get("operator_blocked_seeds") == ["https://unicode.org/Public/Blocks.txt"]
    assert all(call[1] == ("www.unicode.org",) for call in seen)

    # Without an explicit operator cap, site twin is naturally accepted and redirect count is audited.
    seen.clear()
    m, info = automap.ensure_map("www.unicode-fresh.org", "https://unicode-fresh.org/Public/Blocks.txt",
                                 mapper=fake_mapper, log=QUIET)
    assert m is not None
    assert seen == [("https://unicode-fresh.org/Public/Blocks.txt", None)]
    assert info["fast_bootstrap"] == "single_page_http"

    cfg = sites.auto_config("https://www.unicode-fresh.org/")
    boot, why = automap._single_page_bootstrap(
        "www.unicode-fresh.org", cfg,
        {"url": "https://unicode-fresh.org/Public/Blocks.txt",
         "final_url": "https://www.unicode-fresh.org/Public/Blocks.txt",
         "status": 200, "verdict": "ok", "error": "",
         "body_text": html, "content_type": "text/html",
         "redirect_chain": ["https://www.unicode-fresh.org/Public/Blocks.txt"]},
        "https://unicode-fresh.org/Public/Blocks.txt", None, None,
    )
    assert boot is not None and not why
    assert boot["crawl_audit"]["total_requests"] == 2


def test_sandbox_proxy_portless_origin_infers_only_web_ports_on_twin():
    expanded = sandbox_proxy.expand_origin_aliases(["unicode.org"])
    assert ("unicode.org", None) in expanded
    assert ("www.unicode.org", 80) in expanded
    assert ("www.unicode.org", 443) in expanded
    assert ("www.unicode.org", None) not in expanded


def test_browser_crawl_keeps_explicit_operator_allowed_hosts_cap_exact(monkeypatch):
    seen_robots_hosts = []

    class FakeRobots:
        def __init__(self, log, deadline=None, allowed_hosts=None):
            seen_robots_hosts.append(allowed_hosts)

        def allowed(self, url):
            return False

        def delay(self, url):
            return 0.0

    monkeypatch.setattr(crawl, "Robots", FakeRobots)
    cfg = sites.auto_config("https://www.unicode.org/")
    cfg["seeds"] = []
    cfg["allowed_hosts"] = ("www.unicode.org",)
    # Even without launching a browser (empty seeds), Robots must receive the exact operator cap, not the twin.
    class DummyPW:
        def __enter__(self):
            raise RuntimeError("stop-before-browser")

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(crawl, "sync_playwright", lambda: DummyPW())
    with pytest.raises(RuntimeError, match="stop-before-browser"):
        crawl.crawl("www.unicode.org", cfg, log=QUIET, allowed_hosts=("www.unicode.org",))
    assert seen_robots_hosts == [("www.unicode.org",)]
