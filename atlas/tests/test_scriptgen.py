"""Offline checks for the model-written script path: static guard, grounding checks, verified-script cache."""
import pytest

from atlas import store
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
    assert store.verified_script("s.org", "open the docs") is not None
    c.execute("UPDATE active SET version=4 WHERE site='s.org'")  # re-map / heal -> old scripts are not reused
    c.commit()
    assert store.verified_script("s.org", "open the docs") is None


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
    key = store.save_shape(site, "price of {item}", "book", {"item": "A"}, str(script), {}, task_text)
    store.index_task(site, task_text, key, {"item": "A"}, {})

    def execute(path, **kwargs):
        store.index_task(site, task_text, key, {"item": "B"}, {})  # a newer verified correction lands mid-replay
        return {"answer": "£1", "final_url": "https://s.org/item", "final_text": "£1", "error": None}

    monkeypatch.setattr(sg, "execute", execute)
    monkeypatch.setattr(sg, "reuse_check", lambda *args, **kwargs: None)
    task = {"id": "t", "site": site, "start_url": "https://s.org/", "task": task_text}
    got = sg.solve_script(task, "fake", reuse=True, legacy=False)
    assert got["verified"] and got["reuse"] == "exact" and got["llm_calls"] == 0
    row = store.conn().execute("SELECT params_json FROM task_index WHERE site=? AND task_key=?",
                               (site, task_text.lower())).fetchone()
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
        "answer": "x", "error": None, "final_url": "https://s.org/x", "final_text": "x"})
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
        "answer": "x", "error": None, "final_url": "https://s.org/x", "final_text": "x", "run_s": 0.1})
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


def test_credential_binding_sees_locator_positional_values_and_is_case_sensitive():
    from atlas import scriptgen as sg

    locator_code = "def run(page, params):\n    page.locator('input[type=password]').fill(params['password'])\n"
    assert sg.credential_binding_error(locator_code, {"password": "ExactPass1"}, "use password ExactPass1") is None
    assert sg.credential_binding_error(locator_code, {"password": "exactpass1"}, "use password ExactPass1")
    type_code = "def run(page, params):\n    page.locator('input[type=password]').type(params['password'])\n"
    assert sg.credential_binding_error(type_code, {"password": "ExactPass1"}, "use password ExactPass1") is None
    page_two_arg = "def run(page, params):\n    page.fill('input[type=password]', params['password'])\n"
    assert sg.credential_binding_error(page_two_arg, {"password": "ExactPass1"}, "use password ExactPass1") is None


def test_task_header_and_shape_metadata_redact_password_values(monkeypatch, tmp_path):
    from atlas import scriptgen as sg

    assert sg.redact_task_credentials("Register with password Demo1234, then save") == (
        "Register with password [redacted credential], then save")
    monkeypatch.setattr(sg, "OUT", tmp_path)
    path = sg.write_file("example.test", "Register with password Demo1234, then save",
                         "def run(page, params):\n    return 'x'\n", 1)
    text = path.read_text(encoding="utf-8")
    assert "Demo1234" not in text
    assert "[redacted credential]" in text


def test_speculative_reuse_is_noninteractive_and_credential_checked(monkeypatch, tmp_path):
    from atlas import automap, scriptgen as sg

    script = tmp_path / "shape.py"
    script.write_text("def run(page, params):\n    page.locator('input[type=password]').fill(params['password'])\n",
                      encoding="utf-8")
    shape = {"key": "shape1", "shape": "log in", "params": {"password": "ExactPass1"}, "path": str(script),
             "fixed": {}, "answer_sig": {"kind": "text"}, "example_task": "log in"}
    monkeypatch.setattr(automap, "ensure_map", lambda *a, **k: ({"site": "s.org", "base_url": "https://s.org/", "version": 1}, {}))
    monkeypatch.setattr(store, "get", lambda site: {"site": site, "base_url": "https://s.org/", "version": 1})
    monkeypatch.setattr(store, "indexed_task", lambda *a, **k: None)
    monkeypatch.setattr(store, "shapes_for", lambda site: [shape])
    monkeypatch.setattr(sg, "template_fill", lambda *a, **k: (None, {}))
    monkeypatch.setattr(sg.drift, "INTENT_ON", lambda: False)
    monkeypatch.setattr(sg, "SPEC_ON", lambda: True)
    monkeypatch.setattr(sg, "SPEC_WRITE_ON", lambda: False)
    monkeypatch.setattr(sg, "spec_guess", lambda *a, **k: (shape, {"password": "ExactPass1"}))
    monkeypatch.setattr(sg, "confirmation_ready_script", lambda path, *a, **k: str(path))
    monkeypatch.setattr(sg, "_match", lambda *a, **k: (shape, {"password": "ExactPass1"}, "test"))
    monkeypatch.setattr(sg, "MATCH_BATCH_ON", lambda: False)

    submitted = []

    class Future:
        def result(self, timeout=None):
            raise RuntimeError("stop after speculative submission")

    class Pool:
        def submit(self, fn, *args, **kwargs):
            submitted.append((fn, args, kwargs))
            return Future()

    monkeypatch.setattr(sg, "_pool", lambda: Pool())

    def no_execute(*args, **kwargs):
        raise RuntimeError("stop after speculative submission")

    monkeypatch.setattr(sg, "execute", no_execute)
    task = {"id": "t", "site": "s.org", "start_url": "https://s.org/", "task": "use password ExactPass1"}
    with pytest.raises(RuntimeError, match="stop after speculative submission"):
        sg.solve_script(task, "fake", reuse=True, legacy=False,
                        confirm_action=lambda req: (_ for _ in ()).throw(AssertionError("interactive")))
    assert submitted and submitted[0][2]["confirm_action"] is None

    submitted.clear()
    script.write_text("def run(page, params):\n    page.locator('input[type=password]').fill(params['password'])\n",
                      encoding="utf-8")
    monkeypatch.setattr(sg, "spec_guess", lambda *a, **k: (shape, {"password": "exactpass1"}))
    with pytest.raises(RuntimeError, match="stop after speculative submission"):
        sg.solve_script(task, "fake", reuse=True, legacy=False)
    assert not submitted


def test_speculative_approval_result_is_discarded_for_real_confirmation(monkeypatch, tmp_path):
    from atlas import automap, scriptgen as sg

    script = tmp_path / "shape.py"
    script.write_text("def run(page, params):\n    return 'ok'\n", encoding="utf-8")
    shape = {"key": "shape1", "shape": "do it", "params": {}, "path": str(script), "fixed": {},
             "answer_sig": sg.answer_sig("ok"), "example_task": "do it", "template": None}
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setattr(automap, "ensure_map", lambda *a, **k: ({"site": "s.org", "base_url": "https://s.org/", "version": 1, "templates": []}, {}))
    monkeypatch.setattr(store, "get", lambda site: {"site": site, "base_url": "https://s.org/", "version": 1, "templates": []})
    monkeypatch.setattr(store, "indexed_task", lambda *a, **k: None)
    monkeypatch.setattr(store, "shapes_for", lambda site: [shape])
    monkeypatch.setattr(store, "shape_used", lambda *a, **k: None)
    monkeypatch.setattr(store, "index_task", lambda *a, **k: True)
    monkeypatch.setattr(sg, "template_fill", lambda *a, **k: (None, {}))
    monkeypatch.setattr(sg.drift, "INTENT_ON", lambda: False)
    monkeypatch.setattr(sg, "SPEC_ON", lambda: True)
    monkeypatch.setattr(sg, "SPEC_WRITE_ON", lambda: False)
    monkeypatch.setattr(sg, "spec_guess", lambda *a, **k: (shape, {}))
    monkeypatch.setattr(sg, "confirmation_ready_script", lambda path, *a, **k: str(path))
    monkeypatch.setattr(sg, "_match", lambda *a, **k: (shape, {}, "test"))
    monkeypatch.setattr(sg, "MATCH_BATCH_ON", lambda: False)
    monkeypatch.setattr(sg, "_verify", lambda *a, **k: {"verdict": "pass", "answer_span": "ok"})

    class Future:
        def result(self, timeout=None):
            return {"answer": None, "error": "ACTION_APPROVAL_REQUIRED: speculative",
                    "pending_approval": {"nonce": "spec"}, "final_url": "https://s.org/", "final_text": ""}

    class Pool:
        def submit(self, fn, *args, **kwargs):
            assert kwargs["confirm_action"] is None
            return Future()

    monkeypatch.setattr(sg, "_pool", lambda: Pool())
    calls = []

    def real_execute(path, **kwargs):
        calls.append(kwargs)
        return {"answer": "ok", "error": None, "final_url": "https://s.org/", "final_text": "ok", "run_s": 0.1}

    monkeypatch.setattr(sg, "execute", real_execute)
    def confirmer(req):
        return None

    task = {"id": "t", "site": "s.org", "start_url": "https://s.org/", "task": "do it"}
    out = sg.solve_script(task, "fake", reuse=True, legacy=False, confirm_action=confirmer)
    assert calls and calls[0].get("confirm_action") is confirmer
    assert out["spec"]["run_used"] is False
    assert "needs_approval" not in out
    assert out["verified"] is True
