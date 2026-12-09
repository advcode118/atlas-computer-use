"""Offline checks for the model-written script path: static guard, grounding checks, verified-script cache."""
import json
import tempfile
from pathlib import Path

import pytest

from atlas import contract, store
from atlas import scriptgen as sg
from atlas.llm import parse_json
from atlas.scriptgen import GuardError, grounding, guard


@pytest.mark.parametrize("code", [
    "import os\ndef run(page):\n    return 1",
    "def run(page):\n    return open('x').read()",
    "def run(page):\n    return page.__class__",
    "def run(page):\n    p = page.context.new_page()\n    return 1",
    "def helper(page):\n    return 1",
    "def run(page:\n",
])
def test_guard_rejects(code):
    with pytest.raises(GuardError):
        guard(code)


def test_parse_json_accepts_an_escaped_apostrophe():
    # The verifier said pass and escaped the apostrophe. Strict JSON rejects that, so the task was failed.
    raw = '{"verdict": "pass", "answer_span": "it\\\'s 3 bytes", "reason": "shown on the page", "next": ""}'
    assert parse_json(raw)["verdict"] == "pass"
    fenced = '```json\n{"verdict": "fail", "answer_span": "", "reason": "wrong page", "next": "open the manual"}\n```'
    assert parse_json(fenced)["verdict"] == "fail"


def test_guard_accepts_plain_playwright():
    guard("import re\ndef run(page):\n    goto(page, 'https://x.org/')\n"
          "    page.get_by_role('link', name='Docs', exact=True).click()\n    return page_title(page)")


def test_guard_rejects_iterating_or_indexing_read_pre_lines_result():
    for code in (
        "def run(page):\n    for line in read_pre_lines(page, 0):\n        pass\n    return 1",
        "def run(page):\n    return read_pre_lines(page, 0)[0]",
        "def run(page):\n    return [line for line in read_pre_lines(page, 0)]",
    ):
        with pytest.raises(GuardError, match='block\\["lines"\\]'):
            guard(code)
    guard("def run(page):\n    block = read_pre_lines(page, 0)\n    return [line for line in block['lines']]")


def _res(**k):
    base = {"answer": "1.8m", "error": None, "final_url": "https://www.eso.org/public/vlt/", "final_text": "four movable 1.8m diameter ATs"}
    return {**base, **k}


def test_grounding_passes_verbatim_answer_on_site():
    assert grounding(_res(), "www.eso.org") is None


@pytest.mark.parametrize("res,needle", [
    (_res(answer="1.8 metres"), "not verbatim"),
    (_res(answer=""), "empty"),
    (_res(error="RuntimeError: x"), "script error"),
    (_res(final_url="https://evil.example.com/"), "off-site"),
])
def test_grounding_rejects(res, needle):
    assert needle in grounding(res, "www.eso.org")


def test_grounding_rejects_subdomain_of_same_registrable_site():
    assert "off-site" in grounding(_res(final_url="https://spec.commonmark.org/0.30/", answer="x", final_text="x"),
                                 "commonmark.org")
    assert grounding(_res(final_url="https://www.commonmark.org/0.30/", answer="x", final_text="x"),
                     "commonmark.org") is None


def test_verified_script_cache_is_tied_to_active_version(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "t.db")
    monkeypatch.setattr(store, "SCRIPT_CACHE", tmp_path / "cache")
    c = store.conn()
    c.execute("INSERT INTO active VALUES ('s.org', 3, 'now', 'test')")
    c.commit()
    script = tmp_path / "x.py"
    script.write_text("def run(page):\n    return 'x'\n", encoding="utf-8")
    store.save_verified_script("s.org", "Open  the Docs", str(script))
    assert store.verified_script("s.org", " Open  the Docs ") is not None  # only outer whitespace is stripped
    assert store.verified_script("s.org", "open the docs") is None  # case / inner spaces are not an exact hit
    c.execute("UPDATE active SET version=4 WHERE site='s.org'")  # re-map / heal -> old scripts are not reused
    c.commit()
    assert store.verified_script("s.org", "Open  the Docs") is None


@pytest.mark.parametrize("code", [
    "def run(page):\n    page.fill('input#password', 'x')\n    return 1",
    "def run(page):\n    page.locator('input[type=password]').fill(v)\n    return 1",
    "def run(page):\n    page.get_by_label('Password').fill(pwd)\n    return 1",
    "def run(page):\n    page.click('#password')\n    page.keyboard.type(p)\n    return 1",
])
def test_guard_rejects_scripts_that_sign_in(code):
    with pytest.raises(GuardError, match="credentials|keyboard"):
        guard(code)


def test_guard_allows_detecting_a_sign_in_form():
    guard("def run(page):\n    if page.locator('input[type=password]').count():\n"
          "        raise RuntimeError('SIGN_IN_REQUIRED: password form shown')\n    return page_title(page)")


def test_guard_allows_a_password_the_user_gave_in_the_task():
    task = "Register with user name alexexample and password Demo1234, then report the confirmation."
    guard("def run(page):\n    page.fill('input[name=password]', 'Demo1234')\n    return 1", task)
    with pytest.raises(GuardError):  # same field, value not from the task
        guard("def run(page):\n    page.fill('input[name=password]', 'hunter2')\n    return 1", task)


def test_grounding_reads_past_the_8000_char_read_on_long_pages():
    from atlas.scriptgen import answer_window, grounding, observe_text
    res = {"answer": "HaskellLexer", "final_url": "https://pygments.org/languages/", "final_title": "Languages",
           "final_text": "Languages\n" + "x " * 4000, "full_text": "y " * 6000 + "Haskell HaskellLexer haskell, hs"}
    assert grounding(res, "pygments.org") is None
    assert "Haskell HaskellLexer haskell" in answer_window(res, 6000)
    assert "around the returned answer" in observe_text(res)
    assert grounding({**res, "full_text": None}, "pygments.org").endswith("is not verbatim on the final page")
    assert grounding({**res, "answer": "RustLexer"}, "pygments.org").endswith("is not verbatim on the final page")


def test_answer_window_empty_when_answer_already_in_the_read():
    from atlas.scriptgen import answer_window
    res = {"answer": "3.8", "final_text": "Added in version 3.8", "full_text": "Added in version 3.8 " + "z " * 9000}
    assert answer_window(res, 6000) == ""


def test_hardcoded_values_flags_new_slot_literals_only():
    from atlas.scriptgen import hardcoded_values
    old = "page.get_by_role('link', name=params['name']).click()"
    new = "page.get_by_role('link', name='fugitive').click()"
    assert hardcoded_values(old, new, {"name": "fugitive"}) == ["fugitive"]
    assert hardcoded_values(old, old + "\n# ok", {"name": "fugitive"}) == []
    assert hardcoded_values("x = 'fugitive'", "x = 'fugitive'", {"name": "fugitive"}) == []
    assert hardcoded_values(old, new.replace("fugitive", "ab"), {"name": "ab"}) == []


def test_goto_retries_once_after_an_interrupted_navigation():
    from atlas import rt

    class P:
        url = "https://example.org/search?q=x"
        calls = 0

        def goto(self, url, **kw):
            P.calls += 1
            if P.calls == 1:
                raise RuntimeError('Page.goto: Navigation to "x" is interrupted by another navigation to "y"')

        def wait_for_load_state(self, *a, **kw):
            pass

    rt.goto(P(), "https://example.org/pkg")
    assert P.calls == 2

    class Q(P):
        def goto(self, url, **kw):
            raise RuntimeError("net::ERR_NAME_NOT_RESOLVED")

    import pytest
    with pytest.raises(RuntimeError):
        rt.goto(Q(), "https://example.org/pkg")


def _patch_env(monkeypatch, tmp_path):
    from atlas import scriptgen as sg
    from atlas import store
    src = tmp_path / "s.py"
    src.write_text("def run(page, params):\n    goto(page, 'https://dlang.org/spec/contracts.html')\n    return 'x'\n")
    calls = []
    monkeypatch.setattr(sg, "_code_of", lambda p: src.read_text())
    monkeypatch.setattr(sg.drift, "numbered_steps", lambda code: "1. goto")
    monkeypatch.setattr(sg.drift, "apply_patch", lambda code, edits: code.replace("contracts", "template-mixin"))
    monkeypatch.setattr(sg.llm, "call", lambda *a, **k: {"json": {"edits": [{"op": "replace"}]}, "usd": 0, "latency_s": 0})
    monkeypatch.setattr(sg, "guard", lambda code, task: None)
    monkeypatch.setattr(sg, "off_site_urls", lambda code, site: [])
    monkeypatch.setattr(sg, "write_file", lambda site, task, code, tag: str(tmp_path / "p.py"))
    monkeypatch.setattr(sg, "reuse_check", lambda *a, **k: None)
    monkeypatch.setattr(sg, "_verify", lambda *a, **k: {"verdict": "pass", "answer_span": ""})
    monkeypatch.setattr(store, "update_shape_script", lambda *a: calls.append(a))
    def run_fn(p, pa):
        return {"answer": "Template Mixins", "final_url": "https://dlang.org/spec/template-mixin.html",
                "final_text": "Template Mixins"}
    entry = {"path": str(src), "key": "k1", "fixed": {}}
    task = {"task": "On dlang.org open the chapter on template mixins", "id": "t"}
    return sg, calls, run_fn, entry, task


def test_patch_for_another_task_does_not_replace_the_shared_script(monkeypatch, tmp_path):
    sg, calls, run_fn, entry, task = _patch_env(monkeypatch, tmp_path)
    errs = []
    got = sg.patch_repair(task, "dlang.org", None, entry, {}, {}, "verifier: wrong page", "m", None,
                          lambda r, ph: None, run_fn=run_fn, errors=errs, shared=False)
    assert got is not None and got[1]["answer"] == "Template Mixins"
    assert calls == [] and "shared script not updated" in errs[-1]


def test_patch_on_own_exact_repeat_heals_the_shared_script(monkeypatch, tmp_path):
    sg, calls, run_fn, entry, task = _patch_env(monkeypatch, tmp_path)
    got = sg.patch_repair(task, "dlang.org", None, entry, {}, {}, "drift", "m", None,
                          lambda r, ph: None, run_fn=run_fn, errors=[])
    assert got is not None and len(calls) == 1


def test_answer_window_reads_final_text_past_the_prompt_limit():
    from atlas import scriptgen as sg
    res = {"answer": "6.1.0", "final_text": "Install guide " * 1000 + "tensorflow-2.15.0 Clang 16 Bazel 6.1.0 row"}
    w = sg.answer_window(res, 6000)
    assert "Bazel 6.1.0" in w and "around the returned answer" in w
    assert sg.answer_window({"answer": "Install", "final_text": res["final_text"]}, 6000) == ""  # already shown
    assert sg.answer_window({"answer": "absent", "final_text": res["final_text"]}, 6000) == ""


def test_verifier_drops_a_quoted_label_from_the_value():
    from atlas import scriptgen as sg
    for prompt in (sg.VERIFIER, sg.VERIFIER_BATCH):
        assert "is not part of the value" in prompt


def test_writer_does_not_end_on_a_search_result_url():
    from atlas import scriptgen as sg
    assert "A search-result URL is not that page" in sg.WRITER


def test_approved_commit_post_verify_schema_failure_is_single_shot(monkeypatch):
    writes, posts = [], []

    def fake_llm(model, system, user, **kw):
        if system == sg.WRITER:
            writes.append(user)
            payload = {"shape": "place order", "params": {},
                       "code": "def run(page, params):\n    return {}"}
        else:
            payload = {"verdict": "pass", "reason": "confirmation shown",
                       "answer_fields": {"receipt_id": "pending"}}
        return {"json": payload, "text": json.dumps(payload), "usd": 0.0, "latency_s": 0.0}

    def fake_execute(path, **kw):
        posts.append(("POST", "https://shop.test/order"))
        return {"answer": {"receipt_id": "pending"}, "error": None, "final_url": "https://shop.test/order",
                "final_text": "receipt pending", "full_text": "receipt pending", "final_title": "Order",
                "final_links": [], "requests": [["POST", "https://shop.test/order", False, False]],
                "evidence": [], "downloads": [], "run_s": 0.01}

    monkeypatch.setattr(sg, "OUT", Path(tempfile.mkdtemp()))
    monkeypatch.setattr(sg.llm, "call", fake_llm)
    monkeypatch.setattr(sg, "execute", fake_execute)
    monkeypatch.setattr(sg.store, "get", lambda site: {"site": site, "base_url": "https://shop.test/", "version": 1,
                                                       "templates": [], "pages": [], "links": [], "connectors": [],
                                                       "site_actions": []})
    monkeypatch.setattr(sg, "map_context", lambda *a, **k: "map")
    task = {"task": "Place the approved order and return its receipt id", "site": "shop.test",
            "start_url": "https://shop.test/", "id": "order", "task_kind": "mutate",
            "effect_class": "external_commit", "approved_commit": True, "allow_mutation_retry": True,
            "output_schema": {"properties": {"receipt_id": {"type": "integer"}}}}
    out = sg.solve_script(task, "model", max_writes=3, reuse=False)
    assert len(posts) == len(writes) == 1
    assert out["verified"] is False
    assert any("schema type integer" in e for e in out["errors"])
    assert any("mutating step already executed" in e for e in out["errors"])
    receipt = contract.receipt_from_solve(task, out)
    assert not receipt.ok and receipt.verified is False
    assert any("schema type integer" in e for e in receipt.errors)


def test_zero_call_exact_replay_does_not_rewrite_a_newer_binding(monkeypatch, tmp_path):
    """The exact replay already started from a valid binding. If the task is corrected to item B while
    that replay is in flight, accepting the old replay must not index it back to item A."""
    import json

    from atlas import scriptgen as sg

    monkeypatch.setattr(store, "DB", tmp_path / "t.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setattr(store, "SCRIPT_CACHE", tmp_path / "cache")
    monkeypatch.setenv("ATLAS_HTTP", "0")
    site = "s.org"
    c = store.conn()
    c.execute("INSERT INTO active VALUES (?, 1, 'now', 'test')", (site,))
    c.commit()
    c.close()
    monkeypatch.setattr(store, "get", lambda s, v=None: {"site": s, "base_url": "https://s.org/", "version": 1})

    task_text = "Price of the item?"
    script = tmp_path / "shape.py"
    script.write_text("def run(page, params):\n    return params['item']\n", encoding="utf-8")
    donor_sig = {"_final_url": "https://s.org/item/A",
                 "_url_slot_map": {"item": {"path": [2]}}}  # verified save records the final URL and slot mapping
    key = store.save_shape(site, "price of {item}", "book", {"item": "A"}, str(script), donor_sig, task_text)
    store.index_task(site, task_text, key, {"item": "A"}, donor_sig)

    def execute(path, **kwargs):
        store.index_task(site, task_text, key, {"item": "B"}, {})  # a newer verified correction lands mid-replay
        return {"answer": "£1", "final_url": "https://s.org/item/A", "final_text": "£1", "error": None, "requests": []}

    monkeypatch.setattr(sg, "execute", execute)
    monkeypatch.setattr(sg, "reuse_check", lambda *args, **kwargs: None)
    task = {"id": "t", "site": site, "start_url": "https://s.org/", "task": task_text}
    got = sg.solve_script(task, "fake", reuse=True, legacy=False)
    assert got["verified"] and got["reuse"] == "exact" and got["llm_calls"] == 0
    row = store.conn().execute("SELECT params_json FROM task_index WHERE site=? AND task_key=?",
                               (site, store._task_key(task_text))).fetchone()
    assert json.loads(row[0]) == {"item": "B"}


def test_http_replay_never_uses_a_compile_from_a_newer_binding(monkeypatch, tmp_path):
    """A stale exact-replay binding must not pick up the compiled row installed after a signature correction."""
    from atlas import scriptgen as sg

    monkeypatch.setattr(store, "DB", tmp_path / "t.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setattr(store, "SCRIPT_CACHE", tmp_path / "cache")
    c = store.conn()
    c.execute("INSERT INTO active VALUES ('s.org', 1, 'now', 'test')")
    c.commit()
    c.close()
    task_text = "What colour is the swatch?"
    script = tmp_path / "shape.py"
    script.write_text("def run(page, params):\n    return params['name']\n", encoding="utf-8")
    old_sig = {"kind": "text", "fix": {"trim": ["Color ", ""], "verify_always": False}}
    new_sig = {"kind": "text", "fix": {"wrap": None, "verify_always": False}}
    key = store.save_shape("s.org", "colour of {name}", "swatch", {"name": "blue"}, str(script), old_sig, task_text)
    store.index_task("s.org", task_text, key, {"name": "blue"}, old_sig)
    ix_old = store.indexed_task("s.org", task_text)
    assert store.save_compiled("s.org", task_text, {"url": "https://s.org/old"},
                               expected_binding=sg.compile_binding(ix_old)) is True

    monkeypatch.setattr(sg.compiled, "replay", lambda cx: {
        "answer": "Blue", "error": None, "final_url": "https://s.org/blue", "final_text": "Blue"})
    monkeypatch.setattr(sg, "reuse_check", lambda *a, **k: None)
    out = {"errors": []}
    assert sg._http_replay({"task": task_text}, "s.org", None, ix_old, out, lambda *a: None)["answer"] == "Blue"

    assert store.index_task("s.org", task_text, key, {"name": "blue"}, new_sig) is True
    assert store.save_compiled("s.org", task_text, {"url": "https://s.org/new"}) is True

    def replay(cx):
        pytest.fail(f"stale binding mixed into compiled row {cx}")

    monkeypatch.setattr(sg.compiled, "replay", replay)
    out = {"errors": []}
    assert sg._http_replay({"task": task_text}, "s.org", None, ix_old, out, lambda *a: None) is None
    assert out["errors"] == []


def _http_exact_world(monkeypatch, tmp_path, uses):
    from atlas import scriptgen as sg

    script = tmp_path / "exact.py"
    script.write_text("def run(page, params):\n    return 'x'\n", encoding="utf-8")
    ix = {"key": "k", "shape": "exact shape", "params": {}, "path": str(script), "fixed": {},
          "answer_sig": {"kind": "text"}, "task_answer_sig": {"kind": "text"},
          "shape_code_sha": "sha", "shape_map_version": 1, "task_map_version": 1}
    expected = sg.exact_binding_sha(ix)
    seen = {}

    def compiled_for(site, text, expected_binding_sha=None):
        seen["lookup"] = expected_binding_sha
        return {"uses": uses}

    def compiled_used(site, text, canary=None, expected_binding_sha=None):
        seen["used"] = (canary, expected_binding_sha)
        return True

    monkeypatch.setattr(store, "get", lambda site: {"site": site, "base_url": "https://s.org/", "version": 1})
    monkeypatch.setattr(store, "indexed_task", lambda site, text: ix)
    monkeypatch.setattr(store, "compiled_for", compiled_for)
    monkeypatch.setattr(store, "compiled_used", compiled_used)
    monkeypatch.setattr(store, "shape_used", lambda *a: None)
    monkeypatch.setattr(sg, "reuse_check", lambda *a, **k: None)
    monkeypatch.setattr(sg.compiled, "replay", lambda cx: {
        "answer": "x", "error": None, "final_url": "https://s.org/x", "final_text": "x", "requests": []})
    return sg, ix, expected, seen


def test_http_replay_pins_lookup_and_plain_use_accounting_to_the_indexed_binding(monkeypatch, tmp_path):
    sg, ix, expected, seen = _http_exact_world(monkeypatch, tmp_path, uses=0)
    monkeypatch.setattr(sg, "execute", lambda *a, **k: pytest.fail("HTTP replay should have completed"))
    task = {"id": "t", "site": "s.org", "start_url": "https://s.org/", "task": "Exact?"}
    got = sg.solve_script(task, "fake", reuse=True, legacy=False)
    assert got["reuse"] == "exact_http" and got["answer"] == "x"
    assert seen == {"lookup": expected, "used": (None, expected)}


def test_http_canary_accounting_is_pinned_to_the_indexed_binding(monkeypatch, tmp_path):
    from atlas import compiled as compiled_replay

    sg, ix, expected, seen = _http_exact_world(monkeypatch, tmp_path, uses=compiled_replay.CANARY_EVERY - 1)
    monkeypatch.setattr(sg, "execute", lambda *a, **k: {
        "answer": "x", "error": None, "final_url": "https://s.org/x", "final_text": "x", "run_s": 0.1, "requests": []})
    task = {"id": "t", "site": "s.org", "start_url": "https://s.org/", "task": "Exact?"}
    got = sg.solve_script(task, "fake", reuse=True, legacy=False)
    assert got["reuse"] == "exact" and got["canary"] is True
    assert seen == {"lookup": expected, "used": (True, expected)}


def test_legacy_exact_replay_without_db_source_does_not_execute_the_mutable_path(monkeypatch, tmp_path):
    from atlas import scriptgen as sg

    monkeypatch.setattr(store, "DB", tmp_path / "t.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setattr(store, "SCRIPT_CACHE", tmp_path / "cache")
    c = store.conn()
    c.execute("INSERT INTO active VALUES ('s.org', 1, 'now', 'test')")
    c.commit()
    c.close()
    monkeypatch.setattr(store, "get", lambda site: {"site": site, "base_url": "https://s.org/", "version": 1})
    monkeypatch.setattr(sg, "map_context", lambda *a: "MAP")
    script = tmp_path / "legacy.py"
    script.write_text("def run(page):\n    return 'mutable'\n", encoding="utf-8")
    task = {"id": "t", "site": "s.org", "start_url": "https://s.org/", "task": "Open the docs"}
    store.save_verified_script("s.org", task["task"], str(script))
    c = store.conn()
    c.execute("UPDATE scripts SET code=NULL WHERE site=? AND task_key=?", ("s.org", store._task_key(task["task"])))
    c.commit()
    c.close()

    monkeypatch.setattr(sg, "execute", lambda *a, **k: pytest.fail("mutable legacy path was executed"))

    def no_model(*a, **k):
        raise RuntimeError("model fallback reached")

    monkeypatch.setattr(sg.llm, "call", no_model)
    with pytest.raises(RuntimeError, match="model fallback reached"):
        sg.solve_script(task, "fake", reuse=True, legacy=True)


def test_shape_reuse_requires_the_current_target_not_the_donor_target():
    hit = {"slots": {"person": "person a"}, "fixed": {},
           "answer_sig": {"_final_url": "https://site.test/people/person-a"}}
    params = {"person": "person b"}
    task = "When was person b born?"
    donor_res = {"answer": "1960", "final_url": "https://site.test/people/person-a",
                 "final_text": "person a born 1960", "final_links": []}
    assert sg.shape_target_refusal(task, donor_res, hit, params)

    current_res = {"answer": "1970", "final_url": "https://site.test/people/person-b",
                   "final_text": "person b born 1970", "final_links": []}
    assert sg.shape_target_refusal(task, current_res, hit, params) is None

    same_params = {"person": "person a"}
    same_task = "When was person a born?"
    assert sg.shape_target_refusal(same_task, donor_res, hit, same_params) is None


def test_shape_reuse_ignores_donor_record_count_bounds_but_exact_reuse_keeps_them():
    sig = {"records": True, "fields": ["title"], "count": 19, "min_count": 19, "max_count": 19}
    rows = [{"title": f"row {i}"} for i in range(16)]
    assert sg.sig_mismatch(sig, rows, exact=False) is None
    assert "fewer than the verified minimum" in sg.sig_mismatch(sig, rows, exact=True)


def test_slot_literals_allows_parameterized_url_prefix_but_not_a_whole_slot_literal():
    prefix_code = "def run(page, params):\n    u = 'https://site/info/rfc' + str(params['n'])\n    return u"
    assert sg.slot_literals(prefix_code, {"n": "rfc9110"}) == []
    whole_code = "def run(page, params):\n    u = 'rfc9110' + str(params['n'])\n    return u"
    assert sg.slot_literals(whole_code, {"n": "rfc9110"}) == ["rfc9110"]
    fstring_code = "def run(page, params):\n    u = f'https://site/info/rfc{params[chr(110)]}'\n    return u"
    assert sg.slot_literals(fstring_code, {"n": "rfc9110"}) == []

    joined = "def run(page, params):\n    u = '/person/alice?view=' + params['view']\n    return u"
    assert sg.slot_literals(joined, {"person": "alice", "view": "bio"}) == ["/person/alice?view="]
    invariant = "def run(page, params):\n    u = '/person/' + params['person'] + '?view=' + params['view']\n    return u"
    assert sg.slot_literals(invariant, {"person": "alice", "view": "bio"}) == []


def test_compact_schema_type_names_are_canonicalized():
    got = contract.schema_field_types({"stock_count": "int", "price": "float", "ok": "bool", "name": "str"})
    assert got == {"stock_count": "integer", "price": "number", "ok": "boolean", "name": "string"}


def test_patch_failure_invokes_attempt_audit_stop_before_any_redispatch(monkeypatch, tmp_path):
    sg, _calls, _run_fn, entry, task = _patch_env(monkeypatch, tmp_path)
    monkeypatch.setattr(sg, "reuse_check", lambda *a, **k: "stale")
    stopped = []

    def unsafe_run(p, pa):
        return {"answer": "wrong", "final_url": "https://dlang.org/", "final_text": "wrong",
                "requests": [["POST", "https://dlang.org/write", False, False]]}

    def attempt_stop(res):
        stopped.append(res)
        return True

    errs = []
    got = sg.patch_repair(task, "dlang.org", None, entry, {}, {}, "drift", "m", None,
                          lambda r, ph: None, run_fn=unsafe_run, errors=errs, attempt_stop=attempt_stop)
    assert got is None
    assert stopped and stopped[0]["requests"][0][0] == "POST"
    assert any("refusing redispatch" in e for e in errs)


def test_answer_fix_identical_lists_do_not_force_verify_but_changed_lists_do():
    rows = [{"name": "Python 3.8.0", "size": "10"}, {"name": "Python 3.8.1", "size": "11"}]
    assert sg.answer_fix(rows, [dict(row) for row in rows]) == {"wrap": ["", ""], "verify_always": False}
    changed = [dict(rows[0]), {**rows[1], "size": "12"}]
    assert sg.answer_fix(rows, changed)["verify_always"] is True
    assert sg.answer_fix(rows, rows[:-1])["verify_always"] is True

    sig = sg.answer_sig(rows)
    replayed = [{"name": f"Python 3.8.{i}", "size": str(20 + i)} for i in range(2)]
    assert sg.sig_mismatch(sig, replayed, exact=True) is None
    assert "fields changed" in sg.sig_mismatch(sig, [{"name": "Python 3.8.0"}], exact=True)
    assert "outside" in sg.sig_mismatch(sig, rows * 5, exact=True)


def _record_replay_env(monkeypatch, tmp_path, replay_rows, original_goal=None, verified_goal=None):
    """Exact-indexed two-row record answer whose replay returns ``replay_rows``."""
    monkeypatch.setenv("ATLAS_HTTP", "0")
    monkeypatch.setattr(store, "DB", tmp_path / "records.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setattr(store, "SCRIPT_CACHE", tmp_path / "script-cache")
    monkeypatch.setattr(sg, "OUT", tmp_path / "gen")
    site = "records.test"
    start = f"https://{site}/releases"
    task_text = "List the release rows."
    verified_rows = [{"title": "Alpha", "version": "1"}, {"title": "Beta", "version": "2"}]
    m = {"site": site, "base_url": f"https://{site}/", "version": 1, "templates": [], "connectors": [],
         "site_actions": [], "pages": [], "links": []}
    monkeypatch.setattr(store, "get", lambda s, v=None: m if s == site else None)
    monkeypatch.setattr(sg, "map_context", lambda *a, **k: "MAP")
    monkeypatch.setattr(sg, "final_template", lambda m, url: "records")
    c = store.conn()
    c.execute("INSERT INTO active VALUES (?, 1, 'now', 'test')", (site,))
    c.commit()
    script = tmp_path / "records.py"
    script.write_text("# --- end helpers ---\ndef run(page, params):\n    return []\n_OBS_JS = 'x'", encoding="utf-8")
    verified_text = "\n".join(f"{row['title']} version {row['version']}" for row in verified_rows)
    verified_res = {"answer": verified_rows, "final_text": verified_text, "full_text": verified_text,
                    "final_links": []}
    sig = {**sg.answer_contract_sig({**sg.answer_sig(verified_rows),
                                     "fix": sg.answer_fix(verified_rows, verified_rows)}, verified_res),
           "_start_url": start, "_final_url": start}
    if verified_goal is not None:
        sig["_goal_sig"] = sg._original_goal_sig(contract.StepSpec(task=task_text, original_goal=verified_goal))
    key = store.save_shape(site, "release rows", "records", {}, str(script), sig, task_text)
    spec = contract.StepSpec.from_task({"task": task_text, "task_kind": "extract_records"})
    contract_key = contract.output_contract_key(spec)
    assert store.index_task(site, task_text, key, {}, sig, contract_key=contract_key, start_url=start) is True

    def fake_execute(path, key=None, params=None, **kw):
        rows = [dict(row) for row in replay_rows]
        text = "\n".join(f"{row['title']} version {row['version']}" for row in rows)
        return {"answer": rows, "error": None, "final_url": start, "final_title": "Releases",
                "final_text": text, "full_text": text, "final_links": [], "requests": [],
                "evidence": [], "downloads": [], "run_s": 0.01}

    calls = []

    def fake_llm(model, system, user, **kw):
        if system is sg.VERIFIER:
            calls.append("verify")
            return {"json": {"verdict": "pass", "answer_span": "", "reason": "rows match the page", "next": ""},
                    "text": "", "usd": 0.001, "latency_s": 0.01}
        calls.append("write")
        raise AssertionError(f"unexpected model call for system prompt {system!r}")

    monkeypatch.setattr(sg, "execute", fake_execute)
    monkeypatch.setattr(sg.llm, "call", fake_llm)
    task = {"id": "records", "site": site, "start_url": start, "task": task_text,
            "task_kind": "extract_records"}
    if original_goal is not None:
        task["original_goal"] = original_goal
    return task, calls


@pytest.mark.parametrize("row_count, verify_calls", [(1, 1), (2, 0), (3, 1)])
def test_exact_record_replay_verifies_a_shrinking_list_or_page_growth(monkeypatch, tmp_path, row_count, verify_calls):
    rows = [{"title": "Alpha", "version": "1"}, {"title": "Beta", "version": "2"},
            {"title": "Gamma", "version": "3"}][:row_count]
    task, calls = _record_replay_env(monkeypatch, tmp_path, rows)
    got = sg.solve_script(task, "fake", reuse=True, legacy=False)
    assert got["verified"] is True and got["reuse"] == "exact"
    assert got["answer"] == rows
    assert calls == ["verify"] * verify_calls
    assert got["llm_calls"] == verify_calls


def test_fresh_shape_collision_salts_same_task_on_distinct_start_urls():
    shape = "release files in directory"
    task = "List the files in this release directory."
    params = {}
    template = "release-dir"
    url_a = "https://python.org/ftp/python/3.8.0/"
    url_b = "https://python.org/ftp/python/3.9.0/"
    url_c = "https://python.org/ftp/python/3.10.0/"
    existing = {}

    shape_a = sg._fresh_shape_name(shape, template, params, task, url_a, existing)
    assert shape_a != shape and "[start " in shape_a
    assert sg._fresh_shape_name(shape, template, params, task, url_a, existing) == shape_a
    existing[store.shape_key(shape_a, template, params)] = {"example_task": task, "answer_sig": {"_start_url": url_a}}
    assert sg._fresh_shape_name(shape, template, params, task, url_a, existing) == shape_a

    shape_b = sg._fresh_shape_name(shape, template, params, task, url_b, existing)
    assert shape_b != shape_a
    existing[store.shape_key(shape_b, template, params)] = {"example_task": task, "answer_sig": {"_start_url": url_b}}
    shape_c = sg._fresh_shape_name(shape, template, params, task, url_c, existing)
    assert shape_c not in {shape_a, shape_b}
    assert len({store.shape_key(s, template, params) for s in (shape_a, shape_b, shape_c)}) == 3


def test_concurrent_empty_snapshot_fresh_shape_names_are_start_url_distinct():
    shape = "release files in directory"
    task = "List the files in this release directory."
    params = {}
    template = "release-dir"
    empty_snapshot = {}
    names = [
        sg._fresh_shape_name(shape, template, params, task, url, empty_snapshot)
        for url in ("https://python.org/ftp/python/3.8.0/", "https://python.org/ftp/python/3.9.0/")
    ]
    assert names[0] != names[1]
    assert store.shape_key(names[0], template, params) != store.shape_key(names[1], template, params)


def test_concurrent_empty_snapshot_fresh_shape_names_are_task_distinct_on_same_start_url():
    shape = "price of {item}"
    params = {"item": "ignored-example-value"}
    template = "price-page"
    start = "https://shop.test/items"
    empty_snapshot = {}
    alpha = sg._fresh_shape_name(shape, template, params, "Price of Alpha", start, empty_snapshot)
    beta = sg._fresh_shape_name(shape, template, params, "Price of Beta", start, empty_snapshot)
    alpha_repeat = sg._fresh_shape_name(shape, template, params, "  price   of alpha ", start, empty_snapshot)
    assert alpha != beta
    assert alpha == alpha_repeat
    assert store.shape_key(alpha, template, params) != store.shape_key(beta, template, params)


def test_http_replay_lookup_uses_effective_mapped_start(monkeypatch):
    seen = {}

    def fake_compiled_for(site, task_text, **kwargs):
        seen.update(kwargs)
        return None

    monkeypatch.setattr(store, "compiled_for", fake_compiled_for)
    out = {"errors": []}
    ix = {"key": "shape1", "answer_sig": {}, "params": {}}
    got = sg._http_replay({"task": "List the release rows."}, "records.test",
                          {"base_url": "https://records.test/mapped"}, ix, out, lambda *a: None)
    assert got is None
    assert seen["start_url"] == "https://records.test/mapped"


@pytest.mark.parametrize("verified_goal, verify_calls", [("List every runway at KORD.", 0),
                                                         ("List every helipad at KORD.", 1), (None, 1)])
def test_exact_replay_reverifies_only_when_the_goal_differs_from_the_verified_one(monkeypatch, tmp_path,
                                                                                  verified_goal, verify_calls):
    rows = [{"title": "Alpha", "version": "1"}, {"title": "Beta", "version": "2"}]
    task, calls = _record_replay_env(monkeypatch, tmp_path, rows, original_goal="List every runway at KORD.",
                                     verified_goal=verified_goal)
    got = sg.solve_script(task, "fake", reuse=True, legacy=False)
    assert got["verified"] is True and got["reuse"] == "exact"
    assert calls == ["verify"] * verify_calls
