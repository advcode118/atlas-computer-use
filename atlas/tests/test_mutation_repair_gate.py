"""Real-browser checks for the mutating-step repair gate: a failed mutating step is re-run only when the runtime
proves it never acted. Local fixtures only; no model or network calls."""
import http.server
import json
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from atlas import rt, runtime
from atlas import scriptgen as sg

COUNTER = """<html><body><header>Cart <span id="badge">0</span></header>
<main><h1>Counter demo</h1><button id="add"
 onclick="var b=document.getElementById('badge'); b.textContent=String(Number(b.textContent)+1)">Add one</button>
<button id="qty" onclick="sessionStorage.setItem('qty', String(Number(sessionStorage.getItem('qty')||0)+1))">Qty</button>
</main></body></html>"""


class Handler(http.server.BaseHTTPRequestHandler):
    hits = {"action": 0}

    def log_message(self, *args):
        pass

    def _send(self, html):
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/counter"):
            self._send(COUNTER)
        elif self.path.startswith("/action"):
            Handler.hits["action"] += 1
            self._send("<html><body><main><h1>Counter demo</h1><p>added</p></main></body></html>")
        else:
            self._send("<html><body>missing</body></html>")


@pytest.fixture
def server():
    Handler.hits["action"] = 0
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as srv:
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        yield SimpleNamespace(url=f"http://127.0.0.1:{srv.server_port}", hits=Handler.hits)
        srv.shutdown()
        thread.join()


def _run(run, start_url, monkeypatch, open_url=None):
    pw = pytest.importorskip("playwright.sync_api")
    monkeypatch.setenv("ATLAS_EFFECT_CLASS", "session_write")
    monkeypatch.setenv("ATLAS_PARAMS", json.dumps({"__atlas_start_url": start_url}))
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            if open_url is None:
                return rt.run_in_browser(browser, run)
            ctx = browser.new_context()
            try:
                page = ctx.new_page()
                page.goto(open_url, wait_until="domcontentloaded")
                return rt.run_in_browser(browser, run, session_ctx=ctx, session_page=page, keep_open=True)
            finally:
                ctx.close()
        finally:
            browser.close()


def test_click_with_effect_outside_main_is_seen_as_acted(server, monkeypatch):
    def run(page):
        page.goto(server.url + "/counter", wait_until="domcontentloaded")
        page.click("#add")
        raise RuntimeError("Expected confirmation")

    out = _run(run, server.url + "/counter", monkeypatch)
    assert out["state_probe"]["input_dispatched"] is True
    assert sg.observed_state_change(out) is True


def test_get_action_reached_by_navigation_is_seen_as_acted(server, monkeypatch):
    def run(page):
        page.goto(server.url + "/action?add=1", wait_until="domcontentloaded")
        raise RuntimeError("Expected confirmation")

    out = _run(run, server.url + "/counter", monkeypatch)
    assert server.hits["action"] == 1
    assert out["state_probe"]["offsite_navigation"] is True
    assert sg.observed_state_change(out) is True


def test_session_storage_only_write_is_seen_as_acted(server, monkeypatch):
    def run(page):
        page.evaluate("() => sessionStorage.setItem('qty', '1')")  # no input event, no DOM change
        raise RuntimeError("Expected confirmation")

    out = _run(run, server.url + "/counter", monkeypatch, open_url=server.url + "/counter")
    assert out["state_probe"]["storage_changed"] is True
    assert sg.observed_state_change(out) is True


def test_persistent_page_click_is_latched_even_when_loaded_before_the_run(server, monkeypatch):
    def run(page):
        page.click("#qty")
        raise RuntimeError("Expected confirmation")

    out = _run(run, server.url + "/counter", monkeypatch, open_url=server.url + "/counter")
    assert out["state_probe"]["input_dispatched"] is True
    assert sg.observed_state_change(out) is True


def test_genuine_miss_before_any_input_is_provably_unchanged(server, monkeypatch):
    def run(page):
        page.goto(server.url + "/counter", wait_until="domcontentloaded")
        page.wait_for_selector("#does-not-exist", timeout=300)
        return "unreachable"

    out = _run(run, server.url + "/counter", monkeypatch)
    assert "TimeoutError" in str(out["error"])
    probe = out["state_probe"]
    assert probe["complete"] is True
    assert {k: v for k, v in probe.items() if k != "complete"} == dict.fromkeys(sg._PROBE_FLAGS, False)
    assert sg.observed_state_change(out) is False


# ---- end to end: solve_script with the real session runtime ------------------------------------------------


def _install_writer(monkeypatch, codes):
    writes = []

    def fake_llm(model, system, user, **kw):
        if system == sg.WRITER:
            writes.append(user)
            code = codes[min(len(writes), len(codes)) - 1]
            payload = {"shape": "add", "params": {}, "code": code}
        elif system == sg.VERIFIER:
            payload = {"verdict": "pass", "answer_span": "1", "reason": "badge shows 1"}
        else:
            raise AssertionError("unexpected prompt")
        return {"json": payload, "text": json.dumps(payload), "usd": 0.0, "latency_s": 0.0}

    monkeypatch.setattr(sg, "OUT", Path(tempfile.mkdtemp()))
    monkeypatch.setattr(sg.llm, "call", fake_llm)
    monkeypatch.setattr(sg, "map_context", lambda *a, **k: "map context")
    return writes


def _badge(session_id, tmp_path, host):
    path = tmp_path / "read_badge.py"
    path.write_text(rt_source_with("return page.locator('#badge').inner_text()"), encoding="utf-8")
    return runtime.run_script(str(path), key=host, session_id=session_id)["answer"]


def rt_source_with(body):
    return (Path(rt.__file__).read_text(encoding="utf-8") + "\n\ndef run(page):\n    " + body + "\n")


def _task(server, session_id):
    host = server.url.split("://", 1)[1]
    return {"task": "Click Add one once and return the cart badge number", "site": host,
            "start_url": server.url + "/counter", "id": f"gate-{session_id}", "task_kind": "mutate",
            "effect_class": "session_write", "allow_mutation_retry": False, "session_id": session_id}


@pytest.fixture
def no_map(monkeypatch, server):
    host = server.url.split("://", 1)[1]
    monkeypatch.setattr(sg.store, "get", lambda site: {
        "site": site, "base_url": server.url + "/", "version": 1, "templates": [], "pages": [], "links": [],
        "connectors": [], "site_actions": []})
    monkeypatch.setattr(sg.store, "save_shape", lambda *a, **k: "shape-key")
    monkeypatch.setattr(sg.store, "index_task", lambda *a, **k: True)
    return host


def test_acted_then_failed_confirmation_never_clicks_twice(server, no_map, monkeypatch, tmp_path):
    pytest.importorskip("playwright.sync_api")
    click_then_fail = ("def run(page, params):\n    goto(page, %r)\n    page.click('#add')\n"
                       "    raise RuntimeError('Expected confirmation')" % (server.url + "/counter"))
    writes = _install_writer(monkeypatch, [click_then_fail])
    sid = "gate-acted"
    try:
        out = sg.solve_script(_task(server, sid), "model", max_writes=3, reuse=False)
        assert out["verified"] is False
        assert len(writes) == 1
        assert _badge(sid, tmp_path, no_map) == "1"
    finally:
        runtime.close_session(sid)


def test_pre_dispatch_miss_repairs_once_and_clicks_exactly_once(server, no_map, monkeypatch, tmp_path):
    pytest.importorskip("playwright.sync_api")
    miss = ("def run(page, params):\n    goto(page, %r)\n    page.wait_for_selector('#status-banner', timeout=300)\n"
            "    return 'x'" % (server.url + "/counter"))
    click = "def run(page, params):\n    page.click('#add')\n    return page.locator('#badge').inner_text()"
    writes = _install_writer(monkeypatch, [miss, click])
    sid = "gate-miss"
    try:
        out = sg.solve_script(_task(server, sid), "model", max_writes=3, reuse=False)
        assert len(writes) == 2
        assert any("failed before any observed state change" in e for e in out["errors"])
        # the repair ran and clicked once; grounding then rejects the header-only badge (outside <main>), so the
        # third shot is refused too: the real counter proves exactly one click across the whole solve
        assert (out.get("last_run") or {}).get("unverified_answer") == "1"
        assert _badge(sid, tmp_path, no_map) == "1"
    finally:
        runtime.close_session(sid)
