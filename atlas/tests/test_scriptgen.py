"""Offline checks for the model-written script path: static guard, grounding checks, verified-script cache."""
from pathlib import Path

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


def test_grounding_allows_subdomain_of_same_site():
    assert grounding(_res(final_url="https://spec.commonmark.org/0.30/", answer="x", final_text="x"), "commonmark.org") is None


def test_verified_script_cache_is_tied_to_active_version(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "t.db")
    c = store.conn()
    c.execute("INSERT INTO active VALUES ('s.org', 3, 'now', 'test')")
    c.commit()
    store.save_verified_script("s.org", "Open  the Docs", "/x.py")
    assert store.verified_script("s.org", "open the docs") == "/x.py"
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
    payload = "def run(page, params):\n    goto(page, 'https://dlang.org/spec/contracts.html')\n    return 'x'"
    src.write_text(sg._MODEL_HEADER + "1). Task: fixture\n" + sg._MODEL_PREFIX + payload + sg._MODEL_SUFFIX,
                   encoding="utf-8")
    calls = []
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


def test_patch_repair_validates_the_original_wrapper_before_transforming_it(monkeypatch, tmp_path):
    """A plain/tampered saved artifact is never sliced into a payload or offered to the patcher model."""
    from atlas import scriptgen as sg
    src = tmp_path / "plain.py"
    src.write_text("def run(page, params):\n    return 'x'\n", encoding="utf-8")
    events = []
    real_split = sg.wrapper.split

    def split(text):
        events.append("split")
        return real_split(text)

    monkeypatch.setattr(sg.wrapper, "split", split)
    monkeypatch.setattr(sg.drift, "numbered_steps", lambda code: events.append("steps"))
    monkeypatch.setattr(sg.llm, "call", lambda *a, **k: pytest.fail("patcher model called for an invalid artifact"))
    errs = []

    got = sg.patch_repair({"task": "Read the docs.", "id": "t"}, "docs.example", None,
                          {"path": str(src), "key": "k", "fixed": {}}, {}, {}, "drift", "m", None,
                          lambda r, ph: None, errors=errs)

    assert got is None and events == ["split"]
    assert errs[0].startswith("patch: UNKNOWN_RUNTIME: plain script where a wrapped model-written script was required")


def test_patch_repair_itself_treats_a_wrapper_refusal_as_terminal(monkeypatch, tmp_path):
    sg, calls, run_fn, entry, task = _patch_env(monkeypatch, tmp_path)
    errs = []

    got = sg.patch_repair(task, "dlang.org", None, entry, {}, {"error": "UNKNOWN_RUNTIME: edited runtime"},
                          "drift", "m", None, lambda r, ph: None, run_fn=run_fn, errors=errs)

    assert got is None and calls == []
    assert errs == ["patch: terminal wrapper refusal (the saved artifact itself must not run)"]


@pytest.mark.parametrize("refusal", ["UNKNOWN_RUNTIME", "LEGACY_RUNTIME", "SCRIPT_UNREADABLE"])
def test_terminal_wrapper_refusals_are_not_sent_to_patch_repair(monkeypatch, tmp_path, refusal):
    """A saved artifact the wrapper itself refused is terminal: reuse falls through without a repair call."""
    from atlas import scriptgen as sg
    site = "docs.example"
    task = {"id": "t", "site": site, "start_url": "https://docs.example/", "task": "Read the current release."}
    path = tmp_path / "saved.py"
    path.write_text("# saved artifact\n", encoding="utf-8")
    entry = {"path": str(path), "params": {}, "key": "k", "shape": "release", "answer_sig": {}}
    monkeypatch.setenv("ATLAS_PATCH", "1")
    monkeypatch.delenv("ATLAS_LOOK", raising=False)
    monkeypatch.setattr(store, "get", lambda s: {"site": s, "base_url": "https://docs.example/", "version": 1})
    monkeypatch.setattr(store, "indexed_task", lambda s, t: entry)
    monkeypatch.setattr(store, "shapes_for", lambda s: [])
    monkeypatch.setattr(store, "shape_used", lambda *a: None)
    monkeypatch.setattr(sg, "map_context", lambda *a, **k: "context")
    monkeypatch.setattr(sg, "execute", lambda *a, **k: {"answer": None, "error": f"{refusal}: bad artifact",
                                                        "wall_s": 0.0})

    def no_patch(*args, **kwargs):
        pytest.fail("terminal wrapper refusal sent to patch_repair")

    monkeypatch.setattr(sg, "patch_repair", no_patch)
    out = sg.solve_script(task, "none", max_writes=0, reuse=True, legacy=False)

    assert out["verified"] is False
    assert any(f"exact replay refused: script error: {refusal}:" in e for e in out["errors"])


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


def test_execute_forwards_trusted_task_site_and_requires_a_model_wrapper(monkeypatch):
    """The model-script caller, not the editable file header, supplies the authorization context used by the wrapper."""
    from atlas import scriptgen as sg
    seen = {}

    def fake_run_script(*args, **kwargs):
        seen["args"] = args
        seen["kwargs"] = kwargs
        return {"answer": None}

    monkeypatch.setattr(sg, "run_script", fake_run_script)
    sg.execute(Path("saved.py"), key="docs.example#member", params={"x": 1}, task="Read the docs.",
               site="docs.example")
    assert seen["args"] == ("saved.py",)
    assert seen["kwargs"] == {
        "timeout": 90, "key": "docs.example#member", "params": {"x": 1}, "task": "Read the docs.",
        "site": "docs.example", "require_model_wrapper": True,
    }
