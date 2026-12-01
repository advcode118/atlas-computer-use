from atlas import automap, store
from atlas.compass.site_registry import SiteRegistry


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


def test_inspect_site_reports_unmapped_host_without_network(monkeypatch):
    monkeypatch.setattr(store, "get", lambda site, version=None: None)
    reg = SiteRegistry()
    report = reg.inspect_site("WWW.Example.TEST")
    assert report.host == "www.example.test"
    assert report.mapped is False
    assert report.error is None


def test_inspect_site_summarizes_templates_actions_and_shapes(monkeypatch):
    m = _map()
    monkeypatch.setattr(store, "get", lambda site, version=None: m if site == "example.test" else None)
    monkeypatch.setattr(store, "active_version", lambda site: 3)
    monkeypatch.setattr(store, "shapes_for", lambda site: [
        {"shape": "price of {item}", "template": "detail", "slots": {"item": "x"}, "uses": 2, "fails": 0}
    ])
    monkeypatch.setattr(store, "all_indexed", lambda: [{"site": "example.test", "task_key": "x"}])
    reg = SiteRegistry()
    report = reg.inspect_site("example.test", refresh=True)
    assert report.mapped is True
    assert report.map_version == 3
    assert report.base_url == "http://example.test/"
    assert report.template_count == 1
    assert report.templates_summary[0]["fields"] == ["price"]
    assert report.callable_actions_count >= 2  # open + read generated from the template
    assert report.verified_shapes_count == 1
    assert report.indexed_tasks_count == 1
    assert "mapped v3" in report.prompt_summary()


def test_ensure_map_reuses_existing_map_without_calling_automap(monkeypatch):
    m = _map()
    monkeypatch.setattr(store, "get", lambda site, version=None: m if site == "example.test" else None)
    monkeypatch.setattr(store, "shapes_for", lambda site: [])
    monkeypatch.setattr(store, "all_indexed", lambda: [])

    def forbidden(*args, **kwargs):
        raise AssertionError("automap should not run for a fresh mapped host")

    monkeypatch.setattr(automap, "ensure_map", forbidden)
    reg = SiteRegistry()
    got, info = reg.ensure_map("example.test", "http://example.test/")
    assert got is m
    assert info["reused"] is True
    assert info["cost"] == 0.0


def test_ensure_map_runs_once_per_host_and_caches_failure(monkeypatch):
    monkeypatch.setattr(store, "get", lambda site, version=None: None)
    calls = []

    def fake_ensure(site, start_url, **kwargs):
        calls.append((site, start_url, kwargs))
        return None, {"mapped": False, "external": None, "error": "no usable map", "cost": 0.0}

    monkeypatch.setattr(automap, "ensure_map", fake_ensure)
    reg = SiteRegistry()
    first = reg.ensure_map("example.test", "http://example.test/start")
    second = reg.ensure_map("example.test", "http://example.test/other")
    assert first == second
    assert len(calls) == 1
    assert first[1]["error"] == "no usable map"


def test_ensure_map_stale_forces_automap_refresh(monkeypatch):
    m = _map()
    monkeypatch.setattr(store, "get", lambda site, version=None: m if site == "example.test" else None)
    monkeypatch.setattr(store, "shapes_for", lambda site: [])
    monkeypatch.setattr(store, "all_indexed", lambda: [])
    calls = []

    def fake_ensure(site, start_url, **kwargs):
        calls.append((site, start_url, kwargs))
        return m, {"mapped": True, "external": None, "error": None, "cost": 0.0, "forced": True,
                   "new_active_map": True}

    monkeypatch.setattr(automap, "ensure_map", fake_ensure)
    reg = SiteRegistry()
    got, info = reg.ensure_map("example.test", "http://example.test/", stale=True)
    assert got is m
    assert info["forced"] is True
    assert info["new_active_map"] is True
    assert calls[0][2]["force"] is True


def test_reuse_decision_does_not_suppress_later_stale_remap(monkeypatch):
    m = _map()
    monkeypatch.setattr(store, "get", lambda site, version=None: m if site == "example.test" else None)
    monkeypatch.setattr(store, "shapes_for", lambda site: [])
    monkeypatch.setattr(store, "all_indexed", lambda: [])
    calls = []

    def fake_ensure(site, start_url, **kwargs):
        calls.append((site, start_url, kwargs))
        return m, {"mapped": True, "external": None, "error": None, "cost": 0.0, "forced": True,
                   "new_active_map": True}

    monkeypatch.setattr(automap, "ensure_map", fake_ensure)
    reg = SiteRegistry()

    reused, reused_info = reg.ensure_map("example.test", "http://example.test/")
    assert reused is m
    assert reused_info["reused"] is True
    assert calls == []

    remapped, remap_info = reg.ensure_map("example.test", "http://example.test/", stale=True)
    assert remapped is m
    assert remap_info["forced"] is True
    assert len(calls) == 1
    assert calls[0][2]["force"] is True

    repeated, repeated_info = reg.ensure_map("example.test", "http://example.test/", stale=True)
    assert repeated is m
    assert repeated_info["forced"] is True
    assert len(calls) == 1
