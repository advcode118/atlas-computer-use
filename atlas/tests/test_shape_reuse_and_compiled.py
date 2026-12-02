"""Offline coverage for persisted action interfaces and parameterized HTTP replay bindings."""

import hashlib
import json

import pytest

from atlas import compiled as c
from atlas import store
from atlas.compass import actions_api


@pytest.fixture
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setattr(store, "SCRIPT_CACHE", tmp_path / "scripts")
    return tmp_path


def activate(site="one.test", version=1):
    conn = store.conn()
    conn.execute("INSERT OR REPLACE INTO active VALUES (?, ?, 'now', 'test')", (site, version))
    conn.commit()


def seed_shape(tmp_path, site="one.test", slots=None, example="read PEP 8 metadata", shape="read PEP {pep} metadata"):
    activate(site)
    script = tmp_path / "shape.py"
    code = "def run(page, params):\n    return params\n"
    script.write_text(code, encoding="utf-8")
    slots = slots or {"pep": "8"}
    contract = {"task_kind": "extract_value", "effect_class": "read_only", "start_url": f"http://{site}/8"}
    key = store.save_shape(site, shape, None, slots, str(script), {"kind": "str"}, example, step_contract=contract)
    assert key
    store.index_task(site, example, key, dict(slots), {"kind": "str", "_start_url": contract["start_url"]})
    return key, hashlib.sha256(code.encode()).hexdigest()


def test_action_interface_roundtrip_ambiguity_refusal_and_public_fingerprint(isolated_store):
    iface = {
        "param_aliases": {"pep_number": "pep"},
        "fixed_params": {"created_header": "Created"},
        "canonical_params": {"pep": "8", "created_header": "Created"},
        "output_contract": {"task_kind": "extract_value", "effect_class": "read_only"},
        "output": {"type": "string", "fields": {}},
    }
    assert store.save_action_interface("one.test", "shape1", "contract", iface) is True
    got = store.get_action_interface("one.test", "shape1", "contract")
    assert got["param_aliases"] == {"pep_number": "pep"}
    assert got["fixed_params"] == {"created_header": "Created"}
    assert got["output_contract"]["task_kind"] == "extract_value"
    assert "donor" not in json.dumps(got).lower()

    ambiguous = {**iface, "param_aliases": {"a": "pep", "b": "pep"}}
    assert store.save_action_interface("one.test", "shape1", "other", ambiguous) is False
    assert store.get_action_interface("one.test", "shape1", "other") is None
    assert store.save_action_interface("one.test", "shape1", "other", {**iface, "param_alias_error": "ambiguous"}) is False

    schema1 = {"fields": ["a", "b"], "field_types": {"a": "string", "b": "number"}}
    schema2 = {"field_types": {"b": "number", "a": "string"}, "fields": ["b", "a"]}
    fp1 = store.public_action_fingerprint("ONE.test", "shape1", "sha", 3, schema1, "contract")
    fp2 = store.public_action_fingerprint("one.test", "shape1", "sha", 3, schema2, "contract")
    assert fp1 == fp2 and len(fp1) == 64
    assert fp1 != store.public_action_fingerprint("one.test", "shape1", "sha", 4, schema1, "contract")
    digest = "a" * 64
    assert store.is_public_sync_candidate("one.test", effect_class="read_only", auth_state="anon",
                                          code_sha=digest, verified=True) is True
    assert store.is_public_sync_candidate("one.test") is False  # missing evidence is never eligible
    assert store.is_public_sync_candidate("one.test", effect_class="read_only", auth_state="anon",
                                          code_sha=digest, verified=True, private=True) is False
    assert store.is_public_sync_candidate("one.test", effect_class="session_write", auth_state="anon",
                                          code_sha=digest, verified=True) is False
    assert store.is_public_sync_candidate("one.test", effect_class="read_only", auth_state="member",
                                          code_sha=digest, verified=True) is False
    assert store.is_public_sync_candidate("one.test", effect_class="read_only", auth_state="anon",
                                          code_sha=digest, verified=False) is False
    assert store.is_public_sync_candidate("one.test", effect_class="read_only", auth_state="anon",
                                          code_sha="short", verified=True) is False
    assert store.is_public_sync_candidate("one.test#anon", effect_class="read_only", auth_state="anon",
                                          code_sha=digest, verified=True) is False
    assert store.is_public_sync_candidate("one.test@anon", effect_class="read_only", auth_state="anon",
                                          code_sha=digest, verified=True) is False
    assert store.is_public_sync_candidate("", effect_class="read_only", auth_state="anon",
                                          code_sha=digest, verified=True) is False


def test_create_action_aliases_survive_signature_rebuild_and_rich_metadata(isolated_store, tmp_path):
    key, _sha = seed_shape(tmp_path, slots={"pep": "8", "created_header": "Created"})
    base = actions_api.action_signatures("one.test")[0]
    aliased = actions_api.apply_param_aliases(base, {"pep_number": "pep"}, {"created_header": "Created"})
    assert aliased["param_aliases"] == {"pep_number": "pep"}
    assert store.save_action_interface("one.test", key, "", {
        "param_aliases": aliased["param_aliases"],
        "fixed_params": aliased["fixed_params"],
        "canonical_params": aliased["canonical_params"],
        "output_contract": aliased["output_contract"],
        "output": aliased["output"],
    }) is True
    assert store.get_action_interface("one.test", key, "") is not None
    stored_json = store.conn().execute(
        "SELECT interface_json FROM action_interfaces WHERE site='one.test' AND shape_key=?", (key,)).fetchone()[0]
    assert "\"pep\": \"8\"" not in stored_json and "canonical_params" in stored_json

    # A fresh catalog build (the restart/MCP-session path) exposes planner names without any in-memory override.
    rebuilt = actions_api.action_signatures("one.test")[0]
    assert rebuilt["param_names"] == ["pep_number"]
    assert rebuilt["example_params"] == {"pep_number": "8"}
    assert rebuilt["param_aliases"] == {"pep_number": "pep"}
    assert rebuilt["fixed_params"] == {"created_header": "Created"}
    assert rebuilt["canonical_params"]["pep"] == "8"
    assert rebuilt["call_example"] == {
        "type": "call_action", "action_id": rebuilt["action_id"], "params": {"pep_number": "8"}}
    assert "read PEP {pep} metadata" in rebuilt["when_to_use"]
    assert "extract_value" in rebuilt["when_to_use"] and "read_only" in rebuilt["when_to_use"]
    assert rebuilt["slot_bindings"]["pep"]["canonical_param"] == "pep"
    assert rebuilt["slot_bindings"]["pep"]["planner_param"] == "pep_number"
    assert rebuilt["slot_bindings"]["created_header"]["fixed"] is True
    assert rebuilt["public_fingerprint"]
    signed_in = actions_api.signature_from_shape("one.test#member", store.shapes_for("one.test")[0],
                                                 bindings=store.shape_bindings("one.test"))
    assert signed_in is not None and "public_fingerprint" not in signed_in

    from atlas.compass.site_registry import SiteReport
    summary = SiteReport(host="one.test", mapped=True, action_signatures=[rebuilt]).prompt_summary()
    assert "canonical[" in summary and "pep" in summary and "fixed[created_header]" in summary
    assert "binds[" in summary and "pep_number" in summary and "call" in summary

    params, error = actions_api.validate_params(rebuilt, {"pep_number": "9"})
    assert error is None and params == {"pep": "9"}
    _params, error = actions_api.validate_params(rebuilt, {})
    assert error and "pep_number" in error


def test_shape_template_mismatch_falls_back_only_to_unique_donor_occurrence():
    locations = actions_api.build_slot_locations(
        "Open invoice 1 for first quarter", "http://one.test/invoices/1", {"invoice": "1"},
        "Open invoice {invoice} for Q1")
    assert locations["invoice"]["parameterisable"] is True
    rendered, error = actions_api.render_task_text(
        "Open invoice 1 for first quarter", {"invoice": "1"}, {"invoice": "2"}, locations)
    assert error is None and rendered == "Open invoice 2 for first quarter"

    repeated = actions_api.build_slot_locations(
        "Open invoice 1 for the 1st invoice", None, {"invoice": "1"}, "Open invoice {invoice} differently")
    assert repeated["invoice"]["parameterisable"] is False
    rendered, error = actions_api.render_task_text(
        "Open invoice 1 for the 1st invoice", {"invoice": "1"}, {"invoice": "2"}, repeated)
    assert rendered is None and "not parameterisable" in error


def test_url_only_substitution_is_allowed_only_without_stale_donor_task_text():
    donor = {"item": "chair"}
    locations = actions_api.build_slot_locations(
        "read the search results", "http://one.test/search?q=chair", donor, "read the search results")
    rendered_url, error = actions_api.render_start_url_checked(
        "http://one.test/search?q=chair", donor, {"item": "oak table"}, locations)
    assert error is None and rendered_url == "http://one.test/search?q=oak+table"
    error = actions_api.validate_rendered_substitutions(
        donor, {"item": "oak table"}, locations, "read the search results", rendered_url)
    assert error is None

    stale = actions_api.build_slot_locations(
        "read results for chair", "http://one.test/search?q=chair", donor, "read results for {item}")
    error = actions_api.validate_rendered_substitutions(
        donor, {"item": "table"}, stale, "read results for table", "http://one.test/search?q=table")
    # In this fixture both substitutions exist; the stale-donor rejection is for a URL-only copy missing its task span.
    assert error is None
    url_only_copy = {"item": {**stale["item"], "task": None, "task_occurs": True}}
    error = actions_api.validate_rendered_substitutions(
        donor, {"item": "table"}, url_only_copy, "read results for table", "http://one.test/search?q=table")
    assert error and "cannot be bound safely" in error

    malformed = {"item": {**locations["item"], "url": [{"component": "netloc", "start": 0, "end": 1, "form": "raw"}]}}
    error = actions_api.validate_rendered_substitutions(
        donor, {"item": "table"}, malformed, "read the search results", "http://one.test/search?q=table")
    assert error and "malformed recorded URL substitution span" in error


def seed_compiled_binding(tmp_path, site="one.test"):
    activate(site)
    script = tmp_path / "script.py"
    code = "def run(page, params):\n    return read_field(page, 'p')\n"
    script.write_text(code, encoding="utf-8")
    sig = {"kind": "str"}
    key = store.save_shape(site, "price of {item}", None, {"item": "chair"}, str(script), sig,
                           "price of chair")
    store.index_task(site, "price of chair", key, {"item": "chair"}, sig)
    entry = {"url": "http://one.test/chair", "selector": {"id": None, "steps": []}, "answer": "10"}
    assert store.save_compiled(site, "price of chair", entry) is True
    sha = hashlib.sha256(script.read_bytes()).hexdigest()
    return key, sha, sig


def test_binding_level_compiled_lookup_is_canonical_and_validates_identity(isolated_store, tmp_path):
    key, sha, sig = seed_compiled_binding(tmp_path)
    params = {"item": "chair"}
    hit = store.compiled_for_binding("one.test", key, params)
    assert hit and hit["url"] == "http://one.test/chair"
    assert store.compiled_for_binding("one.test", key, {"item": "table"}) is None

    bound = store.binding_sha(key, params, sha, 1, sig)
    assert store.compiled_for_binding("one.test", key, params, expected_binding_sha=bound) is not None
    assert store.compiled_for_binding("one.test", key, params, expected_binding_sha="0" * 64) is None
    assert store.compiled_binding_used("one.test", key, params, expected_binding_sha=bound) is True
    assert store.compiled_for_binding("one.test", key, params)["uses"] == 1

    conn = store.conn()
    conn.execute("UPDATE compiled_bindings SET code_sha='tampered' WHERE site=? AND shape_key=?", ("one.test", key))
    conn.commit()
    assert store.compiled_for_binding("one.test", key, params) is None
    conn.execute("UPDATE compiled_bindings SET code_sha=? WHERE site=? AND shape_key=?", (sha, "one.test", key))
    conn.commit()
    new_sig = {"kind": "str", "fix": {"trim": ["x", ""]}}
    assert store.index_task("one.test", "price of chair", key, params, new_sig) is True
    assert store.compiled_for_binding("one.test", key, params) is None  # answer-signature digest changed

    assert store.compiled_binding_used("one.test", key, params, False, expected_binding_sha=bound) is True
    assert store.compiled_for_binding("one.test", key, params) is None


def test_shape_replacement_and_exact_canary_invalidate_binding_rows(isolated_store, tmp_path):
    key, _sha, _sig = seed_compiled_binding(tmp_path)
    params = {"item": "chair"}
    assert store.compiled_for_binding("one.test", key, params) is not None
    script = tmp_path / "script.py"
    script.write_text("def run(page, params):\n    return 'changed'\n", encoding="utf-8")
    store.save_shape("one.test", "price of {item}", None, {"item": "chair"}, str(script), {}, "price of chair")
    assert store.compiled_for_binding("one.test", key, params) is None

    (tmp_path / "second").mkdir()
    key, sha, sig = seed_compiled_binding(tmp_path / "second")
    assert store.compiled_for_binding("one.test", key, params) is not None
    bound = store.binding_sha(key, params, sha, 1, sig)
    assert store.compiled_used("one.test", "price of chair", False, expected_binding_sha=bound) is True
    assert store.compiled_for("one.test", "price of chair") is None
    assert store.compiled_for_binding("one.test", key, params) is None


def test_same_binding_sha_preserves_canary_quarantine_and_unrelated_sha_does_not_block(isolated_store, tmp_path):
    key, sha, sig = seed_compiled_binding(tmp_path)
    params = {"item": "chair"}
    bound = store.binding_sha(key, params, sha, 1, sig)
    assert store.compiled_used("one.test", "price of chair", True, expected_binding_sha=bound) is True
    assert store.compiled_used("one.test", "price of chair", False, expected_binding_sha=bound) is True
    assert store.compiled_for("one.test", "price of chair") is None

    entry = {"url": "http://one.test/chair?new=1", "selector": {"id": None, "steps": []}, "answer": "10"}
    assert store.save_compiled("one.test", "price of chair", entry) is True  # same immutable binding
    assert store.compiled_for("one.test", "price of chair") is None
    assert store.compiled_for_binding("one.test", key, params) is None
    exact = store.conn().execute(
        "SELECT uses, canary_ok, canary_fail, disabled FROM compiled WHERE site='one.test'").fetchone()
    shared = store.conn().execute(
        "SELECT uses, canary_ok, canary_fail, disabled FROM compiled_bindings WHERE site='one.test'").fetchone()
    assert exact[1:] == (1, 1, 1) and shared[1:] == (1, 1, 1)
    assert exact[3] == 1 and shared[3] == 1

    # An unrelated shared binding row neither clears nor transfers its quarantine to the current exact binding.
    conn = store.conn()
    conn.execute("UPDATE compiled SET disabled=0 WHERE site='one.test'")
    conn.execute("UPDATE compiled_bindings SET binding_sha=?, disabled=1 WHERE site='one.test'", ("0" * 64,))
    conn.commit()
    hit = store.compiled_for("one.test", "price of chair")
    assert hit is not None and hit["uses"] >= 1
    assert store.compiled_for_binding("one.test", key, params) is None

    # When the artifact identity really changes, counters start again rather than carrying stale trust forward.
    conn.execute("UPDATE compiled SET binding_sha=?, uses=7, canary_ok=6, canary_fail=5, disabled=1 WHERE site='one.test'",
                 ("1" * 64,))
    conn.commit()
    assert store.save_compiled("one.test", "price of chair", entry) is True
    exact = store.conn().execute(
        "SELECT uses, canary_ok, canary_fail, disabled FROM compiled WHERE site='one.test'").fetchone()
    assert exact == (0, 0, 0, 0)

    # The shared shape-level row follows the same rule: same sha sticky, changed sha starts clean.
    conn.execute("UPDATE compiled_bindings SET binding_sha=?, uses=9, canary_ok=8, canary_fail=7, disabled=1 WHERE site='one.test'",
                 ("2" * 64,))
    conn.commit()
    assert store.save_compiled("one.test", "price of chair", entry) is True
    shared = store.conn().execute(
        "SELECT uses, canary_ok, canary_fail, disabled, binding_sha FROM compiled_bindings WHERE site='one.test'").fetchone()
    assert shared[:4] == (0, 0, 0, 0) and shared[4] == bound


HTML = '<html><body><main><h1>Book</h1><p class="price">A12345</p></main></body></html>'
READ = "def run(page, params):\n    goto(page, 'http://shop.test/book/sharp-objects')\n    return read_field(page, 'p.price')"


def pages(by_url):
    def fetch(url, timeout=15.0):
        html = by_url.get(url)
        return (html or "", url, 200 if html else 404)
    return fetch


def test_parameterized_url_replay_uses_recorded_dash_position_and_misses_cleanly(monkeypatch):
    final = "http://shop.test/book/sharp-objects"
    donor = {"title": "Sharp Objects"}
    monkeypatch.setattr(c, "fetch", pages({final: HTML}))
    entry, why = c.build(READ, final, "A12345", params=donor, wide=True)
    assert why == "ok" and entry["params"] == donor
    assert entry["url_slots"]["title"][0]["form"] == "dash"
    assert entry["navigation_params"] == ["title"]

    rendered, error = c.prepare_replay_entry(entry, {"title": "Dark Places"})
    assert error is None and rendered["url"] == "http://shop.test/book/dark-places"
    new_html = HTML.replace("A12345", "B23456")
    monkeypatch.setattr(c, "fetch", pages({"http://shop.test/book/dark-places": new_html}))
    result = c.replay(entry, {"title": "Dark Places"})
    assert result["answer"] == "B23456" and result["error"] is None
    monkeypatch.setattr(c, "fetch", pages({}))
    result = c.replay(entry, {"title": "Dark Places"})
    assert result["answer"] is None and result["error"]


def test_parameterized_replay_refuses_unrecorded_or_ambiguous_url_identity(monkeypatch):
    final = "http://shop.test/book/sharp-objects"
    monkeypatch.setattr(c, "fetch", pages({final: HTML}))
    entry, why = c.build(READ, final, "A12345", params={"title": "Sharp Objects"}, wide=True)
    assert why == "ok"
    broken = dict(entry, url_slots={"title": []})
    rendered, error = c.prepare_replay_entry(broken, {"title": "Dark Places"})
    assert rendered is None and "neither URL-bound nor extraction-context keyed" in error

    malformed = dict(entry, url_slots={"title": [{"component": "netloc", "start": 0, "end": 5, "form": "raw"}]})
    rendered, error = c.prepare_replay_entry(malformed, {"title": "Dark Places"})
    assert rendered is None and error
    result = c.replay(malformed, {"title": "Dark Places"})
    assert result["answer"] is None and "browser fallback" in result["error"]


def test_parameterized_replay_requires_all_expected_nonempty_slot_keys(monkeypatch):
    final = "http://shop.test/book/sharp-objects"
    monkeypatch.setattr(c, "fetch", pages({final: HTML}))
    entry, why = c.build(READ, final, "A12345", params={"title": "Sharp Objects"}, wide=True)
    assert why == "ok"
    for target in ({}, {"title": ""}, {"title": "   "}):
        rendered, error = c.prepare_replay_entry(entry, target)
        assert rendered is None and ("missing slot" in error or "empty" in error)


def test_invariant_final_url_replay_requires_context_keyed_by_target_slot(monkeypatch):
    html = ('<html><body><ul><li>0.28 (2017-08-01)</li>'
            '<li>0.29 (2018-01-01)</li></ul></body></html>')
    code = "def run(page, params):\n    goto(page, 'u')\n    return find_text(page, params['v'])"
    monkeypatch.setattr(c, "fetch", pages({"u": html}))
    entry, why = c.build(code, "u", "2017-08-01", params={"v": "0.28"}, wide=True)
    assert why == "ok" and entry["context_params"] == ["v"]
    assert c.replay(entry, {"v": "0.29"})["answer"] == "2018-01-01"
    assert c.replay(entry, {"v": "0.30"})["answer"] is None

    unkeyed = dict(entry, context_params=[])
    rendered, error = c.prepare_replay_entry(unkeyed, {"v": "0.29"})
    assert rendered is None and "neither URL-bound nor extraction-context keyed" in error

    multi = json.loads(json.dumps(entry))
    multi["params"] = {"v": "0.28", "column": "date"}
    rendered, error = c.prepare_replay_entry(multi, {"v": "0.29"})
    assert rendered is None and "missing slot(s): column" in error


def test_intermediate_search_hop_and_final_url_render_together(monkeypatch):
    base = "https://pkg.test/packages/"
    search = base + "?q=nginx"
    final = "https://pkg.test/details/nginx/"
    target_search = base + "?q=apache"
    target_final = "https://pkg.test/details/apache/"
    search_html = f'<html><body><a href="{final}">nginx</a></body></html>'
    target_search_html = f'<html><body><a href="{target_final}">apache</a></body></html>'
    details_html = '<html><body><main><h2>nginx 1.30.7-1</h2></main></body></html>'
    target_details_html = '<html><body><main><h2>apache 2.4.62</h2></main></body></html>'
    code = ("def run(page, params):\n    goto(page, 'https://pkg.test/packages/')\n"
            "    search_form(page, 'input#q', params['package'])\n"
            "    page.get_by_role('link', name=params['package'], exact=True).click()\n"
            "    return read_field(page, 'h2')")
    log = [["GET", base, True, False], ["GET", search, True, False], ["GET", final, True, False]]
    monkeypatch.setattr(c, "fetch", pages({search: search_html, final: details_html}))
    entry, why = c.build(code, final, "nginx 1.30.7-1", requests=log, params={"package": "nginx"}, wide=True)
    assert why == "ok" and entry["hops"] == [search]
    assert entry["hop_url_slots"][0]["package"][0]["component"] == "query"

    rendered, error = c.prepare_replay_entry(entry, {"package": "apache"})
    assert error is None
    assert rendered["hops"] == [target_search] and rendered["url"] == target_final
    monkeypatch.setattr(c, "fetch", pages({target_search: target_search_html, target_final: target_details_html}))
    result = c.replay(entry, {"package": "apache"})
    assert result["answer"] == "apache 2.4.62" and result["error"] is None

    broken = dict(entry, hop_url_slots=[{"package": []}])
    rendered, error = c.prepare_replay_entry(broken, {"package": "apache"})
    assert rendered is None and "no valid recorded complete URL component" in error


def test_direct_final_url_get_search_compiles_without_intermediate_hop(monkeypatch):
    final = "https://pkg.test/packages/?q=nginx"
    html = '<html><body><main><h2>nginx 1.30.7-1</h2></main></body></html>'
    code = ("def run(page, params):\n    page.fill('#q', params['package'])\n"
            "    page.press('#q', 'Enter')\n    return read_field(page, 'h2')")
    log = [["GET", final, True, False]]
    monkeypatch.setattr(c, "fetch", pages({final: html}))
    entry, why = c.build(code, final, "nginx 1.30.7-1", requests=log, params={"package": "nginx"}, wide=True)
    assert why == "ok" and not entry.get("hops")
    assert entry["url_slots"]["package"][0]["component"] == "query"
    assert c.replay(entry)["answer"] == "nginx 1.30.7-1"

    rendered, error = c.prepare_replay_entry(entry, {"package": "apache"})
    assert error is None and rendered["url"] == "https://pkg.test/packages/?q=apache"


def test_wide_rules_default_on_explicitly_opt_out_and_write_gates_remain(monkeypatch):
    final = "https://pkg.test/packages/?q=nginx"
    html = '<html><body><main><h2>version nginx 1.30.7-1 stable</h2></main></body></html>'
    monkeypatch.delenv("ATLAS_HTTP_WIDE", raising=False)
    monkeypatch.setattr(c, "fetch", pages({"u": html, final: html}))
    assert c.WIDE_ON() is True
    entry, why = c.build("def run(page, params):\n    goto(page, 'u')\n    return find_text(page, params['v'])",
                         "u", "nginx 1.30.7-1", params={"v": "nginx"})
    assert why == "ok" and entry.get("context")
    monkeypatch.setenv("ATLAS_HTTP_WIDE", "0")
    assert c.WIDE_ON() is False
    assert c.replay(entry)["answer"] is None
    monkeypatch.delenv("ATLAS_HTTP_WIDE", raising=False)

    code = ("def run(page, params):\n    page.fill('#q', params['package'])\n"
            "    page.press('#q', 'Enter')\n    return read_field(page, 'h2')")
    assert c.build(code, final, "nginx 1.30.7-1", requests=None, params={"package": "nginx"})[0] is None
    bad_cases = [
        code.replace("page.press('#q', 'Enter')", "page.keyboard.press('Enter')"),
        code.replace("page.press('#q', 'Enter')", "page.press('#q', 'Tab')"),
        "def run(page, params):\n    for v in params.values():\n        page.fill('#q', v)\n    return 1",
        "def run(page, params):\n    page.fill('#a', 'x')\n    page.fill('#b', 'y')\n    return 1",
    ]
    log = [["GET", final, True, False]]
    for bad in bad_cases:
        assert c.build(bad, final, "nginx 1.30.7-1", requests=log, params={"package": "nginx"})[0] is None
    post = log + [["POST", "https://pkg.test/save", False, True]]
    assert c.build(code, final, "nginx 1.30.7-1", requests=post, params={"package": "nginx"})[0] is None
