"""Offline regression tests for the two hunt-6 fixes:

1. Windows-safe site filenames (``:`` in a host:port key would be an NTFS alternate data stream):
   ``sites.safe_site_filename``/``site_key_from_filename`` and their use in ``sites.register``,
   the sites_auto reload, and mapper's crawl cache.
2. www./bare-host lookup fallback in ``compass.site_registry``: it is off by default, explicit
   opt-in can use it outside an operator envelope, and a strict operator envelope permits it only
   when both spellings are independently granted.  It never relaxes the port or the ``#auth-state``
   qualifier.
"""
from __future__ import annotations

import json
import urllib.parse

import pytest

from atlas import automap, mapper, sites, store, verify
from atlas.compass.site_registry import SiteRegistry, host_lookup_keys, normalize_site_key

QUIET = lambda *a, **k: None  # noqa: E731

# --------------------------------------------- fix 1: Windows-safe site filenames -------------


def test_safe_site_filename_leaves_normal_hostnames_unchanged():
    for plain in ["example.com", "books.toscrape.com", "en.wikipedia.org", "fast-options.test",
                  "example.com#member", "a-b-c1.example.co.uk"]:
        assert sites.safe_site_filename(plain) == plain


def test_safe_site_filename_encodes_the_port_colon():
    assert sites.safe_site_filename("127.0.0.1:8080") == "127.0.0.1%3a8080"
    assert sites.safe_site_filename("example.com:8443") == "example.com%3a8443"
    assert sites.safe_site_filename("example.com:8443#member") == "example.com%3a8443#member"


@pytest.mark.parametrize("key", [
    "example.com",
    "127.0.0.1:8080",
    "example.com:8443#member",
    "www.example.com",
    "my_host",                  # underscores must round-trip despite being the escape char
    "a:b_c",                    # mixed colons and underscores
    "under_",                   # trailing underscore
    "trailing:",                # trailing colon
    "__double__",
    "host.name#alex@github",
])
def test_safe_site_filename_round_trips(key):
    assert sites.site_key_from_filename(sites.safe_site_filename(key)) == key


@pytest.mark.parametrize("ch", list('<>:"/\\|?*') + ["\x01", "\x1f"])
def test_safe_site_filename_removes_every_windows_forbidden_char(ch):
    key = f"host{ch}name"
    safe = sites.safe_site_filename(key)
    assert ch not in safe
    assert sites.site_key_from_filename(safe) == key


def test_safe_site_filename_never_contains_a_colon_even_for_hostile_keys():
    for key in ["a:b:c", ":::","127.0.0.1:8080", "::1"]:
        assert ":" not in sites.safe_site_filename(key)


def test_register_writes_a_windows_safe_file_and_reload_restores_the_key(tmp_path, monkeypatch):
    monkeypatch.setattr(sites, "_AUTO_DIR", tmp_path / "sites_auto")
    saved = dict(sites.SITES)
    try:
        sites.SITES.pop("127.0.0.1:8080", None)
        cfg = sites.auto_config("http://127.0.0.1:8080/")
        sites.register("127.0.0.1:8080", cfg)

        names = [p.name for p in (tmp_path / "sites_auto").glob("*.json")]
        assert names == ["127.0.0.1%3a8080.json"]
        assert all(":" not in n for n in names)
        written = json.loads((tmp_path / "sites_auto" / names[0]).read_text(encoding="utf-8"))
        assert written["base_url"] == "http://127.0.0.1:8080/"

        # A fresh process reloads the directory: the original host:port key must be restored exactly.
        sites.SITES.pop("127.0.0.1:8080", None)
        sites.load_auto_sites()
        assert sites.SITES["127.0.0.1:8080"]["base_url"] == "http://127.0.0.1:8080/"
    finally:
        sites.SITES.clear()
        sites.SITES.update(saved)


def test_register_round_trips_a_plain_hostname_unchanged(tmp_path, monkeypatch):
    monkeypatch.setattr(sites, "_AUTO_DIR", tmp_path / "sites_auto")
    saved = dict(sites.SITES)
    try:
        sites.register("plain-example.test", {"base_url": "http://plain-example.test/"})
        assert (tmp_path / "sites_auto" / "plain-example.test.json").exists()
        sites.SITES.pop("plain-example.test", None)
        sites.load_auto_sites()
        assert "plain-example.test" in sites.SITES
    finally:
        sites.SITES.clear()
        sites.SITES.update(saved)


def _page(url, *tokens):
    return {"url": url, "status": 200, "shape": urllib.parse.urlsplit(url).path.strip("/") or "root",
            "skeleton": list(tokens), "network": [], "link_groups": [], "forms": [], "headings": []}


def _crawl_data(site):
    return {"site": site, "pages": [_page(f"http://{site}/alpha", "main", "alpha"),
                                    _page(f"http://{site}/beta", "section", "beta")], "probes": []}


def _labeller(todo, pages_by_url, connectors, model, log):
    return {t["id"]: {"label": {"name": t["id"], "purpose": "test", "fields": [], "lists": [], "kv": [],
                                "connectors": [], "uncertain": [], "url_params": []},
                      "usd": 0.0, "rejected": []} for t in todo}


def _actions(crawl_data, templates, model, log):
    return {"actions": [], "usd": 0.0, "rejected": []}


def test_mapper_reads_the_crawl_cache_at_the_windows_safe_path(tmp_path, monkeypatch):
    """A host:port site's crawl cache must live at crawl_<safe name>.json — never through an NTFS stream."""
    site = "127.0.0.1:8080"
    monkeypatch.setattr(mapper, "DATA", tmp_path)
    monkeypatch.setitem(sites.SITES, site, sites.auto_config(f"http://{site}/"))

    def no_network_crawl(*a, **k):
        raise AssertionError("the cached crawl at the safe path must be used instead of crawling")

    def legacy_verify(t, label, connectors, shown, log=print, anonymous=False):
        return {"fields": [], "lists": [], "kv": [], "connectors": [], "notes": [], "verified_on": 0, "held_out": 0}

    monkeypatch.setattr(mapper, "crawl", no_network_crawl)
    monkeypatch.setattr(verify, "verify_template", legacy_verify)
    safe_cache = tmp_path / f"crawl_{sites.safe_site_filename(site)}.json"
    assert safe_cache.name == "crawl_127.0.0.1%3a8080.json"
    safe_cache.write_text(json.dumps(_crawl_data(site)), encoding="utf-8")

    logs = []
    mapper.map_site(site, labeller=_labeller, actions=_actions, log=lambda *a: logs.append(" ".join(str(x) for x in a)))
    assert any("using cached crawl" in line for line in logs)
    # Nothing was ever written through a colon-bearing (alternate-data-stream) name.
    assert all(":" not in p.name for p in tmp_path.iterdir())


def test_mapper_writes_the_crawl_cache_at_the_windows_safe_path(tmp_path, monkeypatch):
    site = "127.0.0.1:8080"
    monkeypatch.setattr(mapper, "DATA", tmp_path)
    monkeypatch.setitem(sites.SITES, site, sites.auto_config(f"http://{site}/"))

    def fake_crawl(s, cfg, log=print, anonymous=False):
        return _crawl_data(s)

    def legacy_verify(t, label, connectors, shown, log=print, anonymous=False):
        return {"fields": [], "lists": [], "kv": [], "connectors": [], "notes": [], "verified_on": 0, "held_out": 0}

    monkeypatch.setattr(mapper, "crawl", fake_crawl)
    monkeypatch.setattr(verify, "verify_template", legacy_verify)
    mapper.map_site(site, labeller=_labeller, actions=_actions, log=QUIET)
    assert (tmp_path / "crawl_127.0.0.1%3a8080.json").exists()
    assert all(":" not in p.name for p in tmp_path.iterdir())


# --------------------------------------------- fix 2: www./bare registry lookup ---------------


def _map(host="example.test", version=3):
    return {
        "site": host,
        "version": version,
        "base_url": f"http://{host}/",
        "templates": [{
            "id": "detail",
            "name": "Detail page",
            "purpose": "a detail page",
            "patterns": ["/detail"],
            "url_params": [],
            "fields": [{"name": "price", "description": "price"}],
            "lists": [],
            "kv": [],
        }],
        "connectors": [],
        "site_actions": [],
    }


def _patch_empty_store(monkeypatch):
    monkeypatch.setattr(store, "shapes_for", lambda site: [])
    monkeypatch.setattr(store, "all_indexed", lambda: [])


def test_host_lookup_keys_exact_first_then_alias():
    assert host_lookup_keys("example.com") == ["example.com", "www.example.com"]
    assert host_lookup_keys("www.example.com") == ["www.example.com", "example.com"]
    assert host_lookup_keys("example.com:8443") == ["example.com:8443", "www.example.com:8443"]
    assert host_lookup_keys("www.example.com#member") == ["www.example.com#member", "example.com#member"]


def test_host_lookup_keys_never_aliasing_ip_literals():
    assert host_lookup_keys("127.0.0.1") == ["127.0.0.1"]
    assert host_lookup_keys("127.0.0.1:8080") == ["127.0.0.1:8080"]
    assert host_lookup_keys("192.168.0.1") == ["192.168.0.1"]


def test_inspect_site_finds_a_bare_host_map_through_the_www_spelling_when_opted_in(monkeypatch):
    m = _map("example.test")
    monkeypatch.setattr(store, "get", lambda site, version=None: m if site == "example.test" else None)
    monkeypatch.setattr(store, "active_version", lambda site: 3 if site == "example.test" else None)
    _patch_empty_store(monkeypatch)
    report = SiteRegistry(allow_www_alias=True).inspect_site("www.example.test", refresh=True)
    assert report.mapped is True
    assert report.map_version == 3
    assert report.template_count == 1


def test_inspect_site_finds_a_www_map_through_the_bare_spelling_when_opted_in(monkeypatch):
    m = _map("www.example.test")
    monkeypatch.setattr(store, "get", lambda site, version=None: m if site == "www.example.test" else None)
    monkeypatch.setattr(store, "active_version", lambda site: 3 if site == "www.example.test" else None)
    _patch_empty_store(monkeypatch)
    report = SiteRegistry(allow_www_alias=True).inspect_site("example.test", refresh=True)
    assert report.mapped is True
    assert report.map_version == 3


def test_inspect_site_prefers_the_exact_spelling_when_both_exist(monkeypatch):
    bare, www = _map("example.test", version=3), _map("www.example.test", version=7)
    monkeypatch.setattr(store, "get",
                        lambda site, version=None: {"example.test": bare, "www.example.test": www}.get(site))
    monkeypatch.setattr(store, "active_version", lambda site: {"example.test": 3, "www.example.test": 7}.get(site))
    _patch_empty_store(monkeypatch)
    reg = SiteRegistry()
    assert reg.inspect_site("example.test", refresh=True).map_version == 3
    assert reg.inspect_site("www.example.test", refresh=True).map_version == 7


def test_www_request_does_not_leak_bare_host_metadata_by_default(monkeypatch):
    m = _map("example.test")
    monkeypatch.setattr(store, "get", lambda site, version=None: m if site == "example.test" else None)
    monkeypatch.setattr(store, "active_version", lambda site: 3 if site == "example.test" else None)
    _patch_empty_store(monkeypatch)

    report = SiteRegistry().inspect_site("www.example.test", refresh=True)

    assert report.mapped is False
    assert report.map_version is None
    assert report.template_count == 0
    assert report.callable_actions_count == 0
    assert report.verified_shapes_count == 0
    assert report.action_signatures == []


def test_operator_envelope_requires_both_spellings_for_alias_metadata(monkeypatch):
    m = _map("example.test")
    monkeypatch.setattr(store, "get", lambda site, version=None: m if site == "example.test" else None)
    monkeypatch.setattr(store, "active_version", lambda site: 3 if site == "example.test" else None)
    _patch_empty_store(monkeypatch)
    reg = SiteRegistry(allow_www_alias=True)

    single = reg.inspect_site("www.example.test", refresh=True, allowed_hosts=("www.example.test",))
    assert single.mapped is False
    assert single.template_count == 0
    assert single.callable_actions_count == 0
    assert single.action_signatures == []

    dual = reg.inspect_site(
        "www.example.test", refresh=True,
        allowed_hosts=("www.example.test", "example.test"),
    )
    assert dual.mapped is True
    assert dual.map_version == 3
    assert dual.template_count == 1
    assert dual.callable_actions_count > 0


def test_ensure_map_uses_alias_only_when_operator_envelope_grants_both_spellings(monkeypatch):
    m = _map("example.test")
    monkeypatch.setattr(store, "get", lambda site, version=None: m if site == "example.test" else None)
    monkeypatch.setattr(store, "active_version", lambda site: 3 if site == "example.test" else None)
    _patch_empty_store(monkeypatch)

    def forbidden(*args, **kwargs):
        raise AssertionError("automap must not run when both spellings are explicitly granted")

    monkeypatch.setattr(automap, "ensure_map", forbidden)
    got, info = SiteRegistry().ensure_map(
        "www.example.test", "http://www.example.test/",
        allowed_hosts=("www.example.test", "example.test"),
    )
    assert got is m
    assert info["reused"] is True


def test_ensure_map_denies_exact_key_missing_from_operator_envelope_before_automap(monkeypatch):
    m = _map("example.test")
    monkeypatch.setattr(store, "get", lambda site, version=None: m if site == "example.test" else None)
    monkeypatch.setattr(store, "active_version", lambda site: 3 if site == "example.test" else None)
    _patch_empty_store(monkeypatch)

    def forbidden(*args, **kwargs):
        raise AssertionError("automap must not run for an exact host outside the operator envelope")

    monkeypatch.setattr(automap, "ensure_map", forbidden)
    got, info = SiteRegistry(allow_www_alias=True).ensure_map(
        "example.test", "http://example.test/", allowed_hosts=["www.example.test"],
    )
    assert got is None
    assert got is not m
    assert info["mapped"] is False
    assert info["denied"] is True
    assert "outside operator allowed host scope" in info["error"]


def test_ensure_cache_does_not_cross_operator_envelopes(monkeypatch):
    m = _map("example.test")
    monkeypatch.setattr(store, "get", lambda site, version=None: m if site == "example.test" else None)
    monkeypatch.setattr(store, "active_version", lambda site: 3 if site == "example.test" else None)
    _patch_empty_store(monkeypatch)
    calls = []

    def fake_ensure(site, start_url, **kwargs):
        calls.append((site, start_url, kwargs))
        return None, {"mapped": False, "external": None, "error": "no usable map", "cost": 0.0}

    monkeypatch.setattr(automap, "ensure_map", fake_ensure)
    reg = SiteRegistry()
    dual = reg.ensure_map(
        "www.example.test", "http://www.example.test/",
        allowed_hosts=("www.example.test", "example.test"),
    )
    assert dual[0] is m
    assert calls == []

    reordered = reg.ensure_map(
        "www.example.test", "http://www.example.test/",
        allowed_hosts=("example.test", "www.example.test"),
    )
    assert reordered is dual
    assert calls == []

    single = reg.ensure_map(
        "www.example.test", "http://www.example.test/", allowed_hosts=("www.example.test",),
    )
    assert single[0] is None
    assert len(calls) == 1


def test_lookup_fallback_never_crosses_ports(monkeypatch):
    m = _map("example.test", version=3)
    monkeypatch.setattr(store, "get", lambda site, version=None: m if site == "example.test:8080" else None)
    monkeypatch.setattr(store, "active_version", lambda site: 3 if site == "example.test:8080" else None)
    _patch_empty_store(monkeypatch)
    reg = SiteRegistry(allow_www_alias=True)
    # The same host:port under the other www spelling is the same site...
    assert reg.inspect_site("www.example.test:8080", refresh=True).mapped is True
    # ...but a different port, or no port, is a different site and must not fall back.
    assert reg.inspect_site("www.example.test", refresh=True).mapped is False
    assert reg.inspect_site("example.test", refresh=True).mapped is False
    assert reg.inspect_site("www.example.test:9090", refresh=True).mapped is False


def test_lookup_fallback_never_crosses_auth_states(monkeypatch):
    m = _map("example.test", version=3)
    monkeypatch.setattr(store, "get", lambda site, version=None: m if site == "example.test#member" else None)
    monkeypatch.setattr(store, "active_version", lambda site: 3 if site == "example.test#member" else None)
    _patch_empty_store(monkeypatch)
    reg = SiteRegistry(allow_www_alias=True)
    assert reg.inspect_site("www.example.test#member", refresh=True).mapped is True
    # The anonymous key must not pick up a signed-in map (personal data lives in signed-in maps).
    assert reg.inspect_site("www.example.test", refresh=True).mapped is False
    assert reg.inspect_site("example.test", refresh=True).mapped is False


def test_lookup_fallback_never_matches_unrelated_hosts(monkeypatch):
    m = _map("example.test")
    monkeypatch.setattr(store, "get", lambda site, version=None: m if site == "example.test" else None)
    monkeypatch.setattr(store, "active_version", lambda site: 3)
    _patch_empty_store(monkeypatch)
    reg = SiteRegistry()
    for unrelated in ["otherexample.test", "www.otherexample.test", "example.test.evil.com",
                      "www2.example.test", "wwww.example.test"]:
        assert reg.inspect_site(unrelated, refresh=True).mapped is False, unrelated


def test_ip_literal_lookup_never_queries_a_www_variant(monkeypatch):
    seen = []

    def recording_get(site, version=None):
        seen.append(site)
        return None

    monkeypatch.setattr(store, "get", recording_get)
    SiteRegistry().inspect_site("127.0.0.1:8080", refresh=True)
    assert seen == ["127.0.0.1:8080"]


def test_ensure_map_reuses_a_map_across_www_spellings_without_remapping(monkeypatch):
    m = _map("example.test")
    monkeypatch.setattr(store, "get", lambda site, version=None: m if site == "example.test" else None)
    monkeypatch.setattr(store, "active_version", lambda site: 3 if site == "example.test" else None)
    _patch_empty_store(monkeypatch)

    def forbidden(*args, **kwargs):
        raise AssertionError("automap must not run: the existing map is reused across the www spelling")

    monkeypatch.setattr(automap, "ensure_map", forbidden)
    got, info = SiteRegistry(allow_www_alias=True).ensure_map("www.example.test", "http://www.example.test/")
    assert got is m
    assert info["reused"] is True
    assert info["cost"] == 0.0


def test_ensure_map_still_maps_once_when_neither_spelling_exists(monkeypatch):
    monkeypatch.setattr(store, "get", lambda site, version=None: None)
    _patch_empty_store(monkeypatch)
    calls = []

    def fake_ensure(site, start_url, **kwargs):
        calls.append((site, start_url))
        return None, {"mapped": False, "external": None, "error": "no usable map", "cost": 0.0}

    monkeypatch.setattr(automap, "ensure_map", fake_ensure)
    reg = SiteRegistry()
    first = reg.ensure_map("www.example.test", "http://www.example.test/")
    second = reg.ensure_map("www.example.test", "http://www.example.test/other")
    assert first == second
    assert len(calls) == 1
    # The new map is keyed by the normalized requested spelling — fallback never rewrites write keys.
    assert calls[0][0] == "www.example.test"


def test_inspect_site_counts_indexed_rows_across_equivalent_spellings(monkeypatch):
    m = _map("example.test")
    monkeypatch.setattr(store, "get", lambda site, version=None: m if site == "example.test" else None)
    monkeypatch.setattr(store, "active_version", lambda site: 3)
    monkeypatch.setattr(store, "shapes_for", lambda site: [])
    monkeypatch.setattr(store, "all_indexed", lambda: [
        {"site": "example.test", "task_key": "a"},
        {"site": "www.example.test", "task_key": "b"},
        {"site": "unrelated.test", "task_key": "c"},
    ])
    report = SiteRegistry(allow_www_alias=True).inspect_site("www.example.test", refresh=True)
    assert report.indexed_tasks_count == 2


def test_inspect_site_reads_shapes_and_signatures_under_the_resolved_key(monkeypatch):
    m = _map("example.test")
    monkeypatch.setattr(store, "get", lambda site, version=None: m if site == "example.test" else None)
    monkeypatch.setattr(store, "active_version", lambda site: 3)
    monkeypatch.setattr(store, "all_indexed", lambda: [])
    shape_keys = []
    monkeypatch.setattr(store, "shapes_for", lambda site: shape_keys.append(site) or [])
    SiteRegistry(allow_www_alias=True).inspect_site("www.example.test", refresh=True)
    assert shape_keys
    assert all(k == "example.test" for k in shape_keys)


def test_normalize_site_key_still_preserves_the_exact_spelling():
    # Lookup fallback is a read-time convenience; keys themselves keep their exact (normalized) spelling
    # so nothing outside the registry's reads changes meaning.
    assert normalize_site_key("WWW.Example.TEST") == "www.example.test"
    assert normalize_site_key("example.test") == "example.test"
    assert normalize_site_key("example.test#member") == "example.test#member"
    assert normalize_site_key("http://www.example.test:8443/") == "www.example.test:8443"


def test_registry_ensure_map_threads_the_operator_envelope_into_automap(monkeypatch):
    monkeypatch.setattr(store, "get", lambda site, version=None: None)
    _patch_empty_store(monkeypatch)
    calls = []

    def fake_ensure(site, start_url, **kwargs):
        calls.append((site, start_url, kwargs))
        return None, {"mapped": False, "external": None, "error": "no usable map", "cost": 0.0}

    monkeypatch.setattr(automap, "ensure_map", fake_ensure)
    reg = SiteRegistry()
    reg.ensure_map(
        "www.example.test", "http://example.test/redirect-or-seed",
        allowed_hosts=["www.example.test"],
    )

    assert len(calls) == 1
    assert calls[0][0] == "www.example.test"
    assert calls[0][2]["allowed_hosts"] == ("www.example.test",)
