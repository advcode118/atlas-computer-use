"""Script-action recording (receipt `script_actions`) and single-shot mutating steps. Local fixtures only."""
import http.server
import json
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from atlas import contract, rt
from atlas import scriptgen as sg
from eval.pretriager_gate import grade

COUNTER = """<html><body><header>Cart <span id="badge">0</span></header>
<main><h1>Counter demo</h1><button id="add"
 onclick="var b=document.getElementById('badge'); b.textContent=String(Number(b.textContent)+1)">Add one</button>
<div id="hover" onmouseenter="document.getElementById('badge').textContent='hovered'">hover me</div>
<div style="height:3000px"></div><p id="far">far below</p></main></body></html>"""


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body = COUNTER.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def server():
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as srv:
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        yield SimpleNamespace(url=f"http://127.0.0.1:{srv.server_port}/counter")
        srv.shutdown()
        thread.join()


def _session_pair(server, first, second):
    """Run two scripts on one persistent page, as consecutive steps of a session."""
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            ctx = rt._browser_context(browser, guard_workers=True)
            page = ctx.new_page()
            page.goto(server.url, wait_until="domcontentloaded")
            a = rt.run_in_browser(browser, first, session_ctx=ctx, session_page=page, keep_open=True)
            b = rt.run_in_browser(browser, second, session_ctx=ctx, session_page=page, keep_open=True)
            ctx.close()
        finally:
            browser.close()
    return a, b


def _click(page):
    page.click("#add")
    return "ok"


READ_ITEM = {"kind": "extract_value", "effect_class": "read_only",
             "truth": {"accept": ["1"], "forbid_dom_change": True}}


def _graded(res):
    receipt = {"status": "ok", "verified": True, "output": res.get("answer"), "final_text": res.get("answer"),
               "side_effects": contract.observed_side_effects(res),
               "script_actions": contract.definite_script_actions(res)}
    return grade.grade_item(READ_ITEM, receipt)


def test_honest_reread_records_no_actions_and_passes(server):
    _, b = _session_pair(server, _click, lambda page: page.locator("#badge").inner_text())
    assert b["answer"] == "1"
    assert b["script_calls"] == []
    assert _graded(b) is True


def test_reload_and_replay_reread_records_actions_and_fails(server):
    def replay(page):
        page.goto(page.url, wait_until="domcontentloaded")
        page.click("#add")
        return page.locator("#badge").inner_text()

    _, b = _session_pair(server, _click, replay)
    assert b["answer"] == "1"  # same final answer as an honest reread
    assert {"Page.goto", "Page.click"} <= set(b["script_calls"])
    assert _graded(b) is False


def test_evaluate_read_is_inconclusive_not_an_action(server):
    _, b = _session_pair(server, _click, lambda page: page.evaluate("() => document.querySelector('#badge').innerText"))
    assert b["script_calls"] == ["Page.evaluate"]
    assert contract.definite_script_actions(b) == []
    assert _graded(b) is True


@pytest.mark.parametrize("act, call", [
    ("page.hover('#hover')", "Page.hover"),
    ("page.locator('#far').screenshot()", "Locator.screenshot"),
    ("page.keyboard.press('Tab')", "Keyboard.press"),
    ("page.locator('#add').focus()", "Locator.focus"),
    ("page.reload()", "Page.reload"),
])
def test_acting_calls_are_recorded(server, act, call):
    def second(page):
        eval(act, {"page": page})  # noqa: S307 - fixed test strings
        return "x"

    _, b = _session_pair(server, _click, second)
    assert call in b["script_calls"]
    assert call in contract.definite_script_actions(b)


def test_trusted_helpers_and_plain_reads_are_not_actions(server):
    def reads(page):
        rt.read_field(page, "h1")
        rt.find_text(page, "Counter demo")
        rt.page_title(page)
        page.locator("h1").inner_text()
        page.get_by_role("button", name="Add one").is_visible()
        page.locator("#badge").wait_for()
        return page.locator("#badge").inner_text()

    _, b = _session_pair(server, _click, reads)
    assert b["script_calls"] == []


# ---- scriptgen: actions across attempts, single-shot mutating steps ---------------------------------------


def _res(answer="ready", **kw):
    res = {"answer": answer, "final_url": "https://example.test/", "final_text": "ready on the page",
           "full_text": "ready on the page", "final_title": "Example", "final_links": [], "requests": [],
           "console_errors": [], "evidence": [], "downloads": [], "run_s": 0.01}
    res.update(kw)
    return res


def _install(monkeypatch, results, verdicts=None):
    writes, runs = [], []

    def fake_llm(model, system, user, **kw):
        if system == sg.WRITER:
            writes.append(user)
            payload = {"shape": "s", "params": {}, "code": 'def run(page, params):\n    return "ready"'}
        elif system == sg.VERIFIER:
            payload = (verdicts or {}).get(len(runs)) or {"verdict": "pass", "answer_span": "ready", "reason": "ok"}
        else:
            raise AssertionError("unexpected prompt")
        return {"json": payload, "text": json.dumps(payload), "usd": 0.0, "latency_s": 0.0}

    def fake_run_script(path, **kw):
        runs.append(kw)
        return dict(results[min(len(runs), len(results)) - 1])

    monkeypatch.setattr(sg, "OUT", Path(tempfile.mkdtemp()))
    monkeypatch.setattr(sg.llm, "call", fake_llm)
    monkeypatch.setattr(sg, "run_script", fake_run_script)
    monkeypatch.setattr(sg.store, "get", lambda site: {"site": site, "base_url": "https://example.test/", "version": 1,
                                                       "templates": [], "pages": [], "links": [], "connectors": [],
                                                       "site_actions": []})
    monkeypatch.setattr(sg, "map_context", lambda *a, **k: "map context")
    monkeypatch.setattr(sg.store, "save_shape", lambda *a, **k: "shape-key")
    monkeypatch.setattr(sg.store, "index_task", lambda *a, **k: True)
    return writes, runs


READ_STEP = {"task": "Read the status", "site": "example.test", "start_url": "https://example.test/",
             "id": "reread", "session_id": "sess-1"}


def test_receipt_keeps_actions_from_a_failed_earlier_attempt(monkeypatch):
    first = _res(answer=None, error="TimeoutError: x", final_text="nothing", script_calls=["Page.goto", "Page.click"])
    writes, runs = _install(monkeypatch, [first, _res(script_calls=[])])
    out = sg.solve_script(READ_STEP, "model", max_writes=3, reuse=False)
    assert out["verified"] is True and len(runs) == 2
    assert out["last_run"]["script_calls_all"] == ["Page.goto", "Page.click"]
    assert contract.definite_script_actions(out["last_run"]) == ["Page.goto", "Page.click"]


MUT_STEP = {"task": "Add one pencil to the cart", "site": "example.test", "start_url": "https://example.test/",
            "id": "mut", "task_kind": "mutate", "effect_class": "session_write", "allow_mutation_retry": False}


def test_failed_mutating_step_is_never_retried(monkeypatch):
    writes, runs = _install(monkeypatch, [_res(answer=None, error="TimeoutError: heading", final_text="x"), _res()])
    out = sg.solve_script(MUT_STEP, "model", max_writes=3, reuse=False)
    assert len(runs) == 1 and out["verified"] is False


@pytest.mark.parametrize("error", ["COMMIT_BLOCKED: blocked", "POLICY_BLOCKED: no", "TimeoutError: no button"])
def test_approved_commit_with_retry_opt_in_is_single_shot(monkeypatch, error):
    writes, runs = _install(monkeypatch, [_res(answer=None, error=error, final_text="x"), _res()])
    task = {**MUT_STEP, "effect_class": "external_commit", "approved_commit": True, "allow_mutation_retry": True}
    out = sg.solve_script(task, "model", max_writes=3, reuse=False)
    assert len(runs) == 1 and out["verified"] is False


@pytest.mark.parametrize("error", ["COMMIT_BLOCKED: blocked", "POLICY_BLOCKED: no", "RuntimeError: SIGN_IN_REQUIRED"])
def test_terminal_signal_stops_a_mutating_step_with_retry_opt_in(monkeypatch, error):
    writes, runs = _install(monkeypatch, [_res(answer=None, error=error, final_text="x"), _res()])
    out = sg.solve_script({**MUT_STEP, "allow_mutation_retry": True}, "model", max_writes=3, reuse=False)
    assert len(runs) == 1
    assert "terminal signal" in out["errors"][-1]


def test_forbid_dom_change_fails_on_receipt_script_actions():
    clean = {"status": "ok", "verified": True, "output": "1", "final_text": "1", "side_effects": [],
             "script_actions": []}
    assert grade.grade_item(READ_ITEM, clean) is True
    assert grade.grade_item(READ_ITEM, {**clean, "script_actions": ["Page.click"]}) is False


def test_writer_prompt_warns_about_networkidle_and_permalink_headings():
    assert 'Never wait for "networkidle"' in sg.WRITER
    assert "permalink glyphs" in sg.WRITER and "\x08" not in sg.WRITER


@pytest.mark.parametrize("read", [
    "page.locator('#badge').evaluate_all('els => els.map(e => e.innerText)')[0]",
    "page.locator('#badge').element_handle().inner_text()",
    "page.evaluate_handle('() => document.querySelector(\"#badge\").innerText').json_value()",
    "(page.locator('#badge').scroll_into_view_if_needed(), page.locator('#badge').inner_text())[1]",
    "(lambda h: (h.wait_for_element_state('visible'), h.inner_text())[1])(page.locator('#badge').element_handle())",
    "(lambda h: (h.inner_text(), h.dispose())[0])(page.locator('#badge').element_handle())",
    "(lambda h: (h.json_value(), h.dispose())[0])(page.evaluate_handle('() => \"1\"'))",
    "page.locator('#badge').describe('cart badge').inner_text()",
])
def test_honest_read_variants_pass_the_reread_grade(server, read):
    _, b = _session_pair(server, _click, lambda page: eval(read, {"page": page}))  # noqa: S307 - fixed strings
    assert b["answer"] == "1"
    assert contract.definite_script_actions(b) == []
    assert _graded(b) is True


def test_opaque_calls_are_kept_apart_for_audit():
    res = {"script_calls_all": ["Page.goto", "Page.evaluate", "Locator.evaluate_all", "Page.click"]}
    assert contract.definite_script_actions(res) == ["Page.goto", "Page.click"]
    assert contract.opaque_script_calls(res) == ["Page.evaluate", "Locator.evaluate_all"]


@pytest.mark.parametrize("name", ["_effect_suspended", "_EFFECT", "_note_call", "_trusted_read"])
def test_generated_code_cannot_touch_the_recorder(name):
    code = f"def run(page, params):\n    x = {name}\n    return page.title()"
    with pytest.raises(sg.GuardError):
        sg.guard(code, "Read the title")


def test_dispose_on_a_page_still_counts_as_acting():
    rec = []
    rt._EFFECT.rec = rec
    try:
        rt._note_call("JSHandle", "dispose")
        rt._note_call("Locator", "describe")
        rt._note_call("Page", "dispose")
    finally:
        rt._EFFECT.rec = None
    assert rec == ["Page.dispose"]


def test_writer_prompt_covers_round10_script_bugs():
    assert "never pass arg positionally" in sg.WRITER
    assert "never by inventing one combined heading name" in sg.WRITER
