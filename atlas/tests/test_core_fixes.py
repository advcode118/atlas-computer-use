"""Offline regression tests for core security/reliability fixes."""
from __future__ import annotations

import http.server
import json
import re
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import unquote

import pytest

from atlas import agents, automap, auth, cluster, crawl, llm, lookup, mapper, migrate, nollm_map, siteprobe, sites, store

MAP = {"site": "s.org", "base_url": "https://s.org/", "site_actions": [],
       "templates": [
           {"id": "home", "name": "Home", "purpose": "front page", "patterns": ["/index.html"],
            "regexes": [r"^/index\.html(\?.*)?$"], "fields": [], "kv": [], "url_params": [], "lists": []},
           {"id": "book", "name": "Book page", "purpose": "one book", "patterns": ["/book/{p}"],
            "regexes": [r"^/book/(?P<p>[^/]+)$"], "lists": [], "kv": [], "url_params": [],
            "fields": [{"name": "price", "selector": "p.price", "attr": "text", "description": "price"}]}],
       "connectors": [], "pages": [], "links": []}


@pytest.fixture(autouse=True)
def isolated_store(tmp_path, monkeypatch):
    """Every test writes its database and map exports under tmp_path, never atlas/maps/."""
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setattr(store, "EXPORT", tmp_path / "maps")
    monkeypatch.setattr(store, "EXPORT_PRIVATE", tmp_path / "private")
    monkeypatch.setattr(store, "SCRIPT_CACHE", tmp_path / "script-cache")


def test_auth_contextvar_is_context_local_and_env_is_only_a_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_DIR", tmp_path / "auth")
    for state in ("one", "two"):
        d = tmp_path / "auth" / "example.org"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{state}.json").write_text('{"cookies": [], "origins": []}', encoding="utf-8")
    monkeypatch.setenv("ATLAS_STORAGE_STATE", "env-state.json")
    assert auth.current_storage_state() == "env-state.json"

    barrier = threading.Barrier(2)
    seen, errors = {}, []

    def worker(state):
        try:
            with auth.signed_in(f"example.org#{state}") as path:
                barrier.wait(timeout=3)
                time.sleep(0.03)  # overlap the two contexts
                seen[state] = (path, auth.current_storage_state())
        except Exception as e:  # pragma: no cover - reported by the assertion below
            errors.append(e)

    ts = [threading.Thread(target=worker, args=(s,)) for s in ("one", "two")]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors
    assert seen["one"][0] == seen["one"][1] and seen["two"][0] == seen["two"][1]
    assert seen["one"][0] != seen["two"][0]
    assert auth.current_storage_state() == "env-state.json"
    assert not Path(seen["one"][0]).exists() and not Path(seen["two"][0]).exists()


@pytest.mark.parametrize("site,state", [
    ("../evil", "member"), ("example.org", "../member"), ("example.org", "bad/state"),
    ("example.org", "bad\\state"), ("example.org", "bad\x00state"), ("example.org", "bad state"),
    ("example.org", "@github"), ("example.org", "member@"), ("example.org", "member@@github"),
    ("example.org", "member@../github"),
])
def test_auth_rejects_path_traversal_and_unsafe_state_names(site, state):
    with pytest.raises(ValueError):
        auth.storage_state(site, state)


def test_provider_qualified_auth_prefers_saved_state_then_falls_back_to_spider(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_DIR", tmp_path)
    folder = tmp_path / "example.org"
    folder.mkdir()
    path = folder / "member@github.json"
    path.write_text('{"cookies": [], "origins": []}', encoding="utf-8")
    spider_calls = []

    def spider(site, state):
        spider_calls.append((site, state))
        return {"cookies": [{"name": "demo"}], "origins": []}

    monkeypatch.setattr(auth, "_spider_cookies", spider)
    with auth.state_file("example.org#member@github") as state_path:
        assert json.loads(Path(state_path).read_text(encoding="utf-8"))["cookies"] == []
    assert not spider_calls
    path.unlink()
    assert auth.storage_state("example.org", "member@github")["cookies"] == [{"name": "demo"}]
    assert spider_calls == [("example.org", "member@github")]


def test_ip_registrable_userinfo_site_key_and_windows_safe_registration(tmp_path, monkeypatch):
    assert sites.registrable("127.0.0.1") == "127.0.0.1"
    assert sites.registrable("127.0.0.1:8000") == "127.0.0.1"
    assert sites.registrable("www.example.co.uk") == "example.co.uk"
    assert sites.site_key("https://user:secret@example.com:8443/path") == "example.com:8443"
    assert re.fullmatch(sites.auto_config("https://www.example.co.uk/x")["allow"].lstrip("^"), "https://example.co.uk/")
    assert re.search(sites.auto_config("http://127.0.0.1:8000/x")["allow"], "http://127.0.0.1:8000/x")
    assert not re.search(sites.auto_config("http://127.0.0.1:8000/x")["allow"], "http://127.0.0.1:9000/x")

    monkeypatch.setattr(sites, "_AUTO_DIR", tmp_path / "auto")
    cfg = {"base_url": "http://localhost:8000/", "seeds": []}
    sites.register("localhost:8000", cfg)
    path = tmp_path / "auto" / "localhost%3A8000.json"
    assert path.exists()
    assert json.loads(path.read_text(encoding="utf-8"))["_site"] == "localhost:8000"
    assert not list((tmp_path / "auto").glob("*.tmp"))


def test_lookup_unmapped_and_cache_is_scoped_to_database_identity(tmp_path, monkeypatch):
    got = lookup.template_for("s.org", "https://s.org/book/one")
    assert got[0] is None and got[1] == {} and got[2] >= 0

    db1 = tmp_path / "one.db"
    monkeypatch.setattr(store, "DB", db1)
    v = store.save("s.org", MAP, None, [], 0.0)
    store.activate("s.org", v)
    tid, slots, _ = lookup.template_for("s.org", "https://s.org/book/one")
    assert tid == "book" and slots == {"p": "one"}

    monkeypatch.setattr(store, "DB", tmp_path / "two.db")
    got = lookup.template_for("s.org", "https://s.org/book/one")
    assert got[0] is None and got[1] == {}


def test_store_activate_and_rollback_reject_missing_versions(tmp_path):
    v = store.save("s.org", MAP, None, [], 0.0)
    store.activate("s.org", v)
    with pytest.raises(ValueError, match="no stored version"):
        store.activate("s.org", 999)
    assert store.active_version("s.org") == v
    with pytest.raises(ValueError, match="no stored version"):
        store.rollback("s.org", 998)
    assert store.active_version("s.org") == v
    assert (tmp_path / "maps" / "s.org" / f"v{v}.json").exists()


def test_store_rejects_unsafe_export_keys():
    with pytest.raises(ValueError):
        store.save("../evil", MAP, None, [], 0.0)
    with pytest.raises(ValueError):
        store.save("example.org#bad/state", MAP, None, [], 0.0)


def _page(url, tokens):
    return {"url": url, "status": 200, "shape": "item|2||x|", "skeleton": tokens, "network": [],
            "link_groups": []}


def test_cluster_disjoint_pages_do_not_collapse_and_no_global_base_host():
    crawl_data = {"site": "example.org", "pages": [
        _page("https://example.org/item/a", {"nav", "article", "price"}),
        _page("https://example.org/item/b", {"footer", "gallery", "rating"}),
        _page("https://example.org/item/c", {"sidebar", "video", "comments"}),
    ]}
    built = cluster.build(crawl_data)
    assert len(built["templates"]) == 3
    assert not hasattr(cluster, "BASE_HOST")


def test_cluster_connector_denominator_counts_unmatched_links():
    pages = [
        {**_page("https://example.org/a", {"nav", "a"}), "link_groups": [
            {"sel": "nav a", "hrefs": ["https://example.org/b", "https://example.org/externalish",
                                       "https://other.invalid/x", "https://example.org/not-mapped"],
             "texts": ["b", "x", "y", "z"]}]},
        _page("https://example.org/b", {"nav", "b"}),
    ]
    built = cluster.build({"site": "example.org", "pages": pages})
    assert all(c["share"] <= 1.0 for c in built["connectors"])
    # The one matching link out of four links is below the connector threshold and must not become a connector.
    assert not built["connectors"]


def test_agents_validate_template_skips_malformed_entries():
    cands = {"S1": {"kind": "leaf", "sel": "h1", "seen": "2/2"},
             "S2": {"kind": "group", "sel": "li.item", "seen": "2/2"},
             "S3": {"kind": "kv", "sel": "table.specs", "seen": "2/2"}}
    ans = {"name": "test", "purpose": "x", "fields": [None, "bad", {"name": "title", "sid": "S1", "attr": "text"}],
           "lists": [None, {"name": "items", "sid": "S2", "fields": [None]}],
           "kv": [None, {"name": "specs", "sid": "S3"}], "connectors": [None, {"id": "C9"}],
           "url_params": [None]}
    clean, rejected = agents.validate_template(ans, cands, set(), set())
    assert [f["name"] for f in clean["fields"]] == ["title"]
    assert len(clean["lists"]) == 1 and len(clean["kv"]) == 1
    assert rejected and all(isinstance(x, str) for x in rejected)


class _FakeResponse:
    status_code = 200
    text = ""

    def json(self):
        return {"status": "completed", "output": [],
                "usage": {"input_tokens": 0, "output_tokens": 0,
                          "input_tokens_details": {"cached_tokens": 0},
                          "output_tokens_details": {"reasoning_tokens": 0}}}


def test_llm_concurrent_calls_cannot_race_past_budget(tmp_path, monkeypatch):
    ledger = tmp_path / "spend.json"
    key = tmp_path / "openai.key"
    key.write_text("test-key", encoding="utf-8")
    monkeypatch.setattr(llm, "LEDGER", ledger)
    monkeypatch.setattr(llm, "KEY_FILE", key)
    monkeypatch.setattr(llm, "CAP_USD", 0.0007)  # one worst-case 1000-token luna call fits; two do not

    entered = threading.Event()

    def fake_post(*args, **kwargs):
        entered.set()
        time.sleep(0.25)
        return _FakeResponse()

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    outcomes = []

    def worker():
        try:
            outcomes.append(("ok", llm.call("gpt-6-luna", "s", "u", max_out=1000, retries=0)["usd"]))
        except Exception as e:
            outcomes.append((type(e).__name__, str(e)))

    first = threading.Thread(target=worker)
    first.start()
    assert entered.wait(2)
    second = threading.Thread(target=worker)
    second.start()
    first.join()
    second.join()
    kinds = sorted(k for k, _ in outcomes)
    assert kinds == ["BudgetExceeded", "ok"]


def test_claude_corrupt_ledger_fails_closed(tmp_path, monkeypatch):
    ledger = tmp_path / "claude-spend.json"
    ledger.write_text("not json", encoding="utf-8")
    monkeypatch.setattr(llm, "CLAUDE_LEDGER", ledger)
    with pytest.raises(RuntimeError, match="unreadable Claude spend ledger"):
        llm.claude_spent()
    assert "claude-sonnet-5-5" in llm.CLAUDE_MODELS


def _http_error(code):
    def raise_it(*args, **kwargs):
        raise urllib.error.HTTPError("https://example.org/robots.txt", code, "err", {}, None)
    return raise_it


def test_robots_5xx_and_network_errors_fail_closed_but_404_allows(monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", _http_error(503))
    assert not crawl.Robots(lambda *a: None).allowed("https://example.org/x")

    monkeypatch.setattr(urllib.request, "urlopen", _http_error(404))
    assert crawl.Robots(lambda *a: None).allowed("https://example.org/x")

    def network_error(*args, **kwargs):
        raise urllib.error.URLError("offline")
    monkeypatch.setattr(urllib.request, "urlopen", network_error)
    assert not crawl.Robots(lambda *a: None).allowed("https://example.org/x")


def test_form_probe_policy_requires_same_origin_safe_target():
    allow = re.compile(r"^https://example\.org/")
    deny = re.compile(r"forbidden")
    assert crawl.form_action_allowed("https://example.org/search", "/results?q=x", allow, deny)
    assert not crawl.form_action_allowed("https://example.org/search", "https://other.org/results", allow, deny)
    assert not crawl.form_action_allowed("https://example.org/search", "/account/delete", allow, deny)
    assert not crawl.form_action_allowed("https://example.org/search", "/forbidden", allow, deny)
    assert not crawl.form_action_allowed("https://example.org/search", "ftp://example.org/x", allow, deny)


def test_recorder_caps_json_response_bodies():
    class Req:
        method = "GET"
        resource_type = "fetch"

    class Resp:
        request = Req()
        url = "https://example.org/api"
        status = 200
        headers = {"content-type": "application/json"}

        def body(self):
            return b'{"x":"' + b"a" * (crawl.MAX_JSON_BODY_BYTES + 10) + b'"}'

    rec = object.__new__(crawl.Recorder)
    rec.items = [("GET", "https://example.org/api", 200, "application/json", Resp())]
    got = rec.drain()
    assert got[0]["body_truncated"] is True and "shape" not in got[0]


def test_nollm_drops_unparameterizable_json_endpoints():
    base = {"method": "GET", "url": "https://example.org/api/search?q=lamp", "shape": {"items": ["dict"]},
            "sample": {"items": [{"title": "Lamp", "price": 12}]}}
    crawl_data = {"pages": [{"url": "https://example.org/", "forms": []}],
                  "probes": [{"term": "lamp", "typing_requests": [base]}]}
    got = nollm_map.site_actions(crawl_data, [], log=lambda *a: None)
    assert len(got["actions"]) == 1 and got["actions"][0]["kind"] == "http_json"
    assert got["actions"][0]["params"] == [{"name": "query", "description": "search text"}]

    raw = dict(base, url="https://example.org/api/search?q=static")
    crawl_data["probes"] = [{"term": "lamp", "typing_requests": [raw]}]
    got = nollm_map.site_actions(crawl_data, [], log=lambda *a: None)
    assert got["actions"] == []


def test_migrate_preserves_distinct_attempts_and_remains_idempotent(tmp_path):
    src_path, dst_path = tmp_path / "src.db", tmp_path / "dst.db"
    src = store.connect(src_path)
    for payload in ('{"attempt": 1}', '{"attempt": 2}'):
        src.execute("INSERT INTO runs(tag, ts, task_id, row_json) VALUES (?,?,?,?)", ("run", "same-ts", "task", payload))
    src.execute("INSERT INTO events(ts, site, version, event, detail) VALUES (?,?,?,?,?)",
                ("same-ts", "s.org", 1, "x", "first"))
    src.execute("INSERT INTO events(ts, site, version, event, detail) VALUES (?,?,?,?,?)",
                ("same-ts", "s.org", 1, "x", "second"))
    src.commit()
    src.close()

    migrate.migrate(src_path, str(dst_path), log=lambda *a: None)
    dst = sqlite3.connect(dst_path)
    assert dst.execute("SELECT COUNT(*) FROM runs WHERE tag='run'").fetchone()[0] == 2
    assert dst.execute("SELECT COUNT(*) FROM events WHERE event='x'").fetchone()[0] == 2
    dst.close()

    migrate.migrate(src_path, str(dst_path), log=lambda *a: None)
    dst = sqlite3.connect(dst_path)
    assert dst.execute("SELECT COUNT(*) FROM runs WHERE tag='run'").fetchone()[0] == 2
    assert dst.execute("SELECT COUNT(*) FROM events WHERE event='x'").fetchone()[0] == 2
    dst.close()


def test_mapper_escapes_css_attribute_selector_values():
    digest = {"forms": [{"sel": "form.search", "method": "get", "action": "/search", "submit": None,
                         "submit_text": "", "inputs": [
                             {"type": "text", "name": 'q"bad', "value": "", "label": "Search", "placeholder": "",
                              "aria": "", "id": "", "sel": "form.search input", "visible": True},
                             {"type": "radio", "name": 'kind"x', "value": 'yes"y', "label": "Yes",
                              "placeholder": "", "aria": "", "id": "", "sel": "form.search input", "visible": True}]}]}
    form = mapper.template_forms(digest)[0]
    selectors = [f["selector"] for f in form["fields"].values()]
    assert any('\\"' in s for s in selectors)
    assert not any('q"bad' in s.replace('\\"', "") for s in selectors)


def test_siteprobe_rejects_non_http_and_private_targets(monkeypatch):
    assert siteprobe._url_error("ftp://example.org/file").startswith("invalid_url")
    assert siteprobe._url_error("http://127.0.0.1/") == "blocked_private_address"
    monkeypatch.setenv("ATLAS_ALLOW_PRIVATE", "1")
    assert siteprobe._url_error("http://127.0.0.1/") is None


def test_signed_in_config_combines_site_and_logout_denies():
    cfg = auth.signed_in_config({"deny": r"private/page", "allow": "x"})
    assert re.search(cfg["deny"], "https://example.org/private/page")
    assert re.search(cfg["deny"], "https://example.org/account/logout")
    assert cfg["signed_in"] is True


def test_lookup_query_deduplicates_unicode_words():
    q = lookup._query("Café café café τιμή τιμή price price")
    assert q.count("café") == 1
    assert q.count("τιμή") == 1
    assert q.count("price") == 1


def test_nollm_does_not_monkeypatch_process_wide_llm(tmp_path, monkeypatch):
    before = llm.call
    seen = {}

    def fake_map_site(site, **kwargs):
        seen.update(kwargs)
        return {"ok": True}

    monkeypatch.setattr(nollm_map.mapper, "map_site", fake_map_site)
    assert nollm_map.map_site_nollm("example.org", recrawl=True) == {"ok": True}
    assert llm.call is before
    assert seen["recrawl"] is True and seen["labeller"] is nollm_map.label_templates
    assert seen["actions"] is nollm_map.site_actions


def test_local_script_rewrites_a_corrupted_materialised_cache_file(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "SCRIPT_CACHE", tmp_path / "cache")
    code = "def run(page, params):\n    return 1\n"
    missing = str(tmp_path / "missing" / "task.py")
    materialised = store.local_script(missing, code)
    assert Path(materialised).read_text(encoding="utf-8") == code
    Path(materialised).write_text("corrupted", encoding="utf-8")
    again = store.local_script(missing, code)
    assert again == materialised
    assert Path(again).read_text(encoding="utf-8") == code


def test_partial_remap_copied_connectors_reference_valid_templates(tmp_path, monkeypatch):
    old = {"site": "s.org", "base_url": "https://s.org/", "site_actions": [], "pages": [], "links": [],
           "templates": [
               {"id": "home", "cluster_id": "home_cluster", "name": "Home", "purpose": "", "patterns": ["/"],
                "regexes": [r"^/$"], "examples": [], "fields": [], "lists": [], "kv": [], "url_params": []},
               {"id": "book", "cluster_id": "book_cluster", "name": "Book", "purpose": "", "patterns": ["/book/{p}"],
                "regexes": [r"^/book/(?P<p>[^/]+)$"], "examples": [], "fields": [], "lists": [], "kv": [], "url_params": []}],
           "connectors": [
               {"id": "C1", "from": "home", "to": "book", "link_sel": "a.book"},
               {"id": "C2", "from": "home", "to": "gone", "link_sel": "a.gone"}]}
    parent = store.save("s.org", old, None, [], 0.0)
    monkeypatch.setitem(mapper.SITES, "s.org", {"base_url": "https://s.org/", "allow": ".*", "deny": "a^"})
    current_templates = [
        {"id": "home_cluster", "patterns": ["/"], "regexes": [r"^/$"], "examples": [], "n_instances": 1,
         "fingerprint": {}, "uncertain": []},
        {"id": "book_cluster", "patterns": ["/book/{p}"], "regexes": [r"^/book/(?P<p>[^/]+)$"], "examples": [],
         "n_instances": 1, "fingerprint": {}, "uncertain": []}]
    monkeypatch.setattr(mapper.cluster, "build", lambda crawl_data: {"templates": current_templates, "connectors": []})

    def fake_labeller(todo, pages_by_url, connectors, **kwargs):
        return {t["id"]: {"label": {"name": "book_new", "purpose": "", "fields": [], "lists": [], "kv": [],
                                    "connectors": [], "url_params": [], "uncertain": []},
                          "rejected": [], "usd": 0.0, "latency_s": 0.0} for t in todo}

    def fake_verify(t, label, connectors, shown, log=print):
        return {"fields": [], "lists": [], "kv": [], "connectors": [], "notes": [], "verified_on": 0, "held_out": 0}

    monkeypatch.setattr("atlas.verify.verify_template", fake_verify)
    monkeypatch.setattr(mapper.agents, "site_actions", lambda *a, **k: {"actions": [], "usd": 0.0, "rejected": []})
    got = mapper.map_site("s.org", only=["book"], parent=parent, activate=False, crawl_data={"site": "s.org", "pages": [], "probes": []},
                          labeller=fake_labeller, log=lambda *a: None)
    final_ids = {t["id"] for t in got["map"]["templates"]}
    assert final_ids == {"home", "book_new"}
    assert [(c["from"], c["to"]) for c in got["map"]["connectors"]] == [("home", "book_new")]
    assert all(c["to"] in final_ids and c["from"] in final_ids for c in got["map"]["connectors"])


def test_map_signed_in_uses_combined_deny_rules(monkeypatch):
    import contextlib
    monkeypatch.setitem(mapper.SITES, "example.org", {"deny": r"private/page", "allow": "x"})
    monkeypatch.setattr(mapper.auth, "signed_in", lambda key: contextlib.nullcontext(None))
    monkeypatch.setattr(mapper, "map_site", lambda key, **kwargs: {"key": key})
    assert mapper.map_signed_in("example.org", "member") == {"key": "example.org#member"}
    deny = mapper.SITES["example.org#member"]["deny"]
    assert re.search(deny, "https://example.org/private/page")
    assert re.search(deny, "https://example.org/logout")


def test_mapper_recrawls_and_atomically_rewrites_corrupt_crawl_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(mapper, "DATA", tmp_path)
    monkeypatch.setitem(mapper.SITES, "cache.org", {"base_url": "https://cache.org/", "allow": ".*", "deny": "a^"})
    cache = tmp_path / "crawl_cache.org.json"
    cache.write_text("{corrupt", encoding="utf-8")
    calls = []

    def fake_crawl(site, cfg, log=print):
        calls.append(site)
        return {"site": site, "pages": [], "probes": []}

    monkeypatch.setattr(mapper, "crawl", fake_crawl)
    monkeypatch.setattr(mapper.cluster, "build", lambda crawl_data: {"templates": [], "connectors": []})
    monkeypatch.setattr(mapper.agents, "label_templates", lambda *a, **k: {})
    monkeypatch.setattr(mapper.agents, "site_actions", lambda *a, **k: {"actions": [], "usd": 0.0, "rejected": []})
    got = mapper.map_site("cache.org", activate=False, log=lambda *a: None)
    assert calls == ["cache.org"] and got["map"]["templates"] == []
    assert json.loads(cache.read_text(encoding="utf-8"))["site"] == "cache.org"
    assert not list(tmp_path.glob("*.tmp"))


def test_claude_call_reads_corrupt_ledger_before_cli_lookup(tmp_path, monkeypatch):
    import shutil
    ledger = tmp_path / "claude-spend.json"
    ledger.write_text("{bad", encoding="utf-8")
    monkeypatch.setattr(llm, "CLAUDE_LEDGER", ledger)
    monkeypatch.setattr(llm, "LEDGER", tmp_path / "openai-spend.json")
    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(RuntimeError, match="unreadable Claude spend ledger"):
        llm.claude_call("claude-sonnet-5-5", "s", "u")


def test_siteprobe_cache_is_bounded():
    siteprobe._CACHE.clear()
    for i in range(siteprobe.MAX_CACHE + 25):
        siteprobe._cache_set(f"https://example.org/{i}", float(i), {"url": str(i)})
    assert len(siteprobe._CACHE) == siteprobe.MAX_CACHE
    siteprobe._CACHE.clear()


def test_form_probing_only_uses_search_like_inputs(monkeypatch):
    digest = {"url": "https://example.org/", "forms": [
        {"method": "get", "sel": "form.login", "action": "/login", "inputs": [
            {"type": "text", "name": "username", "id": "", "placeholder": "Username", "aria": "", "label": "Username",
             "visible": True, "sel": "form.login input"}]},
        {"method": "get", "sel": "form.search", "action": "/search", "inputs": [
            {"type": "text", "name": "q", "id": "", "placeholder": "Search", "aria": "", "label": "Search",
             "visible": True, "sel": "form.search input"}]}]}
    seen = []
    monkeypatch.setattr(crawl, "_probe_one", lambda page, rec, d, form, inp, term: seen.append((form["sel"], inp["name"], term)) or {})
    crawl.probe_forms(object(), object(), digest, ["lamp"])
    assert seen == [("form.search", "q", "lamp")]


def test_mapper_verifier_threads_inherit_signed_in_context(tmp_path, monkeypatch):
    auth_dir = tmp_path / "auth"
    state_dir = auth_dir / "example.org"
    state_dir.mkdir(parents=True)
    (state_dir / "member.json").write_text('{"cookies": [], "origins": []}', encoding="utf-8")
    monkeypatch.setattr(auth, "AUTH_DIR", auth_dir)
    monkeypatch.setitem(mapper.SITES, "example.org#member", {"base_url": "https://example.org/", "allow": ".*", "deny": "a^"})
    monkeypatch.setitem(mapper.SITES, "ctx.org", {"base_url": "https://ctx.org/", "allow": ".*", "deny": "a^"})
    templates = [{"id": f"t{i}", "patterns": [f"/{i}"], "regexes": [rf"^/{i}$"], "examples": [],
                  "n_instances": 1, "fingerprint": {}, "uncertain": []} for i in range(3)]
    monkeypatch.setattr(mapper.cluster, "build", lambda crawl_data: {"templates": templates, "connectors": []})

    def fake_labeller(todo, pages_by_url, connectors, **kwargs):
        return {t["id"]: {"label": {"name": t["id"], "purpose": "", "fields": [], "lists": [], "kv": [],
                                    "connectors": [], "url_params": [], "uncertain": []},
                          "rejected": [], "usd": 0.0, "latency_s": 0.0} for t in todo}

    barrier = threading.Barrier(len(templates))
    seen = {}

    def fake_verify(t, label, connectors, shown, log=print):
        barrier.wait(timeout=2)
        seen[t["id"]] = auth.current_storage_state()
        return {"fields": [], "lists": [], "kv": [], "connectors": [], "notes": [], "verified_on": 0, "held_out": 0}

    monkeypatch.setattr("atlas.verify.verify_template", fake_verify)
    monkeypatch.setattr(mapper.agents, "site_actions", lambda *a, **k: {"actions": [], "usd": 0.0, "rejected": []})
    with auth.signed_in("example.org#member") as state_path:
        mapper.map_site("example.org#member", activate=False,
                        crawl_data={"site": "example.org#member", "pages": [], "probes": []},
                        labeller=fake_labeller, log=lambda *a: None)
        assert sorted(seen) == [t["id"] for t in templates]
        assert set(seen.values()) == {state_path}
        # Mapping a public site key inside an ambient signed-in context must stay strictly anonymous.
        seen.clear()
        mapper.map_site("ctx.org", activate=False, crawl_data={"site": "ctx.org", "pages": [], "probes": []},
                        labeller=fake_labeller, log=lambda *a: None)
        assert set(seen.values()) == {None}


def test_automap_refuses_signed_in_keys_before_probing(monkeypatch):
    monkeypatch.setenv("ATLAS_AUTOMAP", "1")

    def forbidden_probe(url, **kwargs):
        raise AssertionError("signed-in automap must not probe anonymously")

    monkeypatch.setattr(siteprobe, "probe", forbidden_probe)
    got, info = automap.ensure_map("example.com#member", "https://example.com/", mapper=lambda site: {"cost": 0.0})
    assert got is None
    assert info == {"mapped": False, "external": None,
                    "error": "signed-in state must be mapped explicitly with `atlas map --state`", "cost": 0.0}


def test_siteprobe_dns_failure_fails_closed(monkeypatch):
    def no_dns(host, port, type=0):
        raise siteprobe.socket.gaierror("no such host")

    monkeypatch.setattr(siteprobe.socket, "getaddrinfo", no_dns)
    monkeypatch.delenv("ATLAS_ALLOW_PRIVATE", raising=False)
    assert siteprobe._url_error("https://missing.example/") == "dns_resolution_failed"
    with pytest.raises(ValueError, match="dns_resolution_failed"):
        siteprobe._fetch_capped("https://missing.example/", 0.1)
    monkeypatch.setenv("ATLAS_ALLOW_PRIVATE", "1")
    assert siteprobe._url_error("https://missing.example/") == "dns_resolution_failed"

def test_siteprobe_pins_the_validated_ip_and_preserves_host_and_sni(monkeypatch):
    def dns(host, port, type=0):
        assert host == "example.org"
        return [(2, 1, 6, "", ("93.184.216.34", port or 443))]

    class Resp:
        def __init__(self, status, location=None):
            self.status_code = status
            self.headers = {"location": location} if location else {}
            self.encoding = "utf-8"

        @property
        def is_redirect(self):
            return self.status_code in (301, 302, 303, 307, 308)

        def iter_bytes(self, n):
            yield b"<html><title>pinned</title></html>"

    class Stream:
        def __init__(self, resp):
            self.resp = resp

        def __enter__(self):
            return self.resp

        def __exit__(self, *args):
            return False

    calls = []

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def stream(self, method, url, **kwargs):
            calls.append((method, url, kwargs))
            return Stream(Resp(302, "/next") if len(calls) == 1 else Resp(200))

    monkeypatch.setattr(siteprobe.socket, "getaddrinfo", dns)
    monkeypatch.setattr(siteprobe.httpx, "Client", Client)
    status, body = siteprobe._fetch_capped("https://example.org/start?q=1", 1.0)
    assert status == 200 and "pinned" in body
    assert [u for _, u, _ in calls] == ["https://example.org/start?q=1", "https://example.org/next"]
    assert all("headers" not in k and "extensions" not in k for _, _, k in calls)

    connected = []

    class Inner:
        def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
            connected.append((host, port))
            return object()

        def connect_unix_socket(self, *args, **kwargs):
            raise AssertionError("not used")

        def sleep(self, seconds):
            pass

    backend = siteprobe._PinnedNetworkBackend(Inner())
    siteprobe._pin_validated_ip(backend, "https://example.org/start")
    backend.connect_tcp("example.org", 443)
    assert connected == [("93.184.216.34", 443)]


def test_form_policy_short_circuits_before_robots_network_lookup():
    allow = re.compile(r"^https://example\.org/")
    deny = re.compile(r"forbidden")
    calls = []

    class Robots:
        def allowed(self, url):
            calls.append(url)
            return True

    robots = Robots()
    assert not crawl.form_probe_allowed("https://example.org/search", "https://other.org/results", allow, deny, robots)
    assert not crawl.form_probe_allowed("https://example.org/search", "/account/delete", allow, deny, robots)
    assert not crawl.form_probe_allowed("https://example.org/search", "/forbidden", allow, deny, robots)
    assert not crawl.form_probe_allowed("https://example.org/search", "ftp://example.org/x", allow, deny, robots)
    assert calls == []
    assert crawl.form_probe_allowed("https://example.org/search", "/results?q=x", allow, deny, robots)
    assert calls == ["https://example.org/results?q=x"]


def _install_crawl_probe_fakes(monkeypatch, landing_final):
    seed = "https://example.org/"
    landing = "https://example.org/search?q=x"
    visits = []

    class Page:
        def on(self, *args):
            pass

    class Context:
        def new_page(self):
            return Page()

        def close(self):
            pass

    class Browser:
        def new_context(self, **kwargs):
            return Context()

        def close(self):
            pass

    class Chromium:
        def launch(self, headless=True):
            return Browser()

    class Playwright:
        chromium = Chromium()

    class PlaywrightContext:
        def __enter__(self):
            return Playwright()

        def __exit__(self, *args):
            return False

    class Robots:
        def __init__(self, log=print):
            pass

        def allowed(self, url):
            return True

        def delay(self, url):
            return 0.0

    def fake_visit(page, rec, url):
        visits.append(url)
        final = landing_final if url == landing else url
        digest = {"url": final, "status": 200, "load_s": 0.0, "shape": crawl.shape(final),
                  "link_groups": [], "forms": []}
        if url == seed:
            digest["forms"] = [{"method": "get", "sel": "form.search", "action": "/search?q=x", "inputs": []}]
        return digest

    monkeypatch.setattr(crawl, "sync_playwright", lambda: PlaywrightContext())
    monkeypatch.setattr(crawl, "Robots", Robots)
    monkeypatch.setattr(crawl, "CrawlRequestPolicy", lambda *a, **k: object())
    monkeypatch.setattr(crawl, "visit", fake_visit)
    monkeypatch.setattr(crawl, "probe_forms", lambda page, rec, digest, terms: [
        {"term": terms[0], "landed_url": landing, "typing_requests": [], "input_sel": "input"}])
    return seed, landing, visits

def _probe_crawl_cfg(signed_in=False):
    cfg = {"allow": r"^https://example\.org/", "deny": r"a^", "max_pages": 1, "per_shape": 1,
           "seeds": ["https://example.org/"], "probe_terms": ["x"], "delay_s": 0.0}
    if signed_in:
        cfg["signed_in"] = True
    return cfg


def test_probe_landing_redirect_outside_allow_is_not_stored(monkeypatch):
    _, landing, visits = _install_crawl_probe_fakes(monkeypatch, "https://evil.example/results")
    got = crawl.crawl("example.org", _probe_crawl_cfg(), log=lambda *a: None)
    assert landing in visits
    assert [p["url"] for p in got["pages"]] == ["https://example.org/"]
    assert any("redirected outside allow" in e["error"] for e in got["errors"])
    assert "landed_url" not in got["probes"][0]
    assert got["probes"][0]["landing_rejected"] == "redirected outside allow"


def test_probe_landing_signed_out_check_fails_closed(monkeypatch):
    _, landing, _ = _install_crawl_probe_fakes(monkeypatch, "https://example.org/results")
    monkeypatch.setattr(crawl, "logged_out", lambda page, requested=None: requested == landing)
    with pytest.raises(RuntimeError, match="SIGNED_OUT"):
        crawl.crawl("example.org", _probe_crawl_cfg(signed_in=True), log=lambda *a: None)


def test_openai_missing_key_never_creates_a_reservation(tmp_path, monkeypatch):
    ledger = tmp_path / "spend.json"
    monkeypatch.setattr(llm, "LEDGER", ledger)
    monkeypatch.setattr(llm, "KEY_FILE", tmp_path / "missing.key")
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: (_ for _ in ()).throw(AssertionError("network sent")))
    with pytest.raises(FileNotFoundError):
        llm.call("gpt-6-luna", "s", "u", max_out=1, retries=0)
    assert not ledger.exists()
    assert not Path(str(ledger) + ".lock").exists()


def test_openai_retry_reserves_each_attempt_and_reconciles_success(tmp_path, monkeypatch):
    ledger = tmp_path / "spend.json"
    key = tmp_path / "openai.key"
    key.write_text("test-key", encoding="utf-8")
    monkeypatch.setattr(llm, "LEDGER", ledger)
    monkeypatch.setattr(llm, "KEY_FILE", key)
    monkeypatch.setattr(time, "sleep", lambda seconds: None)
    posts = []

    class Response:
        status_code = 200
        text = ""

        def json(self):
            return {"status": "completed", "output": [],
                    "usage": {"input_tokens": 2, "output_tokens": 3,
                              "input_tokens_details": {"cached_tokens": 0},
                              "output_tokens_details": {"reasoning_tokens": 0}}}

    def fake_post(*args, **kwargs):
        posts.append((args, kwargs))
        if len(posts) == 1:
            raise llm.httpx.ReadTimeout("timeout")
        return Response()

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    got = llm.call("gpt-6-luna", "s", "u", max_out=10, retries=1, json_mode=False)
    assert got["usage"]["output_tokens"] == 3 and len(posts) == 2
    entries = json.loads(ledger.read_text(encoding="utf-8"))["calls"]
    assert [e["status"] for e in entries] == ["failed", "completed"]
    assert entries[0]["usd"] > entries[1]["usd"]


def test_openai_request_construction_error_releases_reservation(tmp_path, monkeypatch):
    ledger = tmp_path / "spend.json"
    key = tmp_path / "openai.key"
    key.write_text("test-key", encoding="utf-8")
    monkeypatch.setattr(llm, "LEDGER", ledger)
    monkeypatch.setattr(llm, "KEY_FILE", key)

    def broken_post(*args, **kwargs):
        raise TypeError("not serialisable")

    monkeypatch.setattr(llm.httpx, "post", broken_post)
    with pytest.raises(RuntimeError, match="request construction failed"):
        llm.call("gpt-6-luna", "s", "u", max_out=1, retries=0)
    assert json.loads(ledger.read_text(encoding="utf-8"))["calls"] == []

def test_claude_short_lock_reservation_blocks_concurrent_overspend_and_reconciles(tmp_path, monkeypatch):
    import shutil
    claude_ledger = tmp_path / "claude-spend.json"
    monkeypatch.setattr(llm, "CLAUDE_LEDGER", claude_ledger)
    monkeypatch.setattr(llm, "LEDGER", tmp_path / "openai-spend.json")
    monkeypatch.setattr(llm, "CLAUDE_RESERVE_USD", 0.5)
    monkeypatch.setattr(llm, "CLAUDE_CAP_USD", 0.5)
    monkeypatch.setattr(shutil, "which", lambda name: "/bin/claude")
    monkeypatch.setattr(llm, "_auth_ok", [{"authMethod": "oauth_token"}])
    started = threading.Event()
    finish = threading.Event()

    def fake_run(*args, **kwargs):
        started.set()
        assert finish.wait(2)
        return subprocess.CompletedProcess(args[0], 0, stdout=json.dumps(
            {"type": "system", "subtype": "init", "apiKeySource": "none"}) + "\n" + json.dumps(
            {"result": '{"ok": true}', "total_cost_usd": 0.02, "usage": {"input_tokens": 1}}), stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    errors, results = [], []

    def worker():
        try:
            results.append(llm.claude_call("claude-sonnet", "s", "u"))
        except Exception as e:
            errors.append(e)

    first = threading.Thread(target=worker)
    first.start()
    assert started.wait(2)
    assert not Path(str(claude_ledger) + ".lock").exists()
    during = json.loads(claude_ledger.read_text(encoding="utf-8"))
    assert len(during["reservations"]) == 1
    with pytest.raises(llm.BudgetExceeded):
        llm.claude_call("claude-sonnet", "s", "u")
    finish.set()
    first.join(3)
    assert not errors and len(results) == 1 and results[0]["usd"] == 0.02
    final = json.loads(claude_ledger.read_text(encoding="utf-8"))
    assert final["usd"] == 0.02 and final["calls"] == 1 and final["reservations"] == {}
    assert final["entries"][0]["status"] == "completed" and final["entries"][0]["usd"] == 0.02


def test_claude_pre_send_failure_releases_reservation(tmp_path, monkeypatch):
    import shutil
    claude_ledger = tmp_path / "claude-spend.json"
    monkeypatch.setattr(llm, "CLAUDE_LEDGER", claude_ledger)
    monkeypatch.setattr(llm, "LEDGER", tmp_path / "openai-spend.json")
    monkeypatch.setattr(shutil, "which", lambda name: "/bin/claude")
    monkeypatch.setattr(llm, "_auth_ok", [{"authMethod": "oauth_token"}])

    def missing_binary(*args, **kwargs):
        raise FileNotFoundError("claude")

    monkeypatch.setattr(subprocess, "run", missing_binary)
    with pytest.raises(RuntimeError, match="claude CLI not found"):
        llm.claude_call("claude-sonnet", "s", "u")
    led = json.loads(claude_ledger.read_text(encoding="utf-8"))
    assert led["usd"] == 0.0 and led["calls"] == 0 and led["reservations"] == {}
    assert led["entries"][0]["status"] == "released" and led["entries"][0]["usd"] == 0.0

@pytest.mark.parametrize("site", ["../evil", "example.org/../x", "bad/site", "bad\\site", "bad\x00site",
                                  "bad site", "bad?site", ""])
def test_sites_register_rejects_path_traversal_and_unsafe_keys(tmp_path, monkeypatch, site):
    monkeypatch.setattr(sites, "_AUTO_DIR", tmp_path / "auto")
    with pytest.raises(ValueError, match="unsafe site key"):
        sites.register(site, {"base_url": "https://example.org/", "seeds": []})
    assert site not in sites.SITES
    assert not (tmp_path / "auto").exists()


def test_local_script_detects_a_tampered_existing_file(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "SCRIPT_CACHE", tmp_path / "cache")
    code = "def run(page, params):\n    return 1\n"
    original = tmp_path / "task.py"
    original.write_text("tampered", encoding="utf-8")
    got = store.local_script(str(original), code)
    assert got != str(original)
    assert Path(got).parent == tmp_path / "cache"
    assert Path(got).read_text(encoding="utf-8") == code
    original.write_bytes(code.encode("utf-8"))
    assert store.local_script(str(original), code) == str(original)


def test_shapes_for_verifies_existing_shape_files_instead_of_trusting_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "SCRIPT_CACHE", tmp_path / "cache")
    code = "def run(page, params):\n    return 1\n"
    original = tmp_path / "shape.py"
    original.write_text(code, encoding="utf-8")
    key = store.save_shape("s.org", "price of a thing", "template", {}, str(original), {}, "example task")
    original.write_text("tampered", encoding="utf-8")
    shapes = store.shapes_for("s.org")
    assert len(shapes) == 1 and shapes[0]["key"] == key
    assert shapes[0]["path"] != str(original)
    assert Path(shapes[0]["path"]).read_text(encoding="utf-8") == code


def test_activation_and_rollback_reindex_atomically(tmp_path, monkeypatch):
    v1 = store.save("s.org", MAP, None, [], 0.0)
    store.activate("s.org", v1)
    v2 = store.save("s.org", MAP, v1, [], 0.0)
    store.activate("s.org", v2)
    v3 = store.save("s.org", MAP, v2, [], 0.0)

    def broken_catalog(m):
        raise RuntimeError("index backend failed")

    monkeypatch.setattr("atlas.actions.catalog", broken_catalog)
    with pytest.raises(RuntimeError, match="index backend failed"):
        store.activate("s.org", v3)
    assert store.active_version("s.org") == v2
    assert {r["version"]: r["status"] for r in store.versions("s.org")}[v3] == "candidate"
    with pytest.raises(RuntimeError, match="index backend failed"):
        store.rollback("s.org", v1)
    assert store.active_version("s.org") == v2


def test_default_data_root_honours_atlas_home_source_checkouts_and_read_only_packages(tmp_path, monkeypatch):
    home = tmp_path / "atlas-home"
    monkeypatch.setenv("ATLAS_HOME", str(home))
    assert store._default_data_root() == home
    monkeypatch.delenv("ATLAS_HOME")

    source = tmp_path / "checkout"
    package = source / "atlas"
    package.mkdir(parents=True)
    (source / "data").mkdir()
    source_file = package / "store.py"
    source_file.write_text("", encoding="utf-8")
    monkeypatch.setattr(store, "__file__", str(source_file))
    assert store._default_data_root() == source

    packaged = tmp_path / "venv" / "site-packages" / "atlas"
    packaged_package = packaged / "atlas"
    packaged_package.mkdir(parents=True)
    (packaged / "data").mkdir()
    packaged_file = packaged_package / "store.py"
    packaged_file.write_text("", encoding="utf-8")
    monkeypatch.setattr(store, "__file__", str(packaged_file))
    assert store._default_data_root() == Path.home() / ".atlas"
    assert mapper.DATA == store.DATA_ROOT / "data"


def test_automap_anonymous_mapping_ignores_ambient_storage_state(monkeypatch):
    monkeypatch.setenv("ATLAS_AUTOMAP", "1")
    monkeypatch.setenv("ATLAS_STORAGE_STATE", "ambient-state.json")
    monkeypatch.setattr("atlas.sites.register", lambda site, cfg: None)
    seen = []

    def fake_mapper(site):
        seen.append(auth.current_storage_state())
        v = store.save(site, {**MAP, "site": site}, None, [], 0.0)
        store.activate(site, v)
        return {"cost": 0.0}

    got, info = automap.ensure_map("anon.example", "https://anon.example/", mapper=fake_mapper)
    assert got is not None and info["mapped"] is True
    assert seen == [None]
    assert auth.current_storage_state() == "ambient-state.json"


def test_auth_anonymous_context_overrides_contextvar_and_environment(monkeypatch):
    monkeypatch.setenv("ATLAS_STORAGE_STATE", "env-state.json")
    token = auth._STORAGE_STATE.set("context-state.json")
    try:
        with auth.anonymous():
            assert auth.current_storage_state() is None
            assert auth.ctx_kwargs() == {}
        assert auth.current_storage_state() == "context-state.json"
    finally:
        auth._STORAGE_STATE.reset(token)
    assert auth.current_storage_state() == "env-state.json"


def test_auth_dir_follows_data_root_until_explicitly_overridden(tmp_path, monkeypatch):
    monkeypatch.setenv("ATLAS_HOME", str(tmp_path / "atlas-home"))
    assert store.data_root() == tmp_path / "atlas-home"
    assert auth._auth_dir() == tmp_path / "atlas-home" / "data" / "auth"
    override = tmp_path / "override-auth"
    monkeypatch.setattr(auth, "AUTH_DIR", override)
    assert auth._auth_dir() == override


def test_local_script_without_stored_code_is_always_a_cache_miss(tmp_path):
    existing = tmp_path / "legacy.py"
    existing.write_text("def run(page, params):\n    return 1\n", encoding="utf-8")
    assert store.local_script(str(existing), None) is None
    assert store.local_script(str(existing), "") is None
    assert store.local_script(str(tmp_path / "missing.py"), None) is None


def test_unverified_existing_legacy_script_files_are_not_returned(tmp_path):
    c = store.conn()
    c.execute("INSERT INTO active VALUES ('s.org', 3, 'now', 'test')")
    c.commit()
    script = tmp_path / "legacy.py"
    script.write_text("def run(page, params):\n    return 1\n", encoding="utf-8")
    store.save_verified_script("s.org", "open legacy", str(script))
    key = store.save_shape("s.org", "open {thing}", None, {"thing": "x"}, str(script), {}, "open x")
    store.index_task("s.org", "open x", key, {"thing": "x"}, {})
    c = store.conn()
    c.execute("UPDATE scripts SET code=NULL")
    c.execute("UPDATE shapes SET code=NULL")
    c.commit()

    assert store.verified_script("s.org", "open legacy") is None
    assert store.shapes_for("s.org") == []
    assert store.indexed_task("s.org", "open x") is None


def test_activation_and_rollback_retire_every_other_active_version(tmp_path):
    v1 = store.save("s.org", MAP, None, [], 0.0)
    store.activate("s.org", v1)
    v2 = store.save("s.org", MAP, v1, [], 0.0)
    store.activate("s.org", v2)
    v3 = store.save("s.org", MAP, v2, [], 0.0)
    c = store.conn()
    c.execute("UPDATE versions SET status='active' WHERE site='s.org' AND version IN (?, ?)", (v1, v2))
    c.commit()

    store.activate("s.org", v3)
    statuses = {r["version"]: r["status"] for r in store.versions("s.org")}
    assert statuses[v3] == "active"
    assert sum(s == "active" for s in statuses.values()) == 1
    assert statuses[v1] == statuses[v2] == "retired"

    c = store.conn()
    c.execute("UPDATE versions SET status='active' WHERE site='s.org' AND version=?", (v2,))
    c.commit()
    store.rollback("s.org", v1, "test")
    statuses = {r["version"]: r["status"] for r in store.versions("s.org")}
    assert statuses[v1] == "active"
    assert sum(s == "active" for s in statuses.values()) == 1


def test_concurrent_activations_leave_exactly_one_active_version(tmp_path):
    v1 = store.save("s.org", MAP, None, [], 0.0)
    v2 = store.save("s.org", MAP, v1, [], 0.0)
    barrier = threading.Barrier(4)
    errors = []

    def worker(version):
        try:
            barrier.wait(timeout=3)
            for _ in range(3):
                store.activate("s.org", version)
        except Exception as e:  # pragma: no cover - reported by the assertion below
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(v,)) for v in (v1, v2, v1, v2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert not errors and all(not t.is_alive() for t in threads)
    assert sum(r["status"] == "active" for r in store.versions("s.org")) == 1
    assert store.active_version("s.org") in (v1, v2)


def test_openai_missing_usage_retains_conservative_reservation_charge(tmp_path, monkeypatch):
    ledger = tmp_path / "spend.json"
    key = tmp_path / "openai.key"
    key.write_text("test-key", encoding="utf-8")
    monkeypatch.setattr(llm, "LEDGER", ledger)
    monkeypatch.setattr(llm, "KEY_FILE", key)

    class NoUsageResponse:
        status_code = 200
        text = ""

        def json(self):
            return {"status": "completed", "output": []}

    monkeypatch.setattr(llm.httpx, "post", lambda *args, **kwargs: NoUsageResponse())
    got = llm.call("gpt-6-luna", "s", "u", max_out=10, retries=0, json_mode=False)
    expected = ((len(b"s") + len(b"u") + 512) * llm.PRICES["gpt-6-luna"]["in"]
                + 10 * llm.PRICES["gpt-6-luna"]["out"]) / 1e6
    assert got["usd"] == pytest.approx(expected)
    entries = json.loads(ledger.read_text(encoding="utf-8"))["calls"]
    assert len(entries) == 1 and entries[0]["usd"] == pytest.approx(round(expected, 6))
    assert entries[0]["billing"] == "conservative_no_usage"
    assert entries[0]["usd"] > 0


def test_openai_connect_error_releases_reservation_without_charge(tmp_path, monkeypatch):
    ledger = tmp_path / "spend.json"
    key = tmp_path / "openai.key"
    key.write_text("test-key", encoding="utf-8")
    monkeypatch.setattr(llm, "LEDGER", ledger)
    monkeypatch.setattr(llm, "KEY_FILE", key)

    def no_connect(*args, **kwargs):
        raise llm.httpx.ConnectError("connect failed")

    monkeypatch.setattr(llm.httpx, "post", no_connect)
    with pytest.raises(RuntimeError, match="OpenAI call failed"):
        llm.call("gpt-6-luna", "s", "u", max_out=10, retries=0, json_mode=False)
    assert json.loads(ledger.read_text(encoding="utf-8"))["calls"] == []
    assert not Path(str(ledger) + ".lock").exists()


def test_claude_cli_receives_cap_bounded_budget_and_missing_cost_charges_it(tmp_path, monkeypatch):
    import shutil
    claude_ledger = tmp_path / "claude-spend.json"
    claude_ledger.write_text(json.dumps({"usd": 0.6, "calls": 1, "reservations": {}, "entries": []}), encoding="utf-8")
    monkeypatch.setattr(llm, "CLAUDE_LEDGER", claude_ledger)
    monkeypatch.setattr(llm, "CLAUDE_RESERVE_USD", 0.5)
    monkeypatch.setattr(llm, "CLAUDE_CAP_USD", 0.75)
    monkeypatch.setattr(shutil, "which", lambda name: "/bin/claude")
    monkeypatch.setattr(llm, "_auth_ok", [{"authMethod": "oauth_token"}])
    # Remaining $0.15 < reserve $0.50: must refuse BEFORE invoking CLI so one call cannot exceed cap.
    with pytest.raises(llm.BudgetExceeded):
        llm.claude_call("claude-sonnet", "s", "u")

    # With sufficient cap, CLI receives floored budget (never rounded upward) and missing cost charges reserve.
    monkeypatch.setattr(llm, "CLAUDE_RESERVE_USD", 0.14999)
    commands = []

    def fake_run(*args, **kwargs):
        commands.append(args[0])
        output = json.dumps({"type": "system", "subtype": "init", "apiKeySource": "none"})
        return subprocess.CompletedProcess(args[0], 0, stdout=output + "\n" + json.dumps({"result": '{"ok": true}'}), stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    got = llm.claude_call("claude-sonnet", "s", "u")
    cmd = commands[0]
    assert cmd[cmd.index("--max-budget-usd") + 1] == "0.1499"
    assert got["usd"] == pytest.approx(0.14999)
    led = json.loads(claude_ledger.read_text(encoding="utf-8"))
    assert led["usd"] == pytest.approx(0.74999) and led["reservations"] == {}
    assert led["entries"][-1]["error"] == "Claude CLI did not report its cost"


def test_form_probe_applies_policy_before_typing_and_blocks_out_of_policy_requests():
    seed = "https://example.org/"
    allow = re.compile(r"^https://example\.org/")
    deny = re.compile(r"forbidden")

    class Robots:
        def allowed(self, url):
            return True

    events = []
    policy = crawl.CrawlRequestPolicy.__new__(crawl.CrawlRequestPolicy)
    policy.allow, policy.deny, policy.robots = allow, deny, Robots()
    policy.seed = policy.navigation_origin = policy.probe_origin = None

    class Keyboard:
        def type(self, text, delay=0):
            assert policy.probe_origin == seed
            for method, url, allowed in (
                ("POST", "https://example.org/search?q=lamp", False),
                ("GET", "https://example.org/forbidden", False),
                ("GET", "https://elsewhere.org/search?q=lamp", False),
                ("GET", "https://example.org/search?q=lamp", True),
            ):
                assert policy.allowed(method, url, False, False) is allowed
            events.append("type")

        def press(self, key):
            events.append("press")

    class Page:
        def __init__(self):
            self.keyboard = Keyboard()
            self.url = seed

        def goto(self, *args, **kwargs):
            events.append("goto")

        def click(self, *args, **kwargs):
            events.append("click")

        def wait_for_timeout(self, ms):
            pass

        def wait_for_load_state(self, *args, **kwargs):
            pass

        def evaluate(self, script):
            return "input"

    class Rec:
        def drain(self):
            return []

    inp = {"sel": "input[type=search]", "name": "q"}
    form = {"sel": "form.search", "method": "get", "action": "/search", "inputs": [inp]}
    digest = {"url": seed, "forms": [form], "_probe_policy": policy}
    out = crawl._probe_one(Page(), Rec(), digest, form, inp, "lamp")
    assert "error" not in out
    assert events.index("goto") < events.index("type") < events.index("press")
    assert policy.probe_origin is None


def test_crawl_blocks_redirect_targets_before_requesting_them(monkeypatch):
    requested = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            requested.append(self.path)
            redirects = {
                "/allowed": "/next",
                "/next": "/ok",
                "/deny": "/forbidden",
                "/robot": "/private",
                "/offsite": f"http://localhost:{self.server.server_port}/outside",
                "/results": "/private",
            }
            body = (b"User-agent: *\nDisallow: /private\n" if self.path == "/robots.txt" else
                    b'<title>Demo</title><form action="/results"><input name="q" type="search"></form>'
                    b'<img src="/asset"><img src="/account/delete"><iframe src="/frame"></iframe>'
                    b'<script>window.open("/popup");fetch("/write", {method: "POST"}).catch(()=>{})</script>')
            if self.path in redirects:
                self.send_response(302)
                self.send_header("Location", redirects[self.path])
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/plain" if self.path == "/robots.txt" else "text/html")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            requested.append(self.path)
            self.send_response(204)
            self.end_headers()

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        base = f"http://127.0.0.1:{server.server_port}"
        monkeypatch.setattr(crawl, "probe_forms", lambda *a: [{"term": "lamp", "landed_url": base + "/results"}])
        try:
            result = crawl.crawl("fixture", {
                "seeds": [f"{base}/{path}" for path in ("allowed", "deny", "robot", "offsite")],
                "allow": "^" + re.escape(base) + "/", "deny": "/forbidden", "max_pages": 5, "per_shape": 2,
                "delay_s": 0, "probe_terms": ["lamp"],
            }, log=lambda *a: None)
        finally:
            server.shutdown()
            worker.join()

    assert [p["url"] for p in result["pages"]] == [base + "/ok"]
    assert {"/allowed", "/next", "/ok", "/deny", "/robot", "/offsite", "/results", "/asset"} <= set(requested)
    assert not {"/forbidden", "/private", "/outside", "/frame", "/popup", "/write", "/account/delete"} & set(requested)
    assert result["probes"][0]["landing_rejected"] == "redirected outside crawl policy"


def test_probe_landing_rejected_before_revisit_is_discarded(monkeypatch):
    _, _, visits = _install_crawl_probe_fakes(monkeypatch, "https://example.org/results")
    forbidden = "https://example.org/forbidden"
    monkeypatch.setattr(crawl, "probe_forms", lambda page, rec, digest, terms: [
        {"term": terms[0], "landed_url": forbidden, "typing_requests": [], "input_sel": "input"}])
    cfg = _probe_crawl_cfg()
    cfg["deny"] = r"forbidden"
    got = crawl.crawl("example.org", cfg, log=lambda *a: None)
    assert forbidden not in visits
    assert "landed_url" not in got["probes"][0]
    assert got["probes"][0]["landing_rejected"] == "outside crawl policy"


def test_probe_landing_signed_out_redirect_is_discarded_for_anonymous_crawl(monkeypatch):
    _, landing, _ = _install_crawl_probe_fakes(monkeypatch, "https://example.org/login")
    monkeypatch.setattr(crawl, "logged_out", lambda page, requested=None: requested == landing)
    got = crawl.crawl("example.org", _probe_crawl_cfg(), log=lambda *a: None)
    assert [p["url"] for p in got["pages"]] == ["https://example.org/"]
    assert "landed_url" not in got["probes"][0]
    assert got["probes"][0]["landing_rejected"] == "signed-out redirect"


def test_mapper_never_retains_a_rejected_probe_landing(monkeypatch):
    monkeypatch.setitem(mapper.SITES, "probe.org", {
        "base_url": "https://probe.org/", "allow": r"^https://probe\.org/", "deny": r"forbidden"})
    monkeypatch.setattr(mapper.cluster, "build", lambda crawl_data: {"templates": [], "connectors": []})
    monkeypatch.setattr(mapper.agents, "site_actions", lambda *a, **k: {"actions": [], "usd": 0.0, "rejected": []})
    crawl_data = {"site": "probe.org", "pages": [], "probes": [
        {"input_sel": "input", "landed_url": "https://probe.org/forbidden", "typing_requests": []}]}
    got = mapper.map_site("probe.org", activate=False, crawl_data=crawl_data,
                          labeller=lambda *a, **k: {}, log=lambda *a: None)
    assert got["map"]["probes"] == [{"input": "input", "landed": None, "endpoints": []}]


def test_auto_config_strips_userinfo_and_site_filenames_are_reversible(tmp_path, monkeypatch):
    cfg = sites.auto_config("https://user:secret@example.com:8443/path?q=1#frag")
    assert cfg["seeds"] == ["https://example.com:8443/path?q=1#frag"]
    assert "user" not in cfg["base_url"] and "secret" not in cfg["base_url"]
    site = "localhost:8000"
    safe = sites.safe_site_filename(site)
    assert safe == "localhost%3A8000" and unquote(safe) == site
    monkeypatch.setattr(mapper, "DATA", tmp_path)
    assert mapper.crawl_cache_path(site) == tmp_path / "crawl_localhost%3A8000.json"
