import json

import pytest

from atlas import scriptgen as sg
from atlas import store


PEOPLE = "https://people.test"
BOB_URL = f"{PEOPLE}/people/bob"
ALICE_URL = f"{PEOPLE}/people/alice"


def _shape_hit():
    return {
        "key": "shape1",
        "slots": {"person": "alice"},
        "fixed": {},
        "answer_sig": {"_final_url": ALICE_URL, "fix": {}, "_url_slot_map": {"person": {"path": [2]}}},
    }


def _person_res(person, year, *, extra_text="", final_url=None):
    return {
        "answer": year,
        "error": None,
        "final_url": final_url or f"{PEOPLE}/people/{person}",
        "final_title": f"{person.title()} profile",
        "final_text": f"{person.title()} profile\nBorn {year}\n{extra_text}",
        "full_text": f"{person.title()} profile\nBorn {year}\n{extra_text}",
        "final_links": [],
        "downloads": [],
        "evidence": [],
        "requests": [],
        "run_s": 0.01,
    }


def test_target_binding_uses_url_or_main_heading_not_sidebar_or_body():
    hit = _shape_hit()
    task_text = "When was bob born?"
    res = _person_res("alice", "1970", extra_text="Sidebar: bob\nbob is mentioned in the body")
    res["final_links"] = [["bob", BOB_URL]]
    why = sg.shape_target_refusal(task_text, res, hit, {"person": "bob"}, start_url=BOB_URL)
    assert why and "does not reflect current slot" in why

    res = _person_res("alice", "1970", final_url="https://people.test/people/other")
    res["final_title"] = ""
    res["final_text"] = "Team bob profile\nBorn 1970"
    assert sg.shape_target_refusal(task_text, res, hit, {"person": "bob"}, start_url=BOB_URL) is None


def test_target_binding_accepts_start_url_canonical_form_and_same_target_reuse():
    hit = _shape_hit()
    task_text = "When was bob born?"
    res = _person_res("alice", "1970", final_url=BOB_URL + "/")
    res["final_title"] = res["final_headings"] = ["Profile"]
    res["final_text"] = "Profile\nBorn 1970"
    assert sg.shape_target_refusal(task_text, res, hit, {"person": "bob"}, start_url=BOB_URL) is None

    same_target_task = "When was alice born?"
    assert sg.shape_target_refusal(same_target_task, _person_res("alice", "1970"), hit, {"person": "alice"}) is None


def _solver_world(monkeypatch, tmp_path):
    site = "people.test"
    monkeypatch.setenv("ATLAS_HTTP", "0")
    monkeypatch.setenv("ATLAS_SPEC", "0")
    monkeypatch.setattr(store, "DB", tmp_path / "store.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setattr(store, "SCRIPT_CACHE", tmp_path / "script-cache")
    monkeypatch.setattr(sg, "OUT", tmp_path / "generated")
    c = store.conn()
    c.execute("INSERT INTO active VALUES (?, 1, 'now', 'test')", (site,))
    c.commit()
    c.close()
    monkeypatch.setattr(store, "get", lambda s, v=None: {
        "site": s, "base_url": PEOPLE + "/", "version": 1, "templates": [], "pages": [], "links": [],
        "connectors": [], "site_actions": []})
    monkeypatch.setattr(sg, "map_context", lambda *a, **k: "people map")
    monkeypatch.setattr(sg.drift, "PATCH_ON", lambda: False)
    return site


def _save_alice_shape(tmp_path, site):
    script = tmp_path / "alice_shape.py"
    script.write_text("def run(page, params):\n    return '1970'\n", encoding="utf-8")
    sig = {"_final_url": ALICE_URL, "fix": {}}
    key = store.save_shape(site, "when was {person} born?", None, {"person": "alice"}, str(script), sig,
                           "When was alice born?")
    assert key
    return key


def _fake_llm(verifier_prompts):
    def call(model, system, user, **kw):
        if system == sg.VERIFIER:
            verifier_prompts.append(user)
            payload = {"verdict": "pass", "answer_span": "1980", "reason": "ok", "next": ""}
        elif system == sg.WRITER:
            payload = {"shape": "when was {person} born?", "params": {"person": "bob"},
                       "code": "def run(page, params):\n    person = params['person']\n    return '1980'"}
        else:
            raise AssertionError(f"unexpected model prompt: {system[:80]}")
        return {"json": payload, "text": json.dumps(payload), "usd": 0.0, "latency_s": 0.0}
    return call


def test_shape_reuse_wrong_person_falls_through_to_verified_fresh_write(monkeypatch, tmp_path):
    site = _solver_world(monkeypatch, tmp_path)
    _save_alice_shape(tmp_path, site)
    runs = []
    verifier_prompts = []

    def execute(path, **kw):
        runs.append((str(path), dict(kw.get("params") or {})))
        if len(runs) == 1:
            res = _person_res("alice", "1970", extra_text="Sidebar: bob")
            res["final_links"] = [["bob", BOB_URL]]
            return res
        return _person_res("bob", "1980")

    monkeypatch.setattr(sg, "execute", execute)
    monkeypatch.setattr(sg.llm, "call", _fake_llm(verifier_prompts))
    task = {"id": "bob-shape", "site": site, "start_url": BOB_URL, "task": "When was bob born?"}
    out = sg.solve_script(task, "model", reuse=True, legacy=False)

    assert len(runs) == 2
    assert runs[0][1] == {"person": "bob"}
    assert out["verified"] is True and out["answer"] == "1980"
    assert any("does not reflect current slot" in e for e in out["errors"])
    assert verifier_prompts
    assert "Task: When was bob born?\nStart URL: https://people.test/people/bob\n" in verifier_prompts[0]


def test_shape_reuse_same_target_still_runs_without_a_fresh_write(monkeypatch, tmp_path):
    site = _solver_world(monkeypatch, tmp_path)
    _save_alice_shape(tmp_path, site)
    runs = []
    verifier_prompts = []

    def execute(path, **kw):
        runs.append(dict(kw.get("params") or {}))
        return _person_res("alice", "1970")

    def call(model, system, user, **kw):
        assert system == sg.VERIFIER
        verifier_prompts.append(user)
        payload = {"verdict": "pass", "answer_span": "1970", "reason": "ok", "next": ""}
        return {"json": payload, "text": json.dumps(payload), "usd": 0.0, "latency_s": 0.0}

    monkeypatch.setattr(sg, "execute", execute)
    monkeypatch.setattr(sg.llm, "call", call)
    task = {"id": "alice-shape", "site": site, "start_url": ALICE_URL, "task": "When was alice born?"}
    out = sg.solve_script(task, "model", reuse=True, legacy=False)

    assert len(runs) == 1 and runs[0] == {"person": "alice"}
    assert out["verified"] is True and out["answer"] == "1970"
    assert out["reuse"] == "shape"


def test_patch_repair_rejects_a_wrong_person_run_before_verifying(monkeypatch, tmp_path):
    path = tmp_path / "shape.py"
    path.write_text("def run(page, params):\n    return params['person']\n", encoding="utf-8")
    entry = {**_shape_hit(), "path": str(path)}
    task = {"id": "bob-patch", "site": "people.test", "start_url": BOB_URL, "task": "When was bob born?"}
    errors = []

    def call(model, system, user, **kw):
        assert system == sg.PATCHER
        payload = {"edits": [{"op": "replace", "step": 1, "code": "return params['person']"}], "reason": "retarget"}
        return {"json": payload, "text": json.dumps(payload), "usd": 0.0, "latency_s": 0.0}

    monkeypatch.setattr(sg.llm, "call", call)
    monkeypatch.setattr(sg, "write_file", lambda *a: tmp_path / "patched.py")
    monkeypatch.setattr(sg, "reuse_check", lambda *a, **k: None)
    monkeypatch.setattr(sg, "_verify", lambda *a, **k: pytest.fail("wrong target reached the verifier"))

    got = sg.patch_repair(task, "people.test", None, entry, {"person": "bob"}, {}, "drift", "model", None,
                          lambda r, phase: None, run_fn=lambda p, pa: _person_res("alice", "1970"), errors=errors)
    assert got is None
    assert any("does not reflect current slot" in e for e in errors)


def test_patch_repair_accepts_the_requested_target(monkeypatch, tmp_path):
    path = tmp_path / "shape.py"
    path.write_text("def run(page, params):\n    return params['person']\n", encoding="utf-8")
    entry = {**_shape_hit(), "path": str(path)}
    task = {"id": "bob-patch", "site": "people.test", "start_url": BOB_URL, "task": "When was bob born?"}

    def call(model, system, user, **kw):
        payload = {"edits": [{"op": "replace", "step": 1, "code": "return '1980'"}], "reason": "retarget"}
        return {"json": payload, "text": json.dumps(payload), "usd": 0.0, "latency_s": 0.0}

    monkeypatch.setattr(sg.llm, "call", call)
    monkeypatch.setattr(sg, "write_file", lambda *a: tmp_path / "patched.py")
    monkeypatch.setattr(sg, "reuse_check", lambda *a, **k: None)
    monkeypatch.setattr(sg, "_verify", lambda *a, **k: {"verdict": "pass", "answer_span": "1980"})
    monkeypatch.setattr(sg, "verified_sig_check", lambda *a, **k: None)
    monkeypatch.setattr(sg.store, "update_shape_script", lambda *a, **k: True)

    got = sg.patch_repair(task, "people.test", None, entry, {"person": "bob"}, {}, "drift", "model", None,
                          lambda r, phase: None, run_fn=lambda p, pa: _person_res("bob", "1980"), errors=[])
    assert got is not None and got[1]["answer"] == "1980"


def test_compiled_http_replay_rejects_wrong_person_and_accepts_requested_target(monkeypatch):
    ix = {**_shape_hit(), "params": {"person": "bob"}}
    task = {"task": "When was bob born?", "start_url": BOB_URL}
    monkeypatch.setattr(store, "compiled_for", lambda *a, **k: {"uses": 1})
    monkeypatch.setattr(sg.compiled, "CANARY_EVERY", 999)
    monkeypatch.setattr(sg, "reuse_check", lambda *a, **k: None)
    monkeypatch.setattr(store, "compiled_used", lambda *a, **k: True)

    monkeypatch.setattr(sg.compiled, "replay", lambda cx: _person_res("alice", "1970"))
    out = {"errors": []}
    assert sg._http_replay(task, "people.test", None, ix, out, lambda *a: None) is None
    assert any("does not reflect current slot" in e for e in out["errors"])

    monkeypatch.setattr(sg.compiled, "replay", lambda cx: _person_res("bob", "1980"))
    out = {"errors": []}
    got = sg._http_replay(task, "people.test", None, ix, out, lambda *a: None)
    assert got is not None and got["answer"] == "1980"


def test_shared_directory_url_is_not_target_identity_and_a_dict_answer_cannot_echo_it():
    hit = _shape_hit()
    task_text = "When was alice born?"
    res = _person_res("alice", "1970", final_url=f"{PEOPLE}/people")
    res["final_title"] = "People directory"
    res["final_text"] = "People directory\nAlice appears in a row and was born 1970"
    assert sg.shape_target_refusal(task_text, res, hit, {"person": "alice"})

    # A script can echo params['person'] next to another entity's value: a dict answer is never identity.
    dict_res = dict(res, answer={"person": "alice", "born": "1970"})
    assert sg.shape_target_refusal(task_text, dict_res, hit, {"person": "alice"})


def _directory_res(headings, primary=None):
    res = _person_res("bob", "1950", final_url=f"{PEOPLE}/people")
    res["final_title"] = "People directory"
    res["final_headings"] = headings
    res["final_text"] = "\n".join(headings) + "\nBob born 1950\nAlice born 1970"
    if primary is not None:
        res["final_primary_heading"] = primary
    return res


def test_sibling_headings_never_establish_target_identity():
    hit = _shape_hit()
    task_text = "When was alice born?"
    # Bob and Alice are separate card headings on one shared directory page: Bob's year is not Alice's.
    for res in (_directory_res(["People directory", "Bob", "Alice"], primary="People directory"),
                _directory_res(["Bob", "Alice"], primary=""),
                _directory_res(["Bob", "Alice"]),
                _directory_res(["Alice", "Bob"])):
        why = sg.shape_target_refusal(task_text, res, hit, {"person": "alice"})
        assert why and "does not reflect current slot" in why
    # The single primary heading is identity.
    res = _directory_res(["Alice"], primary="Alice")
    assert sg.shape_target_refusal(task_text, res, hit, {"person": "alice"}) is None


def test_primary_heading_reader_rule():
    from atlas import compiled
    assert compiled.primary_heading(compiled.parse("<h1>Alice</h1><h2>Bob</h2><h2>Carol</h2>")) == "Alice"
    assert compiled.primary_heading(compiled.parse("<h2>Bob</h2><h2>Alice</h2>")) == ""
    assert compiled.primary_heading(compiled.parse("<h1>Bob</h1><h1>Alice</h1>")) == ""
    assert compiled.primary_heading(compiled.parse("<h2>Alice</h2><h3>Born</h3>")) == "Alice"


def test_shared_directory_exact_replay_never_returns_a_sibling_cards_value_zero_call(monkeypatch, tmp_path):
    site = _solver_world(monkeypatch, tmp_path)
    key = _save_alice_shape(tmp_path, site)
    _index_alice_exact(site, key)
    monkeypatch.setattr(sg, "execute", lambda *a, **k: _directory_res(["Bob", "Alice"], primary=""))

    def call(model, system, user, **kw):
        if system == sg.VERIFIER:
            payload = {"verdict": "fail", "answer_span": "", "reason": "not alice", "next": ""}
        else:
            payload = {"shape": "when was {person} born?", "params": {"person": "alice"},
                       "code": "def run(page, params):\n    return None"}
        return {"json": payload, "text": json.dumps(payload), "usd": 0.0, "latency_s": 0.0}

    monkeypatch.setattr(sg.llm, "call", call)
    task = {"id": "alice-dir", "site": site, "start_url": f"{PEOPLE}/people", "task": "When was alice born?"}
    out = sg.solve_script(task, "model", reuse=True, legacy=False)
    assert not (out.get("verified") and out.get("answer") == "1950")
    assert out.get("reuse") != "exact"
    assert any("exact replay refused" in e for e in out["errors"])


SHOP = "https://shop.test"


def _price_hit():
    return {"key": "price1", "slots": {"price": "£20"}, "fixed": {},
            "answer_sig": {"_final_url": f"{SHOP}/books?max=20", "fix": {},
                           "_url_slot_map": {"price": {"query": ["max"]}}}}


def _price_res(url, title="Books"):
    return {"answer": "7", "error": None, "final_url": url, "final_title": title, "final_primary_heading": title,
            "final_text": f"{title}\n7 books", "final_links": [], "requests": []}


def test_numeric_slot_binds_only_to_the_mapped_url_parameter():
    task_text = "How many books cost under £50?"
    params = {"price": "£50"}
    # page_size=50 is not the parameter the shape maps the price slot to
    why = sg.shape_target_refusal(task_text, _price_res(f"{SHOP}/books?max=20&page_size=50"), _price_hit(), params)
    assert why and "does not reflect current slot" in why
    # £50.99 in the title is a different number, and a numeric mismatch is final (no text fallback)
    why = sg.shape_target_refusal(task_text, _price_res(f"{SHOP}/books?max=20", "Books £50.99"), _price_hit(),
                                  params)
    assert why and "does not reflect current slot" in why
    # a bare 50 in the title is not the £50 slot either
    assert sg.shape_target_refusal(task_text, _price_res(f"{SHOP}/books?max=20", "Top 50 books"), _price_hit(),
                                   params)
    # the mapped `max` parameter legitimately carries the unitless value
    assert sg.shape_target_refusal(task_text, _price_res(f"{SHOP}/books?max=50&page_size=50"), _price_hit(),
                                   params) is None
    # an explicit compatible currency in the title is still identity
    assert sg.shape_target_refusal(task_text, _price_res(f"{SHOP}/books", "Books under £50"), _price_hit(),
                                   params) is None


def test_url_slot_binding_is_case_preserving_when_the_donor_was():
    hit = {"key": "sku", "slots": {"sku": "AB"}, "fixed": {}, "answer_sig": {"_final_url": f"{SHOP}/sku/AB", "_url_slot_map": {"sku": {"path": [2]}}}}
    res = _price_res(f"{SHOP}/sku/cd", title="")
    assert sg.shape_target_refusal("Price of sku CD?", res, hit, {"sku": "CD"})
    res["final_url"] = f"{SHOP}/sku/CD"
    assert sg.shape_target_refusal("Price of sku CD?", res, hit, {"sku": "CD"}) is None


def _index_alice_exact(site, key):
    sig = {"_final_url": ALICE_URL, "fix": {}}
    store.index_task(site, "When was alice born?", key, {"person": "alice"}, sig)


def test_same_target_exact_replay_with_identity_stays_zero_call(monkeypatch, tmp_path):
    site = _solver_world(monkeypatch, tmp_path)
    key = _save_alice_shape(tmp_path, site)
    _index_alice_exact(site, key)
    monkeypatch.setattr(sg, "execute", lambda *a, **k: _person_res("alice", "1970"))

    def no_model(*a, **k):
        pytest.fail("same-target exact replay should not call the model")

    monkeypatch.setattr(sg.llm, "call", no_model)
    task = {"id": "alice-exact", "site": site, "start_url": ALICE_URL, "task": "When was alice born?"}
    out = sg.solve_script(task, "model", reuse=True, legacy=False)
    assert out["verified"] is True and out["reuse"] == "exact" and out["llm_calls"] == 0


def test_wrong_person_exact_replay_falls_through_to_verifier_checked_reuse(monkeypatch, tmp_path):
    site = _solver_world(monkeypatch, tmp_path)
    key = _save_alice_shape(tmp_path, site)
    _index_alice_exact(site, key)
    runs = []

    def execute(path, **kw):
        runs.append(dict(kw.get("params") or {}))
        return _person_res("bob", "1980") if len(runs) == 1 else _person_res("alice", "1970")

    verifier_calls = []

    def call(model, system, user, **kw):
        assert system == sg.VERIFIER
        verifier_calls.append(user)
        payload = {"verdict": "pass", "answer_span": "1970", "reason": "ok", "next": ""}
        return {"json": payload, "text": json.dumps(payload), "usd": 0.0, "latency_s": 0.0}

    monkeypatch.setattr(sg, "execute", execute)
    monkeypatch.setattr(sg.llm, "call", call)
    task = {"id": "alice-exact", "site": site, "start_url": f"{PEOPLE}/people", "task": "When was alice born?"}
    out = sg.solve_script(task, "model", reuse=True, legacy=False)

    assert len(runs) == 2
    assert out["reuse"] == "shape" and out["verified"] is True and out["answer"] == "1970"
    assert len(verifier_calls) == 1 and out["llm_calls"] == 1
    assert any("exact replay refused" in e and "does not reflect current slot" in e for e in out["errors"])


HOCKEY = "https://people.test/forms/"
TORONTO = "Toronto Maple Leafs"
CHICAGO = "Chicago Blackhawks"


def _team_url(team):
    from urllib.parse import quote_plus
    return f"{HOCKEY}?q={quote_plus(team)}&per_page=100"


def _team_res(team, page=1):
    return {"answer": [{"name": team, "wins": "10"}], "error": None,
            "final_url": _team_url(team) + (f"&page={page}" if page else ""),
            "final_title": f"{team} results", "final_primary_heading": f"{team} results",
            "final_text": f"{team} results\n{team} 10", "full_text": f"{team} results\n{team} 10",
            "final_links": [], "requests": [], "evidence": [], "downloads": [], "run_s": 0.01}


def _save_team_shape(tmp_path, site):
    script = tmp_path / "team_shape.py"
    script.write_text("def run(page, params):\n    return [{'name': params['team'], 'wins': '10'}]\n",
                      encoding="utf-8")
    sig = {"_final_url": _team_url(TORONTO), "fix": {}, "records": True,
           "fields": ["name", "wins"], "count": 1,
           "_url_slot_map": {"team": {"query": ["q"]}}}
    key = store.save_shape(site, "list results for {team}", None, {"team": TORONTO}, str(script), sig,
                           f"List results for {TORONTO}", {"per_page": "100"})
    assert key
    return key


def _forced_team_task(site):
    schema = {"type": "array",
              "items": {"type": "object", "required": ["name", "wins"],
                        "properties": {"name": {"type": "string"}, "wins": {"type": "string"}},
                        "additionalProperties": False}}
    return {"id": "forced-team", "site": site, "start_url": _team_url(CHICAGO),
            "task": f"List results for {TORONTO}", "task_kind": "extract_records", "output_schema": schema,
            "forced_params": {"team": CHICAGO, "per_page": "100"}}


def _verifier_only(monkeypatch, verifier_calls):
    def call(model, system, user, **kw):
        if system != sg.VERIFIER:
            pytest.fail("forced shape reuse should not write or match with the model")
        verifier_calls.append(user)
        payload = {"verdict": "pass", "answer_span": "", "reason": "ok", "next": ""}
        return {"json": payload, "text": json.dumps(payload), "usd": 0.0, "latency_s": 0.0}
    monkeypatch.setattr(sg.llm, "call", call)


def test_forced_team_params_never_accept_donor_rows_or_params(monkeypatch, tmp_path):
    site = _solver_world(monkeypatch, tmp_path)
    key = _save_team_shape(tmp_path, site)
    store.index_task(site, f"List results for {TORONTO}", key, {"team": TORONTO},
                     {"_final_url": _team_url(TORONTO), "fix": {}})
    runs, verifier_calls = [], []

    def execute(path, **kw):
        runs.append(dict(kw.get("params") or {}))
        return _team_res(TORONTO)

    monkeypatch.setattr(sg, "execute", execute)
    _verifier_only(monkeypatch, verifier_calls)
    out = sg.solve_script(_forced_team_task(site), "model", reuse=True, legacy=False, shape_id=key)

    assert runs == [{"team": CHICAGO, "per_page": "100"}]
    assert out["verified"] is False and out["answer"] is None
    assert verifier_calls == []
    assert any("forced param not reflected" in e for e in out["errors"])
    assert store.indexed_task(site, f"List results for {TORONTO}")["params"] == {"team": TORONTO}


def test_correct_forced_team_substitution_is_used_and_verified(monkeypatch, tmp_path):
    site = _solver_world(monkeypatch, tmp_path)
    key = _save_team_shape(tmp_path, site)
    runs, verifier_calls = [], []

    def execute(path, **kw):
        runs.append(dict(kw.get("params") or {}))
        return _team_res(CHICAGO)

    monkeypatch.setattr(sg, "execute", execute)
    _verifier_only(monkeypatch, verifier_calls)
    out = sg.solve_script(_forced_team_task(site), "model", reuse=True, legacy=False, shape_id=key)

    assert runs == [{"team": CHICAGO, "per_page": "100"}]
    assert out["verified"] is True and out["reuse"] == "shape"
    assert out["params"] == {"team": CHICAGO, "per_page": "100"}
    assert verifier_calls


def test_forced_page_number_must_occupy_the_mapped_url_parameter(monkeypatch, tmp_path):
    site = _solver_world(monkeypatch, tmp_path)
    script = tmp_path / "page_shape.py"
    script.write_text("def run(page, params):\n    return [{'title': 'row'}]\n", encoding="utf-8")
    donor_url = f"{PEOPLE}/catalogue/page/2"
    sig = {"_final_url": donor_url, "fix": {}, "records": True, "fields": ["title"], "count": 1,
           "_url_slot_map": {"page_number": {"path": [3]}}}
    key = store.save_shape(site, "list catalogue page {page_number}", None, {"page_number": "2"}, str(script), sig,
                           "List catalogue page 2")
    assert key
    res = {"answer": [{"title": "page two row"}], "error": None, "final_url": donor_url,
           "final_title": "Catalogue page 2", "final_primary_heading": "Catalogue page 2",
           "final_text": "Catalogue page 2\npage two row", "full_text": "Catalogue page 2\npage two row",
           "final_links": [], "requests": [], "evidence": [], "downloads": [], "run_s": 0.01}
    runs = []

    def execute(path, **kw):
        runs.append(dict(kw.get("params") or {}))
        return dict(res)

    monkeypatch.setattr(sg, "execute", execute)
    monkeypatch.setattr(sg.llm, "call", lambda *a, **k: pytest.fail("wrong page reached the verifier/writer"))
    task = {"id": "forced-page", "site": site, "start_url": f"{PEOPLE}/catalogue/page/3",
            "task": "List catalogue page 2", "forced_params": {"page_number": "3"}}
    out = sg.solve_script(task, "model", reuse=True, legacy=False, shape_id=key)

    assert runs == [{"page_number": "3"}]
    assert out["verified"] is False and out["answer"] is None
    assert any("forced param not reflected" in e and "mapped parameter" in e for e in out["errors"])
    assert store.indexed_task(site, "List catalogue page 2") is None
