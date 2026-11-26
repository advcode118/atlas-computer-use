"""Offline regression tests for core security/reliability fixes."""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from atlas import agents, auth, cluster, crawl, llm, lookup, mapper, migrate, nollm_map, siteprobe, sites, store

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
])
def test_auth_rejects_path_traversal_and_unsafe_state_names(site, state):
    with pytest.raises(ValueError):
        auth.storage_state(site, state)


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
    path = tmp_path / "auto" / "localhost_8000.json"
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
