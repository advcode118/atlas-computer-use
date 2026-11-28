"""Persistent browser sessions and deterministic argmin/argmax runtime operations. Local fixtures only."""
import http.server
import threading
from pathlib import Path
from textwrap import dedent, indent
from types import SimpleNamespace

import pytest

from atlas import rt, runtime

ATLAS = Path(__file__).resolve().parents[1]
RT_SOURCE = (ATLAS / "atlas" / "rt.py").read_text(encoding="utf-8")


class SessionHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_html(self, html, status=200, cookie=False):
        body = html.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        if cookie:
            self.send_header("Set-Cookie", "fixture_cookie=base; Path=/")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/start":
            html = """<html><body><main><h1>Session fixture</h1>
<div id="dom-state">initial</div>
<button id="mark" onclick="document.getElementById('dom-state').textContent='dom-ready'">mark</button>
</main></body></html>"""
            self.send_html(html, cookie=True)
        elif self.path == "/long":
            padding = "x" * 201000
            html = f"<html><body><main><h1>Long</h1><p>{padding}</p><span>needle record</span><b>42</b></main></body></html>"
            self.send_html(html)
        else:
            self.send_html("missing", 404)


@pytest.fixture
def session_server():
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), SessionHandler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield SimpleNamespace(url=f"http://127.0.0.1:{server.server_port}")
        server.shutdown()
        thread.join()


def write_run_script(tmp_path, name, body):
    path = tmp_path / name
    source = RT_SOURCE + "\n\ndef run(page):\n" + indent(dedent(body).strip(), "    ") + "\n"
    path.write_text(source, encoding="utf-8")
    return str(path)


def test_argmin_argmax_are_deterministic_and_require_verified_labels():
    entries = [
        {"label": "Alpha", "quote": "£10.00", "label_verified": True},
        {"label": "Beta", "quote": "£10.00", "label_verified": True},
        {"label": "Gamma", "quote": "£20.00", "label_verified": True},
    ]
    assert rt._compute_operation("argmin", entries, unit="£") == ("Alpha", {"label": "Alpha", "value": "10"})
    assert rt._compute_operation("argmax", entries, unit="£") == ("Gamma", {"label": "Gamma", "value": "20"})
    tied_high = [
        {"label": "First high", "quote": "£20.00", "label_verified": True},
        {"label": "Second high", "quote": "£20.00", "label_verified": True},
    ]
    assert rt._compute_operation("argmax", tied_high, unit="£")[0] == "First high"
    with pytest.raises(ValueError, match="COMPUTATION_LABEL_UNVERIFIED"):
        rt._compute_operation("argmin", [{"label": "Unverified", "quote": "£1.00", "label_verified": False}])
    with pytest.raises(ValueError, match="COMPUTATION_LABEL_UNVERIFIED"):
        rt._compute_operation("argmax", [{"label": "Unverified", "quote": "£1.00"}])


def test_list_of_record_answers_is_handled_for_answer_around_lookup(session_server):
    pw = pytest.importorskip("playwright.sync_api")

    def run(page):
        page.goto(session_server.url + "/long", wait_until="domcontentloaded")
        return [{"name": "needle record", "price": "42"}, {"name": 7, "price": None}]

    with pw.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        out = rt.run_in_browser(browser, run)
        browser.close()
    assert out["error"] is None
    assert out["answer"][0]["name"] == "needle record"
    assert out["session_alive"] is False
    assert "needle record" in out["full_text"]


def test_persistent_session_preserves_state_isolates_sessions_and_close_destroys_it(tmp_path, session_server):
    step_one = write_run_script(tmp_path, "step_one.py", f"""
        goto(page, {session_server.url + '/start'!r})
        page.click('#mark')
        page.evaluate("() => localStorage.setItem('session_marker', 'alpha')")
        page.evaluate("() => document.cookie = 'manual=one; path=/'")
        return 'step-one'
    """)
    read_state = write_run_script(tmp_path, "read_state.py", """
        return {
            'url': page.url,
            'dom': page.locator('#dom-state').inner_text(),
            'storage': page.evaluate("() => localStorage.getItem('session_marker')"),
            'cookies': page.evaluate("() => document.cookie"),
        }
    """)
    fresh_read = write_run_script(tmp_path, "fresh_read.py", f"""
        goto(page, {session_server.url + '/start'!r})
        return {{
            'url': page.url,
            'dom': page.locator('#dom-state').inner_text(),
            'storage': page.evaluate("() => localStorage.getItem('session_marker')"),
            'cookies': page.evaluate("() => document.cookie"),
        }}
    """)

    first = runtime.run_script(step_one, session_id="main-session")
    assert first["error"] is None and first["answer"] == "step-one"
    assert first["session_alive"] is True and first["session_id"] == "main-session"

    chained = runtime.run_script(read_state, session_id="main-session")
    assert chained["error"] is None and chained["session_alive"] is True
    assert chained["answer"]["url"] == session_server.url + "/start"
    assert chained["answer"]["dom"] == "dom-ready"
    assert chained["answer"]["storage"] == "alpha"
    assert "manual=one" in chained["answer"]["cookies"]
    assert "fixture_cookie=base" in chained["answer"]["cookies"]

    isolated = runtime.run_script(fresh_read, session_id="other-session")
    assert isolated["error"] is None and isolated["answer"]["dom"] == "initial"
    assert isolated["answer"]["storage"] is None
    assert "manual=one" not in isolated["answer"]["cookies"]

    assert runtime.close_session("main-session") is True
    assert runtime.close_session("main-session") is False
    destroyed = runtime.run_script(fresh_read, session_id="main-session")
    assert destroyed["error"] is None
    assert destroyed["answer"]["dom"] == "initial"
    assert destroyed["answer"]["storage"] is None
    assert "manual=one" not in destroyed["answer"]["cookies"]
    assert runtime.close_session("main-session") is True
    assert runtime.close_session("other-session") is True


def test_legacy_run_in_browser_signature_uses_trusted_runtime_for_sessions(tmp_path):
    legacy = tmp_path / "legacy_script.py"
    legacy.write_text(
        "def run(page):\n"
        "    return 'trusted-runtime'\n\n"
        "def run_in_browser(browser, run):\n"
        "    return {'answer': 'legacy-wrapper', 'error': None}\n",
        encoding="utf-8",
    )
    result = runtime.run_script(str(legacy), session_id="legacy-session")
    assert result["answer"] == "trusted-runtime"
    assert result["error"] is None
    assert result["session_alive"] is True and result["session_id"] == "legacy-session"
    assert runtime.close_session("legacy-session") is True


def test_effect_class_fail_closed_and_commit_approval(tmp_path, monkeypatch):
    script = write_run_script(tmp_path, "effect.py", "return 'ran'")
    blocked = runtime.run_script(script, effect_class="external_commit", commit_approved=False)
    assert blocked["answer"] is None
    assert blocked["error"] == "COMMIT_BLOCKED: external_commit requires explicit approval"
    approved = runtime.run_script(script, effect_class="external_commit", commit_approved=True)
    assert approved["answer"] == "ran" and approved["error"] is None
    assert "ATLAS_EFFECT_CLASS" in runtime.WORKER_ENV and "ATLAS_COMMIT_APPROVED" in runtime.WORKER_ENV

    monkeypatch.setenv("ATLAS_WORKER", "0")
    refused = runtime.run_script(script, session_id="needs-worker")
    assert refused == {"answer": None, "error": "persistent session_id requires ATLAS_WORKER=1"}


def test_open_session_generates_ids_and_closes_on_exit(monkeypatch):
    closed = []
    monkeypatch.setattr(runtime, "close_session", lambda sid: closed.append(sid) or True)
    with runtime.open_session() as generated:
        assert isinstance(generated, str) and len(generated) == 32
        int(generated, 16)
    assert closed == [generated]
    with runtime.open_session("named") as named:
        assert named == "named"
    assert closed == [generated, "named"]
    with runtime.SessionHandle("direct") as direct:
        assert direct == "direct"
    assert closed == [generated, "named", "direct"]


FAKE_SESSION_WORKER = r'''
import json, os, sys, time
print(json.dumps({"ready": True}), flush=True)
for line in sys.stdin:
    req = json.loads(line)
    if req.get("op") == "close_session":
        print(json.dumps({"ok": True, "closed": True}), flush=True)
        continue
    if req["path"] == "hang":
        time.sleep(60)
    time.sleep(float(req["env"].get("SLEEP") or 0))
    print(json.dumps({"ok": True, "result": {"answer": req["path"], "pid": os.getpid(),
                                             "session_id": req.get("session_id")}}), flush=True)
'''


def fake_pool(tmp_path, monkeypatch, workers):
    script = tmp_path / "fake_session_worker.py"
    script.write_text(FAKE_SESSION_WORKER, encoding="utf-8")
    monkeypatch.setenv("ATLAS_WORKERS", str(workers))
    return runtime._Pool(factory=lambda: runtime._Worker(str(script)))


def test_same_session_is_pinned_to_the_same_worker_and_close_uses_it(tmp_path, monkeypatch):
    pool = fake_pool(tmp_path, monkeypatch, 2)
    try:
        out = []

        def run_session(sid):
            out.append((sid, pool.run("slow", {"SLEEP": "0.25"}, 10, session_id=sid)))

        threads = [threading.Thread(target=run_session, args=("s1",)),
                   threading.Thread(target=run_session, args=("s2",))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        results = dict(out)
        assert results["s1"]["session_id"] == "s1" and results["s2"]["session_id"] == "s2"
        assert results["s1"]["pid"] != results["s2"]["pid"]
        owners = {sid: w for sid, w in pool.session_workers.items()}
        assert owners["s1"] is not owners["s2"]

        again = pool.run("again", {}, 10, session_id="s1")
        assert again["pid"] == results["s1"]["pid"]
        assert pool.close_session("s1") is True
        assert "s1" not in pool.session_workers
        assert pool.close_session("s1") is False
    finally:
        pool.kill()


def test_worker_restart_drops_session_pins_even_when_a_stateless_run_recovers_it(tmp_path, monkeypatch):
    pool = fake_pool(tmp_path, monkeypatch, 1)
    try:
        pool.run("first", {}, 10, session_id="pinned")
        worker = pool.session_workers["pinned"]
        worker.kill()
        recovered = pool.run("stateless", {}, 10)
        assert recovered["answer"] == "stateless" and worker.generation == 2
        assert "pinned" not in pool.session_workers
    finally:
        pool.kill()


def test_stateless_and_session_work_do_not_deadlock_one_worker_and_timeout_drops_pin(tmp_path, monkeypatch):
    pool = fake_pool(tmp_path, monkeypatch, 1)
    try:
        first = pool.run("first", {}, 10, session_id="pinned")
        stateless = pool.run("stateless", {}, 10)
        second = pool.run("second", {}, 10, session_id="pinned")
        assert first["pid"] == stateless["pid"] == second["pid"]
        assert pool.session_workers["pinned"] is pool.workers[0]

        timed_out = pool.run("hang", {}, 0.2, session_id="pinned")
        assert timed_out["error"].startswith("TIMEOUT")
        assert "pinned" not in pool.session_workers
    finally:
        pool.kill()
